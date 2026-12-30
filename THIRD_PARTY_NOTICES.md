# Third-Party Notices / 第三方声明

本项目自身代码采用 [MIT License](LICENSE)。本声明列出项目依赖、外部组件与参考资料，以及各自的许可与来源。**本项目的 MIT 许可不替代以下组件各自的许可条款。**

## 1. 原创性说明

以下文件为本项目独立编写的原创代码/配置/文档，**未复制第三方项目源码**：

- `jz_bridge.py`、`device_profiles.py`、`jz_audio_haptic.py`、`probe_device.py`
- `haptic.ini`、`devices.ini`、`requirements.txt`
- `install.bat`、`run.bat`、`calibrate.bat`、`启动桥接.vbs`、`停止桥接.vbs`
- 托盘图标由 `jz_bridge.py` 使用 Pillow 运行时绘制，未使用外部图标素材

## 2. Python 依赖（通过 pip 安装，仓库不捆绑）

| 组件 | 版本（参考） | 许可证 | 用途 | 来源 |
| --- | --- | --- | --- | --- |
| vgamepad | 0.2.0+ | MIT | 虚拟 Xbox 360 手柄（ViGEmClient 封装） | https://github.com/yannbouteiller/vgamepad |
| hidapi | 0.16.0 | BSD-3-Clause / GPLv3 / HIDAPI 原许可（上游三选一） | HID 枚举与报告读写 | https://github.com/trezor/cython-hidapi ; https://github.com/libusb/hidapi |
| pystray | 0.19.5 | LGPLv3 | 系统托盘图标与菜单 | https://github.com/moses-palmer/pystray |
| Pillow | 13.0.0 | MIT-CMU | 托盘图标绘制 | https://github.com/python-pillow/Pillow |
| SoundCard | 0.4.6 | BSD-3-Clause | 系统音频回环采集 | https://github.com/bastibe/SoundCard |
| NumPy | 2.6.0 | BSD-3-Clause | 音频频段分析 | https://github.com/numpy/numpy |
| winrt-runtime / winrt-Windows.Devices.Bluetooth / winrt-Windows.Devices.Bluetooth.GenericAttributeProfile / winrt-Windows.Devices.Bluetooth.Advertisement / winrt-Windows.Foundation / winrt-Windows.Foundation.Collections / winrt-Windows.Storage.Streams | 4.x | MIT | Windows BLE 链路状态监测与 GATT 写入 | https://github.com/pybricks/pywinrt （Microsoft Corporation、David Lechner） |

关于 LGPLv3 依赖 `pystray`：本项目仅声明依赖并由用户通过 pip 安装，**不在仓库中分发该库副本**；程序只使用 `Icon`、`Menu`、`MenuItem` 三个公开接口，未修改该库，用户可自行安装任意兼容版本替换。

关于 `hidapi`：PyPI 的 `hidapi` 包源自 cython-hidapi，提供多种许可选择；项目仅通过 pip 安装使用，不随仓库再分发其二进制。

## 3. 外部内核驱动（未随项目分发）

- **ViGEmBus**：Nefarius Software Solutions e.U.，BSD-3-Clause / MIT（不同版本许可见上游仓库）。
  用户需自行从官方发布页下载安装：https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0
  本仓库不含 ViGEmBus 的 `.exe`、`.msi`、`.sys` 或任何提取文件。

## 4. 参考的公开协议资料（仅参考规范，未复制源码）

- SDL：`src/hidapi/` 中 Xbox One / DualShock 4 / DualSense / Switch 手柄的 HID 协议说明（https://github.com/libsdl-org/SDL），LGPLv2.1
- Chromium `device/gamepad`（https://chromium.googlesource.com/chromium/src/+/main/device/gamepad/），BSD-3-Clause
- OpenDS 协议文档（https://github.com/OpenDS/OpenDS）
- Linux `hid-nintendo` 驱动文档（https://www.kernel.org/），GPLv2
- 通用音频触觉 DSP 方法（低频带通、自适应噪声门限、冲击检测等），参考公开技术资料后独立实现

上述资料仅用于了解公开协议字段、帧结构与通用信号处理方法；本项目没有复制其源代码，也不受其 copyleft 条款约束（因未包含其代码）。

## 5. 商标与免责声明

京东、京造、小米、索尼、微软、Nefarius 及相关产品名称均为各自商标持有人所有。本项目为非官方兼容工具，与上述任何主体无隶属、赞助或授权关系。

本项目按「原样」提供，无明示或默示担保。此声明不构成法律意见。
