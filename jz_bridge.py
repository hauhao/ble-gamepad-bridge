# -*- coding: utf-8 -*-
"""BLE HID 游戏手柄 -> 虚拟 Xbox 360 / DualShock 4 桥接（默认京造 JZ-V3N）。

原理：读取手柄的 BLE HID 输入报告，实时映射为虚拟手柄（ViGEmBus）；游戏下发的
XInput 震动经私有 GATT 0x7310/0x7312 线性写回物理马达。

输入报告 ID 3（11 字节）：
    [2]=十字键(0~7,15=松开) [3]=A/B/X/Y/LB/RB [4]=Back/Start/L3/R3
    [5..8]=左右摇杆 int8（Y 向下为正） [9..10]=LT/RT 0~255
震动帧（6 字节）：[0x02, 0x08, 左马达, 右马达, 0, 0]，固件不会自动停震，
需显式写 0；线性映射与起震门槛见 jz_rumble.py，可调参数见 haptic.ini。

连接管理：震动通道在自身 WinRT 循环里顺带检查 BLE 链路状态，输入线程只做
「带超时的阻塞读 + 转发」，不调用 WinRT。手柄休眠时静默等待按键唤醒。

用法：
    python jz_bridge.py                 正常桥接（托盘右键可切模式/退出）
    python jz_bridge.py --ds4           虚拟 DualShock 4
    python jz_bridge.py --no-vibration  关闭震动转发
    python jz_bridge.py --no-xbox       校准模式：只打印原始报告
    python jz_bridge.py --rumble-test   连上后震动自检
    python jz_bridge.py --no-tray       不显示托盘图标

其他手柄（device_profiles.py + devices.ini）：--list-devices / --list-profiles /
--profile NAME / probe_device.py。
"""

import argparse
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

try:
    import jz_game_profiles as gp
except ImportError:
    gp = None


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
RUMBLE_STALE_STOP = 8.0   # 安全阀：超过该秒数没收到新的震动回调，自动写 0 停震
from jz_rumble import RUMBLE_CONFIG, map_rumble, should_write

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

    if data[0] != 3 or n < 11:
        return None
    b1, b2, dpad = data[3], data[4], data[2]
    ax = (data[5], data[6], data[7], data[8])
    lt, rt = data[9], data[10]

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
    STOP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stop.flag")
    ZERO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zero.flag")

    def __init__(self, log_fn=None):
        super().__init__(daemon=True)
        self._log_fn = log_fn or (lambda *a: None)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._addr = None
        self._game = (0, 0)          # 游戏最新 (大马达, 小马达)，各 0~255
        self._last_set = 0.0
        self._out = (0, 0)           # 当前下发的 (左,右) 驱动字节；(-1,-1) 表示重连后必须重发
        self._out_since = 0.0
        self._zero_confirm = 0       # 停震后待补发的确认零帧数（防固件丢包/残留）
        self._zero_next = 0.0
        self._last_slow_log = 0.0
        self._last_err_log = 0.0
        self._last_err_key = ""
        self._ready = False
        self._connected = None       # True/False/None：供输入线程判断手柄是否休眠
        self._state = "init"
        self._loop = None
        self._wake = None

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

    @property
    def connected(self):
        """BLE 链路状态：True=已连接 / False=休眠断开 / None=未知。"""
        return self._connected

    def request_stop(self):
        """收到 stop.flag：停震并结束自身循环。"""
        self.stop()

    def request_zero(self):
        """收到 zero.flag：清零目标并补发确认零帧。"""
        with self._lock:
            self._game = (0, 0)
            self._last_set = time.time()
        self._zero_confirm = 3
        self._zero_next = 0.0
        self._notify()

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
            self._game = (large, small)
            self._last_set = time.time()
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
            wake = asyncio.Event()
            self._wake = wake

            async def aw(coro, timeout, name):
                """给 WinRT 异步调用加超时，避免链路抖动时永久挂住。"""
                try:
                    return await asyncio.wait_for(coro, timeout)
                except asyncio.TimeoutError:
                    raise RuntimeError("%s 超时(%.1fs)" % (name, timeout))

            async def discover(call, items_attr, prefix, timeout):
                """先查系统缓存，缓存未命中再回退空口发现，减少与 HID 输入争抢。"""
                for mode, limit in ((BluetoothCacheMode.CACHED, 3.0),
                                    (BluetoothCacheMode.UNCACHED, timeout)):
                    try:
                        res = await aw(call(mode), limit, "枚举 GATT")
                        for item in getattr(res, items_attr):
                            if str(item.uuid).startswith(prefix):
                                return item
                    except Exception:
                        if mode == BluetoothCacheMode.UNCACHED:
                            raise
                return None

            fail_backoff = 1.5
            zero_frame = bytes((0x02, 0x08, 0, 0, 0, 0))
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
                    # 等系统已有 BLE 链路连上（不主动拉起，避免反复唤醒休眠手柄），
                    # 同时把链路状态同步给输入线程，无需额外监测线程。
                    t0 = time.time()
                    while (not self._stop.is_set()) and int(dev.connection_status) != 1 \
                            and time.time() - t0 < 6.0:
                        self._connected = False
                        await asyncio.sleep(0.2)
                    self._connected = (int(dev.connection_status) == 1)
                    if not self._connected:
                        raise RuntimeError("not connected")
                    await asyncio.sleep(0.3)   # 给 HID 链路稳定时间再枚举 GATT
                    sess = await aw(GattSession.from_device_id_async(dev.bluetooth_device_id),
                                    5.0, "建立 GattSession")
                    sess.maintain_connection = True
                    svc = await discover(dev.get_gatt_services_async, "services",
                                         "00007310", 8.0)
                    if svc is None:
                        raise RuntimeError("service 7310 not found")
                    ch = await discover(svc.get_characteristics_async, "characteristics",
                                        "00007312", 8.0)
                    if ch is None:
                        raise RuntimeError("characteristic 7312 not found")
                    fail_backoff = 1.5
                    try:
                        await aw(ch.write_value_with_result_async(buf(b"\x12BAT")),
                                 4.0, "热身写入")
                    except Exception:
                        pass
                    await asyncio.sleep(0.05)
                    # 固件不会自动停震：连接后连发 3 帧零帧清除可能残留的马达状态。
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
                        self._out = (-1, -1)
                        self._out_since = 0.0
                        self._zero_confirm = 0
                        self._zero_next = 0.0
                    self._ready = True
                    self._log_state("ready", "[震动] 私有 GATT 通道就绪（7310/7312），震动可用。")

                    while (not self._stop.is_set()) and int(dev.connection_status) == 1:
                        now = time.time()
                        with self._lock:
                            large, small = self._game
                            if now - self._last_set > RUMBLE_STALE_STOP:
                                if self._game != (0, 0):
                                    self._game = (0, 0)
                                    self._last_set = now
                                large = small = 0
                        # 线性直通：large -> 左握把，small -> 右握把
                        wl, wr = map_rumble(large, small)
                        pl, pr = (0, 0) if self._out[0] < 0 else self._out
                        need = should_write((wl, wr), self._out, now, self._out_since,
                                            RUMBLE_CONFIG)
                        if wl or wr:
                            self._zero_confirm = 0
                        elif self._zero_confirm > 0 and now >= self._zero_next:
                            need = True
                        if need:
                            t_w0 = time.time()
                            try:
                                await aw(ch.write_value_with_result_async(
                                    buf(bytes((0x02, 0x08, wl, wr, 0x00, 0x00)))), 3.0, "震动写入")
                                cost_ms = int((time.time() - t_w0) * 1000)
                                if cost_ms >= 80 and time.time() - self._last_slow_log >= 10.0:
                                    self._last_slow_log = time.time()
                                    log("[诊断] GATT 震动写入耗时 %dms，BLE 链路偏慢" % cost_ms)
                                if wl == 0 and wr == 0 and self._zero_confirm > 0:
                                    self._zero_confirm -= 1
                                    self._zero_next = time.time() + 0.15
                                self._out = (wl, wr)
                                self._out_since = time.time()
                                if (not (wl or wr)) and (pl or pr) and self._zero_confirm == 0:
                                    self._zero_confirm = 2
                                    self._zero_next = time.time() + 0.12
                                if wl or wr:
                                    log("[震动] 下发 L=0x%02X R=0x%02X game=(%d,%d)"
                                        % (wl, wr, large, small))
                            except Exception as e:
                                # 零帧写失败必须保留“未确认”状态，让下个周期继续重试
                                if wl == 0 and wr == 0:
                                    self._out = (-1, -1)
                                if time.time() - self._last_slow_log > 5.0:
                                    self._last_slow_log = time.time()
                                    log("[震动] 写入失败（稍后重试）：%r" % (e,))
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=0.02)
                        except asyncio.TimeoutError:
                            pass
                        wake.clear()
                    self._connected = False
                    if self._stop.is_set():
                        try:
                            await aw(ch.write_value_with_result_async(buf(zero_frame)),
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
                    self._connected = False
                    self._out = (-1, -1)   # 硬件状态未知：重连后必须补写零帧确认停震
                    with self._lock:
                        self._game = (0, 0)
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
            self._connected = False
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
        self.tray = None
        self.requested_mode = None

        if self.enable_vibration:
            try:
                self.pad.register_notification(self._on_rumble)
            except Exception as e:
                print("[提示] 震动回调注册失败（不影响使用）：", e)

    # ---- 连接生命周期 ----
    def attach(self, dev):
        """绑定物理手柄句柄，并重置输入/震动状态。"""
        self.dev = dev
        self._last_rumble = (0, 0)
        self._pressed = set()
        self._col01_btns = set()
        self._ls = (0.0, 0.0)
        self._ls_ts = 0.0
        self._rs = (0.0, 0.0)
        self._rs_ts = 0.0
        if self.enable_vibration and self.rumble_link is not None \
                and hasattr(self.rumble_link, "attach_hid"):
            self.rumble_link.attach_hid(dev)

    @property
    def rumble_available(self):
        return self.rumble_link is not None

    def detach(self):
        """手柄断开时：虚拟手柄归零，停掉震动，解绑句柄。"""
        self.reset()
        self.dev = None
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
        if gp is not None:
            gp.observe(big, small)
        if self.rumble_link is not None:
            try:
                self.rumble_link.submit(big, small)
            except Exception:
                pass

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
def _pump(h, bridge, status_fn, args):
    """读报告并即时转发；返回 (结果, 是否收到过数据)。

    输入线程只读 status_fn 缓存的链路状态，不做任何 WinRT 调用。
    """
    last_rx = time.time()
    got_data = False
    err_streak = 0
    diag_n, diag_max, diag_big, diag_last = 0, 0.0, 0, 0.0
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
            if diag_last > 0.0:
                g = last_rx - diag_last
                diag_n += 1
                diag_big += g > 0.05
                diag_max = max(diag_max, g)
            diag_last = last_rx
            bridge.apply(data)
            if last_rx >= diag_next:
                if diag_n and (diag_max > 0.05 or diag_big):
                    log("[诊断] HID 30s: n=%d max=%.0fms >50ms=%d（BLE 输入间隔偏大）"
                        % (diag_n, diag_max * 1000, diag_big))
                diag_n, diag_max, diag_big = 0, 0.0, 0
                diag_next = last_rx + 30.0
            continue

        # 无数据（超时返回）：链路已断开则转入休眠等待唤醒
        if status_fn is not None and status_fn() is False:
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
    if HAPTIC_INI and not universal:
        log("[触觉] haptic.ini 生效：" + ", ".join(
            "%s=%s" % (k, v) for k, v in sorted(HAPTIC_INI.items())))
    if not universal and gp is not None:
        mgr = gp.init(RUMBLE_CONFIG, log_fn=log)
        if mgr is not None and mgr.enabled:
            log("[触觉] 游戏震动档案自动识别已启用（%d 款逐游戏规则 / %d 条精确进程 / %d 类画像 / %d 条已学习）"
                % (len(gp.TITLE_INDEX), len(gp.EXACT_PROFILES),
                   len(gp.CATEGORIES), len(mgr.learned)))
    if universal:
        log("[档案] 当前设备档案：%s（输入=%s，震动=%s）%s"
            % (prof.name, prof.input, prof.rumble,
               "；" + prof.note if prof.note else ""))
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

    # 标志守护轮询：BLE 抖动时主循环可能进不到 GATT 写帧，统一在这里处理
    # stop.flag（优雅停震退出）与 zero.flag（紧急停震），避免停止脚本失效。
    if not universal:
        def _watch_flags():
            while not STOP.is_set():
                try:
                    if gp is not None:
                        gp.poll()
                    if os.path.exists(RumbleLink.STOP_FILE):
                        os.remove(RumbleLink.STOP_FILE)
                        log("[信息] 收到停止请求，正在停震并退出……")
                        STOP.set()
                        if link is not None:
                            link.stop()
                        return
                    if os.path.exists(RumbleLink.ZERO_FILE):
                        os.remove(RumbleLink.ZERO_FILE)
                        if link is not None:
                            log("[震动] 收到紧急停震请求，连发零帧纠正固件状态。")
                            link.request_zero()
                except Exception:
                    pass
                STOP.wait(0.25)
        threading.Thread(target=_watch_flags, daemon=True).start()

    # 链路状态直接复用震动通道的检查结果，无需额外 WinRT 设备与轮询线程
    status_fn = (lambda: link.connected if hasattr(link, "connected") else None) \
        if link is not None else None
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
            if link is not None and hasattr(link, "set_addr"):
                link.set_addr(addr)
            conn = status_fn() if status_fn is not None else None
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
            bridge.attach(h)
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

            result, got_data = _pump(h, bridge, status_fn, args)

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
    parser.add_argument("--rumble-test", action="store_true", help="连接后震动自检")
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
