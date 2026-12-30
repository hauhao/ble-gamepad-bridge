# -*- coding: utf-8 -*-
"""系统音频低频触觉层（次低频冲击补充）。

采集系统音频回环，通过 45~110 Hz 带通与自适应基线检测低频冲击
（爆炸、重击等），输出短脉冲给辅助握把马达。回环为系统级混音，
包含语音、音乐等全部播放声音，无法按进程区分来源，因此默认关闭；
仅在用户将游戏音频单独路由到专用回环设备时建议启用。

接口：AudioHaptic(on_level, log_fn=None).start() / .stop()，
每 10 ms 音频块回调 on_level(0~1)（在音频线程里调用）。
"""

import math
import threading
import time

import numpy as np

# ---- 可调参数（改完重启桥接生效）----
AUDIO_SR = 48000             # 回环采样率
AUDIO_BLOCK = 480            # 每块采样数（10ms）
AUDIO_TAP = 10               # 抽取倍数：低频分析降到 4.8kHz（省 CPU）

AUDIO_BAND_F0 = 70.0         # 次低频带通中心频率（Hz）
AUDIO_BAND_Q = 0.80          # Q=0.80 ≈ 45~110Hz（脚步/人声主体在 150Hz 以上被压掉）
AUDIO_HIT_DB = -20.0         # 撞击触发绝对门限（带通 RMS，dBFS）；越负越灵敏
AUDIO_HOLD_DB = -16.0        # 触发后维持震动的下限（低于此值立即释放）
AUDIO_CEIL_DB = -5.0         # 达到此电平即满强度
AUDIO_GAMMA = 1.6            # 感知曲线指数（>1 压低中等音量）
AUDIO_HIT_RISE_DB = 6.0      # 相对自身慢速基线至少突增这么多 dB 才算“撞击”
AUDIO_BASE_UP = 0.15         # 基线跟随上升时间常数（秒）：太慢会把持续音反复当撞击
AUDIO_BASE_DOWN = 1.2        # 基线回落时间常数（秒）
AUDIO_ATTACK_TAU = 0.005     # 起音时间常数（秒）
AUDIO_RELEASE_TAU = 0.07     # 释放时间常数（秒）
AUDIO_MAX_HOLD = 0.55        # 一次撞击最长持续驱动时间（秒）
AUDIO_GATE = 0.03            # 包络低于此值直接归零

_AUDIO_DEBUG = bool(__import__("os").environ.get("JZ_AUDIO_DEBUG"))


class HapticDsp:
    """音频块 → 0~1 触觉包络（纯计算，不依赖音频设备，便于离线调参/测试）。"""

    def __init__(self):
        sr = AUDIO_SR / float(AUDIO_TAP)
        w0 = 2.0 * math.pi * AUDIO_BAND_F0 / sr
        al = math.sin(w0) / (2.0 * AUDIO_BAND_Q)
        a0 = 1.0 + al
        self.b0 = al / a0
        self.b1 = 0.0
        self.b2 = -al / a0
        self.a1 = -2.0 * math.cos(w0) / a0
        self.a2 = (1.0 - al) / a0
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0

        self.env = 0.0               # 输出包络 0~1
        self.base_db = None          # 次低频慢速基线（dBFS）
        self.hold_t = 0.0            # 撞击后剩余可保持时间（秒）

        self.dt = AUDIO_BLOCK / float(AUDIO_SR)
        self.a_att = 1.0 - math.exp(-self.dt / AUDIO_ATTACK_TAU)
        self.a_rel = 1.0 - math.exp(-self.dt / AUDIO_RELEASE_TAU)
        self.a_base_up = 1.0 - math.exp(-self.dt / AUDIO_BASE_UP)
        self.a_base_dn = 1.0 - math.exp(-self.dt / AUDIO_BASE_DOWN)

    # ---- 次低频带通（biquad，状态跨块延续）----
    def _low_rms(self, x):
        n = (len(x) // AUDIO_TAP) * AUDIO_TAP
        if n <= 0:
            return 0.0
        low = x[:n].reshape(-1, AUDIO_TAP).mean(axis=1)
        b0, b1, b2, a1, a2 = self.b0, self.b1, self.b2, self.a1, self.a2
        x1, x2, y1, y2 = self.x1, self.x2, self.y1, self.y2
        s = 0.0
        for v in low.tolist():
            y = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2 = x1
            x1 = v
            y2 = y1
            y1 = y
            s += y * y
        self.x1, self.x2, self.y1, self.y2 = x1, x2, y1, y2
        return math.sqrt(s / len(low))

    def process(self, block):
        """输入一块单声道 float 采样（约 AUDIO_BLOCK 个），输出 0~1 触觉强度。"""
        x = np.asarray(block, dtype=np.float64).reshape(-1)
        if x.size == 0:
            return 0.0

        # 1) 次低频能量 → dBFS
        low_rms = self._low_rms(x)
        low_db = 20.0 * math.log10(low_rms * 1.41421356 + 1e-9)

        # 2) 慢速基线（跟随环境低频电平）
        if self.base_db is None:
            self.base_db = low_db
        elif low_db >= self.base_db:
            self.base_db += (low_db - self.base_db) * self.a_base_up
        else:
            self.base_db += (low_db - self.base_db) * self.a_base_dn
        rise_db = low_db - self.base_db

        # 3) 撞击判定：绝对够响 + 相对基线突增
        hit = low_db >= AUDIO_HIT_DB and rise_db >= AUDIO_HIT_RISE_DB
        if hit:
            self.hold_t = AUDIO_MAX_HOLD

        # 4) 目标强度：保持期内跟随当前响度，否则归零
        target = 0.0
        if self.hold_t > 0.0 and low_db >= AUDIO_HOLD_DB:
            self.hold_t -= self.dt
            m = (low_db - AUDIO_HIT_DB) / (AUDIO_CEIL_DB - AUDIO_HIT_DB)
            if m < 0.0:
                m = 0.0
            elif m > 1.0:
                m = 1.0
            target = m ** AUDIO_GAMMA
        else:
            self.hold_t = 0.0

        # 5) 快起慢落包络
        if target > self.env:
            self.env += (target - self.env) * self.a_att
        else:
            self.env += (target - self.env) * self.a_rel
        if self.env < AUDIO_GATE:
            self.env = 0.0
        return self.env

    def level(self, block):
        """兼容旧接口：返回 0~1 触觉强度。"""
        return self.process(block)


class AudioHaptic(threading.Thread):
    """后台线程：WASAPI 回环采集系统声音 → HapticDsp → on_level(0~1)。"""

    def __init__(self, on_level, log_fn=None):
        super().__init__(daemon=True, name="AudioHaptic")
        self._on_level = on_level
        self._log_fn = log_fn or (lambda *a: None)
        self._stop = threading.Event()
        self._dsp = HapticDsp()
        self._spk_id = None
        self._fail_logged = False

    def stop(self):
        self._stop.set()

    def _log(self, msg):
        try:
            self._log_fn(msg)
        except Exception:
            pass

    def run(self):
        try:
            import soundcard as sc
        except Exception as e:
            self._log("[音频触觉] 未安装 soundcard，音频触觉不可用（不影响其他功能）：%s" % e)
            return

        debug_next = 0.0
        while not self._stop.is_set():
            try:
                spk = sc.default_speaker()
                if spk is None:
                    raise RuntimeError("系统没有默认播放设备")
                mic = sc.get_microphone(spk.id, include_loopback=True)
                if mic is None:
                    raise RuntimeError("当前播放设备不支持回环采集")
                channels = int(getattr(mic, "channels", 2) or 2)
                channels = 2 if channels >= 2 else 1
                self._spk_id = spk.id
                self._log("[音频触觉] 已启用：回环采集系统声音（%s）→ 低频冲击补充。" % spk.name)

                def new_recorder():
                    return mic.recorder(samplerate=AUDIO_SR, channels=channels,
                                        blocksize=AUDIO_BLOCK)

                with new_recorder() as rec:
                    last_switch_check = time.time()
                    while not self._stop.is_set():
                        data = rec.record(numframes=AUDIO_BLOCK)
                        if data is None or len(data) == 0:
                            continue
                        arr = np.asarray(data, dtype=np.float64)
                        if arr.ndim == 2 and arr.shape[1] > 1:
                            mono = arr.mean(axis=1)
                        else:
                            mono = arr.reshape(-1)
                        level = self._dsp.process(mono)
                        try:
                            self._on_level(level)
                        except Exception:
                            pass
                        if _AUDIO_DEBUG:
                            now = time.time()
                            if now >= debug_next and level > 0.0:
                                debug_next = now + 0.1
                                self._log("[音频] level=%.2f env=%.2f" % (level, self._dsp.env))
                        # 默认播放设备换了（如插耳机）：重开回环
                        now = time.time()
                        if now - last_switch_check > 2.0:
                            last_switch_check = now
                            try:
                                if sc.default_speaker().id != self._spk_id:
                                    break
                            except Exception:
                                break
            except Exception as e:
                if not self._fail_logged:
                    self._fail_logged = True
                    self._log("[音频触觉] 采集异常，稍后重试（不影响其他功能）：%s" % e)
                try:
                    self._on_level(0.0)
                except Exception:
                    pass
                self._stop.wait(2.0)
        try:
            self._on_level(0.0)
        except Exception:
            pass
