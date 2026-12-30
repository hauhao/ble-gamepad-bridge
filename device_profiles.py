# -*- coding: utf-8 -*-
"""通用手柄设备档案、HID 描述符解析与震动适配层。

设计目标：
    让 jz_bridge.py 支持标准 HID 游戏手柄桥接为虚拟 Xbox 360，
    同时保留 JZ-V3N 的专用解析与震动路径。

分层：
    1. Profile：设备档案（VID/PID、输入解析方式、震动通道与帧模板、触觉策略）。
       内置常见协议模板，用户可在 devices.ini 里增补/覆盖任意型号。
    2. ReportLayout + parse_hid_descriptor()：解析标准 HID 报告描述符，
       自动推导摇杆/扳机/十字键/按钮的字节与位偏移，覆盖绝大多数
       Generic Desktop (0x0001) + Button (0x0009) 游戏手柄。
    3. build_rumble_frame()：按模板生成震动帧，支持 Xbox PID 页、DS4 蓝牙
       CRC32、DS5 蓝牙序号+CRC32、私有 GATT 帧以及任意自定义字节模板。
    4. GenericRumbleLink：非 JZ-V3N 设备使用的震动线程（HID 输出/特征报告
       或私有 GATT 写特征），只做去抖/限流/退出清零，不套用 JZ-V3N 的
       ERM 0x70 起转曲线。

参考的公开协议资料：
    SDL_hidapi_xboxone.c / SDL_hidapi_ps4.c / SDL_hidapi_ps5.c /
    SDL_hidapi_switch.c / Chromium device/gamepad/xbox_controller_mac.mm /
    OpenDS docs/guides/protocol.md / Linux hid-nintendo.c
"""

import math
import os
import struct
import threading
import time
import zlib

try:
    import hid
except ImportError:
    hid = None


HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# 标准按钮顺序（XInput 语义）
# ---------------------------------------------------------------------------
BUTTON_ORDER = (
    "A", "B", "X", "Y", "LB", "RB", "BACK", "START",
    "L3", "R3", "GUIDE", "SELECT", "HOME", "EXTRA",
)

# HID Usage Page 0x0001 Generic Desktop 的轴用法
USAGE_X, USAGE_Y, USAGE_Z, USAGE_RX, USAGE_RY, USAGE_RZ = 0x30, 0x31, 0x32, 0x33, 0x34, 0x35
USAGE_HAT = 0x39

# 常见厂商的原生 XInput / 已由 Windows 直接驱动的 VID/PID（默认跳过，避免双虚拟手柄）
NATIVE_VIDS = (0x045E,)          # Microsoft Xbox 全系（Windows 原生 XInput）
NATIVE_SONY_PIDS = (0x0CE6, 0x0CE5, 0x0B0A)  # DualSense / Edge（Windows 原生 XInput）


def _hex(s):
    """把 '02 08 {l:02X} {r:02X} 00 00' 或 '0208...' 解析成模板字节列表。

    占位符：{l:02X}/{r:02X}/{l}/{r}/{seq:02X} 保留为 str 项，其余为 int。
    """
    import re
    if isinstance(s, (list, tuple)):
        return list(s)
    s = (s or "").strip().replace(",", " ")
    out = []
    for tok in re.split(r"\s+", s):
        if not tok:
            continue
        if tok.startswith("{"):
            out.append(tok)
        elif len(tok) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in tok):
            out.extend(int(tok[i:i + 2], 16) for i in range(0, len(tok), 2))
        else:
            out.extend(tok.encode("ascii", "ignore"))
    return out


def _u16(s):
    if isinstance(s, int):
        return s & 0xFFFF
    try:
        return int(str(s), 16) & 0xFFFF
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# 设备档案
# ---------------------------------------------------------------------------
class Profile:
    """一个设备型号/协议族的完整描述。"""

    def __init__(self, name, **kw):
        self.name = name
        self.vid = _u16(kw.get("vid")) if kw.get("vid") not in (None, "", "*") else None
        self.pid = _u16(kw.get("pid")) if kw.get("pid") not in (None, "", "*") else None
        self.product_contains = (kw.get("product_contains") or "").lower() or None
        self.priority = int(kw.get("priority", 10))

        # 输入：jz_v3n（专用原版解析） | hid（描述符自动解析） | manual（手工布局）
        self.input = (kw.get("input") or "hid").lower()

        # 震动：gatt（私有 GATT 写特征） | hid（HID 输出/特征报告） | none
        self.rumble = (kw.get("rumble") or "none").lower()
        self.gatt_svc = (kw.get("gatt_svc") or "").lower()
        self.gatt_chr = (kw.get("gatt_chr") or "").lower()
        self.gatt_warmup = _hex(kw.get("gatt_warmup"))
        self.gatt_clear_count = int(kw.get("gatt_clear_count", 2))
        self.frame = _hex(kw.get("frame"))
        self.hid_rumble_mode = (kw.get("hid_rumble_mode") or "output").lower()
        self.crc_bt = int(kw.get("crc_bt", 0))
        self.seq_off = int(kw.get("seq_off", -1))

        # 触觉策略：erm_curve=1 用 JZ-V3N 的 dB 曲线/瞬态整形/音频触觉；
        #           0 = 直接把 XInput 大/小马达值映射到帧模板（通用手柄）
        self.erm_curve = int(kw.get("erm_curve", 0))
        self.audio_haptic = int(kw.get("audio_haptic", 0))
        self.gain = float(kw.get("gain", 1.0))
        self.native_skip = int(kw.get("native_skip", 0))
        self.ble_sleep = int(kw.get("ble_sleep", 1))  # 是否需要 WinRT BLE 链路监测
        self.note = kw.get("note", "")

        # 手工输入布局（input=manual 时）；也用于覆盖自动解析的按钮映射
        self.button_map = kw.get("button_map") or {}
        self.manual = None

    def matches(self, dev, strict=True):
        """判断 hid.enumerate 条目是否匹配本档案。strict=False 用于通用兜底。"""
        vid = dev.get("vendor_id")
        pid = dev.get("product_id")
        if self.vid is not None and vid != self.vid:
            return False
        if self.pid is not None and pid != self.pid:
            return False
        if self.product_contains:
            prod = (dev.get("product_string") or "").lower()
            if self.product_contains not in prod:
                return False
        if dev.get("usage_page") not in (None, 0x0001):
            return False
        if dev.get("usage") not in (0x04, 0x05):
            return False
        return True

    def score(self, dev):
        if not self.matches(dev):
            return -1
        s = self.priority * 100
        if self.vid is not None:
            s += 20
        if self.pid is not None:
            s += 20
        if self.product_contains:
            s += 5
        return s


def _builtin_profiles():
    """内置档案。JZ-V3N 为专用默认档案；其余为公开协议模板。"""
    p = {}

    p["jz_v3n"] = Profile(
        "jz_v3n",
        vid="20BC", pid="505E", priority=100,
        input="jz_v3n", rumble="gatt",
        gatt_svc="00007310-0000-1000-8000-00805f9b34fb",
        gatt_chr="00007312-0000-1000-8000-00805f9b34fb",
        gatt_warmup="12BAT", gatt_clear_count=2,
        frame="02 08 {l:02X} {r:02X} 00 00",
        erm_curve=1, audio_haptic=1, ble_sleep=1,
        note="京东京造 JZ-V3N / 同 20BC:505E BLE 手柄（默认档案）",
    )

    p["xbox_one_bt"] = Profile(
        "xbox_one_bt",
        vid="045E", priority=60,
        input="hid", rumble="hid", hid_rumble_mode="output",
        frame="03 0F 00 00 {l:02X} {r:02X} FF 00 EB",
        native_skip=1, ble_sleep=0,
        note="Xbox One S / Series X|S 蓝牙 HID（原生 XInput，默认跳过；SDL 协议）",
    )

    # DS4 蓝牙：78 字节 0x11 + CRC32(0xA2 前缀)，byte6=弱(右) byte7=强(左)
    ds4 = bytearray(78)
    ds4[0], ds4[1], ds4[3] = 0x11, 0xC4, 0x01
    ds4_tpl = ["%02X" % b for b in ds4]
    ds4_tpl[6], ds4_tpl[7] = "{r:02X}", "{l:02X}"
    p["ds4_bt"] = Profile(
        "ds4_bt",
        vid="054C", pid="09CC", priority=60,
        input="hid", rumble="hid", hid_rumble_mode="output",
        frame=" ".join(ds4_tpl), crc_bt=1, ble_sleep=0,
        button_map={1: "X", 2: "A", 3: "B", 4: "Y", 5: "LB", 6: "RB",
                    7: "BACK", 8: "START", 9: "L3", 10: "R3", 11: "GUIDE"},
        note="DualShock 4 蓝牙（0x11 + CRC32；SDL 协议）",
    )

    # DS5 蓝牙：78 字节 0x31 + seq + 0x10 tag + 47 字节公共块 + CRC32
    ds5 = bytearray(78)
    ds5[0], ds5[2], ds5[3] = 0x31, 0x10, 0x01
    ds5_tpl = ["%02X" % b for b in ds5]
    ds5_tpl[1], ds5_tpl[6], ds5_tpl[7] = "{seq:02X}", "{r:02X}", "{l:02X}"
    p["ds5_bt"] = Profile(
        "ds5_bt",
        vid="054C", pid="0CE6", priority=60,
        input="hid", rumble="hid", hid_rumble_mode="output",
        frame=" ".join(ds5_tpl), crc_bt=1, seq_off=1,
        native_skip=1, ble_sleep=0,
        button_map={1: "X", 2: "A", 3: "B", 4: "Y", 5: "LB", 6: "RB",
                    7: "BACK", 8: "START", 9: "L3", 10: "R3", 11: "GUIDE"},
        note="DualSense 蓝牙（0x31 + seq + CRC32；Windows 原生 XInput，默认跳过）",
    )

    # Switch Pro 蓝牙：0x10 纯震动报告，8 字节中性 [00 01 40 40] 每侧
    p["switch_pro"] = Profile(
        "switch_pro",
        vid="057E", pid="2009", priority=50,
        input="hid", rumble="hid", hid_rumble_mode="output",
        frame="10 {seq:02X} 00 01 40 40 {l:02X} 01 40 40" + " 00" * 39,
        seq_off=1, ble_sleep=0,
        button_map={1: "B", 2: "A", 3: "Y", 4: "X", 5: "LB", 6: "RB",
                    7: "BACK", 8: "START", 9: "L3", 10: "R3", 11: "GUIDE"},
        note="Switch Pro 蓝牙（仅示意：HD 震动幅度需查表编码，见 SDL_hidapi_switch.c）",
    )

    p["generic_hid"] = Profile(
        "generic_hid",
        priority=1, input="hid", rumble="none", ble_sleep=0,
        note="通用兜底：HID 描述符自动解析按键/摇杆；震动需按探测结果在 devices.ini 配置",
    )
    return p


BUILTIN_PROFILES = _builtin_profiles()


def load_profiles():
    """内置档案 + 同目录 devices.ini（ini 可覆盖内置档案或新增自定义档案）。"""
    out = {k: Profile(k, **{a: getattr(v, a) for a in (
        "vid", "pid", "product_contains", "priority", "input", "rumble",
        "gatt_svc", "gatt_chr", "gatt_warmup", "gatt_clear_count", "frame",
        "hid_rumble_mode", "crc_bt", "seq_off", "erm_curve", "audio_haptic",
        "gain", "native_skip", "ble_sleep", "note", "button_map")})
        for k, v in BUILTIN_PROFILES.items()}
    path = os.path.join(HERE, "devices.ini")
    if os.path.exists(path):
        import configparser
        cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
        try:
            cp.read(path, encoding="utf-8-sig")
            for sec in cp.sections():
                kw = dict(cp.items(sec))
                if sec.lower() == "options":
                    continue
                out[sec.lower()] = Profile(sec.lower(), **kw)
        except Exception:
            pass
    return out


def match_profile(dev, profiles=None, forced=None):
    """按 VID/PID/产品名为 HID 条目挑选档案；返回 (Profile, 是否精确命中)。"""
    profiles = profiles or load_profiles()
    if forced:
        key = forced.lower()
        if key in profiles:
            return profiles[key], True
        raise KeyError("未找到设备档案：%s（用 --list-profiles 查看）" % forced)
    best = None
    best_score = 0
    for p in profiles.values():
        s = p.score(dev)
        if s > best_score:
            best, best_score = p, s
    if best is not None and best.name != "generic_hid":
        return best, True
    return profiles.get("generic_hid"), False


def should_skip_native(dev, profile):
    """Windows 已原生提供 XInput 的设备默认跳过，避免与虚拟手柄冲突。"""
    if profile.native_skip:
        return True
    vid = dev.get("vendor_id")
    pid = dev.get("product_id")
    if vid in NATIVE_VIDS:
        return True
    if vid == 0x054C and pid in NATIVE_SONY_PIDS:
        return True
    path = (dev.get("path") or b"")
    if isinstance(path, bytes):
        path = path.decode("utf-8", "ignore")
    low = path.lower()
    return "ig_" in low or "xinput" in low or "xbox360" in low


# ---------------------------------------------------------------------------
# HID 报告描述符解析（标准 Gamepad / Joystick）
# ---------------------------------------------------------------------------
class Field:
    __slots__ = ("bit", "size", "page", "usage", "logical_min", "logical_max", "is_array")

    def __init__(self, bit, size, page, usage, lo, hi, is_array=False):
        self.bit = bit
        self.size = size
        self.page = page
        self.usage = usage
        self.logical_min = lo
        self.logical_max = hi
        self.is_array = is_array


class ReportLayout:
    """解析后的单个 HID 输入报告布局。"""

    def __init__(self, report_id=0, size=0, numbered=False):
        self.report_id = report_id
        self.size = size
        self.numbered = numbered
        self.fields = []          # 摇杆/扳机（value）
        self.buttons = []         # (bit, size, page, usage_min, usage_max)
        self.button_arrays = []   # (bit, size, usage_min, usage_max)
        self.hats = []            # (bit, size, logical_min, logical_max)
        self.button_map = {}

    def describe(self):
        return ("report_id=0x%02X size=%d axes=%d buttons=%d hats=%d"
                % (self.report_id, self.size, len(self.fields), len(self.buttons), len(self.hats)))


def _get_bits(data, bit_off, size):
    if size <= 0 or bit_off + size > len(data) * 8:
        return None
    v = 0
    for i in range(size):
        b = bit_off + i
        byte = data[b >> 3]
        bit = (b & 7)              # HID 位序：字节内 LSB first
        v |= ((byte >> bit) & 1) << i
    return v


def _signed(v, size):
    if v & (1 << (size - 1)):
        return v - (1 << size)
    return v


def parse_hid_descriptor(raw, button_map=None):
    """解析 HID 报告描述符，返回 {report_id: ReportLayout}。

    支持常见 Main/Global/Local item、Push/Pop、Usage Minimum/Maximum 展开、
    有/无 Report ID、4/8/12/16 位字段与位级打包。
    """
    layouts = {}
    if not raw:
        return layouts

    def val(data, signed=False):
        if not data:
            return 0
        v = int.from_bytes(data, "little", signed=signed)
        return v

    # 全局状态栈
    g = dict(usage_page=0, logical_min=0, logical_max=0, report_size=0,
             report_count=0, report_id=0)
    stack = []
    local_usages = []            # [(page, usage)]
    local_min = local_max = None
    # 每个 report_id 的当前 bit 位置（含 Report ID 字节时从 8 起）
    bit_pos = {}
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        i += 1
        sz = (b & 0x03)
        nbytes = 0 if sz == 0 else (1 if sz == 1 else (2 if sz == 2 else 4))
        data = raw[i:i + nbytes]
        i += nbytes
        tag = b >> 4
        btype = (b >> 2) & 0x03

        if btype == 1:            # Global
            if tag == 0x0:
                v = val(data)
                g["usage_page"] = (v >> 16) if nbytes == 4 and v > 0xFFFF else v
            elif tag == 0x1:
                g["logical_min"] = val(data, signed=True)
            elif tag == 0x2:
                g["logical_max"] = val(data, signed=True)
            elif tag == 0x7:
                g["report_size"] = val(data)
            elif tag == 0x8:
                g["report_id"] = val(data)
                if g["report_id"] not in bit_pos:
                    bit_pos[g["report_id"]] = 8   # 报告首字节是 Report ID
            elif tag == 0x9:
                g["report_count"] = val(data)
            elif tag == 0xA:
                stack.append(dict(g))
            elif tag == 0xB and stack:
                g = stack.pop()
            continue

        if btype == 2:            # Local
            if tag == 0x0:        # Usage
                v = val(data)
                if nbytes == 4 and v > 0xFFFF:
                    local_usages.append(((v >> 16) & 0xFFFF, v & 0xFFFF))
                else:
                    local_usages.append((g["usage_page"], v))
            elif tag == 0x1:
                local_min = val(data)
            elif tag == 0x2:
                local_max = val(data)
            continue

        if btype != 0:            # Main only
            continue

        if tag in (0x8, 0x9, 0xB):  # Input / Output / Feature
            rid = g["report_id"]
            if rid not in bit_pos:
                bit_pos[rid] = 8 if tag == 0x8 else 0
            if tag != 0x8:        # 只建输入报告布局
                local_usages, local_min, local_max = [], None, None
                continue
            flags = data[0] if data else 0
            if flags & 0x01:      # Constant（填充位）
                bit_pos[rid] += g["report_size"] * g["report_count"]
                local_usages, local_min, local_max = [], None, None
                continue
            cnt, size = g["report_count"], g["report_size"]
            lay = layouts.get(rid)
            if lay is None:
                lay = layouts[rid] = ReportLayout(rid, 0, numbered=any(k != 0 for k in bit_pos))
            start_bit = bit_pos[rid]
            # HID Input 主项标志：bit0=Constant, bit1=Variable(1)/Array(0), bit2=Absolute
            is_var = bool(flags & 0x02)
            is_array = not is_var
            # 展开本 item 的 usage 列表
            us = list(local_usages)
            if local_min is not None and local_max is not None:
                span = local_max - local_min + 1
                if 0 < span <= 4096:
                    us = [(g["usage_page"], u) for u in range(local_min, local_max + 1)]
            if len(us) < cnt and us:
                us = us * cnt
            for k in range(cnt):
                page, usage = us[k] if k < len(us) else (g["usage_page"], 0)
                f = Field(start_bit + k * size, size, page, usage,
                          g["logical_min"], g["logical_max"], is_array=is_array)
                if is_array and page == 0x0009 and local_min is not None:
                    lay.button_arrays.append((f.bit, size, local_min,
                                              local_max if local_max is not None else local_min))
                elif page == 0x0009 and usage:
                    lay.buttons.append((f.bit, size, page, usage, usage))
                elif page == 0x0001 and usage == USAGE_HAT:
                    lay.hats.append((f.bit, size, g["logical_min"], g["logical_max"]))
                elif page == 0x0001 and is_var and usage in (
                        USAGE_X, USAGE_Y, USAGE_Z, USAGE_RX, USAGE_RY, USAGE_RZ):
                    lay.fields.append(f)
            bit_pos[rid] += cnt * size
            local_usages, local_min, local_max = [], None, None
            continue

        if tag == 0xA or tag == 0xC:  # Collection / End Collection
            local_usages, local_min, local_max = [], None, None

    has_rx = any(f.usage in (USAGE_RX, USAGE_RY) for f in layouts.get(0, ReportLayout()).fields) or any(
        f.usage in (USAGE_RX, USAGE_RY) for lay in layouts.values() for f in lay.fields)
    for lay in layouts.values():
        lay.size = max(1, (bit_pos.get(lay.report_id, 8) + 7) // 8)
        lay.numbered = any(k != 0 for k in bit_pos)
        lay.button_map = dict(button_map or {})
        # 建立轴映射：X/Y 左摇杆；有 Rx/Ry 则做右摇杆、Z/Rz 做扳机，否则 Z/Rz 做右摇杆
        amap = {USAGE_X: "lx", USAGE_Y: "ly"}
        if has_rx:
            amap.update({USAGE_RX: "rx", USAGE_RY: "ry", USAGE_Z: "lt", USAGE_RZ: "rt"})
        else:
            amap.update({USAGE_Z: "rx", USAGE_RZ: "ry"})
        lay.axis_map = {f.usage: f for f in lay.fields if f.usage in amap}
        lay.axis_role = {f.usage: amap[f.usage] for f in lay.fields if f.usage in amap}
    return layouts


def _norm_axis(f, data, deadzone=0.10):
    v = _get_bits(data, f.bit, f.size)
    if v is None:
        return 0.0
    if f.logical_min < 0:
        sv = _signed(v, f.size)
        half = max(abs(f.logical_min), abs(f.logical_max), 1)
        r = max(-1.0, min(1.0, sv / float(half)))
    else:
        mid = (f.logical_min + f.logical_max) / 2.0
        half = max((f.logical_max - f.logical_min) / 2.0, 1.0)
        r = max(-1.0, min(1.0, (v - mid) / half))
    if abs(r) < deadzone:
        return 0.0
    return r


def _norm_trigger(f, data):
    v = _get_bits(data, f.bit, f.size)
    if v is None:
        return 0
    span = max(1, f.logical_max - f.logical_min)
    return max(0, min(255, int(round((v - f.logical_min) * 255.0 / span))))


def parse_report_generic(data, layout):
    """按 ReportLayout 解析一条 HID 输入报告，返回与 jz_bridge.parse_report 相同结构。"""
    if layout is None or not data:
        return None
    if layout.numbered:
        if data[0] != layout.report_id:
            return None
        payload = data[1:]
    else:
        payload = data
    if len(payload) < (layout.size - (1 if layout.numbered else 0)):
        return None

    shift = 8 if layout.numbered else 0
    btns = set()
    for bit, size, page, umin, umax in layout.buttons:
        if size != 1:
            continue
        v = _get_bits(payload, bit - shift, 1)
        if v:
            idx = umin
            name = layout.button_map.get(idx)
            if name is None and idx <= len(BUTTON_ORDER):
                name = BUTTON_ORDER[idx - 1]
            if name:
                btns.add(name)

    for bit, size, umin, umax in layout.button_arrays:
        v = _get_bits(payload, bit - shift, size)
        if v is None or v < umin or v > umax:
            continue
        idx = v - umin + 1
        name = layout.button_map.get(idx)
        if name is None and idx <= len(BUTTON_ORDER):
            name = BUTTON_ORDER[idx - 1]
        if name:
            btns.add(name)

    for bit, size, lo, hi in layout.hats:
        v = _get_bits(payload, bit - shift, size)
        if v is None or v >= 8:
            continue          # 8 / 15 = 居中
        # 0=上 1=右上 2=右 3=右下 4=下 5=左下 6=左 7=左上
        if v in (0, 1, 7):
            btns.add("UP")
        if v in (1, 2, 3):
            btns.add("RIGHT")
        if v in (3, 4, 5):
            btns.add("DOWN")
        if v in (5, 6, 7):
            btns.add("LEFT")

    def shift_field(f):
        return Field(f.bit - shift, f.size, f.page, f.usage, f.logical_min, f.logical_max, f.is_array)

    def axis(role):
        for usage, f in layout.axis_map.items():
            if layout.axis_role[usage] == role:
                return _norm_axis(shift_field(f), payload)
        return 0.0

    def trig(role):
        for usage, f in layout.axis_map.items():
            if layout.axis_role[usage] == role:
                return _norm_trigger(shift_field(f), payload)
        return 0

    return btns, (axis("lx"), axis("ly"), axis("rx"), axis("ry")), (trig("lt"), trig("rt"))


def load_layout(dev, profile):
    """打开设备读取 HID 描述符并生成 ReportLayout（失败返回 None）。"""
    if hid is None:
        return None
    h = hid.device()
    try:
        h.open_path(dev["path"])
        raw = h.get_report_descriptor()
    except Exception:
        raw = None
    finally:
        try:
            h.close()
        except Exception:
            pass
    if not raw:
        return None
    layouts = parse_hid_descriptor(raw, profile.button_map)
    if not layouts:
        return None
    # 优先选与枚举到的报告长度最接近的布局
    want = dev.get("input_report_length", 0)
    best = sorted(layouts.values(), key=lambda l: (abs(l.size - want), -len(l.fields)))
    return best[0] if best else None


# ---------------------------------------------------------------------------
# 震动帧构造
# ---------------------------------------------------------------------------
def _crc32_bt(frame):
    """DS4 / DS5 蓝牙输出报告 CRC32：0xA2 前缀 + 除末尾 4 字节外的报告内容。"""
    c = zlib.crc32(bytes((0xA2,)), 0) & 0xFFFFFFFF
    c = zlib.crc32(bytes(frame[:-4]), c) & 0xFFFFFFFF
    return struct.pack("<I", c)


def build_rumble_frame(profile, large, small, seq=0):
    """按档案模板构造震动帧；large=低频/左马达，small=高频/右马达（0~255）。"""
    tpl = profile.frame
    if not tpl:
        return None
    if profile.rumble == "hid" and profile.hid_rumble_mode == "feature":
        pass
    l = max(0, min(255, int(large)))
    r = max(0, min(255, int(small)))
    out = bytearray()
    for item in tpl:
        if isinstance(item, int):
            out.append(item & 0xFF)
        elif item in ("{l:02X}", "{l}"):
            out.append(l)
        elif item in ("{r:02X}", "{r}"):
            out.append(r)
        elif item in ("{seq:02X}", "{seq}"):
            out.append(seq & 0xFF)
        else:
            out.append(0)
    if profile.crc_bt and len(out) >= 5:
        out[-4:] = _crc32_bt(out)
    return bytes(out)


def clear_frame(profile):
    return build_rumble_frame(profile, 0, 0, 0)


# ---------------------------------------------------------------------------
# 通用震动线程（非 JZ-V3N；HID 输出/特征报告，或私有 GATT 写特征）
# ---------------------------------------------------------------------------
class GenericRumbleLink(threading.Thread):
    """通用震动通道：HID 输出/特征报告或私有 GATT 写特征。

    - submit(large, small) 非阻塞，线程内按限流下发，退出/断开写清零帧。
    - 不套用 JZ-V3N 的 ERM 0x70 起转曲线与瞬态整形（其他马达不需要）。
    """

    def __init__(self, profile, log_fn=None, stop_file=None):
        super().__init__(daemon=True, name="GenericRumble")
        self.profile = profile
        self._log_fn = log_fn or (lambda *a: None)
        self._stop_file = stop_file
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._addr = None
        self._dev = None            # hid.device()（仅 HID 模式）
        self._game = (0, 0)
        self._last_write = 0.0
        self._out = None
        self._seq = 0
        self._ready = False
        self._min_interval = 0.04
        self._deadband = 3

    @property
    def available(self):
        return self._ready

    def set_addr(self, addr):
        with self._lock:
            self._addr = addr

    def attach_hid(self, dev):
        """绑定当前 HID 设备（HID 震动模式调用）。"""
        self._dev = dev
        self._ready = (dev is not None and self.profile.rumble == "hid")

    def detach_hid(self):
        self._send(0, 0)
        self._dev = None
        self._ready = False

    def submit(self, large, small=0):
        l = max(0, min(255, int(large)))
        r = max(0, min(255, int(small)))
        with self._lock:
            self._game = (l, r)
        self._send(l, r)

    def _send(self, large, small, force=False):
        if not self._ready or self.profile.rumble == "none":
            return False
        frame = build_rumble_frame(self.profile, large, small, self._seq)
        if frame is None:
            return False
        now = time.time()
        with self._lock:
            if not force and self._out == frame:
                return True
            if not force and self._out is not None:
                if now - self._last_write < self._min_interval:
                    return True
                old = self._out
                if old and len(old) == len(frame) and \
                        max(abs(a - b) for a, b in zip(frame, old)) < self._deadband:
                    return True
            self._out = frame
            self._last_write = now
            if self.profile.seq_off >= 0:
                self._seq = (self._seq + 1) & 0xFF
        try:
            if self.profile.rumble == "hid" and self._dev is not None:
                if self.profile.hid_rumble_mode == "feature":
                    self._dev.send_feature_report(frame)
                else:
                    self._dev.write(frame)
                return True
        except Exception:
            self._ready = False
        return False

    def stop(self):
        self._stop.set()

    def run(self):
        if self.profile.rumble != "gatt":
            return
        try:
            import asyncio
            from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothCacheMode
            from winrt.windows.devices.bluetooth.genericattributeprofile import GattSession
            from winrt.windows.storage.streams import DataWriter
        except Exception:
            return
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        def buf(data):
            w = DataWriter()
            w.write_bytes(bytes(data))
            return w.detach_buffer()

        async def aw(coro, timeout, name):
            try:
                return await asyncio.wait_for(coro, timeout)
            except asyncio.TimeoutError:
                raise RuntimeError("%s 超时" % name)

        async def pump():
            p = self.profile
            while not self._stop.is_set():
                with self._lock:
                    addr = self._addr
                if addr is None:
                    await asyncio.sleep(0.2)
                    continue
                dev = sess = ch = None
                try:
                    dev = await aw(BluetoothLEDevice.from_bluetooth_address_async(addr), 5.0, "打开设备")
                    if dev is None or int(dev.connection_status) != 1:
                        raise RuntimeError("未连接")
                    await asyncio.sleep(0.3)
                    sess = await aw(GattSession.from_device_id_async(dev.bluetooth_device_id),
                                    5.0, "GattSession")
                    sess.maintain_connection = True
                    res = await aw(dev.get_gatt_services_async(BluetoothCacheMode.UNCACHED),
                                   8.0, "枚举服务")
                    svc = next((s for s in res.services
                                if str(s.uuid).lower().startswith(p.gatt_svc)), None)
                    if svc is None:
                        raise RuntimeError("未找到服务 %s" % p.gatt_svc)
                    cr = await aw(svc.get_characteristics_async(BluetoothCacheMode.UNCACHED),
                                  8.0, "枚举特征")
                    ch = next((c for c in cr.characteristics
                               if str(c.uuid).lower().startswith(p.gatt_chr)), None)
                    if ch is None:
                        raise RuntimeError("未找到特征 %s" % p.gatt_chr)
                    if p.gatt_warmup:
                        try:
                            await aw(ch.write_value_with_result_async(buf(p.gatt_warmup)), 4.0, "热身")
                        except Exception:
                            pass
                    zero = clear_frame(p)
                    for _ in range(max(1, p.gatt_clear_count)):
                        try:
                            await aw(ch.write_value_with_result_async(buf(zero)), 3.0, "清零")
                        except Exception:
                            pass
                        await asyncio.sleep(0.04)
                    self._out = None
                    self._ready = True
                    self._log_fn("[震动] 私有 GATT 通道就绪（%s/%s）" % (p.gatt_svc[-4:], p.gatt_chr[-4:]))
                    while (not self._stop.is_set()) and int(dev.connection_status) == 1:
                        if self._stop_file and os.path.exists(self._stop_file):
                            try:
                                os.remove(self._stop_file)
                            except Exception:
                                pass
                            self._log_fn("[信息] 收到停止请求，正在停震并退出……")
                            self._stop.set()
                            break
                        with self._lock:
                            l, r = self._game
                        frame = build_rumble_frame(p, l, r, self._seq)
                        if frame != self._out and frame is not None:
                            try:
                                await aw(ch.write_value_with_result_async(buf(frame)), 3.0, "震动写入")
                                self._out = frame
                                self._last_write = time.time()
                                if p.seq_off >= 0:
                                    self._seq = (self._seq + 1) & 0xFF
                            except Exception:
                                raise
                        await asyncio.sleep(0.04)
                except Exception as e:
                    self._ready = False
                    if not self._stop.is_set():
                        self._log_fn("[震动] 通道等待重连：%s" % e)
                    await asyncio.sleep(1.0)
            try:
                if ch is not None:
                    await aw(ch.write_value_with_result_async(buf(clear_frame(p))), 2.0, "退出清零")
            except Exception:
                pass
            self._ready = False

        try:
            loop.run_until_complete(pump())
        finally:
            loop.close()
