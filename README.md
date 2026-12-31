# BLE Gamepad Bridge

Windows 蓝牙手柄桥接工具：把京东京造 JZ-V3N（`20BC:505E`）等 BLE HID 手柄映射为虚拟 **Xbox 360（XInput）** 或 **PS4（DualShock 4）** 手柄，支持按键、双摇杆、线性扳机、震动反馈与托盘模式切换；支持按游戏自动适配震动参数，也支持通过设备档案与 HID 描述符自动解析适配其他 HID 手柄。

## 功能

- 虚拟 Xbox 360 / DualShock 4 切换：右下角托盘图标右键 →「模拟模式」，即时生效。
- 按键、十字键、双摇杆、线性扳机（0~255 模拟量）实时转发；左右摇杆逐轴线性死区重映射。
- 震动：XInput `large` / `small` 一对一线性映射到左右握把马达，边沿立即下发、仅在变化时写帧。
- 游戏震动档案：自动识别前台游戏并匹配震动参数，未收录游戏可运行时学习并保存；可在 `haptic.ini` 中关闭或自定义规则。
- 连接管理：直接复用震动通道的 BLE 链路状态判断，休眠静默等待、唤醒自动接回；输入线程不执行 WinRT 调用。
- 安全停震：连接清零、停震确认帧、紧急停震文件 `zero.flag`、看门狗超时停震。
- 单实例保护、托盘状态显示与日志（`jz_bridge.log`）。
- 通用设备档案（`devices.ini` + `device_profiles.py`）与探测工具 `probe_device.py`。

## 环境要求

- Windows 10 / 11，蓝牙适配器（支持 BLE）
- [ViGEmBus](https://github.com/ViGEm/ViGEmBus) 驱动
- Python 3.10+，依赖见 `requirements.txt`（`hidapi`、`vgamepad`、`pywinrt` 相关包、`pystray`、`Pillow`）

```bash
pip install -r requirements.txt
```

## 使用

1. 双击 `启动桥接.vbs`（或运行 `python jz_bridge.py`），右下角出现托盘图标。
2. 按手柄任意键唤醒蓝牙，桥接自动发现并连接。
3. 游戏里识别为 Xbox 360 Controller；右键托盘图标可切换 Xbox 360 / PS4 模式、查看日志或退出。
4. 托盘右键「退出」或双击 `停止桥接.vbs` 优雅停止（先停震再退出）。

```bash
python jz_bridge.py                    # 默认 Xbox 360 模式
python jz_bridge.py --ds4              # DualShock 4 模式
python jz_bridge.py --no-vibration     # 关闭震动转发
python jz_bridge.py --imu              # DS4 + 软件模拟体感
python jz_bridge.py --profile <name>   # 指定设备档案
python probe_device.py --list          # 探测手柄与 HID 描述符
python calibrate.bat                   # 查看原始 HID 报告
```

## 协议摘要（JZ-V3N）

HID 输入报告 ID 3（11 字节，BLE）：

```
[0] 0x03  [1] 保留  [2] 十字键(0~7 方向, 15=松开)
[3] 按钮组1: bit0=A bit1=B bit3=X bit4=Y bit6=LB bit7=RB
[4] 按钮组2: bit2=Back bit3=Start bit5=L3 bit6=R3
[5] 左摇杆X [6] 左摇杆Y [7] 右摇杆X [8] 右摇杆Y   (int8, 中心 0, Y 向下为正)
[9] 左扳机  [10] 右扳机                          (0~255)
```

输入报告 ID 1（2 字节）的 `b[1]&0x01` 为 Play / Guide 键，由 `Col01Monitor` 接管。

震动走厂商私有 GATT 服务 `7310` 的写特征 `7312`，6 字节帧：

```
[0x02, 0x08, 左马达 0~255, 右马达 0~255, 0x00, 0x00]
```

字节 2 驱动左握把（4 偏心块，强而快），字节 3 驱动右握把（2 偏心块，弱而沉）；驱动字节低于 `0x70` 时马达不转。固件不会自动停震，需显式写零帧停止。

## 参数配置（`haptic.ini`）

```ini
[rumble]
gain = 1.0            # 全局震动增益
left_gain = 1.0       # 左握把增益
right_gain = 1.0      # 右握把增益
start_input = 110     # 起震门槛（0~255），低于该值静默
deadband = 6          # 驱动字节变化死区
min_interval = 0.08   # 非边沿最小写入间隔（秒）

[game_profile]
auto = 1              # 游戏自动识别与震动档案（0=全程使用上方固定参数）
learn = 1             # 未知游戏运行时自适应学习，结果写入 game_rumble.ini

[game_profiles]
# 自定义精确进程规则（可选，优先级最高），格式：
#   进程名.exe = 类型, start_input=110, deadband=6, min_interval=0.08

[input]
stick_deadzone = 0.07          # 左摇杆逐轴死区
stick_gamma = 1.0              # 左摇杆响应指数（1.0 严格线性）
stick_smooth = 0.0             # 左摇杆低通时间常数（秒）
right_stick_deadzone = 0.063   # 右摇杆逐轴死区
right_stick_gamma = 1.0        # 右摇杆响应指数
right_stick_smooth = 0.02      # 右摇杆低通时间常数（秒）
trigger_min = 0                # 扳机零点校准
trigger_max = 255              # 扳机满程校准
trigger_deadzone = 4           # 扳机底端死区
```

## 常见问题

**Q: 手柄没反应？**
A: 按任意键唤醒蓝牙；确认 ViGEmBus 服务运行；检查 `jz_bridge.log`。

**Q: 按一下手柄要等一会儿才有反应 / 偶尔卡顿？**
A: 多数是 BLE 空口干扰或适配器问题：避免边充边玩、让蓝牙适配器远离 USB 3.0 设备 / 2.4GHz WiFi / 其他蓝牙音频设备、缩短距离。日志中的 `[诊断] HID 30s: n=.. max=..ms >50ms=..` 可区分桥接转发与链路延迟（桥接收到报告后 <1ms 转发）。

**Q: 手柄一直震个不停？**
A: 固件不会自动停震，需显式写零帧。本程序在连接与停震时会补发确认零帧；若需紧急停震，在程序目录新建空文件 `zero.flag` 即可立即连发零帧（不退出程序）。若日志中无 `[震动] 下发` 而手柄仍在震，说明是固件残留，重启手柄即可消除。

**Q: 如何为特定游戏调整震动？**
A: 在 `haptic.ini` 的 `[game_profiles]` 中按进程名添加规则即可（优先级最高）；若不需要自动适配，设 `[game_profile] auto = 0`。删除 `game_rumble.ini` 可重置已学习档案。

**Q: 如何退出？**
A: 右键托盘图标 →「退出」，或双击 `停止桥接.vbs`。

## 文件清单

| 文件 | 作用 |
|------|------|
| `jz_bridge.py` | 核心桥接程序（HID 输入、GATT 震动、托盘、模式切换） |
| `jz_rumble.py` | 震动映射内核（线性直通、写入去抖、起震门槛） |
| `jz_game_profiles.py` / `jz_game_library.py` | 游戏震动档案识别、匹配与运行时学习 |
| `jz_imu.py` | DS4 模拟体感模块 |
| `device_profiles.py` / `devices.ini` | 通用设备档案与 HID 描述符解析 |
| `probe_device.py` | 新设备探测工具 |
| `haptic.ini` | 震动与输入参数配置 |
| `启动桥接.vbs` / `停止桥接.vbs` | 一键启动 / 优雅停止 |
| `run.bat` / `calibrate.bat` / `install.bat` | 调试、校准与依赖安装脚本 |
| `THIRD_PARTY_NOTICES.md` | 第三方组件声明 |
| `LICENSE` | MIT 许可证 |
