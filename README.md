# BLE Gamepad Bridge

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-blue.svg)](README.md)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](requirements.txt)

将蓝牙 BLE 游戏手柄（HID / DirectInput）实时桥接为虚拟 **Xbox 360 手柄（XInput）**，并把游戏的震动指令回传给物理手柄马达。支持按键、摇杆、扳机、十字键、双通道震动，以及可选的系统音频低频触觉补充。

默认针对 **京东京造 JZ-V3N（VID `0x20BC` / PID `0x505E`）** 做了完整适配；其他标准 HID 手柄可通过设备档案与自动描述符解析接入。

---

## 目录

- [特性](#特性)
- [支持的设备](#支持的设备)
- [快速开始](#快速开始)
- [使用方法](#使用方法)
- [配置](#配置)
- [接入新手柄](#接入新手柄)
- [项目结构](#项目结构)
- [常见问题](#常见问题)
- [代码来源与致谢](#代码来源与致谢)
- [法律声明](#法律声明)
- [许可证](#许可证)

---

## 特性

- **低延迟输入转发**：HID 报告带超时阻塞读取，按键变化即时写入虚拟手柄；托盘状态只在变化时更新。
- **完整按键映射**：A/B/X/Y、LB/RB、Back/Start、L3/R3、十字键、双摇杆、左右扳机。
- **双通道震动**：主握把与辅助握把独立驱动；针对 ERM 马达的低起转门槛、最短脉冲、瞬态收尾与强度曲线做了适配。
- **可选音频触觉**：回环采集系统声音，仅对 45–110 Hz 的低频冲击给出短脉冲补充，持续背景音不会触发。
- **休眠与重连管理**：后台监测真实 BLE 链路状态；手柄休眠时静默等待，按任意键唤醒后自动接回。
- **安全停震**：连接就绪、退出程序及长时间无震动指令时显式写零帧，避免马达持续转动。
- **通用设备档案**：标准 HID 报告描述符自动解析；通过 `devices.ini` 可配置 HID 输出/特征报告或私有 GATT 震动帧。
- **系统托盘**：右下角托盘图标显示连接状态，右键可退出或打开日志；单实例保护防止重复启动。

---

## 支持的设备

| 类别 | 典型设备 | 说明 |
| --- | --- | --- |
| **JZ-V3N 专用档案** | 京东京造 JZ-V3N（`20BC:505E`） | 完整输入解析、私有 GATT `7310/7312` 双通道震动、触觉曲线与音频触觉，开箱即用 |
| **私有 GATT 族** | 同 `0x20BC` 系列及其他使用私有 GATT 写特征传震动的 BLE 手柄 | 用 `probe_device.py --gatt` 扫描服务/特征后，在 `devices.ini` 填入 UUID 与帧模板 |
| **标准 HID 手柄** | DualShock 4 蓝牙、部分 8BitDo / GameSir / 北通 / 飞智 DirectInput 蓝牙模式、公模 BLE 手柄 | 输入由 HID 报告描述符自动解析；震动按档案帧模板经 HID 输出/特征报告下发 |
| **系统原生 XInput** | Xbox One S / Series X\|S 蓝牙、DualSense 蓝牙、Xbox 360 接收器等 | Windows 已原生支持，程序默认自动跳过以避免出现重复虚拟手柄；可用 `--profile` 强制接管 |

> 内置参考档案：`jz_v3n`、`xbox_one_bt`、`ds4_bt`、`ds5_bt`、`switch_pro`、`generic_hid`。

---

## 快速开始

### 环境要求

- Windows 10 / 11（x64），蓝牙支持 BLE
- Python 3.10+（安装时勾选 **Add python.exe to PATH**）
- [ViGEmBus 1.22.0](https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0) 内核驱动（由 Nefarius Software Solutions 提供，需用户自行从官方发布页下载安装；本仓库不捆绑该驱动）

### 安装

```bat
:: 1. 以管理员身份运行，安装 Python 依赖并检查 ViGEmBus
install.bat

:: 2. 若无 ViGEmBus，按提示从官方发布页下载安装并重启电脑
```

或手动安装依赖：

```bash
pip install -r requirements.txt
```

### 启动与退出

- **启动**：双击 `启动桥接.vbs`（无窗口后台运行，右下角出现托盘图标）；也可直接运行 `python jz_bridge.py`
- **连接**：按一下手柄任意按键唤醒蓝牙，程序自动发现并开始桥接
- **在游戏中**：手柄显示为 `Xbox 360 Controller`
- **退出**：右键托盘图标 →「退出」，或双击 `停止桥接.vbs`（会先写零帧停震再退出）

> 请勿在马达震动时强制结束 `pythonw.exe` 进程；手柄固件不会自动停震，强杀可能导致持续震动。若已发生，重启桥接即可自动清零。

---

## 使用方法

### 命令行参数

```bash
python jz_bridge.py                     # 启动桥接（托盘显示）
python jz_bridge.py --no-vibration      # 关闭震动转发
python jz_bridge.py --no-audio-haptic   # 关闭系统音频触觉，仅保留游戏震动
python jz_bridge.py --no-xbox           # 校准模式：只打印原始 HID 报告
python jz_bridge.py --rumble-test       # 连接后震动 0.5 秒自检
python jz_bridge.py --no-tray           # 不显示托盘图标
python jz_bridge.py --log bridge.log    # 指定日志文件
python jz_bridge.py --list-profiles     # 列出内置与自定义设备档案
python jz_bridge.py --list-devices      # 列出本机 HID 手柄与匹配档案
python jz_bridge.py --profile NAME      # 强制使用指定设备档案
python jz_bridge.py --probe 20BC:505E   # 探测指定手柄的 HID 描述符
```

### 辅助脚本

```bat
run.bat          :: 前台窗口启动（便于查看输出）
calibrate.bat    :: 校准模式，按手柄按键观察原始报告
probe_device.py  :: --list / --dump VID:PID / --gatt <地址后12位>
```

---

## 配置

### `haptic.ini` — JZ-V3N 触觉参数

修改后重启桥接生效；参数超出范围会自动夹取，格式错误则忽略该项。

| 段 | 键 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `[game]` | `gain` | `1.0` | 全局震动强度增益（0.4–2.5） |
| `[game]` | `floor` | `0.02` | 起震门槛（0.005–0.6），低于该比例不震 |
| `[game]` | `min_pulse` | `0.24` | 单次最短脉冲秒数（0.16–0.6） |
| `[game]` | `shape` | `1` | 瞬态整形开关；`1` 在强度衰减后及时收尾 |
| `[game]` | `decay_cut` | `0.55` | 衰减截止比例（0.3–0.9） |
| `[game]` | `small_tone` | `0` | 小马达质感分频开关（默认与主通道同曲线） |
| `[game]` | `right` | `1` | 右握把辅助马达开关 |
| `[game]` | `right_gain` | `1.25` | 右握把强度增益（0.4–2.5） |
| `[audio]` | `enable` | `1` | 音频触觉开关（也可用 `--no-audio-haptic` 关闭） |
| `[audio]` | `gain` | `1.0` | 音频触觉强度增益（0.4–2.5） |

调试环境变量：`JZ_HAPTIC_DEBUG=1`、`JZ_AUDIO_DEBUG=1` 可在日志中输出震动与音频包络；`JZ_AUDIO_HAPTIC=0` 可关闭音频触觉。

### `devices.ini` — 设备档案

每个 `[档案名]` 段描述一个型号，常用键：

```ini
[my_controller]
vid = 20BC
pid = 1234
priority = 110
input = hid                 ; jz_v3n | hid
rumble = hid                ; gatt | hid | none
hid_rumble_mode = output    ; output | feature
frame = 03 0F 00 00 {l:02X} {r:02X} FF 00 EB
crc_bt = 0                  ; 1 = 蓝牙报告末尾 4 字节 CRC32（DS4/DS5）
seq_off = -1                ; 序号字节下标，-1 表示无序号
erm_curve = 0               ; 1 = 套用 JZ-V3N 的 ERM 触觉曲线
audio_haptic = 0            ; 1 = 启用系统音频触觉
gain = 1.0
native_skip = 0             ; 1 = 跳过（Windows 原生 XInput）
```

震动帧模板占位符：`{l:02X}` 低频/大马达、`{r:02X}` 高频/小马达、`{seq:02X}` 递增序号。私有 GATT 设备另需 `gatt_svc` 与 `gatt_chr`。

---

## 接入新手柄

1. `python probe_device.py --list` 找到手柄的 `VID:PID` 与产品名。
2. `python probe_device.py --dump VID:PID`，按键观察 RAW 数据与自动解析结果；若为私有 GATT 设备，再用 `python probe_device.py --gatt <序列号后12位>` 扫描服务与写特征。
3. 在 `devices.ini` 增加对应档案，填入实测帧模板与参数，重启桥接。也可用 `--profile 档案名` 强制指定。

> 非 JZ-V3N 档案默认不套用 JZ-V3N 的 ERM 起转曲线与音频触觉层，仅做去抖、限流与退出清零；可按需要在档案中开启 `erm_curve=1` / `audio_haptic=1`。

---

## 项目结构

```text
.
├── jz_bridge.py          # 核心桥接、连接管理、触觉曲线、托盘图标
├── device_profiles.py    # 设备档案、HID 描述符解析、通用震动帧构造与通道
├── jz_audio_haptic.py    # 系统音频低频冲击触觉层
├── probe_device.py       # 新设备探测工具
├── haptic.ini            # JZ-V3N 触觉参数
├── devices.ini           # 设备档案配置
├── jz_pad.ico            # 托盘图标（由 Pillow 绘制）
├── install.bat           # 依赖安装与环境检查
├── run.bat / calibrate.bat
├── 启动桥接.vbs / 停止桥接.vbs
├── requirements.txt
├── LICENSE               # MIT
└── THIRD_PARTY_NOTICES.md
```

---

## 常见问题

**Q：提示「请按一下手柄任意按键唤醒」？**
A：BLE 手柄空闲会休眠。按任意键唤醒即可，程序会自动接回。

**Q：游戏里按键错乱或无反应？**
A：运行 `calibrate.bat` 查看原始报告，确认固件报告格式；不同固件批次可能需要在 `jz_bridge.py` 的 `parse_report()` 中调整位偏移。

**Q：震动没有反应？**
A：查看日志是否出现「私有 GATT 通道就绪」；若未出现，确认手柄已唤醒并等待自动重连。可用 `--rumble-test` 自检。

**Q：停止程序后手柄仍在震动？**
A：请使用托盘退出或 `停止桥接.vbs`（优雅退出会先写零帧）。若已被强制结束，重新启动桥接即可自动清零。

**Q：边充电边玩时按键偶尔延迟？**
A：部分手柄在连接 USB 充电线时 BLE 链路调度会变慢，拔线后通常恢复；这与桥接内部转发无关。

**Q：WinRT / BLE 相关报错？**
A：请确认已安装 `requirements.txt` 中的 `winrt-*` 包，且系统蓝牙支持 BLE。

---

## 代码来源与致谢

### 本项目代码

`jz_bridge.py`、`device_profiles.py`、`jz_audio_haptic.py`、`probe_device.py`、`haptic.ini`、`devices.ini`、批处理/VBS 脚本及 `jz_pad.ico` 均为本项目**独立编写的原创代码**，**未复制任何第三方项目的源代码**。

### 使用的开源依赖库

本项目通过 `pip` 安装以下开源库，仓库内**不捆绑**任何第三方二进制文件或源码副本：

| 组件 | 用途 | 许可证 | 上游项目 |
| --- | --- | --- | --- |
| [vgamepad](https://github.com/yannbouteiller/vgamepad) | 通过 ViGEmClient 创建虚拟 Xbox 360 手柄 | MIT | yannbouteiller/vgamepad |
| [hidapi (Python 绑定)](https://github.com/trezor/cython-hidapi) | HID 设备枚举与报告读写 | BSD-3-Clause / GPLv3（上游三选一） | trezor/cython-hidapi、libusb/hidapi |
| [pystray](https://github.com/moses-palmer/pystray) | 系统托盘图标与菜单 | LGPLv3 | moses-palmer/pystray |
| [Pillow](https://github.com/python-pillow/Pillow) | 托盘图标绘制 | MIT-CMU | python-pillow/Pillow |
| [SoundCard](https://github.com/bastibe/SoundCard) | 系统音频回环采集 | BSD-3-Clause | bastibe/SoundCard |
| [NumPy](https://github.com/numpy/numpy) | 音频频段分析 | BSD-3-Clause | numpy/numpy |
| [winrt-*](https://github.com/pybricks/pywinrt) | Windows BLE / GATT 链路监测与写入 | MIT | Microsoft Corporation、David Lechner（pywinrt） |

外部驱动：**ViGEmBus** 由 [Nefarius Software Solutions e.U.](https://github.com/nefarius/ViGEmBus) 开发（BSD-3-Clause / MIT，视版本而定），需由用户自行从官方发布页安装，本项目不分发其安装包或驱动文件。

### 参考的公开协议资料

以下公开项目/文档仅用于了解 HID 报告与手柄协议字段定义，**未复制其源代码**：

- [SDL](https://github.com/libsdl-org/SDL)（`src/hidapi/` 下的 Xbox One / PS4 / PS5 / Switch hidapi 驱动文档与协议说明）
- [Chromium device/gamepad](https://chromium.googlesource.com/chromium/src/+/main/device/gamepad/)
- [OpenDS 协议文档](https://github.com/OpenDS/OpenDS)
- [Linux hid-nintendo 驱动文档](https://www.kernel.org/)

此外，音频触觉的信号处理思路参考了公开的音频触觉设计资料（低频带通、自适应噪声门限、冲击检测等通用 DSP 方法），实现为本项目原创代码。

完整第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

## 法律声明

- 本项目为**独立开发的兼容性工具**，与京东、京造、小米、索尼、微软、Nefarius 等任何厂商或商标持有人**无隶属、赞助或官方授权关系**。文中提及的产品名称与商标仅用于说明兼容性，其权利归各自所有人所有。
- 本项目不包含任何厂商专有代码、固件、安装包或受版权保护的资源文件；用户需自行合法获取并安装 ViGEmBus 驱动。
- 使用者应遵守所在地区的法律、设备保修条款及相应软件许可协议。本项目按「原样」提供，不提供任何明示或默示担保；因使用或修改本项目造成的任何损失，作者不承担责任。
- 本节不构成法律意见；如需商业分发或合规审查，请自行咨询专业法律人士。

---

## 许可证

本项目代码采用 [MIT License](LICENSE) 开源。第三方依赖与驱动分别适用各自许可证，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
