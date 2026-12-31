"""JZ-V3N 震动映射内核（线性直通）。

参考同款手柄的成熟开源实现：
  - nmb0725/JD-jzv3n-gamepad（VID 0x20BC / PID 0x505E）：把 SCP/XInput 输出的
    big_motor / small_motor 两个字节原样写入手柄，仅在字节变化时写 HID，
    不做低端放大、事件整形、脉冲拉伸或冷却。
  - Linux drivers/hid/hid-betopff.c（同 VID 0x20bc）：strong_magnitude / 256
    线性映射到马达字节。

本机双 ERM 马达的物理特性：
  - 字节 2 = 左握把（4 偏心块，强而快），字节 3 = 右握把（2 偏心块，弱而沉）；
  - 驱动字节 < 0x70 马达不转，0x70 起转后随字节增大连续加强。

Xbox 360 / PS4 的游戏震动曲线本身就是按“真实马达有启动电压死区”设计的。
因此这里把 XInput 的 large/small 一对一线性映射到左右马达，让 0x70 这个物理
起转门槛自然过滤掉引擎/路面底噪，而不人为把底噪抬到起转点之上。

起震门槛 start_input 默认 110/255：略低于硬件 0x70（112），在 GTA5 驾驶底噪
（19~109）与《时之笛》等游戏的中等震动（110~150）之间取平衡点；达到门槛后
从 0x70 线性铺到 0xFF，仍不做任何低端放大或事件整形。
"""

import configparser
import os

MOTOR_ON_BYTE = 0x70   # 实测物理起转字节；仅用于把低于它的驱动归一为 0，不做低端放大

DEFAULTS = {
    "gain": 1.0,
    "left_gain": 1.0,
    "right_gain": 1.0,
    "start_input": 110,
    "deadband": 6,
    "min_interval": 0.08,
}


class RumbleConfig:
    """震动参数；从同目录 haptic.ini 的 [rumble] 读取，缺项用默认值。"""

    def __init__(self, path=None):
        for k, v in DEFAULTS.items():
            setattr(self, k, v)
        self.applied = {}
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "haptic.ini")
        try:
            cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
            if not cp.read(path, encoding="utf-8-sig"):
                return

            def val(sec, key, lo, hi, is_int=False, default=None):
                try:
                    f = float(cp.get(sec, key))
                except Exception:
                    return default
                f = max(lo, min(hi, f))
                return int(round(f)) if is_int else f

            def apply(attr, sec, key, lo, hi, is_int=False):
                v = val(sec, key, lo, hi, is_int)
                if v is not None:
                    setattr(self, attr, v)
                    self.applied["%s.%s" % (sec, key)] = v

            apply("gain", "rumble", "gain", 0.2, 2.0)
            apply("left_gain", "rumble", "left_gain", 0.2, 2.0)
            apply("right_gain", "rumble", "right_gain", 0.2, 2.0)
            apply("start_input", "rumble", "start_input", 0, 255, True)
            apply("deadband", "rumble", "deadband", 0, 20, True)
            apply("min_interval", "rumble", "min_interval", 0.0, 0.5)
        except Exception:
            pass

    def summary(self):
        return ("gain=%.2f left=%.2f right=%.2f start_input=%d deadband=%d "
                "min_interval=%.2f motor_on=0x%02X" % (
                    self.gain, self.left_gain, self.right_gain,
                    self.start_input, self.deadband, self.min_interval,
                    MOTOR_ON_BYTE))


RUMBLE_CONFIG = RumbleConfig()


def _drive(value, gain, start_input=None):
    """0~255 输入 × 增益 → 0 或 0x70~0xFF 马达驱动字节（线性，无低端放大）。

    输入低于 start_input 时完全静默；达到后从硬件最轻档 0x70 开始线性铺到 0xFF。
    start_input=0 时退化为纯字节直通，由硬件物理门槛 0x70 过滤。
    默认 110 是 GTA5 驾驶底噪过滤与《时之笛》中等震动保留之间的平衡点：
    110~111 这类最轻意图震动以硬件最轻档 0x70 呈现，而非把 19~109 的噪声抬起。
    """
    start = RUMBLE_CONFIG.start_input if start_input is None else start_input
    v = int(round(max(0, min(255, value)) * gain))
    if v <= 0 or v < start:
        return 0
    if start <= 0:
        return v if v >= MOTOR_ON_BYTE else 0
    if start >= 255:
        return 255
    t = (v - start) / float(255 - start)
    return min(255, MOTOR_ON_BYTE + int(round((255 - MOTOR_ON_BYTE) * t)))


def map_rumble(large, small, cfg=None):
    """XInput (large, small) → 本机 (左握把, 右握把) 驱动字节。"""
    cfg = cfg or RUMBLE_CONFIG
    g, start = cfg.gain, cfg.start_input
    return (_drive(large, g * cfg.left_gain, start),
            _drive(small, g * cfg.right_gain, start))


def should_write(want, prev, now, out_since, cfg=None):
    """决定是否写这一帧：边沿立即写；非边沿受死区与最小间隔约束。"""
    cfg = cfg or RUMBLE_CONFIG
    wl, wr = want
    if prev[0] < 0:
        # 重连后硬件状态未知：即使目标为 (0,0) 也必须补写零帧确认停震
        return True
    pl, pr = prev
    if (wl, wr) == (pl, pr):
        return False
    edge = ((pl == 0) != (wl == 0)) or ((pr == 0) != (wr == 0))
    if edge or not (wl or wr):
        return True
    if now - out_since < cfg.min_interval:
        return False
    return max(abs(wl - pl), abs(wr - pr)) >= cfg.deadband
