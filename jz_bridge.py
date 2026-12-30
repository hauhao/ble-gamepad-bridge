# -*- coding: utf-8 -*-
"""
京东京造 JZ-V3N 手柄 -> 虚拟 Xbox 360 手柄 桥接程序（含震动转发）
=================================================================

原理：
    JZ-V3N 为电视/Android TV 设计，通过蓝牙 BLE（HID over GATT）连接，
    Windows 识别的是一般 HID 游戏手柄（DirectInput），主流 PC 游戏只认 XInput。
    本程序读取其 HID 输入报告，实时翻译成 Xbox 360 手柄信号，通过 ViGEmBus
    虚拟总线输出；并把游戏发给虚拟手柄的震动，转发回物理手柄的马达。

硬件（2023 拆机帖 tieba.baidu.com/p/8361075123 + 实机复测）：
    北通板 / TLSR8271F512ET48（泰凌微 BLE 5.1，START 云游戏定制）、普耀摇杆
    （中心死区约 7%、无十字吸附）、两个线性扳机电位器、微动肩键与 ABXY、
    两个可编程背键、4:2 非对称双 ERM 震动马达、450mAh 电池、260g（含可拆配重）。
    输入侧：摇杆用 7% 径向平滑死区+重映射；线性扳机 0~255 模拟量透传，
    支持 haptic.ini [input] 零点/满程/死区校准；Col01 的 Play 键映射为
    Xbox Guide / DS4 PS；M1/M2 背键为硬件本地录制（固件不单独上报，
    重放已录按键），Fn 为固件内部修饰键。参考 missxueo/jzv3n-xbox-driver。
    震动侧：4:2 非对称 ERM 与声学实测一致（左 4 偏心块强而快、右 2 偏心块弱而沉），
    默认 console 预设对标 Xbox 360 / PS4 默认形态（XInput 值近似线性占空比、
    无低强度 dB 放大、中弱事件最小静默间隔、右马达只参与明确重震）；
    第八版原曲线完整保留为 classic 预设（haptic.ini profile=classic）。

协议（逆向自 JZ-V3N / 小米手柄）：
    输入报告 ID 3（11 字节，BLE 实测格式）：
        [0]=0x03 报告 ID
        [1]=保留
        [2]=十字键（0~7 方向，15=松开）
        [3]=按钮组1：bit0=A bit1=B bit3=X bit4=Y bit6=LB bit7=RB
        [4]=按钮组2：bit2=Back bit3=Start bit5=L3 bit6=R3；bit0/bit1 为左右扳机数字标志
        [5]=左摇杆X [6]=左摇杆Y [7]=右摇杆X [8]=右摇杆Y  （int8，中心 0，Y 向下为正）
        [9]=左扳机 [10]=右扳机（0~255）
    震动（BLE 实测可用通道）：
        该手柄 BLE 模式下 HID 报告里没有任何可写的输出/特征报告（HOGP 无输出
        报告特征），震动走厂商私有 GATT 服务 0x7310 的写特征 0x7312，6 字节帧：
            [0x02, 0x08, 左/大马达 0~255, 右马达 0~255, 0x00, 0x00]
        协议逆向自「天翼云游戏 TV 版」APK（CloudUsbManager.blueVibrator）。
        实测要点：固件不会自动停震，必须显式写 00 00；起震/停震有约 0.2 秒延迟。
        双马达：字节 2 = 左握把马达，字节 3 = 右握把马达，两路都能独立驱动
        （2026-12-30 握持复测确认：仅写左通道→左手震，仅写右通道→右手震，右手力度偏弱、
        转速偏低：声学实测左马达 0x70→0xFF 基频约 106→239Hz，右马达约 111→133Hz，
        即右马达是较“沉”的重转子；旧版只写左通道故右马达从未被驱动）。
        本程序把左握把当主通道（保持用户认可的第一版合并映射），右握把作为辅助通道
        只跟随 large（低频重震动），在撞击/轰鸣时补一层低频厚度。
        另保留旧协议 [0x20, 小, 大] 的 HID 特征/输出报告路径作兜底（其他固件用）。

连接管理（重点）：
    手柄空闲休眠时会断开 BLE 链路，但 Windows 里 HID 设备节点仍然存在。
    本程序用后台线程低频查询 BLE 链路状态并缓存结果；确认链路真的建立后
    才打开句柄。输入线程只做"带超时的阻塞读取 + 转发"，绝不调用 WinRT，
    避免状态查询卡住输入。读取失败会退避重试；休眠时静默等待，按任意键
    唤醒后自动接回。若活跃使用后突然长时间无输入但链路仍显示已连接，
    会重新打开一次 HID 句柄，以恢复可能失效的句柄。

用法：
    python jz_bridge.py                 正常桥接（右下角托盘图标显示状态，右键可退出）
    python jz_bridge.py --no-vibration  关闭震动转发
    python jz_bridge.py --no-audio-haptic  关闭系统音频驱动的触觉（只保留游戏震动）
    python jz_bridge.py --no-xbox       校准模式：只打印原始报告
    python jz_bridge.py --rumble-test   连上后震动 0.5 秒自检
    python jz_bridge.py --no-tray       不显示托盘图标（纯后台）

音频触觉（jz_audio_haptic.py，可选，默认关闭）：
    通过 WASAPI 回环采集系统默认扬声器的全部播放混音，检测 45~110Hz 低频冲击
    作为辅助握把的短脉冲补充。由于回环是设备级混音，无法区分游戏与开黑语音、
    音乐、系统提示音等来源，因此默认关闭以免误触；游戏 XInput 震动始终独立工作。
    如确需启用，请在 haptic.ini 设 [audio] enable=1，并配合虚拟音频设备把游戏
    音频单独路由到专用回环设备。

退出：
    右下角托盘的「京造手柄」图标 → 右键 → 退出（关闭手柄桥接）
    或双击 jz-controller\停止桥接.lnk

通用化（device_profiles.py + devices.ini）：
    京造 JZ-V3N（20BC:505E）仍走上面完全未改动的第八版专用路径；
    其他标准 HID 游戏手柄由设备档案驱动，HID 描述符自动解析按键/摇杆，
    震动可按档案走 HID 输出/特征报告或私有 GATT 写特征。
    python jz_bridge.py --list-devices   列出本机手柄与匹配档案
    python jz_bridge.py --list-profiles  列出内置与自定义档案
    python jz_bridge.py --profile NAME   强制使用指定档案
    python probe_device.py --list        探测新手柄并生成 devices.ini 模板
"""

import argparse
from collections import deque
import math
import os
import sys
import threading
import time

try:
    import hid
except ImportError:
    print("[错误] 缺少 hidapi 库，请先运行 install.bat")
    sys.exit(1)

try:
    import vgamepad as vg
except ImportError:
    print("[错误] 缺少 vgamepad 库，请先运行 install.bat")
    sys.exit(1)

try:
    import device_profiles as dp
except ImportError:
    dp = None

try:
    import jz_imu
except ImportError:
    jz_imu = None


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
VID = 0x20BC
PID = 0x505E
# 当前生效的设备档案；默认京造 JZ-V3N（第八版专用路径，行为完全不变）
ACTIVE_PROFILE = dp.BUILTIN_PROFILES["jz_v3n"] if dp else None
ACTIVE_LAYOUT = None

# 输入（依据 2023 拆机帖 + 实机）：普耀摇杆中心死区约 7%、无十字吸附；
# 两个帝国线性扳机电位器顺滑精准；微动肩键/ABXY；两颗可编程背键；
# 主控泰凌微 TLSR8271F512ET48（北通 2S 贴牌、START 云游戏定制）。
# 左右摇杆统一使用逐轴线性死区重映射：每根轴独立按 (|v|-dz)/(1-dz) 铺到 ±1，
# 斜向推摇杆时两轴不再因径向半径互相牵制，满推每轴都能到头；死区匹配硬件约 7%，
# 与同款手柄参考项目 missxueo/jzv3n-xbox-driver 的线性映射一致。
DEADZONE = 0.07         # 左摇杆逐轴死区（归一化 0~1，haptic.ini [input].stick_deadzone 可调）
STICK_GAMMA = 1.0       # 左摇杆响应指数（1.0=严格线性；haptic.ini [input].stick_gamma 可调）
STICK_SMOOTH = 0.0      # 左摇杆一阶低通时间常数（秒，0=关闭无附加延迟）
RIGHT_STICK_DEADZONE = 0.063   # 右摇杆逐轴死区（8/127，与 jzv3n-xbox-driver 一致；haptic.ini 可调）
RIGHT_STICK_GAMMA = 1.0        # 右摇杆响应指数（1.0=严格线性；>1 中心更精细，<1 起步更灵敏）
RIGHT_STICK_SMOOTH = 0.02      # 右摇杆一阶低通时间常数（秒，0=关闭；抹平 8bit 量化台阶）
TRIGGER_MIN = 0         # 线性扳机零点校准（0~255，默认 0 保持原样）
TRIGGER_MAX = 255       # 线性扳机满程校准（0~255，默认 255 保持原样）
TRIGGER_DEADZONE = 0    # 线性扳机死区（0~20 /255，默认 0 保持电位器线性细腻）
READ_TIMEOUT_MS = 50   # 读取等待超时（有数据立即返回，无数据每 50ms 醒一次）
STALE_SILENCE = 120.0  # 活跃使用后静默超过该秒数且链路仍在：刷新手柄句柄
                       # （每次刷新会重开句柄并复位虚拟手柄，若恰在此时按键会感到一次
                       #  “延迟/丢一下”；20s 太敏感，60s 在 GTA5 过场/挂机仍会误触发）
READ_ERR_LIMIT = 3     # 连续读失败多少次判定为断开
RUMBLE_ID = 0x20       # 旧协议震动报告 ID（HID 特征/输出报告兜底用）
RUMBLE_STALE_STOP = 8.0   # 私有通道安全阀：超过该秒数没收到新的震动回调，自动写 0 停震
#   ViGEm 对“同值重复提交”会去重，但持续震动时 _on_rumble 每次回调都会 touch() 续期，
#   因此 8 秒足够区分“持续同值震动”与“游戏已停震但最后一帧 0 丢失”。

# ---- 震动：线性直通（详见 jz_rumble.py）----
# 实测：驱动字节 < 0x70 马达不转；0x70 起转后随字节连续增强。
# 参照同款手柄开源项目 nmb0725/JD-jzv3n-gamepad（VID 0x20BC/PID 0x505E）与
# Linux hid-betopff：XInput large/small 一对一线性映射到左右马达，仅在变化时
# 写帧，不做低端 dB 放大、事件整形、脉冲保底或冷却。起震门槛默认 110/255
# （仅略低于硬件 0x70 起转字节），滤掉 GTA5 驾驶时 19~109 的引擎/路面底噪，
# 同时保留《时之笛》等游戏中 110~150 的中等强度反馈；无人为低端放大。
from jz_rumble import RUMBLE_CONFIG, MOTOR_ON_BYTE, map_rumble, should_write

AUDIO_STALE = 0.8              # 音频触觉层超过该秒数没更新则视为 0
HAPTIC_AUDIO_ENABLE = RUMBLE_CONFIG.audio_enabled
DISABLE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "disable.flag")
                               # 紧急熔断文件：存在时桥接拒绝启动，防止异常自启导致持续震动


def _load_haptic_ini():
    """读取同目录 haptic.ini 的输入校准项（震动项由 jz_rumble.py 解析）。"""
    global DEADZONE, STICK_GAMMA, STICK_SMOOTH
    global RIGHT_STICK_DEADZONE, RIGHT_STICK_GAMMA, RIGHT_STICK_SMOOTH
    global TRIGGER_MIN, TRIGGER_MAX, TRIGGER_DEADZONE
    applied = dict(RUMBLE_CONFIG.applied)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "haptic.ini")
    try:
        import configparser
        cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        if not cp.read(path, encoding="utf-8-sig"):
            return applied

        def val(sec, key, lo, hi, is_int=False):
            try:
                f = float(cp.get(sec, key))
            except Exception:
                return None
            f = max(lo, min(hi, f))
            v = int(round(f)) if is_int else f
            applied["%s.%s" % (sec, key)] = v
            return v

        v = val("input", "stick_deadzone", 0.0, 0.25)
        if v is not None:
            DEADZONE = v
        v = val("input", "stick_gamma", 0.5, 2.0)
        if v is not None:
            STICK_GAMMA = v
        v = val("input", "stick_smooth", 0.0, 0.10)
        if v is not None:
            STICK_SMOOTH = v
        v = val("input", "right_stick_deadzone", 0.0, 0.25)
        if v is not None:
            RIGHT_STICK_DEADZONE = v
        v = val("input", "right_stick_gamma", 0.5, 2.0)
        if v is not None:
            RIGHT_STICK_GAMMA = v
        v = val("input", "right_stick_smooth", 0.0, 0.10)
        if v is not None:
            RIGHT_STICK_SMOOTH = v
        v = val("input", "trigger_min", 0, 255, True)
        if v is not None:
            TRIGGER_MIN = v
        v = val("input", "trigger_max", 0, 255, True)
        if v is not None:
            TRIGGER_MAX = v
        v = val("input", "trigger_deadzone", 0, 20, True)
        if v is not None:
            TRIGGER_DEADZONE = v
    except Exception:
        pass
    return applied


HAPTIC_INI = _load_haptic_ini()

XUSB = vg.XUSB_BUTTON
NAME_TO_XUSB = {
    "A": XUSB.XUSB_GAMEPAD_A,
    "B": XUSB.XUSB_GAMEPAD_B,
    "X": XUSB.XUSB_GAMEPAD_X,
    "Y": XUSB.XUSB_GAMEPAD_Y,
    "LB": XUSB.XUSB_GAMEPAD_LEFT_SHOULDER,
    "RB": XUSB.XUSB_GAMEPAD_RIGHT_SHOULDER,
    "BACK": XUSB.XUSB_GAMEPAD_BACK,
    "START": XUSB.XUSB_GAMEPAD_START,
    "L3": XUSB.XUSB_GAMEPAD_LEFT_THUMB,
    "R3": XUSB.XUSB_GAMEPAD_RIGHT_THUMB,
    "UP": XUSB.XUSB_GAMEPAD_DPAD_UP,
    "DOWN": XUSB.XUSB_GAMEPAD_DPAD_DOWN,
    "LEFT": XUSB.XUSB_GAMEPAD_DPAD_LEFT,
    "RIGHT": XUSB.XUSB_GAMEPAD_DPAD_RIGHT,
    "GUIDE": XUSB.XUSB_GAMEPAD_GUIDE,
}

# 虚拟 DS4 模式（可选 --ds4 / --imu）：承载 IMU 输入给支持 DS4 体感的 PC 游戏。
# 震动回调签名与 X360 完全一致，第八版震动曲线不受影响。
DS4 = vg.DS4_BUTTONS
DPAD = vg.DS4_DPAD_DIRECTIONS
NAME_TO_DS4 = {
    "A": DS4.DS4_BUTTON_CROSS,
    "B": DS4.DS4_BUTTON_CIRCLE,
    "X": DS4.DS4_BUTTON_SQUARE,
    "Y": DS4.DS4_BUTTON_TRIANGLE,
    "LB": DS4.DS4_BUTTON_SHOULDER_LEFT,
    "RB": DS4.DS4_BUTTON_SHOULDER_RIGHT,
    "BACK": DS4.DS4_BUTTON_SHARE,
    "START": DS4.DS4_BUTTON_OPTIONS,
    "L3": DS4.DS4_BUTTON_THUMB_LEFT,
    "R3": DS4.DS4_BUTTON_THUMB_RIGHT,
}
DS4_DPAD = {
    frozenset(): DPAD.DS4_BUTTON_DPAD_NONE,
    frozenset(("UP",)): DPAD.DS4_BUTTON_DPAD_NORTH,
    frozenset(("DOWN",)): DPAD.DS4_BUTTON_DPAD_SOUTH,
    frozenset(("LEFT",)): DPAD.DS4_BUTTON_DPAD_WEST,
    frozenset(("RIGHT",)): DPAD.DS4_BUTTON_DPAD_EAST,
    frozenset(("UP", "RIGHT")): DPAD.DS4_BUTTON_DPAD_NORTHEAST,
    frozenset(("UP", "LEFT")): DPAD.DS4_BUTTON_DPAD_NORTHWEST,
    frozenset(("DOWN", "RIGHT")): DPAD.DS4_BUTTON_DPAD_SOUTHEAST,
    frozenset(("DOWN", "LEFT")): DPAD.DS4_BUTTON_DPAD_SOUTHWEST,
}


def log(*parts):
    """带时间戳的日志输出（pythonw 下 stdout 已被重定向到日志文件）。"""
    print(time.strftime("[%H:%M:%S]"), *parts, flush=True)


# ---------------------------------------------------------------------------
# 协议解析
# ---------------------------------------------------------------------------
def _s8(b):
    """无符号字节 -> 有符号 int8（JZ-V3N 摇杆中心为 0）"""
    return b - 256 if b >= 128 else b


def parse_report(data):
    """解析一条 HID 输入报告。

    返回 (buttons:set[str], axes:(lx,ly,rx,ry), triggers:(lt,rt)) 或 None
    """
    n = len(data)
    if n == 0:
        return None

    rid = data[0]
    if rid == 3 and n >= 11:
        # BLE 实测报告格式
        b1, b2, dpad = data[3], data[4], data[2]
        ax = (data[5], data[6], data[7], data[8])
        lt, rt = data[9], data[10]
        guide = False
    elif rid == 4 and n >= 21:
        # 小米协议完整报告（含加速度计 / 电量 / MI 键）
        b1, b2, dpad = data[1], data[2], data[4]
        ax = (data[5], data[6], data[7], data[8])
        lt, rt = data[11], data[12]
        guide = bool(data[20] & 1)
    else:
        return None

    btns = set()
    if b1 & 0x01:
        btns.add("A")
    if b1 & 0x02:
        btns.add("B")
    if b1 & 0x08:
        btns.add("X")
    if b1 & 0x10:
        btns.add("Y")
    if b1 & 0x40:
        btns.add("LB")
    if b1 & 0x80:
        btns.add("RB")
    if b2 & 0x04:
        btns.add("BACK")
    if b2 & 0x08:
        btns.add("START")
    if b2 & 0x20:
        btns.add("L3")
    if b2 & 0x40:
        btns.add("R3")
    if guide:
        btns.add("GUIDE")

    if dpad != 15:
        if dpad in (0, 1, 7):
            btns.add("UP")
        if dpad in (3, 4, 5):
            btns.add("DOWN")
        if dpad in (5, 6, 7):
            btns.add("LEFT")
        if dpad in (1, 2, 3):
            btns.add("RIGHT")

    return btns, ax, (lt, rt)


def _axis_stick(b0, b1, dz, gamma=1.0):
    """逐轴线性死区重映射 -> (x, y)（左右摇杆统一使用）。

    每根轴独立按 (|v|-dz)/(1-dz) 线性铺到 ±1：斜向推摇杆时 X/Y 不会因
    径向半径互相牵制（无“越偏斜越慢”的耦合感），响应严格线性、满推每轴
    都能到头。参考 missxueo/jzv3n-xbox-driver 的线性映射。
    """
    def _one(b):
        v = _s8(b) / 127.0
        a = abs(v)
        if a <= dz or a <= 0.0:
            return 0.0
        u = (a - dz) / (1.0 - dz)
        if gamma != 1.0:
            u = u ** gamma
        return math.copysign(min(1.0, u), v)

    return _one(b0), _one(b1)


def _smooth_pair(pair, prev, prev_ts, tau, now):
    """可选一阶低通：抹平 8bit 量化台阶；BLE 突发/长间隔后直接跟随新值。"""
    if tau <= 0.0:
        return pair, prev_ts
    x, y = pair
    if prev_ts <= 0.0 or now - prev_ts > 0.25:
        return (x, y), now
    a = 1.0 - math.exp(-max(now - prev_ts, 0.004) / tau)
    return (prev[0] + (x - prev[0]) * a,
            prev[1] + (y - prev[1]) * a), now


def _norm_trigger(v):
    """线性扳机原始字节 0~255 -> 校准后的 0~1 浮点（默认完全线性透传）。"""
    t = max(0, min(255, int(v)))
    span = TRIGGER_MAX - TRIGGER_MIN
    if span <= 0:
        return 0.0
    t = (t - TRIGGER_MIN) * 255.0 / span
    if t <= TRIGGER_DEADZONE or t <= 0.0:
        return 0.0
    if TRIGGER_DEADZONE > 0:
        t = (t - TRIGGER_DEADZONE) * 255.0 / (255.0 - TRIGGER_DEADZONE)
    return max(0.0, min(1.0, t / 255.0))


# ---------------------------------------------------------------------------
# 设备查找 / 能力探测
# ---------------------------------------------------------------------------
def _path_str(d):
    p = d.get("path", b"")
    return p.decode("utf-8", "ignore") if isinstance(p, bytes) else str(p)


def find_device():
    """查找手柄的游戏控制器集合（COL03），返回 hid.enumerate 的条目或 None。

    JZ-V3N 保持原有 COL03/Game Pad 优先逻辑；其他档案按 VID/PID/产品名匹配。
    """
    try:
        if dp is None or ACTIVE_PROFILE is None or ACTIVE_PROFILE.name == "jz_v3n":
            devs = hid.enumerate(VID, PID)
        elif ACTIVE_PROFILE.vid is not None or ACTIVE_PROFILE.pid is not None:
            devs = hid.enumerate(ACTIVE_PROFILE.vid, ACTIVE_PROFILE.pid)
        else:
            devs = [d for d in hid.enumerate()
                    if d.get("usage_page") in (0x0001, None) and d.get("usage") in (0x04, 0x05)]
    except Exception:
        return None
    if not devs:
        return None

    if dp is not None and ACTIVE_PROFILE is not None and ACTIVE_PROFILE.name != "jz_v3n":
        devs = [d for d in devs if ACTIVE_PROFILE.matches(d)]
        # 排除 Windows 原生 XInput 设备（包括本程序创建的虚拟 Xbox 360 手柄）
        devs = [d for d in devs if not dp.should_skip_native(d, ACTIVE_PROFILE)]
        if not devs:
            return None
        # 优先 Usage=Game Pad (0x05)
        for d in devs:
            if d.get("usage") == 0x05:
                return d
        return devs[0]

    for d in devs:                                   # 优先 COL03（游戏手柄集合）
        if "col03" in _path_str(d).lower():
            return d
    for d in devs:                                   # 其次 Usage=Game Pad
        if d.get("usage") == 0x05:
            return d
    for d in devs:                                   # 再次 Usage=Joystick
        if d.get("usage") == 0x04:
            return d
    return devs[0]


_CAPS_CACHE = {}
_CAPS_SNIPPET = r'''
import ctypes, sys
from ctypes import wintypes
path = sys.argv[1]
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
hd = ctypes.WinDLL("hid")
hd.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hd.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
hd.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hd.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
hd.HidP_GetCaps.restype = ctypes.c_long
h = k32.CreateFileW(path, 0x80000000 | 0x40000000, 3, None, 3, 0, None)
if not h or h == wintypes.HANDLE(-1).value:
    sys.exit(2)
pp = ctypes.c_void_p()
if not hd.HidD_GetPreparsedData(h, ctypes.byref(pp)):
    sys.exit(3)
raw = (ctypes.c_ushort * 16)()
hr = hd.HidP_GetCaps(pp, raw)
hd.HidD_FreePreparsedData(pp)
k32.CloseHandle(h)
if hr != 0x00110000:
    sys.exit(4)
sys.stdout.write("%d %d %d" % (raw[2], raw[3], raw[4]))
'''


def _helper_python():
    """返回用于跑一次性探测子进程的 python 解释器（优先 python.exe 而非 pythonw.exe）。"""
    exe = sys.executable or ""
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            return cand
    return exe or "python"


def hid_report_caps(dev):
    """查询该 HID 集合的报告能力，返回 (in_len, out_len, feat_len) 或 None。

    用来判断震动可以走 feature report 还是 output report；两者都为 0 表示
    当前连接没有可写的 HID 报告。

    查询放在独立子进程里执行：ctypes 调 Win32 若发生原生访问违例
    （实测遇到过一次 _ctypes.pyd 0xc0000005），try/except 拦不住，
    会连带整个桥接进程退出。放进子进程后崩了也只影响子进程，桥接照常运行。
    结果按设备路径缓存（同一集合适配器不变时只查一次）。
    """
    path = _path_str(dev)
    key = path.lower()
    if key in _CAPS_CACHE:
        return _CAPS_CACHE[key]
    result = None
    try:
        import subprocess
        cp = subprocess.run([_helper_python(), "-c", _CAPS_SNIPPET, path],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=8, creationflags=0x08000000)
        if cp.returncode == 0:
            parts = cp.stdout.decode("ascii", "ignore").split()
            if len(parts) == 3:
                result = (int(parts[0]), int(parts[1]), int(parts[2]))
    except Exception:
        result = None
    _CAPS_CACHE[key] = result
    return result


def _open(dev):
    """打开手柄 HID 集合（保持阻塞模式，配合带超时的 read 实现事件驱动）。"""
    h = hid.device()
    h.open_path(dev["path"])
    return h


def find_col01_device():
    """JZ-V3N 的 Col01 系统控制集合（Report ID 0x01, 2B）：b[1]&0x01 = Play 键。"""
    try:
        for d in hid.enumerate(VID, PID):
            if d.get("usage_page") == 0x0001 and d.get("usage") == 0x0020:
                return d
    except Exception:
        pass
    return None


class Col01Monitor(threading.Thread):
    """后台读取 Col01 的 Play 键，映射到 Xbox Guide / DS4 PS。

    Col01 与 Col03 是两个独立 HID 集合，hidapi 单次只能阻塞读一个句柄；
   但两者共享同一条 BLE 链路。每轮读完必须主动让出 0.30s，进一步压低 Col01
   对 BLE HID 空口的占用，把 Col03 的游戏输入包延迟降到最低。
    Play 键是系统键，≤0.45s 响应完全够用，游戏输入保持 <1ms 转发。
    """

    POLL_GAP = 0.30

    def __init__(self, bridge):
        super().__init__(daemon=True)
        self.bridge = bridge
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            dev = find_col01_device()
            if dev is None:
                self._stop.wait(0.5)
                continue
            h = None
            try:
                h = _open(dev)
                while not self._stop.is_set():
                    data = h.read(16, timeout_ms=100)
                    if data:
                        self.bridge.set_col01_report(data)
                    self._stop.wait(self.POLL_GAP)
            except Exception:
                pass
            finally:
                if h is not None:
                    try:
                        h.close()
                    except Exception:
                        pass
            self._stop.wait(0.3)


# ---------------------------------------------------------------------------
# BLE 链路状态后台监测（避免状态查询阻塞输入转发）
# ---------------------------------------------------------------------------
def _addr_from_dev(dev):
    """从 hid.enumerate 条目的序列号里解析 6 字节蓝牙地址，失败返回 None。"""
    serial = dev.get("serial_number") or ""
    s = "".join(ch for ch in str(serial) if ch in "0123456789abcdefABCDEF")
    if len(s) >= 12:
        try:
            return int(s[-12:], 16)
        except ValueError:
            return None
    return None


class LinkMonitor(threading.Thread):
    """后台线程：低频查询手柄 BLE 链路状态并缓存，输入线程只读缓存。

    status(): True=已连接 / False=未连接（休眠或断开） / None=未知或超出有效期。
    一个 BluetoothLEDevice 对象复用到底（不再每次新建），减少 WinRT 开销与
    对蓝牙适配器的干扰；WinRT 不可用时恒为 None（调用方按"未知"处理）。
    """

    def __init__(self, interval=1.0):
        super().__init__(daemon=True)
        self.interval = interval
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._addr = None
        self._status = None
        self._ts = 0.0

    def set_addr(self, addr):
        with self._lock:
            self._addr = addr

    def stop(self):
        self._stop.set()

    def _set(self, status):
        with self._lock:
            self._status = status
            self._ts = time.time()

    def status(self, max_age=5.0):
        with self._lock:
            if self._ts <= 0 or time.time() - self._ts > max_age:
                return None
            return self._status

    def run(self):
        try:
            import asyncio
            from winrt.windows.devices.bluetooth import BluetoothLEDevice
        except Exception:
            return
        loop = asyncio.new_event_loop()
        dev = None
        retry_at = 0.0
        while not self._stop.is_set():
            with self._lock:
                addr = self._addr
            if addr is None:
                self._stop.wait(self.interval)
                continue
            if dev is None:
                if time.time() < retry_at:
                    self._stop.wait(0.2)
                    continue
                try:
                    dev = loop.run_until_complete(
                        BluetoothLEDevice.from_bluetooth_address_async(addr))
                except Exception:
                    dev = None
                if dev is None:
                    retry_at = time.time() + 3.0
                    self._set(None)
                    self._stop.wait(self.interval)
                    continue
            try:
                self._set(int(dev.connection_status) == 1)
            except Exception:
                try:
                    dev.close()
                except Exception:
                    pass
                dev = None
                self._set(None)
            self._stop.wait(self.interval)
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
        try:
            loop.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 私有 GATT 震动通道（7310 服务 / 7312 写特征）
# ---------------------------------------------------------------------------
class RumbleLink(threading.Thread):
    """后台线程：用 WinRT GATT 客户端向 7312 写震动帧 02 08 L R 00 00。

    - submit(large, small)：游戏给的大/小马达强度（0~255，线程安全、不阻塞），
      由后台线程经 map_rumble() 一对一线性映射到左右马达，仅在变化时写帧。
    - 固件不会自动停震：游戏停发震动超过 RUMBLE_STALE_STOP 秒，看门狗自动
      写 0 停震；桥接退出/手柄断开时也会补发 0。
    - 断线（手柄休眠）后自动退避重连；重连成功会强制重发当前非零目标值。
    """

    SVC = "00007310-0000-1000-8000-00805f9b34fb"
    CHR = "00007312-0000-1000-8000-00805f9b34fb"
    # 优雅停止标志文件：由 停止桥接.vbs 创建；桥接轮询到后先写 0 停震再退出
    STOP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stop.flag")
    # 紧急停震标志文件：放入 zero.flag 即连发 3 帧零帧（不退出桥接）
    ZERO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zero.flag")

    def __init__(self, log_fn=None):
        super().__init__(daemon=True)
        self._log_fn = log_fn or (lambda *a: None)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._addr = None
        self._game = (0, 0)          # 游戏最新 (大马达, 小马达)，各 0~255
        self._last_set = 0.0
        self._game_ts = 0.0          # 当前游戏目标值最近一次变化的时间（调试测延迟用）
        self._audio = 0.0            # 音频触觉层最新包络 0~1（来自 jz_audio_haptic）
        self._audio_ts = 0.0
        self._out = (0, 0)           # 当前下发的 (左,右) 驱动字节；(-1,-1) 表示重连后必须重发
        self._out_since = 0.0        # 当前驱动开始/最近一次变化的时间
        self._zero_confirm = 0       # 停震后待补发的确认零帧数（防固件丢包/残留）
        self._zero_next = 0.0        # 下一帧确认零帧的最早时间
        self._last_audio_write = 0.0 # 上一次音频触觉驱动写入的时间（限流用）
        self._last_zero_err = 0.0    # 上一次零帧写入失败日志时间（限流）
        self._last_audit = 0.0       # 上一次非零震动写入审计日志时间（限流）
        self._last_slow_log = 0.0    # 上一次 GATT 写入偏慢日志时间（限流）
        self._last_err_log = 0.0     # 上一次 GATT 异常日志时间（限流）
        self._last_err_key = ""
        self._ready = False
        self._state = "init"
        self._loop = None            # 后台事件循环（submit 用来即时唤醒）
        self._wake = None            # asyncio.Event：有新目标值时立即唤醒写循环

    # ---- 外部接口 ----
    def set_addr(self, addr):
        with self._lock:
            self._addr = addr

    def stop(self):
        self._stop.set()
        self._notify()

    @property
    def available(self):
        return self._ready

    def _notify(self):
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            try:
                loop.call_soon_threadsafe(wake.set)
            except Exception:
                pass

    def submit(self, large, small=0):
        """提交游戏震动强度（大马达, 小马达，各 0~255）。非阻塞，可任意线程调用。"""
        large = max(0, min(255, int(large)))
        small = max(0, min(255, int(small)))
        with self._lock:
            if (large, small) != self._game:
                self._game_ts = time.time()
            self._game = (large, small)
            self._last_set = time.time()
        self._notify()
        if os.environ.get("JZ_HAPTIC_DEBUG"):
            log("[调试] submit large=%d small=%d t=%.3f" % (large, small, time.time()))

    def submit_audio(self, level):
        """提交音频触觉层包络（0~1，来自 jz_audio_haptic）。非阻塞，音频线程调用。"""
        try:
            v = float(level)
        except Exception:
            return
        if v < 0.0:
            v = 0.0
        elif v > 1.0:
            v = 1.0
        with self._lock:
            changed = abs(v - self._audio) > 1e-3
            self._audio = v
            self._audio_ts = time.time()
        if changed:
            self._notify()

    def touch(self):
        """心跳续期：只刷新看门狗时间，不改变目标值（同强度的重复回调也说明游戏仍在震）。"""
        with self._lock:
            self._last_set = time.time()

    # ---- 内部 ----
    def _log_state(self, state, text):
        if state == self._state:
            return
        self._state = state
        try:
            self._log_fn(text)
        except Exception:
            pass

    def run(self):
        try:
            import asyncio
            from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothCacheMode
            from winrt.windows.devices.bluetooth.genericattributeprofile import GattSession
            from winrt.windows.storage.streams import DataWriter
        except Exception:
            return

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop

        def buf(data):
            w = DataWriter()
            w.write_bytes(bytes(data))
            return w.detach_buffer()

        async def pump():
            SVC, CHR = self.SVC, self.CHR
            wake = asyncio.Event()
            self._wake = wake

            async def aw(coro, timeout, name):
                """给 WinRT 异步调用加超时：GATT 调用在链路抖动时会一直挂住不返回，
                导致震动通道永久卡死（旧版 13:54 实测卡了十余分钟不重试）。"""
                try:
                    return await asyncio.wait_for(coro, timeout)
                except asyncio.TimeoutError:
                    raise RuntimeError("%s 超时(%.1fs)" % (name, timeout))

            fail_backoff = 1.5   # 连续失败时退避，避免反复 GATT 枚举占满蓝牙栈、拖慢 HID 输入
            while not self._stop.is_set():
                with self._lock:
                    addr = self._addr
                if addr is None:
                    await asyncio.sleep(0.2)
                    continue
                dev = sess = ch = None
                try:
                    dev = await aw(BluetoothLEDevice.from_bluetooth_address_async(addr),
                                   5.0, "打开蓝牙设备")
                    if dev is None:
                        raise RuntimeError("device null")
                    # 先等系统里已有的 BLE 链路处于已连接状态（手柄唤醒后才有）；
                    # 不主动拉起连接，避免手柄休眠时被反复唤醒耗电
                    t0 = time.time()
                    while (not self._stop.is_set()) and int(dev.connection_status) != 1 \
                            and time.time() - t0 < 6.0:
                        await asyncio.sleep(0.2)
                    if int(dev.connection_status) != 1:
                        raise RuntimeError("not connected")
                    # 给 HID 链路一点稳定时间再做 GATT 发现，避免刚连上时枚举不到 7310
                    await asyncio.sleep(0.3)
                    # 注意：这里不再主动 request_preferred_connection_parameters。
                    # 实测控制器冷重连的默认协商结果就是 interval=10 / latency=6 / timeout=500，
                    # 主动请求吞吐优先并不会改变它，反而在部分固件上会触发重连抖动。
                    sess = await aw(GattSession.from_device_id_async(dev.bluetooth_device_id),
                                    5.0, "建立 GattSession")
                    sess.maintain_connection = True
                    # 先查系统缓存，避免每次重连都做空口 GATT 发现（会与 HID 输入包争抢、
                    # 在链路抖动时直接超时）；缓存里没有 7310 再回退到 UNCACHED 发现。
                    svc = None
                    for mode, timeout in ((BluetoothCacheMode.CACHED, 3.0),
                                          (BluetoothCacheMode.UNCACHED, 8.0)):
                        try:
                            res = await aw(dev.get_gatt_services_async(mode),
                                           timeout, "枚举 GATT 服务")
                        except Exception:
                            if mode == BluetoothCacheMode.UNCACHED:
                                raise
                            continue
                        for s in res.services:
                            if str(s.uuid).startswith("00007310"):
                                svc = s
                                break
                        if svc is not None:
                            break
                    if svc is None:
                        raise RuntimeError("service 7310 not found")
                    for mode, timeout in ((BluetoothCacheMode.CACHED, 3.0),
                                          (BluetoothCacheMode.UNCACHED, 8.0)):
                        try:
                            cr = await aw(svc.get_characteristics_async(mode),
                                          timeout, "枚举 GATT 特征")
                        except Exception:
                            if mode == BluetoothCacheMode.UNCACHED:
                                raise
                            continue
                        for c in cr.characteristics:
                            if str(c.uuid).startswith("00007312"):
                                ch = c
                                break
                        if ch is not None:
                            break
                    if ch is None:
                        raise RuntimeError("characteristic 7312 not found")
                    fail_backoff = 1.5
                    # 新连接的第一包可能被固件吃掉：先发个查询包热身
                    try:
                        await aw(ch.write_value_with_result_async(buf(b"\x12BAT")),
                                 4.0, "热身写入")
                    except Exception:
                        pass
                    await asyncio.sleep(0.05)
                    # 固件不会自动停震：若上一次桥接异常退出/被强杀时马达仍在转，
                    # 重连后必须立刻显式写全 0 帧把它停掉，否则手柄会一直震个不停。
                    # 连发 3 帧（间隔 80ms）：
                    #   单帧 GATT 写入收到应答也可能被固件状态机吞掉，多帧确认能纠正残留；
                    #   仅在连接/停震瞬间补发，非周期写入，不会导致“周期性自行震动”。
                    zero_frame = bytes((0x02, 0x08, 0, 0, 0, 0))
                    zero_ok = False
                    for i in range(6):
                        try:
                            await aw(ch.write_value_with_result_async(buf(zero_frame)),
                                     3.0, "清零写入")
                            zero_ok = True
                            if i < 2:
                                await asyncio.sleep(0.08)
                            else:
                                break
                        except Exception as e:
                            log("[震动] 连接清零写入失败（重试）：%r" % (e,))
                            await asyncio.sleep(0.08)
                    if not zero_ok:
                        log("[震动] 连接清零未确认，主循环将持续补写零帧。")
                    with self._lock:
                        self._out = (-1, -1)       # 就绪后强制重发当前目标值
                        self._out_since = 0.0
                        self._zero_confirm = 0
                        self._zero_next = 0.0
                    self._ready = True
                    next_stop_check = time.time()
                    self._log_state("ready", "[震动] 私有 GATT 通道就绪（7310/7312），震动可用。")
                    if os.environ.get("JZ_HAPTIC_DEBUG"):
                        try:
                            cp = dev.get_connection_parameters()
                            log("[调试] BLE 连接参数 interval=%s latency=%s timeout=%s" % (
                                cp.connection_interval, cp.connection_latency, cp.link_timeout))
                        except Exception as e:
                            log("[调试] 读取 BLE 连接参数失败: %r" % (e,))

                    while (not self._stop.is_set()) and int(dev.connection_status) == 1:
                        now = time.time()
                        if now >= next_stop_check:
                            # 轮询优雅停止标志（停止桥接.vbs）：先走正常收尾流程写 0 停震
                            next_stop_check = now + 0.25
                            try:
                                if os.path.exists(self.STOP_FILE):
                                    os.remove(self.STOP_FILE)
                                    log("[信息] 收到停止请求，正在停震并退出……")
                                    STOP.set()
                                    self._stop.set()
                                    break
                                if os.path.exists(self.ZERO_FILE):
                                    os.remove(self.ZERO_FILE)
                                    with self._lock:
                                        self._game = (0, 0)
                                        self._audio = 0.0
                                        self._last_set = time.time()
                                    self._zero_confirm = 3
                                    self._zero_next = now
                                    log("[震动] 收到紧急停震请求，连发零帧纠正固件状态。")
                            except Exception:
                                pass
                        with self._lock:
                            large, small = self._game
                            last_set = self._last_set
                            audio = self._audio
                            audio_ts = self._audio_ts
                            if now - last_set > RUMBLE_STALE_STOP:
                                # 看门狗：长时间没收到游戏震动回调则停震（并清掉旧目标）
                                if self._game != (0, 0):
                                    self._game = (0, 0)
                                    self._last_set = now
                                large = small = 0
                            if audio > 0.0 and now - audio_ts > AUDIO_STALE:
                                self._audio = 0.0
                                audio = 0.0
                        # 线性直通：large -> 左握把，small -> 右握把，无放大/整形/脉冲拉伸
                        wl, wr = map_rumble(large, small, audio)
                        pl, pr = (0, 0) if self._out[0] < 0 else self._out
                        audio_only = (RUMBLE_CONFIG.audio_enabled and audio > 0.0
                                      and wr > pr and wl == pl)
                        need = should_write((wl, wr), self._out, now, self._out_since,
                                            RUMBLE_CONFIG, audio_only)
                        if wl or wr:
                            # 新非零目标：取消待补发的确认零帧
                            self._zero_confirm = 0
                        elif self._zero_confirm > 0 and now >= self._zero_next:
                            # 停震确认：Event-driven 补写 2~3 帧零帧，纠正固件丢包/
                            # 状态机残留导致的持续震动（不是周期零帧，不会自行触发震动）
                            need = True
                        if need:
                            frame = bytes((0x02, 0x08, wl, wr, 0x00, 0x00))
                            t_w0 = time.time()
                            try:
                                await aw(ch.write_value_with_result_async(buf(frame)), 3.0, "震动写入")
                                cost_ms = int((time.time() - t_w0) * 1000)
                                if cost_ms >= 80 and time.time() - self._last_slow_log >= 10.0:
                                    self._last_slow_log = time.time()
                                    log("[诊断] GATT 震动写入耗时 %dms，BLE 链路偏慢（可能导致输入延迟）" % cost_ms)
                                if wl == 0 and wr == 0 and self._zero_confirm > 0:
                                    self._zero_confirm -= 1
                                    self._zero_next = time.time() + 0.15
                                if os.environ.get("JZ_HAPTIC_DEBUG"):
                                    log("[调试] 震动写 L=0x%02X R=0x%02X game=(%d,%d) audio=%.2f t=%.3f prev=(0x%02X,0x%02X) 耗时=%dms 启动延迟=%dms" % (
                                        wl, wr, large, small, audio, time.time(), pl, pr,
                                        int((time.time() - t_w0) * 1000),
                                        int((t_w0 - self._game_ts) * 1000) if self._game_ts else -1))
                                self._out = (wl, wr)
                                self._out_since = time.time()
                                if (not (wl or wr)) and (pl or pr) and self._zero_confirm == 0:
                                    # 从非零停震：补发 2 帧确认零帧，防固件吞掉最后一包
                                    self._zero_confirm = 2
                                    self._zero_next = time.time() + 0.12
                                if (wl or wr) and (not (pl or pr) or time.time() - self._last_audit >= 2.0):
                                    # 正式日志里留痕非零下发：便于判定“自行震动”是否来自桥接
                                    self._last_audit = self._out_since
                                    log("[震动] 下发 L=0x%02X R=0x%02X game=(%d,%d) audio=%.2f"
                                        % (wl, wr, large, small, audio))
                                if audio_only:
                                    self._last_audio_write = self._out_since
                            except Exception as e:
                                # 零帧写失败必须保留“未确认”状态，让下个周期继续重试；
                                # 否则一次丢包就会让固件留在非零震动状态直到下次事件。
                                if wl == 0 and wr == 0:
                                    self._out = (-1, -1)
                                if time.time() - self._last_zero_err > 5.0:
                                    self._last_zero_err = time.time()
                                    log("[震动] 写入失败（稍后重试）：%r" % (e,))
                        # 有新目标时立即唤醒，否则最多等 20ms
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=0.02)
                        except asyncio.TimeoutError:
                            pass
                        wake.clear()
                    if self._stop.is_set():
                        # 退出前尽量把马达停掉
                        try:
                            await aw(ch.write_value_with_result_async(buf(bytes((0x02, 0x08, 0, 0, 0, 0)))),
                                     2.0, "停震写入")
                        except Exception:
                            pass
                except Exception as e:
                    # 异常必须在正式日志里可见；同一原因 30 秒内限流，避免手柄断电时刷屏
                    key = repr(e)
                    now = time.time()
                    if key != self._last_err_key or now - self._last_err_log >= 30.0:
                        self._last_err_key = key
                        self._last_err_log = now
                        log("[震动] RumbleLink 异常: %s" % key)
                finally:
                    self._ready = False
                    self._out = (-1, -1)   # 硬件状态未知：重连后必须补写零帧确认停震
                    with self._lock:
                        self._game = (0, 0)
                        self._audio = 0.0
                    try:
                        if sess is not None:
                            sess.maintain_connection = False
                    except Exception:
                        pass
                    try:
                        if dev is not None:
                            dev.close()
                    except Exception:
                        pass
                if not self._stop.is_set():
                    self._log_state("down", "[震动] 私有 GATT 通道断开，等待重连…")
                    await asyncio.sleep(fail_backoff)
                    fail_backoff = min(fail_backoff + 1.5, 10.0)

        try:
            loop.run_until_complete(pump())
        except Exception:
            pass
        finally:
            self._ready = False
            self._wake = None
            self._loop = None
            try:
                loop.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 桥接主体
# ---------------------------------------------------------------------------
class JZBridge:
    def __init__(self, enable_vibration=True, verbose=False, rumble_link=None,
                 virtual_ds4=False, imu=None):
        self.virtual_ds4 = virtual_ds4
        self.imu = imu
        self.pad = vg.VDS4Gamepad() if virtual_ds4 else vg.VX360Gamepad()
        self.enable_vibration = enable_vibration
        self.verbose = verbose
        self.rumble_link = rumble_link      # 私有 GATT 震动通道（优先使用）
        self.dev = None
        self._pressed = set()
        self._col01_btns = set()          # Col01 Play 键（独立于 Col03 报告）
        self._last_report = None
        self._ls = (0.0, 0.0)            # 左摇杆一阶低通状态（仅平滑，不改变线性斜率）
        self._ls_ts = 0.0
        self._rs = (0.0, 0.0)            # 右摇杆一阶低通状态
        self._rs_ts = 0.0
        self._last_rumble = (0, 0)
        self._rumble_mode = "none"       # feature / output / none
        self._rumble_warned = False
        self.tray = None                 # 托盘右键模式切换请求由主循环消费
        self.requested_mode = None

        if self.enable_vibration:
            try:
                self.pad.register_notification(self._on_rumble)
            except Exception as e:
                print("[提示] 震动回调注册失败（不影响使用）：", e)

    # ---- 连接生命周期 ----
    def attach(self, dev, caps=None):
        """绑定物理手柄句柄，并按 HID 报告能力决定震动下发方式。"""
        self.dev = dev
        self._last_rumble = (0, 0)
        self._pressed = set()
        self._col01_btns = set()
        self._ls = (0.0, 0.0)
        self._ls_ts = 0.0
        self._rs = (0.0, 0.0)
        self._rs_ts = 0.0
        self._rumble_mode = "none"
        if not self.enable_vibration:
            return
        # 非 JZ-V3N 档案：震动由 GenericRumbleLink 按档案模板负责，不走旧版 0x20 兜底
        universal = (dp is not None and ACTIVE_PROFILE is not None
                     and ACTIVE_PROFILE.name != "jz_v3n")
        if universal:
            if self.rumble_link is not None and hasattr(self.rumble_link, "attach_hid"):
                self.rumble_link.attach_hid(dev)
            return
        if caps:
            _in_len, out_len, feat_len = caps
            if feat_len >= 3:
                self._rumble_mode = "feature"
            elif out_len >= 3:
                self._rumble_mode = "output"
        if self._rumble_mode == "none" and self.rumble_link is None and not self._rumble_warned:
            self._rumble_warned = True
            log("[提示] 当前蓝牙连接的 HID 接口没有可写的输出/特征报告，且私有震动通道未启用，震动不可用。")

    @property
    def rumble_available(self):
        return self.rumble_link is not None or self._rumble_mode in ("feature", "output")

    def detach(self):
        """手柄断开时：虚拟手柄归零，停掉震动，解绑句柄。"""
        self.reset()
        self.dev = None
        self._rumble_mode = "none"
        if self.rumble_link is not None:
            try:
                if hasattr(self.rumble_link, "detach_hid"):
                    self.rumble_link.detach_hid()
                else:
                    self.rumble_link.submit(0, 0)
            except Exception:
                pass

    # ---- 震动：游戏 -> 虚拟手柄 -> 物理手柄 ----
    def _on_rumble(self, client, target, large_motor, small_motor, led_number, user_data):
        # large_motor = 大马达（低频，左），small_motor = 小马达（高频，右）
        self.rumble(small=small_motor, big=large_motor)
        # 游戏每帧重复下发同一强度时不会产生新帧，但回调本身说明游戏仍在震：
        # 给看门狗续期，避免持续震动被 3 秒安全阀误停
        link = self.rumble_link
        if link is not None and self.enable_vibration:
            try:
                link.touch()
            except Exception:
                pass

    def rumble(self, small, big):
        small = max(0, min(255, int(small)))
        big = max(0, min(255, int(big)))
        if (small, big) == self._last_rumble:
            return
        self._last_rumble = (small, big)
        if not self.enable_vibration:
            return
        link = self.rumble_link
        if link is not None:
            # 私有 GATT 通道（7312）：large/small 交给 RumbleLink 一对一线性映射到左右马达
            try:
                link.submit(big, small)
            except Exception:
                pass
            return
        d = self.dev
        mode = self._rumble_mode
        if d is None or mode == "none":
            return
        payload = bytes([RUMBLE_ID, small, big])
        try:
            if mode == "feature":
                d.send_feature_report(payload)
            else:
                d.write(payload)
        except Exception as e:
            # 该连接实际上不可写：降级为无震动，避免反复报错
            self._rumble_mode = "none"
            if self.verbose:
                print(f"[震动] 下发失败（{e}），本次连接关闭震动转发。")

    # ---- 输入：HID 报告 -> 虚拟 Xbox 360 手柄 ----
    def apply(self, data):
        if dp is not None and ACTIVE_PROFILE is not None and ACTIVE_PROFILE.input == "hid":
            parsed = dp.parse_report_generic(data, ACTIVE_LAYOUT) if ACTIVE_LAYOUT else None
        else:
            parsed = parse_report(data)
        if parsed is None:
            return
        self._last_report = data
        btns, ax, (lt, rt) = parsed

        lx, ly = _axis_stick(ax[0], ax[1], DEADZONE, STICK_GAMMA)
        rx, ry = _axis_stick(ax[2], ax[3], RIGHT_STICK_DEADZONE, RIGHT_STICK_GAMMA)
        if STICK_SMOOTH > 0.0 or RIGHT_STICK_SMOOTH > 0.0:
            now = time.time()
            (lx, ly), self._ls_ts = _smooth_pair((lx, ly), self._ls, self._ls_ts,
                                                 STICK_SMOOTH, now)
            self._ls = (lx, ly)
            (rx, ry), self._rs_ts = _smooth_pair((rx, ry), self._rs, self._rs_ts,
                                                 RIGHT_STICK_SMOOTH, now)
            self._rs = (rx, ry)
        # 物理报告 Y 轴「上为负」；vgamepad 两种虚拟手柄的 Y 轴符号相反：
        #   XInput  sThumbLY = round(y*32767)，上为正 -> 需要取反
        #   DS4     bThumbLY = 128 + round(y*127)，上为 0/负 -> 不能取反
        # 统一做取反会让 PS4 模拟下前推变后退、左右/斜向全部错乱。
        ly_up, ry_up = -ly, -ry
        if self.virtual_ds4:
            self.pad.left_joystick_float(lx, ly)
            self.pad.right_joystick_float(rx, ry)
        else:
            self.pad.left_joystick_float(lx, ly_up)
            self.pad.right_joystick_float(rx, ry_up)
        self.pad.left_trigger_float(_norm_trigger(lt))
        self.pad.right_trigger_float(_norm_trigger(rt))

        new = set(btns) | self._col01_btns
        if self.virtual_ds4:
            # DS4 的十字键是单一方向值，不能按独立按钮 press/release
            dpad = frozenset(new & {"UP", "DOWN", "LEFT", "RIGHT"})
            self.pad.directional_pad(DS4_DPAD.get(dpad, DPAD.DS4_BUTTON_DPAD_NONE))
            other = new - {"UP", "DOWN", "LEFT", "RIGHT"}
            for name in other - self._pressed:
                if name == "GUIDE":
                    self.pad.press_special_button(vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_PS)
                elif name in NAME_TO_DS4:
                    self.pad.press_button(NAME_TO_DS4[name])
            for name in self._pressed - other:
                if name == "GUIDE":
                    self.pad.release_special_button(vg.DS4_SPECIAL_BUTTONS.DS4_SPECIAL_BUTTON_PS)
                elif name in NAME_TO_DS4:
                    self.pad.release_button(NAME_TO_DS4[name])
            if self.imu is not None:
                # SimulatedIMU 约定「上为正」，始终传 ly_up/ry_up
                accel, gyro = self.imu.update((lx, ly_up, rx, ry_up), new)
                self.pad.accelerometer(*accel)
                self.pad.gyroscope(*gyro)
            self._pressed = set(other)
        else:
            for name in new - self._pressed:
                self.pad.press_button(NAME_TO_XUSB[name])
            for name in self._pressed - new:
                self.pad.release_button(NAME_TO_XUSB[name])
            self._pressed = set(new)
        self.pad.update()

    def set_col01_report(self, data):
        """Col01 报告 (0x01, 2B) 的 Play 键 -> Xbox Guide / DS4 PS。"""
        if not data or len(data) < 2 or data[0] != 0x01:
            return
        self._col01_btns = {"GUIDE"} if (data[1] & 0x01) else set()
        if self._last_report is not None:
            self.apply(self._last_report)

    def reset(self):
        """把虚拟手柄状态归零。"""
        self._pressed.clear()
        self._col01_btns.clear()
        self._ls = (0.0, 0.0)
        self._ls_ts = 0.0
        self._rs = (0.0, 0.0)
        self._rs_ts = 0.0
        try:
            self.pad.reset()
            self.pad.update()
        except Exception:
            pass
        self._last_rumble = (0, 0)

    def set_virtual_ds4(self, virtual_ds4):
        """动态切换虚拟设备类型（Xbox 360 / DualShock 4），保持物理连接与震动通道。"""
        virtual_ds4 = bool(virtual_ds4)
        if virtual_ds4 == self.virtual_ds4:
            return False
        old = self.pad
        try:
            old.reset()
            old.update()
        except Exception:
            pass
        # vgamepad 的 VGamepad.__del__ 会 vigem_target_remove + free；
        # 先清空引用再建新设备，避免旧虚拟手柄残留占用槽位
        self.pad = None
        old = None
        self._pressed = set()
        self._last_rumble = (0, 0)
        self.virtual_ds4 = virtual_ds4
        self.pad = vg.VDS4Gamepad() if virtual_ds4 else vg.VX360Gamepad()
        if self.enable_vibration:
            try:
                self.pad.register_notification(self._on_rumble)
            except Exception as e:
                print("[提示] 震动回调注册失败（不影响使用）：", e)
        log("[信息] 虚拟手柄模式已切换为：%s"
            % ("PS4 (DualShock 4)" if virtual_ds4 else "Xbox 360"))
        return True


# ---------------------------------------------------------------------------
# 右下角托盘图标（后台显示 + 右键退出）
# ---------------------------------------------------------------------------
STOP = threading.Event()


def _load_tray_image():
    """加载托盘图标（jz_pad.ico），失败则退化为简单圆点。"""
    here = os.path.dirname(os.path.abspath(__file__))
    ico = os.path.join(here, "jz_pad.ico")
    try:
        from PIL import Image, ImageDraw
        if os.path.exists(ico):
            return Image.open(ico).convert("RGBA")
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse((4, 4, 60, 60), fill=(43, 104, 232, 255))
        return img
    except Exception:
        return None


class BridgeTray:
    """右下角通知区域图标：显示桥接状态，右键可切换模拟模式或退出。"""

    def __init__(self, log_path=None):
        import pystray
        from pystray import Menu, MenuItem

        self._Menu = Menu
        self._MenuItem = MenuItem
        self.log_path = log_path
        self.status = "正在启动…"
        self.bridge = None           # 由 run_bridge 在创建 JZBridge 后绑定
        self.requested_mode = None   # "x360" / "ps4"，由主循环消费

        image = _load_tray_image()
        self.icon = pystray.Icon(
            "JZV3NBridge",
            icon=image,
            title="京造手柄桥接 · " + self.status,
            menu=self._build_menu(),
        )

    def _build_menu(self):
        Menu, MenuItem = self._Menu, self._MenuItem
        return Menu(
            MenuItem(lambda item: "状态：" + self.status, None, enabled=False),
            MenuItem(lambda item: "模拟模式：" + self.mode_label(), Menu(
                MenuItem("Xbox 360", self._on_mode_x360,
                         checked=lambda item: not self.is_ps4(), radio=True),
                MenuItem("PS4（DualShock 4）", self._on_mode_ps4,
                         checked=lambda item: self.is_ps4(), radio=True),
            )),
            MenuItem("打开日志", self._on_open_log),
            Menu.SEPARATOR,
            MenuItem("退出（关闭手柄桥接）", self._on_quit),
        )

    def is_ps4(self):
        return bool(getattr(self.bridge, "virtual_ds4", False))

    def mode_label(self):
        return "PS4（DualShock 4）" if self.is_ps4() else "Xbox 360"

    def request_mode(self, mode):
        self.requested_mode = mode

    def _on_mode_x360(self, icon, item):
        self.request_mode("x360")

    def _on_mode_ps4(self, icon, item):
        self.request_mode("ps4")

    def start(self):
        self.icon.run_detached()

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass

    def set_status(self, text, notify=False):
        self.status = text
        try:
            self.icon.title = "京造手柄桥接 · %s · %s" % (text, self.mode_label())
            self.icon.update_menu()
        except Exception:
            pass
        if notify:
            try:
                self.icon.notify(text, "京造手柄桥接")
            except Exception:
                pass

    def _on_open_log(self, icon, item):
        if self.log_path and os.path.exists(self.log_path):
            try:
                os.startfile(self.log_path)
            except Exception:
                pass

    def _on_quit(self, icon, item):
        log("[信息] 托盘选择退出，正在关闭……")
        STOP.set()
        self.set_status("已退出")
        self.stop()


def _set_status(tray, text, notify=False):
    if tray is not None:
        try:
            tray.set_status(text, notify=notify)
        except Exception:
            pass


def _consume_mode_request(bridge, tray):
    """消费托盘右键的模拟模式切换请求（在主线程执行，避免与输入帧竞争）。"""
    if bridge is None:
        return
    req = None
    if tray is not None and getattr(tray, "requested_mode", None):
        req = tray.requested_mode
        tray.requested_mode = None
    elif getattr(bridge, "requested_mode", None):
        req = bridge.requested_mode
        bridge.requested_mode = None
    if req not in ("x360", "ps4"):
        return
    if bridge.set_virtual_ds4(req == "ps4"):
        _set_status(tray, tray.status if tray is not None else "已连接")


# ---------------------------------------------------------------------------
# 运行模式
# ---------------------------------------------------------------------------
def _pump(h, bridge, monitor, args):
    """读报告并转发，直到断开/休眠/句柄失效或退出。返回 (结果, 是否收到过数据)。

    使用带超时的阻塞读取：有数据立即返回并转发（最低延迟），无数据每
    READ_TIMEOUT_MS 醒一次做轻量检查。这里只读 monitor 的缓存状态，绝不
    做任何 WinRT 调用，保证输入线程始终畅通。
    """
    last_rx = time.time()
    got_data = False
    err_streak = 0
    # 统计 HID 报告到达间隔：判断 BLE 链路是否把输入"攒着发"/卡顿
    dbg = bool(os.environ.get("JZ_HAPTIC_DEBUG"))
    dbg_n = 0
    dbg_max = 0.0
    dbg_big = 0
    dbg_last = 0.0
    dbg_next = time.time() + 5.0
    diag_n = 0
    diag_max = 0.0
    diag_big = 0
    diag_last = 0.0
    diag_next = time.time() + 30.0
    while not STOP.is_set():
        _consume_mode_request(bridge, bridge.tray)
        try:
            data = h.read(64, timeout_ms=READ_TIMEOUT_MS)
        except Exception as e:
            err_streak += 1
            if err_streak >= READ_ERR_LIMIT:
                if args.verbose:
                    log("[调试] 读取异常：", e)
                return "disconnect", got_data
            STOP.wait(0.05)
            continue

        if data:
            err_streak = 0
            got_data = True
            last_rx = time.time()
            if dbg_last > 0.0:
                g = last_rx - dbg_last
                diag_n += 1
                if g > 0.05:
                    diag_big += 1
                if g > diag_max:
                    diag_max = g
                if dbg:
                    dbg_n += 1
                    if g > 0.05:
                        dbg_big += 1
                    if g > dbg_max:
                        dbg_max = g
            dbg_last = last_rx
            bridge.apply(data)
            if dbg and last_rx >= dbg_next:
                if dbg_n:
                    log("[调试] HID 5s: n=%d max=%.0fms >50ms=%d" % (dbg_n, dbg_max * 1000, dbg_big))
                dbg_n = 0
                dbg_max = 0.0
                dbg_big = 0
                dbg_next = last_rx + 5.0
            if last_rx >= diag_next:
                if diag_n and (diag_max > 0.05 or diag_big):
                    log("[诊断] HID 30s: n=%d max=%.0fms >50ms=%d（BLE 输入间隔偏大）"
                        % (diag_n, diag_max * 1000, diag_big))
                diag_n = 0
                diag_max = 0.0
                diag_big = 0
                diag_next = last_rx + 30.0
            continue

        # 无数据（超时返回）：链路已断开则转入休眠等待唤醒
        if monitor is not None and monitor.status() is False:
            return "sleep", got_data
        # 活跃使用后突然长时间无输入、但链路仍显示已连接：可能是句柄失效
        if got_data and time.time() - last_rx > STALE_SILENCE:
            return "stale", got_data
    return "stop", got_data


def run_bridge(args, tray=None):
    global ACTIVE_LAYOUT
    prof = ACTIVE_PROFILE
    universal = (dp is not None and prof is not None and prof.name != "jz_v3n")
    link = None
    if not args.no_vibration:
        try:
            if os.path.exists(RumbleLink.STOP_FILE):
                os.remove(RumbleLink.STOP_FILE)   # 清理上次残留的停止标志
        except Exception:
            pass
        if universal:
            if prof.rumble != "none":
                link = dp.GenericRumbleLink(prof, log_fn=lambda msg: log(msg),
                                            stop_file=RumbleLink.STOP_FILE)
                link.start()
        else:
            link = RumbleLink(log_fn=lambda msg: log(msg))
            link.start()
    # 音频触觉层：默认关闭。系统音频回环包含开黑语音、音乐、提示音等全部播放声音，
    # 无法按进程区分来源，仅当 haptic.ini 设 [audio] enable=1 时启用（建议先做
    # 游戏音频独立路由）。游戏 XInput 震动与此开关无关，始终正常转发。
    # 也可用 --no-audio-haptic 或环境变量 JZ_AUDIO_HAPTIC=0 关闭。
    audio = None
    want_audio = (not universal) or bool(prof.audio_haptic)
    audio_on = (link is not None
                and want_audio
                and hasattr(link, "submit_audio")
                and not getattr(args, "no_audio_haptic", False)
                and os.environ.get("JZ_AUDIO_HAPTIC", "1") != "0"
                and HAPTIC_AUDIO_ENABLE)
    if HAPTIC_INI and not universal:
        log("[触觉] haptic.ini 生效：" + ", ".join(
            "%s=%s" % (k, v) for k, v in sorted(HAPTIC_INI.items())))
    if universal:
        log("[档案] 当前设备档案：%s（输入=%s，震动=%s）%s"
            % (prof.name, prof.input, prof.rumble,
               "；" + prof.note if prof.note else ""))
    if audio_on:
        try:
            from jz_audio_haptic import AudioHaptic
            audio = AudioHaptic(link.submit_audio, log_fn=lambda msg: log(msg))
            audio.start()
        except Exception as e:
            log("[音频触觉] 初始化失败（不影响其他功能）：%s" % e)
            audio = None
    virtual_ds4 = bool(getattr(args, "ds4", False) or getattr(args, "imu", False))
    imu = None
    if getattr(args, "imu", False) and jz_imu is not None:
        if getattr(args, "imu_mode", "sim") == "real":
            reader = jz_imu.Col02IMUReader(log_fn=lambda msg: log(msg))
            reader.start()
            time.sleep(0.3)
            if reader.enabled:
                imu = reader
                log("[IMU] 真实加速度计（Col02）已启用")
            else:
                reader.stop()
                log("[IMU] Col02 真实加速度计不可用，回退为右摇杆模拟倾斜")
                imu = jz_imu.SimulatedIMU(sensitivity=getattr(args, "imu_sensitivity", 0.5))
        else:
            imu = jz_imu.SimulatedIMU(sensitivity=getattr(args, "imu_sensitivity", 0.5))
            log("[IMU] 软件模拟体感已启用：右摇杆倾斜 -> DS4 重力/姿态（灵敏度 %.2f）"
                % getattr(args, "imu_sensitivity", 0.5))
    bridge = JZBridge(enable_vibration=not args.no_vibration, verbose=args.verbose,
                      rumble_link=link, virtual_ds4=virtual_ds4, imu=imu)
    bridge.tray = tray
    if tray is not None:
        tray.bridge = bridge
    if virtual_ds4:
        log("[信息] 虚拟设备类型：DualShock 4（可承载 IMU；震动回调与 X360 兼容）")
    log("[信息] 桥接已启动（右下角托盘图标可查看状态，右键可退出）。")
    log("[信息] 手柄按任意键即可连接，虚拟 %s 手柄已就绪。"
        % ("DualShock 4" if virtual_ds4 else "Xbox 360"))
    _set_status(tray, "等待手柄唤醒")

    # 停止标志守护轮询：BLE 断连/重连抖动时主循环进不到 GATT 写帧，
    # 若只在主循环里查 stop.flag，停止桥接.vbs 会失效、只能强杀进程。
    if link is not None and not universal:
        def _watch_stop():
            while not STOP.is_set():
                try:
                    if os.path.exists(RumbleLink.STOP_FILE):
                        os.remove(RumbleLink.STOP_FILE)
                        log("[信息] 收到停止请求，正在停震并退出……")
                        STOP.set()
                        link.stop()
                        return
                except Exception:
                    pass
                STOP.wait(0.25)
        threading.Thread(target=_watch_stop, daemon=True).start()

    monitor = None
    if not universal or prof.ble_sleep:
        monitor = LinkMonitor()
        monitor.start()
    col01_mon = None
    if not universal and find_col01_device() is not None:
        col01_mon = Col01Monitor(bridge)
        col01_mon.start()
        log("[信息] Col01 Play 键已接管（映射为 Xbox Guide / DS4 PS）。")
    announced_wait = False
    fail_streak = 0

    while not STOP.is_set():
        _consume_mode_request(bridge, tray)
        try:
            dev = find_device()

            if dev is None:
                if not announced_wait:
                    log("[等待] 未发现手柄……请按任意键唤醒。")
                    announced_wait = True
                _set_status(tray, "等待手柄唤醒")
                fail_streak = 0
                STOP.wait(0.5)
                continue

            if universal and dp.should_skip_native(dev, prof):
                if not announced_wait:
                    log("[跳过] 检测到 Windows 原生 XInput 手柄（%04X:%04X），本桥接不接管。"
                        % (dev["vendor_id"], dev["product_id"]))
                    announced_wait = True
                _set_status(tray, "原生 XInput · 无需桥接")
                STOP.wait(1.0)
                continue

            addr = _addr_from_dev(dev)
            if monitor is not None:
                monitor.set_addr(addr)
            if link is not None and hasattr(link, "set_addr"):
                link.set_addr(addr)
            conn = True
            if monitor is not None:
                conn = monitor.status()
                if conn is None and addr is not None:
                    # 后台线程首次查询尚未完成，稍等片刻取结果
                    STOP.wait(0.2)
                    conn = monitor.status()
            if conn is False:
                # 设备节点还在但 BLE 链路没连上（手柄休眠）：静默等待，不要反复打开句柄
                if not announced_wait:
                    log("[等待] 手柄休眠中……按任意键唤醒。")
                    announced_wait = True
                _set_status(tray, "等待手柄唤醒")
                fail_streak = 0
                STOP.wait(0.5)
                continue

            try:
                h = _open(dev)
            except Exception as e:
                if fail_streak == 0:
                    log(f"[等待] 打开手柄失败：{e}")
                fail_streak += 1
                STOP.wait(min(0.5 * (2 ** min(fail_streak, 3)), 4.0))
                continue

            dev_name = "JZ-V3N" if not universal else (
                dev.get("product_string") or prof.name)
            if universal and prof.input == "hid":
                ACTIVE_LAYOUT = dp.load_layout(dev, prof)
                if ACTIVE_LAYOUT is not None:
                    log("[档案] HID 报告布局：" + ACTIVE_LAYOUT.describe())
                else:
                    log("[警告] 无法解析 HID 描述符，输入可能无法映射；"
                        "请用 probe_device.py --dump 检查。")
            caps = hid_report_caps(dev)
            bridge.attach(h, caps)
            log("[已连接] %s 手柄；开始桥接。" % dev_name)
            _set_status(tray, "已连接 · " + dev_name)
            announced_wait = False

            if getattr(args, "rumble_test", False) and bridge.rumble_available:
                if link is not None:
                    for _ in range(40):          # 最多等 4 秒让私有 GATT 通道就绪
                        if link.available:
                            break
                        STOP.wait(0.1)
                bridge.rumble(140, 220)
                STOP.wait(0.7)
                bridge.rumble(0, 0)
                log("[自检] 已发送震动自检帧。")

            result, got_data = _pump(h, bridge, monitor, args)

            bridge.detach()
            try:
                h.close()
            except Exception:
                pass

            if STOP.is_set():
                break

            if result == "stale":
                log("[刷新] 链路仍连接但长时间无输入，重新打开手柄句柄。")
                fail_streak = 0
                STOP.wait(0.2)
            elif result == "disconnect":
                if not args.verbose:
                    log("[断开] 手柄连接中断，等待重新连接……")
                else:
                    log("[断开] 手柄连接中断。")
                _set_status(tray, "等待手柄唤醒")
                if got_data:
                    fail_streak = 0
                else:
                    fail_streak += 1
                # 退避等待：避免链路抖动时高频重开句柄
                STOP.wait(min(1.0 + 0.5 * min(fail_streak, 4), 4.0))
            else:
                # 休眠：等链路真正断开后再回到等待，防止立刻重开
                if not args.verbose:
                    log("[休眠] 手柄已休眠，按任意键唤醒。")
                _set_status(tray, "等待手柄唤醒")
                fail_streak = 0
                STOP.wait(0.8)
        except Exception:
            import traceback
            log("[错误] 主循环异常，已恢复：" + traceback.format_exc().replace("\n", " | "))
            STOP.wait(0.5)
    if audio is not None:
        try:
            audio.stop()
            audio.join(timeout=1.0)
        except Exception:
            pass
    if link is not None:
        try:
            link.submit(0, 0)
        except Exception:
            pass
        STOP.wait(0.15)
        link.stop()
        try:
            link.join(timeout=1.0)
        except Exception:
            pass
    if monitor is not None:
        monitor.stop()
    if col01_mon is not None:
        col01_mon.stop()
    if imu is not None and hasattr(imu, "stop"):
        imu.stop()


def run_calibrate(args):
    print("[校准模式] 按手柄任意键，观察原始报告字节（Ctrl+C 退出）。\n")
    while True:
        dev = find_device()
        if dev is None:
            time.sleep(0.5)
            continue
        try:
            h = _open(dev)
        except Exception as e:
            print(f"[警告] 打开失败：{e}")
            time.sleep(0.5)
            continue
        print("[已连接] 开始打印原始报告：")
        try:
            while True:
                data = h.read(64, timeout_ms=READ_TIMEOUT_MS)
                if data:
                    print("RAW:", " ".join(f"{b:02X}" for b in data))
                    if dp is not None and ACTIVE_PROFILE is not None and ACTIVE_PROFILE.input == "hid":
                        p = dp.parse_report_generic(data, ACTIVE_LAYOUT) if ACTIVE_LAYOUT else None
                    else:
                        p = parse_report(data)
                    if p:
                        print("  ->", p)
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"[断开] {e}")
        finally:
            try:
                h.close()
            except Exception:
                pass


def _acquire_single_instance():
    """用 Windows 命名互斥体保证只跑一个桥接实例（避免抢 HID 设备）。

    返回互斥体句柄（需保持引用）；若已有实例在运行则返回 None。
    """
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Local\\JZV3NBridgeSingleton")
        if not handle:
            return True          # 建不出来就不拦
        if ctypes.get_last_error() == 183:   # ERROR_ALREADY_EXISTS
            return None
        return handle
    except Exception:
        return True


def main():
    parser = argparse.ArgumentParser(description="HID 游戏手柄 -> 虚拟 Xbox 360 手柄 桥接（含震动；默认京造 JZ-V3N）")
    parser.add_argument("--vid", type=lambda x: int(x, 16), default=None)
    parser.add_argument("--pid", type=lambda x: int(x, 16), default=None)
    parser.add_argument("--profile", default=None, help="强制使用 devices.ini 中的设备档案名")
    parser.add_argument("--list-profiles", action="store_true", help="列出内置与自定义设备档案")
    parser.add_argument("--list-devices", action="store_true", help="列出本机 HID 手柄及匹配档案")
    parser.add_argument("--probe", metavar="VID:PID", help="探测指定手柄的 HID 描述符与实时报告")
    parser.add_argument("--no-xbox", action="store_true", help="校准模式：只打印原始 HID 报告")
    parser.add_argument("--no-vibration", action="store_true", help="关闭震动转发")
    parser.add_argument("--no-audio-haptic", action="store_true",
                        help="关闭系统音频驱动的触觉（DualSenseX 式音频震动）")
    parser.add_argument("--rumble-test", action="store_true", help="连接后震动 0.5 秒自检")
    parser.add_argument("--verbose", action="store_true", help="打印更多调试信息")
    parser.add_argument("--log", default=None, help="日志文件（无窗口运行时使用）")
    parser.add_argument("--no-tray", action="store_true", help="不显示右下角托盘图标（纯后台）")
    parser.add_argument("--ds4", action="store_true",
                        help="虚拟 DualShock 4 手柄（XInput 无 IMU 通道，需体感时启用）")
    parser.add_argument("--imu", action="store_true",
                        help="启用重力/姿态输入（隐含 --ds4；默认右摇杆模拟倾斜，Col02 可解锁时自动读真实 IMU）")
    parser.add_argument("--imu-mode", choices=("sim", "real"), default="sim",
                        help="IMU 来源：sim=右摇杆模拟倾斜；real=Col02 真实加速度计（需解锁 Col02）")
    parser.add_argument("--imu-sensitivity", type=float, default=0.5,
                        help="模拟倾斜灵敏度（默认 0.5，对应最大 ±30°）")
    parser.add_argument("--imu-check", action="store_true",
                        help="只检测 Col02/GATT 加速度计可用性并退出（不启动桥接）")
    args = parser.parse_args()

    # pythonw 无窗口运行时 stdout 为 None，改为写日志文件
    log_path = None
    if args.log or sys.stdout is None:
        log_path = args.log or os.path.join(os.path.dirname(os.path.abspath(__file__)), "jz_bridge.log")
        try:
            _f = open(log_path, "a", encoding="utf-8", buffering=1)
            sys.stdout = sys.stderr = _f
        except Exception:
            pass

    # 通用设备档案（默认 JZ-V3N，行为与第八版完全一致）
    if dp is not None:
        profiles = dp.load_profiles()
        if args.profile:
            try:
                pf = dp.match_profile({}, profiles, forced=args.profile)[0]
                pf.native_skip = 0    # 用户显式指定档案时允许接管
                globals()["ACTIVE_PROFILE"] = pf
            except KeyError as e:
                print("[错误]", e)
                return
        elif args.vid is not None or args.pid is not None:
            # 显式 --vid/--pid：按 VID/PID 匹配档案，找不到则用通用 HID 兜底
            fake = {"vendor_id": args.vid if args.vid is not None else -1,
                    "product_id": args.pid if args.pid is not None else -1,
                    "usage_page": 0x0001, "usage": 0x05}
            globals()["ACTIVE_PROFILE"] = dp.match_profile(fake, profiles)[0]
        if args.imu_check:
            if jz_imu is None:
                print("[IMU] jz_imu 模块不可用")
            else:
                info = jz_imu.full_probe()
                print("[IMU] HID 集合：")
                for c in info["hid_collections"]:
                    print("  ", c)
                print("[IMU] Col02 诊断：", info["col02"])
                print("[IMU] 私有 GATT 诊断：", info["gatt"])
            return
        if args.list_profiles:
            for k, p in sorted(profiles.items(), key=lambda x: -x[1].priority):
                print("%-18s vid=%s pid=%s input=%-6s rumble=%-4s  %s"
                      % (k, "%04X" % p.vid if p.vid is not None else "****",
                         "%04X" % p.pid if p.pid is not None else "****",
                         p.input, p.rumble, p.note))
            return
        if args.list_devices or args.probe:
            import probe_device
            if args.list_devices:
                probe_device.list_devices(profiles)
            if args.probe:
                try:
                    v, i = (int(x, 16) for x in args.probe.split(":"))
                except ValueError:
                    print("[错误] --probe 格式应为 VID:PID，例如 20BC:505E")
                    return
                devs = [d for d in hid.enumerate()
                        if d.get("usage_page") in (0x0001, None) and d.get("usage") in (0x04, 0x05)]
                dev = next((d for d in devs if d["vendor_id"] == v and d["product_id"] == i), None)
                if dev is None:
                    print("[错误] 未找到 %04X:%04X" % (v, i))
                    return
                pf, _ = dp.match_profile(dev, profiles)
                probe_device.dump_device(dev, pf)
            return
        if args.profile is None and args.vid is None and args.pid is None:
            globals()["ACTIVE_PROFILE"] = profiles.get("jz_v3n")
    globals()["VID"] = args.vid if args.vid is not None else VID
    globals()["PID"] = args.pid if args.pid is not None else PID

    # 紧急熔断：存在 disable.flag 时拒绝启动，防止异常自启导致持续震动
    if os.path.exists(DISABLE_FILE):
        log("[信息] 检测到 disable.flag，桥接已禁用（防止异常自启与持续震动）；删除该文件后恢复。")
        return

    # 单实例保护：已在运行时直接退出（快捷方式可放心重复点）
    lock = _acquire_single_instance()
    if lock is None:
        print("[信息] 桥接已在运行中，无需重复启动。")
        return
    globals()["_LOCK_HANDLE"] = lock   # 保持引用，进程退出自动释放

    tray = None
    if not args.no_tray and not args.no_xbox:
        try:
            tray = BridgeTray(log_path=log_path)
            tray.start()
        except Exception as e:
            print("[提示] 托盘图标不可用（不影响桥接）：", e)
            tray = None

    try:
        if args.no_xbox:
            run_calibrate(args)
        else:
            run_bridge(args, tray=tray)
    except KeyboardInterrupt:
        print("\n[信息] 已退出。")
    finally:
        if tray is not None:
            tray.stop()


if __name__ == "__main__":
    main()
