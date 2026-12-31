# -*- coding: utf-8 -*-
"""游戏自动识别与震动档案自适应（JZ-V3N 桥接内置模块）。

设计依据（各平台震动链路的实测与公开资料）：
  - XInput / SDL3 Rumble 只有两个 ERM 马达的 0~65535 转速档位，经 vgamepad
    回调折算为 0~255；没有频率/波形信息。
  - 竞速 / 开放世界：悬挂、路面、RPM 造成持续性低幅底噪（典型 19~109），
    需要起震门槛抑制，同时保留碰撞/爆炸的高幅脉冲。
  - 射击 / 动作 / 格斗：以 100~250ms 的短脉冲为主，底噪少，重视起停边沿与
    连发节奏，适合更小的死区与写入间隔。
  - 策略 / 模拟经营：震动稀疏，偏低幅，需要抑制误触。
  - Switch 重编译 / 模拟器（RenHDrum / Ryujinx / yuzu 系）：HD Rumble 的
    LRA 归一化幅度被压到 XInput 的 0~60/255（实测时之笛 0.04~0.23），
    单靠降低门槛无效（硬件 0x70=112 才起转），必须做低幅归一化。

工作流程：
  1. 每 0.25s 读取前台窗口进程名、路径与标题（复用标志守护线程，不新增线程）。
  2. 精确进程规则 -> 用户自定义 -> 路径/标题关键词 -> 引擎/类型兜底 -> 默认。
  3. 命中规则后把该游戏的震动画像写入运行时 RUMBLE_CONFIG。
  4. 未命中精确规则的未知游戏，在线统计幅度分布与占空比，自动推导档案并
     持久化到 game_rumble.ini 的 [learned] 段；下次启动直接命中。
  5. 已验证的精确规则（如 GTA5、时之笛）固定参数，不被自适应改写。

无第三方依赖；Win32 不可用或任何异常时静默退回默认参数，不影响桥接。
"""

import configparser
import os
import re
import time
import unicodedata

try:
    import jz_game_library as _LIB
except ImportError:
    _LIB = None

try:
    import ctypes
    from ctypes import wintypes
    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _USER32.GetForegroundWindow.restype = wintypes.HWND
    _USER32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _USER32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _USER32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _KERNEL32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _KERNEL32.OpenProcess.restype = wintypes.HANDLE
    _KERNEL32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
    _WIN32_OK = True
except Exception:
    _WIN32_OK = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LEARNED_FILE = os.path.join(BASE_DIR, "game_rumble.ini")

# 低幅归一化时，低于 ceiling * 该比例的输入归零，避免极弱底噪被抬到起转点。
LOW_FLOOR_RATIO = 0.10
MOTOR_ON_BYTE = 0x70

# ---------------------------------------------------------------------------
# 主流游戏类型震动画像
#   start_input    : 起震门槛（0~255）；>0 时低于门槛完全静默
#   input_ceiling  : 低幅归一化上限（0=关闭，>0 时把 0~ceiling 铺到 0x70~0xFF）
#   deadband       : 驱动字节变化死区
#   min_interval   : 非边沿最小写入间隔（秒）
#   learn          : 是否允许运行时自适应覆盖
# ---------------------------------------------------------------------------
def _cat(start, ceiling, deadband, interval, lg=1.0, rg=1.0, learn=True, note=""):
    return dict(start_input=start, input_ceiling=ceiling, deadband=deadband,
                min_interval=interval, left_gain=lg, right_gain=rg,
                learn=learn, note=note)


CATEGORIES = {
    "default": _cat(110, 0, 6, 0.08, note="默认均衡"),
    "racing": _cat(112, 0, 6, 0.08, rg=0.95, note="竞速 / 驾驶"),
    "open_world": _cat(106, 0, 5, 0.06, note="开放世界"),
    "shooter": _cat(82, 0, 2, 0.03, rg=1.10, note="射击"),
    "action": _cat(85, 0, 3, 0.04, lg=1.08, note="动作 / 砍杀"),
    "adventure": _cat(95, 0, 4, 0.05, note="动作冒险"),
    "fighting": _cat(75, 0, 2, 0.03, lg=1.10, rg=1.10, note="格斗"),
    "rpg": _cat(100, 0, 4, 0.05, note="角色扮演"),
    "sports": _cat(90, 0, 3, 0.05, rg=1.05, note="体育"),
    "flight": _cat(100, 0, 5, 0.06, note="飞行 / 空战"),
    "horror": _cat(90, 0, 3, 0.05, note="恐怖 / 生存"),
    "survival": _cat(102, 0, 5, 0.06, note="生存模拟"),
    "strategy": _cat(110, 0, 8, 0.10, note="策略 / 模拟经营"),
    "tactical": _cat(110, 0, 7, 0.09, note="回合战略 / 塔防"),
    "sim": _cat(112, 0, 8, 0.10, note="模拟经营 / 建造"),
    "rogue": _cat(80, 0, 2, 0.03, lg=1.05, rg=1.05, note="动作类 Rogue"),
    "metroidvania": _cat(85, 0, 3, 0.04, note="类银河战士恶魔城"),
    "platform": _cat(85, 0, 3, 0.04, note="平台跳跃"),
    "card": _cat(108, 0, 6, 0.08, note="卡牌游戏"),
    "puzzle": _cat(112, 0, 8, 0.10, note="休闲益智"),
    "visual_novel": _cat(118, 0, 8, 0.12, note="视觉小说 / 互动小说"),
    "party": _cat(88, 0, 3, 0.04, note="双人 / 派对"),
    "music": _cat(80, 0, 2, 0.03, lg=1.05, rg=1.05, note="音乐节奏"),
    "hd_rumble": _cat(0, 60, 2, 0.04, learn=False, note="Switch 重编译 / HD Rumble 低幅归一化"),
    "emulator": _cat(0, 0, 3, 0.05, note="模拟器（默认直通，按实测自适应）"),
}

# 精确进程名规则（小写）；learn=False 表示已验证的固定参数，不被自适应改写。
EXACT = {
    # 本机已确认：RenHDrum / Switch 重编译家族（低幅 HD Rumble）
    "longshot-game.exe": ("hd_rumble", "塞尔达传说：时之笛 (Longshot)"),
    "longshot.exe": ("hd_rumble", "塞尔达传说：时之笛 (Longshot 启动器)"),
    "fefw.exe": ("hd_rumble", "火焰纹章 (RenHDrum)"),
    "fefw-launcher.exe": ("hd_rumble", "火焰纹章 (启动器)"),
    "acnh.exe": ("hd_rumble", "动物森友会 (重编译)"),
    "acnhrecomp launcher.exe": ("hd_rumble", "动物森友会 (启动器)"),
    # 本机已确认：标准 XInput / Unreal
    "gta5_enhanced.exe": ("racing", "GTA V 增强版"),
    "gta5.exe": ("racing", "GTA V"),
    "shproto.exe": ("horror", "寂静岭 2 重制"),
    "shf.exe": ("horror", "寂静岭 f"),
    "acz.exe": ("flight", "皇牌空战 8"),
    # 主流开放世界 / 竞速
    "rdr2.exe": ("open_world", "荒野大镖客 2"),
    "cyberpunk2077.exe": ("open_world", "赛博朋克 2077"),
    "witcher3.exe": ("rpg", "巫师 3"),
    "skyrimse.exe": ("rpg", "上古卷轴 5 特别版"),
    "fallout4.exe": ("rpg", "辐射 4"),
    "hogwartslegacy.exe": ("open_world", "霍格沃茨之遗"),
    "baldursgate3.exe": ("rpg", "博德之门 3"),
    "blackmythwukong.exe": ("action", "黑神话：悟空"),
    "eldenring.exe": ("action", "艾尔登法环"),
    "sekiro.exe": ("action", "只狼"),
    "darksoulsiii.exe": ("action", "黑暗之魂 3"),
    "darksoulsii.exe": ("action", "黑暗之魂 2"),
    "darksouls.exe": ("action", "黑暗之魂"),
    "liesofp.exe": ("action", "匹诺曹的谎言"),
    "wuchang.exe": ("action", "明末：渊虚之羽"),
    "starrail.exe": ("rpg", "崩坏：星穹铁道"),
    "genshinimpact.exe": ("open_world", "原神"),
    "yuanshen.exe": ("open_world", "原神"),
    "wutheringwaves.exe": ("open_world", "鸣潮"),
    "forzahorizon5.exe": ("racing", "极限竞速：地平线 5"),
    "forzahorizon4.exe": ("racing", "极限竞速：地平线 4"),
    "forzamotorsport.exe": ("racing", "极限竞速"),
    "f1_24.exe": ("racing", "F1 24"),
    "f1_25.exe": ("racing", "F1 25"),
    "f1_23.exe": ("racing", "F1 23"),
    "f1_22.exe": ("racing", "F1 22"),
    "assettocorsa.exe": ("racing", "Assetto Corsa"),
    "ac2.exe": ("racing", "Assetto Corsa Competizione"),
    "dirt5.exe": ("racing", "尘埃 5"),
    "nfs_unbound.exe": ("racing", "极品飞车：不羁"),
    "gran turismo 7.exe": ("racing", "Gran Turismo 7"),
    "gt3-revisited.exe": ("racing", "GT3 Revisited"),
    # 射击
    "cs2.exe": ("shooter", "Counter-Strike 2"),
    "deadlock.exe": ("shooter", "Deadlock"),
    "apex_legends.exe": ("shooter", "Apex 英雄"),
    "r5apex.exe": ("shooter", "Apex 英雄"),
    "valorant-win64-shipping.exe": ("shooter", "无畏契约"),
    "overwatch.exe": ("shooter", "守望先锋"),
    "rainbowsix.exe": ("shooter", "彩虹六号：围攻"),
    "callofduty.exe": ("shooter", "使命召唤"),
    "cod.exe": ("shooter", "使命召唤"),
    "battlefield2042.exe": ("shooter", "战地 2042"),
    "helldivers2.exe": ("shooter", "绝地潜兵 2"),
    "payday3.exe": ("shooter", "收获日 3"),
    "escape from tarkov.exe": ("shooter", "逃离塔科夫"),
    "tarkov.exe": ("shooter", "逃离塔科夫"),
    "doomthe-darkages.exe": ("shooter", "毁灭战士：黑暗时代"),
    "doometernalx64vk.exe": ("shooter", "毁灭战士：永恒"),
    "ultrakill.exe": ("shooter", "ULTRAKILL"),
    # 格斗 / 动作
    "streetfighter6.exe": ("fighting", "街霸 6"),
    "tekken8.exe": ("fighting", "铁拳 8"),
    "mortalkombat1.exe": ("fighting", "真人快打 1"),
    "guiltygearstrive.exe": ("fighting", "罪恶装备：斗争"),
    "devilmaycry5.exe": ("action", "鬼泣 5"),
    "monsterhunterworld.exe": ("action", "怪物猎人：世界"),
    "monsterhunterrise.exe": ("action", "怪物猎人：崛起"),
    "monsterhunterwilds.exe": ("action", "怪物猎人：荒野"),
    "bayonetta3.exe": ("action", "猎天使魔女 3"),
    "stellarblade.exe": ("action", "剑星"),
    # 体育
    "fc24.exe": ("sports", "EA Sports FC 24"),
    "fc25.exe": ("sports", "EA Sports FC 25"),
    "fc26.exe": ("sports", "EA Sports FC 26"),
    "nba2k24.exe": ("sports", "NBA 2K24"),
    "nba2k25.exe": ("sports", "NBA 2K25"),
    "madden24.exe": ("sports", "Madden NFL 24"),
    "efootball2025.exe": ("sports", "eFootball 2025"),
    # 策略 / 模拟
    "factorio.exe": ("strategy", "异星工厂"),
    "cities_skylines.exe": ("strategy", "城市：天际线"),
    "cities2.exe": ("strategy", "城市：天际线 2"),
    "stardewvalley.exe": ("strategy", "星露谷物语"),
    "civilizationvi.exe": ("strategy", "文明 6"),
    "civilizationvii.exe": ("strategy", "文明 7"),
    "totalwarwarhammer3.exe": ("strategy", "全面战争：战锤 3"),
    "rimworld.exe": ("strategy", "环世界"),
    "footballmanager2024.exe": ("strategy", "足球经理 2024"),
    # 模拟器家族
    "ryujinx.exe": ("emulator", "Ryujinx"),
    "yuzu.exe": ("emulator", "yuzu"),
    "eden.exe": ("emulator", "Eden"),
    "dolphin.exe": ("emulator", "Dolphin"),
    "cemu.exe": ("emulator", "Cemu"),
    "project64.exe": ("emulator", "Project64"),
    "mupen64plus.exe": ("emulator", "Mupen64Plus"),
    "retroarch.exe": ("emulator", "RetroArch"),
    "rpcs3.exe": ("emulator", "RPCS3"),
    "duckstation.exe": ("emulator", "DuckStation"),
    "ppsspp.exe": ("emulator", "PPSSPP"),
    "melonds.exe": ("emulator", "melonDS"),
    "citra.exe": ("emulator", "Citra"),
}

# 进程名 / 路径 / 窗口标题关键词兜底（按列表顺序优先匹配）
KEYWORDS = (
    ("renhdrum", "hd_rumble"),
    ("longshot", "hd_rumble"),
    ("oot", "hd_rumble"),
    ("ocarina", "hd_rumble"),
    ("zelda", "hd_rumble"),
    ("时之笛", "hd_rumble"),
    ("塞尔达", "hd_rumble"),
    ("gta", "racing"),
    ("forza", "racing"),
    ("horizon", "racing"),
    ("f1_", "racing"),
    ("assetto", "racing"),
    ("nfs", "racing"),
    ("dirt", "racing"),
    ("racing", "racing"),
    ("cs2", "shooter"),
    ("deadlock", "shooter"),
    ("valorant", "shooter"),
    ("overwatch", "shooter"),
    ("rainbow", "shooter"),
    ("apex", "shooter"),
    ("callofduty", "shooter"),
    ("battlefield", "shooter"),
    ("helldivers", "shooter"),
    ("shooter", "shooter"),
    ("eldenring", "action"),
    ("sekiro", "action"),
    ("darksouls", "action"),
    ("monsterhunter", "action"),
    ("wukong", "action"),
    ("action", "action"),
    ("tekken", "fighting"),
    ("streetfighter", "fighting"),
    ("mortal", "fighting"),
    ("fighting", "fighting"),
    ("shf", "horror"),
    ("shproto", "horror"),
    ("silent hill", "horror"),
    ("寂静岭", "horror"),
    ("horror", "horror"),
    ("witcher", "rpg"),
    ("baldursgate", "rpg"),
    ("skyrim", "rpg"),
    ("fallout", "rpg"),
    ("cyberpunk", "open_world"),
    ("rdr2", "open_world"),
    ("open_world", "open_world"),
    ("sports", "sports"),
    ("nba2k", "sports"),
    ("efootball", "sports"),
    ("factorio", "strategy"),
    ("cities", "strategy"),
    ("civilization", "strategy"),
    ("totalwar", "strategy"),
    ("strategy", "strategy"),
    ("ac", "flight"),
    ("flight", "flight"),
    ("emulator", "emulator"),
    ("recomp", "emulator"),
    # 站点类型中文关键词兜底（精确到游戏标题无法命中时）
    ("动作类rogue", "rogue"), ("轻度rogue", "rogue"), ("银河战士恶魔城", "metroidvania"),
    ("生存恐怖", "horror"), ("恐怖惊悚", "horror"), ("赛车竞技", "racing"),
    ("即时战略", "strategy"), ("回合战略", "tactical"), ("模拟经营", "sim"),
    ("模拟建造", "sim"), ("视觉小说", "visual_novel"), ("互动小说", "visual_novel"),
    ("卡牌游戏", "card"), ("平台解谜", "platform"), ("体育游戏", "sports"),
    ("生存模拟", "survival"), ("音乐游戏", "music"), ("休闲益智", "puzzle"),
    ("塞尔达", "hd_rumble"), ("火焰纹章", "hd_rumble"), ("动物森友会", "hd_rumble"),
    ("宝可梦", "hd_rumble"), ("口袋妖怪", "hd_rumble"), ("异度神剑", "hd_rumble"),
    ("星之卡比", "hd_rumble"), ("密特罗德", "hd_rumble"), ("斯普拉遁", "hd_rumble"),
    ("皮克敏", "hd_rumble"), ("咚奇刚", "hd_rumble"), ("longshot", "hd_rumble"),
)


def _norm_key(s):
    """标题归一化：全角转半角、小写、仅保留中英文与数字。"""
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def _params_kw(params):
    """(start, ceiling, deadband, interval, left_gain, right_gain) -> GameProfile kwargs。"""
    if not params:
        return {}
    p = tuple(params)
    kw = dict(start_input=p[0], input_ceiling=p[1], deadband=p[2], min_interval=p[3])
    if len(p) >= 6:
        kw["left_gain"] = p[4]
        kw["right_gain"] = p[5]
    return kw


_EDITION_SUFFIXES = (
    "digital deluxe edition", "ultimate edition", "complete edition",
    "definitive edition", "anniversary edition", "premium edition",
    "deluxe edition", "digital deluxe", "remastered", "deluxe",
    "数字豪华版", "终极版", "完全版", "导演剪辑版", "典藏版",
    "豪华版", "重制版", "完整版", "增强版",
)


def _add_title_key(idx, raw, label, cat, params):
    key = _norm_key(raw)
    if not key:
        return
    ascii_letters = sum(1 for c in key if c.isascii() and c.isalpha())
    cjk = len(key) - sum(1 for c in key if c.isascii())
    if (cjk >= 2 or ascii_letters >= 4) and key not in idx:
        idx[key] = (label, cat, params)
    # 去掉版本后缀与副标题，生成窗口标题常用的短名别名
    heads = []
    low = raw.lower()
    for suf in _EDITION_SUFFIXES:
        if low.endswith(suf):
            heads.append(raw[:len(raw) - len(suf)])
            break
    for sep in ("：", ":", " - ", "–", "／", "/"):
        if sep in raw:
            heads.append(raw.split(sep)[0])
            break
    # 站点英文名偶有混入尾部汉字（如 "Ghost of Yotei羊"），剥离为纯英文别名
    m = re.match(r"^([A-Za-z0-9 :\-\u2019'&.,!]+)[\u4e00-\u9fff]+$", raw.strip())
    if m:
        heads.append(m.group(1))
    for head in heads:
        k = _norm_key(head.strip(" :：-–|《》"))
        cjk_h = len(k) - sum(1 for c in k if c.isascii())
        if (cjk_h >= 3 or ascii_letters >= 5) and k not in idx:
            idx[k] = (label, cat, params)


def _build_title_index():
    """从游戏库构建归一化标题索引：标题键 -> (显示名, 类别, 参数元组)。"""
    idx = {}
    if _LIB is None:
        return idx
    for zh, en, cat, params, _size, _pid in getattr(_LIB, "CATALOG", ()):
        label = zh or en
        _add_title_key(idx, zh, label, cat, params)
        _add_title_key(idx, en, label, cat, params)
    return idx


def _build_exact_profiles():
    """合并内置精确进程规则与游戏库的逐游戏校准规则。"""
    out = {}
    for proc, (cat, label) in EXACT.items():
        out[proc] = GameProfile(cat, name=label, source="内置规则")
    if _LIB is not None:
        for proc, (cat, label, params) in getattr(_LIB, "EXACT_TUNING", {}).items():
            out[proc] = GameProfile(cat, name=label, source="内置规则", **_params_kw(params))
    return out


def _match_title(proc, path, title):
    """按规范化窗口标题 / 路径精确匹配到具体游戏。"""
    if not TITLE_INDEX:
        return None
    stem = os.path.splitext(os.path.basename(path or ""))[0]
    proc_stem = os.path.splitext(proc or "")[0]
    hay = _norm_key(" ".join(x for x in (title, stem, proc_stem) if x))
    if not hay:
        return None
    # 1) 完整标题相等
    for part in (title, stem, proc_stem):
        k = _norm_key(part)
        if k in TITLE_INDEX:
            label, cat, params = TITLE_INDEX[k]
            return GameProfile(cat, name=label, source="逐游戏库", learn=False, **_params_kw(params))
    # 2) 最长标题键包含匹配（中文 >=3 字 / 英文 >=5 字母词边界）
    for key in TITLE_KEYS:
        if len(key) < 3:
            continue
        if key not in hay:
            continue
        if key.isascii():
            if len(key) < 5:
                continue
            i = hay.find(key)
            before = hay[i - 1] if i > 0 else ""
            after = hay[i + len(key)] if i + len(key) < len(hay) else ""
            if (before.isascii() and before.isalnum()) or (after.isascii() and after.isalnum()):
                continue
        else:
            cjk = sum(1 for c in key if "\u4e00" <= c <= "\u9fff")
            if cjk < 3:
                continue
        label, cat, params = TITLE_INDEX[key]
        return GameProfile(cat, name=label, source="逐游戏库", learn=True, **_params_kw(params))
    return None


class GameProfile(object):
    """一个游戏（或类型）的运行时震动画像。"""

    def __init__(self, category, name="", source="default", learn=True, **params):
        base = dict(CATEGORIES.get(category, CATEGORIES["default"]))
        base.update({k: v for k, v in params.items() if k in base and k != "note"})
        self.category = category
        self.name = name or CATEGORIES.get(category, {}).get("note", "默认")
        self.source = source
        self.learn = bool(base.get("learn", learn))
        self.start_input = int(base["start_input"])
        self.input_ceiling = int(base["input_ceiling"])
        self.deadband = int(base["deadband"])
        self.min_interval = float(base["min_interval"])
        self.left_gain = float(base.get("left_gain", 1.0))
        self.right_gain = float(base.get("right_gain", 1.0))

    def as_dict(self):
        return dict(category=self.category, start_input=self.start_input,
                    input_ceiling=self.input_ceiling, deadband=self.deadband,
                    min_interval=self.min_interval, left_gain=self.left_gain,
                    right_gain=self.right_gain, learn=self.learn)

    def describe(self):
        mode = ("低幅归一化 ceiling=%d" % self.input_ceiling if self.input_ceiling
                else "起震门槛 %d" % self.start_input)
        gains = (" L=%.2f R=%.2f" % (self.left_gain, self.right_gain)
                 if (self.left_gain != 1.0 or self.right_gain != 1.0) else "")
        return "%s [%s] %s deadband=%d interval=%.2f%s (%s)" % (
            self.name, self.category, mode, self.deadband,
            self.min_interval, gains, self.source)


TITLE_INDEX = _build_title_index()
TITLE_KEYS = sorted((k for k in TITLE_INDEX
                     if len(k) >= 3 and not re.fullmatch(r"[0-9]+", k)),
                    key=len, reverse=True)
EXACT_PROFILES = _build_exact_profiles()


def _read_ini(path):
    if not os.path.exists(path):
        return None
    cp = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    try:
        if cp.read(path, encoding="utf-8-sig"):
            return cp
    except Exception:
        pass
    return None


def load_learned():
    """读取已学习的游戏档案：{进程名(小写): GameProfile}。"""
    out = {}
    cp = _read_ini(LEARNED_FILE)
    if cp is None or not cp.has_section("learned"):
        return out
    try:
        for proc, raw in cp.items("learned"):
            parts = [x.strip() for x in str(raw).split(",")]
            if len(parts) < 5:
                continue
            try:
                start = max(0, min(255, int(float(parts[0]))))
                ceiling = max(0, min(255, int(float(parts[1]))))
                deadband = max(0, min(20, int(float(parts[2]))))
                interval = max(0.0, min(0.5, float(parts[3])))
                category = parts[4] or "learned"
                label = parts[5] if len(parts) > 5 else proc
            except ValueError:
                continue
            out[proc.lower()] = GameProfile(
                category, name=label, source="已学习",
                start_input=start, input_ceiling=ceiling,
                deadband=deadband, min_interval=interval, learn=True)
    except Exception:
        pass
    return out


def save_learned(proc, profile):
    """持久化单个学习结果（原子写，失败静默，最多保留 64 条）。"""
    try:
        cp = _read_ini(LEARNED_FILE) or configparser.ConfigParser()
        if not cp.has_section("learned"):
            cp.add_section("learned")
        if len(cp.items("learned")) >= 64 and not cp.has_option("learned", proc):
            first = cp.options("learned")[0]
            cp.remove_option("learned", first)
        cp.set("learned", proc, "%d, %d, %d, %.3f, %s, %s" % (
            profile.start_input, profile.input_ceiling, profile.deadband,
            profile.min_interval, profile.category, profile.name))
        tmp = LEARNED_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("# 自动学习到的游戏震动档案；删除某行或本文件即可重置。\n")
            f.write("# 格式: 进程名 = start_input, input_ceiling, deadband, min_interval, 类型, 备注\n")
            cp.write(f)
        os.replace(tmp, LEARNED_FILE)
    except Exception:
        pass


def _foreground_info():
    """返回 (进程名小写, 可执行文件路径小写, 窗口标题小写)；不可用时返回空。"""
    if not _WIN32_OK:
        return "", "", ""
    try:
        hwnd = _USER32.GetForegroundWindow()
        if not hwnd:
            return "", "", ""
        pid = wintypes.DWORD()
        _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return "", "", ""
        hproc = _KERNEL32.OpenProcess(0x1000, False, pid.value)
        path = ""
        if hproc:
            try:
                n = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(1024)
                if _KERNEL32.QueryFullProcessImageNameW(
                        hproc, 0, buf, ctypes.byref(n)):
                    path = buf.value
            finally:
                _KERNEL32.CloseHandle(hproc)
        length = _USER32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            _USER32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
        proc = os.path.basename(path).lower() if path else ""
        return proc, path.lower(), title.lower()
    except Exception:
        return "", "", ""


class RumbleLearner(object):
    """在线统计前台游戏的震动幅度分布，推导未知游戏的最合适档案。"""

    def __init__(self, min_samples=140, min_seconds=2.5):
        self.min_samples = min_samples
        self.min_seconds = min_seconds
        self.reset()

    def reset(self):
        self.proc = ""
        self.t0 = 0.0
        self.n = 0
        self.nonzero = 0
        self.hist = [0] * 64          # 0~255 共 64 桶，每桶 4
        self.peak = 0
        self.active_streak = 0
        self.active_frames = 0
        self.done = False

    def observe(self, proc, large, small):
        if not proc or self.done:
            return None
        if proc != self.proc:
            self.reset()
            self.proc = proc
            self.t0 = time.time()
        v = max(int(large), int(small))
        self.n += 1
        if v > 0:
            self.nonzero += 1
            self.active_streak += 1
            self.hist[min(63, v // 4)] += 1
            if v > self.peak:
                self.peak = v
        else:
            if self.active_streak > 0:
                self.active_frames += 1
                self.active_streak = 0
        if self.nonzero < self.min_samples or time.time() - self.t0 < self.min_seconds:
            return None
        return self._derive()

    def _quantile(self, q):
        target = max(1, int(self.nonzero * q))
        acc = 0
        for i, c in enumerate(self.hist):
            acc += c
            if acc >= target:
                return (i + 1) * 4 - 1
        return self.peak

    def _derive(self):
        self.done = True
        p50 = self._quantile(0.50)
        p80 = self._quantile(0.80)
        p95 = self._quantile(0.95)
        p25 = self._quantile(0.25)
        duty = self.nonzero / float(max(1, self.n))
        # 1) 低幅链路（HD Rumble / 模拟器 / 老主机移植）：峰值远低于硬件起转点
        if self.peak < 105 and p95 < 80:
            ceiling = max(48, min(160, int(round(self.peak * 1.15))))
            return GameProfile(
                "hd_rumble", name="自适应低幅震动", source="运行时学习",
                start_input=0, input_ceiling=ceiling,
                deadband=2, min_interval=0.04, learn=True)
        # 2) 持续底噪型（竞速 / 开放世界驾驶）：非零占比高且集中在中低幅
        if duty > 0.60 and p50 < 105:
            return GameProfile(
                "racing", name="自适应底噪抑制", source="运行时学习",
                start_input=max(85, min(140, p80 + 8)), input_ceiling=0,
                deadband=6, min_interval=0.08, learn=True)
        # 3) 脉冲型（射击 / 动作 / 格斗）：占空比低、峰值高
        if duty < 0.35 and self.peak >= 110:
            return GameProfile(
                "shooter", name="自适应脉冲直通", source="运行时学习",
                start_input=max(50, min(90, p25 - 10)), input_ceiling=0,
                deadband=2, min_interval=0.03, learn=True)
        # 4) 其余：均衡，略按分布调整门槛
        return GameProfile(
            "default", name="自适应均衡", source="运行时学习",
            start_input=max(80, min(125, p80)), input_ceiling=0,
            deadband=4, min_interval=0.05, learn=True)


class GameProfileManager(object):
    """前台进程识别、档案切换与自适应学习的统一入口。"""

    def __init__(self, cfg, log_fn=None):
        self.cfg = cfg
        self.log = log_fn or (lambda msg: None)
        self.learned = load_learned()
        self.learner = RumbleLearner()
        self.enabled = True
        self._last_raise = 0.0
        try:
            cp = _read_ini(os.path.join(BASE_DIR, "haptic.ini"))
            if cp and cp.has_section("game_profile"):
                self.enabled = cp.getint("game_profile", "auto", fallback=1) != 0
                self.learner = RumbleLearner(
                    min_samples=max(40, cp.getint("game_profile", "learn_samples", fallback=140)),
                    min_seconds=max(1.0, cp.getfloat("game_profile", "learn_seconds", fallback=2.5)))
                if cp.getint("game_profile", "learn", fallback=1) == 0:
                    self.learner.min_samples = 10 ** 9
        except Exception:
            pass
        self.default_profile = GameProfile(
            "default", name="默认均衡", source="haptic.ini",
            start_input=getattr(cfg, "start_input", 110),
            input_ceiling=getattr(cfg, "input_ceiling", 0),
            deadband=getattr(cfg, "deadband", 6),
            min_interval=getattr(cfg, "min_interval", 0.08),
            left_gain=getattr(cfg, "left_gain", 1.0),
            right_gain=getattr(cfg, "right_gain", 1.0), learn=True)
        self.current_proc = ""
        self.current_profile = self.default_profile
        self.user_rules = self._load_user_rules()

    def _load_user_rules(self):
        out = {}
        cp = _read_ini(os.path.join(BASE_DIR, "haptic.ini"))
        if cp is None or not cp.has_section("game_profiles"):
            return out
        try:
            for proc, raw in cp.items("game_profiles"):
                parts = [x.strip() for x in str(raw).split(",")]
                cat = parts[0] if parts else "default"
                params = {}
                for kv in parts[1:]:
                    if "=" in kv:
                        k, v = kv.split("=", 1)
                        k, v = k.strip(), v.strip()
                        if k in ("start_input", "input_ceiling", "deadband"):
                            params[k] = int(float(v))
                        elif k in ("min_interval", "left_gain", "right_gain"):
                            params[k] = float(v)
                out[proc.lower()] = GameProfile(
                    cat, name=proc, source="用户规则", learn=False, **params)
        except Exception:
            pass
        return out

    def _match(self, proc, path, title):
        # 1. 用户自定义精确规则
        if proc in self.user_rules:
            return self.user_rules[proc]
        # 2. 已学习档案
        if proc in self.learned:
            return self.learned[proc]
        # 3. 内置精确进程规则（含逐游戏校准参数）
        if proc in EXACT_PROFILES:
            return EXACT_PROFILES[proc]
        # 4. 精确到游戏的窗口标题 / 路径匹配
        by_title = _match_title(proc, path, title)
        if by_title is not None:
            return by_title
        # 5. 路径 / 标题 / 进程关键词兜底
        hay = " ".join(x for x in (proc, path, title) if x)
        for kw, cat in KEYWORDS:
            if kw in hay:
                return GameProfile(cat, name="类型识别：" + cat, source="关键词")
        return None

    def apply(self, profile):
        self.current_profile = profile
        self.cfg.start_input = profile.start_input
        self.cfg.input_ceiling = profile.input_ceiling
        self.cfg.deadband = profile.deadband
        self.cfg.min_interval = profile.min_interval
        self.cfg.left_gain = profile.left_gain
        self.cfg.right_gain = profile.right_gain
        self.cfg.active_game = profile.name
        self.cfg.active_category = profile.category
        self.cfg.learn = profile.learn
        self.learner.reset()
        self.learner.proc = self.current_proc if profile.learn else ""
        self.learner.t0 = time.time()
        self.learner.done = not profile.learn
        self.log("[震动档案] " + profile.describe())

    def poll_foreground(self):
        """在守护线程中每 0.25s 调用一次；仅进程切换时更新配置。"""
        if not self.enabled:
            return
        proc, path, title = _foreground_info()
        if not proc or proc == self.current_proc:
            return
        self.current_proc = proc
        profile = self._match(proc, path, title)
        if profile is None:
            profile = GameProfile(
                "default", name="默认均衡", source="默认",
                start_input=self.default_profile.start_input,
                input_ceiling=self.default_profile.input_ceiling,
                deadband=self.default_profile.deadband,
                min_interval=self.default_profile.min_interval, learn=True)
        cur = self.current_profile
        if (cur.category == profile.category
                and cur.start_input == profile.start_input
                and cur.input_ceiling == profile.input_ceiling
                and cur.deadband == profile.deadband
                and cur.min_interval == profile.min_interval
                and cur.left_gain == profile.left_gain
                and cur.right_gain == profile.right_gain
                and cur.source == profile.source):
            # 参数未变化（如进程在多个默认档案间切换）：只重置学习采样，不刷日志
            self.current_profile.name = profile.name
            self.cfg.active_game = profile.name
            if profile.learn:
                self.learner.reset()
                self.learner.proc = proc
                self.learner.t0 = time.time()
                self.learner.done = False
            return
        self.apply(profile)

    def observe(self, large, small):
        """采样当前游戏震动强度；学习完成后自动应用并持久化。"""
        if not self.enabled or not self.current_proc:
            return
        prof = self.current_profile
        if prof.learn:
            profile = self.learner.observe(self.current_proc, large, small)
            if profile is None:
                return
            learned = GameProfile(
                profile.category, name="%s (%s)" % (prof.name, self.current_proc),
                source="运行时学习", start_input=profile.start_input,
                input_ceiling=profile.input_ceiling, deadband=profile.deadband,
                min_interval=profile.min_interval, learn=False)
            self.learned[self.current_proc] = learned
            save_learned(self.current_proc, learned)
            self.apply(learned)
            return
        # 已定型的低幅档案：若后续出现更强峰值，缓慢上调归一化上限，保留层次感
        if prof.input_ceiling > 0:
            v = max(int(large), int(small))
            if v >= prof.input_ceiling * 0.95 and v < 200:
                now = time.time()
                if now - getattr(self, "_last_raise", 0.0) < 5.0:
                    return
                new_ceil = min(160, max(prof.input_ceiling, int(round(v * 1.15))))
                if new_ceil > prof.input_ceiling + 4:
                    self._last_raise = now
                    updated = GameProfile(
                        prof.category, name=prof.name, source="运行时学习",
                        start_input=prof.start_input, input_ceiling=new_ceil,
                        deadband=prof.deadband, min_interval=prof.min_interval,
                        learn=False)
                    self.learned[self.current_proc] = updated
                    save_learned(self.current_proc, updated)
                    self.apply(updated)


_MANAGER = None


def init(cfg, log_fn=None):
    """由桥接启动时调用一次；返回管理器。"""
    global _MANAGER
    try:
        _MANAGER = GameProfileManager(cfg, log_fn)
    except Exception:
        _MANAGER = None
    return _MANAGER


def poll():
    if _MANAGER is not None:
        try:
            _MANAGER.poll_foreground()
        except Exception:
            pass


def observe(large, small):
    if _MANAGER is not None:
        try:
            _MANAGER.observe(large, small)
        except Exception:
            pass


def current_profile():
    return _MANAGER.current_profile if _MANAGER is not None else None
