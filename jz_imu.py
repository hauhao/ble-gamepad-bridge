"""重力/姿态输入（IMU）支持与逆向诊断。

背景（北通 2S / 阿修罗2 贴牌方向取证）：
- 北通阿修罗2 双模（BTP-A1T2S）等型号官方标称「六轴体感、原生支持 NS 体感」，
  北通官方手柄助手也提供「体感映射到摇杆」，说明同族硬件含 IMU。
- 同方案的 Xiaomi Gamepad 逆向（nmb0725/JD-jzv3n-gamepad）：Feature Report
  31 01 08 开启加速度计，21 字节输入报告 (Report ID 0x04) 的 data[12..17]
  为三轴 int16 小端值；该报告在 Windows 侧属于 Col02 鼠标集合。
- JZ-V3N (20BC:505E) 在 Windows HOGP 蓝牙模式下只暴露 3 个 HID 集合：
  Col01 系统控制、Col02 鼠标（mouhid.sys 独占，CreateFileW err=5）、
  Col03 11 字节游戏手柄；未暴露 Sensor 集合或 21 字节 IMU 报告。
- 私有 GATT 0x7310 完整特征：7311(READ|NOTIFY,20B)、7312(WRITE,震动)、
  7313(READ|NOTIFY)。订阅通知后 12BAT -> 12 42 41 54 01 63（电量 99%）、
  12TIM -> 11 54 49 4D 00；小米的 31 01 08 / 12ACC / 12GYR / 12IMU 均无响应。
- 0x1812 HOGP 服务被 Windows GattReservedServices 策略保留，用户态
  get_characteristics_async 返回 AccessDenied(status=3)。

本模块提供两条路径：
1. Col02IMUReader：真实 IMU 读取器（保留接口；若通过驱动替换/过滤驱动解锁 Col02，
   可直接启用，无需改桥接主逻辑）。
2. SimulatedIMU：把右摇杆倾斜角映射为 DS4 格式的加速度计/陀螺仪读数，
   供支持 DS4 体感的 PC 游戏 / Steam Input 使用（明确为软件模拟，非硬件 IMU）。

诊断入口：probe_col02() / probe_gatt_imu() / full_probe()，对应 --imu-check。

DS4 报告单位：加速度 1g ≈ 8192（±2g 量程），角速度约 16 bit 有符号值。
"""

import hid
import math
import struct
import threading
import time

ACC_1G = 8192.0
GYRO_FULL = 1024.0       # 约 1024 ≈ 100 deg/s（Steam Input 常用标定）

# 小米/JZ-V3N 同族协议常量
ACCEL_ENABLE_REPORT = bytes((0x31, 0x01, 0x08))
ACCEL_DISABLE_REPORT = bytes((0x31, 0x00, 0x00))
ACCEL_INPUT_RID = 0x04
ACCEL_INPUT_MIN = 18


def probe_col02(vid=0x20BC, pid=0x505E, listen_sec=1.0):
    """探测 Col02 能否打开、是否支持加速度计；返回诊断字典（不修改系统）。"""
    info = {"found": False, "openable": False, "feature_ok": False,
            "imu_frames": 0, "sample": None, "note": ""}
    dev = None
    for d in hid.enumerate(vid, pid):
        s = (d.get("path") or b"").decode("utf-8", "ignore").lower()
        if "col02" in s:
            dev = d
            break
    if dev is None:
        info["note"] = "未找到 Col02 集合"
        return info
    info["found"] = True
    h = hid.device()
    try:
        h.open_path(dev["path"])
        info["openable"] = True
    except Exception as e:
        info["note"] = "Col02 无法打开（多被 mouhid.sys 独占）：%r" % (e,)
        return info
    try:
        try:
            r = h.send_feature_report(ACCEL_ENABLE_REPORT)
            info["feature_ok"] = (r >= 0)
        except Exception as e:
            info["note"] = "Feature 31 01 08 失败：%r" % (e,)
        h.set_nonblocking(True)
        t0 = time.time()
        while time.time() - t0 < listen_sec:
            data = h.read(64)
            if not data:
                time.sleep(0.01)
                continue
            if len(data) >= ACCEL_INPUT_MIN and data[0] == ACCEL_INPUT_RID:
                x, y, z = struct.unpack_from("<hhh", data, 12)
                info["imu_frames"] += 1
                if info["sample"] is None:
                    info["sample"] = (x, y, z)
    except Exception as e:
        info["note"] = (info["note"] + "；读取异常：%r" % (e,)).strip("；")
    finally:
        try:
            if info["feature_ok"]:
                h.send_feature_report(ACCEL_DISABLE_REPORT)
        except Exception:
            pass
        h.close()
    if not info["note"] and not info["imu_frames"]:
        info["note"] = "未收到 21 字节加速度计报告（该固件可能未开放 IMU）"
    return info


GATT_SVC = "00007310-0000-1000-8000-00805f9b34fb"


def probe_gatt_imu(addr=0x80E4DA196644, listen_sec=2.0):
    """订阅私有 GATT 7311/7313 通知并试探 IMU 开启命令；需先停掉桥接。"""
    info = {"connected": False, "chars": {}, "notifies": [], "imu_frames": 0, "note": ""}
    try:
        import asyncio
        from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothCacheMode
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattClientCharacteristicConfigurationDescriptorValue, GattSession)
        from winrt.windows.storage.streams import DataReader, DataWriter
    except Exception as e:
        info["note"] = "WinRT GATT 不可用：%r" % (e,)
        return info

    def _bytes(buf):
        b = bytearray(buf.length)
        DataReader.from_buffer(buf).read_bytes(b)
        return bytes(b)

    async def _run():
        d = await BluetoothLEDevice.from_bluetooth_address_async(addr)
        if d is None or int(d.connection_status) != 1:
            info["note"] = "手柄 BLE 未连接（请按任意键唤醒并停掉桥接）"
            return
        info["connected"] = True
        try:
            s = await GattSession.from_device_id_async(d.bluetooth_device_id)
            s.maintain_connection = True
        except Exception:
            pass
        r = await d.get_gatt_services_async(BluetoothCacheMode.UNCACHED)
        svc = next((x for x in r.services if str(x.uuid).startswith(GATT_SVC)), None)
        if svc is None:
            info["note"] = "未发现 7310 私有服务"
            return
        cr = await svc.get_characteristics_async(BluetoothCacheMode.UNCACHED)
        if int(cr.status) != 0:
            info["note"] = "7310 特征枚举被拒（status=%d，通常因桥接正持有连接）" % int(cr.status)
            return
        chars = {}
        for c in cr.characteristics:
            tag = str(c.uuid).split("-")[0][-4:]
            try:
                v = await c.read_value_async(BluetoothCacheMode.UNCACHED)
                val = _bytes(v.value)
            except Exception:
                val = b""
            chars[tag] = {"props": int(c.characteristic_properties), "read": val.hex(" ")}
        info["chars"] = chars

        def on_changed(sender, args):
            data = _bytes(args.characteristic_value)
            tag = str(sender.uuid).split("-")[0][-4:]
            info["notifies"].append("%s:%s" % (tag, data.hex(" ")))
            if len(data) >= 18 and data[0] == ACCEL_INPUT_RID:
                info["imu_frames"] += 1

        for tag in ("7311", "7313"):
            c = next((x for x in cr.characteristics
                      if str(x.uuid).split("-")[0][-4:] == tag), None)
            if c is None or not (int(c.characteristic_properties) & 0x10):  # NOTIFY
                continue
            try:
                c.add_value_changed(on_changed)
                await c.write_client_characteristic_configuration_descriptor_with_result_async(
                    GattClientCharacteristicConfigurationDescriptorValue.NOTIFY)
            except Exception as e:
                info["note"] = ("订阅 %s 失败：%r " % (tag, e)) + info["note"]
        w = next((x for x in cr.characteristics
                  if str(x.uuid).split("-")[0][-4:] == "7312"), None)
        if w is not None:
            for p in (ACCEL_ENABLE_REPORT, b"\x12ACC", b"\x12GYR", b"\x12BAT"):
                try:
                    wr = DataWriter()
                    wr.write_bytes(p)
                    await w.write_value_with_result_async(wr.detach_buffer())
                    await asyncio.sleep(0.15)
                except Exception as e:
                    info["note"] = ("写入 %s 失败：%r " % (p.hex(" "), e)) + info["note"]
        await asyncio.sleep(listen_sec)
        for tag in ("7311", "7313"):
            c = next((x for x in cr.characteristics
                      if str(x.uuid).split("-")[0][-4:] == tag), None)
            if c is not None:
                try:
                    await c.write_client_characteristic_configuration_descriptor_with_result_async(
                        GattClientCharacteristicConfigurationDescriptorValue.NONE)
                except Exception:
                    pass

    try:
        asyncio.run(_run())
    except Exception as e:
        info["note"] = (info["note"] + "；GATT 探测异常：%r" % (e,)).strip("；")
    return info


def full_probe(vid=0x20BC, pid=0x505E, addr=0x80E4DA196644):
    """完整 IMU 取证：HID 集合 + Col02 + 私有 GATT 通知，返回结构化结果。"""
    import hid as _hid
    cols = []
    for d in _hid.enumerate(vid, pid):
        p = (d.get("path") or b"").decode("utf-8", "ignore")
        tag = ("Col01" if "col01" in p.lower() else
               "Col02" if "col02" in p.lower() else
               "Col03" if "col03" in p.lower() else "?")
        cols.append({"col": tag, "usage_page": d.get("usage_page"),
                     "usage": d.get("usage"), "in": d.get("input_report_length"),
                     "out": d.get("output_report_length"),
                     "feat": d.get("feature_report_length")})
    return {"hid_collections": cols,
            "col02": probe_col02(vid, pid),
            "gatt": probe_gatt_imu(addr)}


class Col02IMUReader(threading.Thread):
    """真实加速度计读取线程（Col02 可打开时使用）。"""

    def __init__(self, vid=0x20BC, pid=0x505E, log_fn=None):
        super().__init__(daemon=True)
        self.vid, self.pid = vid, pid
        self.log = log_fn or (lambda *_: None)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._accel = (0.0, 0.0, ACC_1G)
        self._gyro = (0.0, 0.0, 0.0)
        self._prev = None
        self._prev_t = 0.0
        self.enabled = False

    def stop(self):
        self._stop.set()

    def get(self):
        with self._lock:
            return self._accel, self._gyro

    def run(self):
        h = hid.device()
        try:
            dev = next((d for d in hid.enumerate(self.vid, self.pid)
                        if "col02" in (d.get("path") or b"").decode("utf-8", "ignore").lower()), None)
            if dev is None:
                self.log("[IMU] 未找到 Col02 集合")
                return
            h.open_path(dev["path"])
            h.set_nonblocking(True)
            try:
                h.send_feature_report(ACCEL_ENABLE_REPORT)
            except Exception as e:
                self.log("[IMU] 开启加速度计失败：%r" % (e,))
            self.enabled = True
            self.log("[IMU] Col02 加速度计已开启")
            while not self._stop.is_set():
                data = h.read(64)
                if not data:
                    time.sleep(0.01)
                    continue
                if len(data) < ACCEL_INPUT_MIN or data[0] != ACCEL_INPUT_RID:
                    continue
                x, y, z = struct.unpack_from("<hhh", data, 12)
                now = time.time()
                # 常见 DS4 加速度标定：原始值约 1g=8192，量纲一致直接送入
                ax, ay, az = float(x), float(y), float(z)
                gx = gy = gz = 0.0
                if self._prev is not None and now > self._prev_t:
                    dt = now - self._prev_t
                    gx = max(-32768, min(32767, (ax - self._prev[0]) / dt / 8192.0 * GYRO_FULL))
                    gy = max(-32768, min(32767, (ay - self._prev[1]) / dt / 8192.0 * GYRO_FULL))
                    gz = max(-32768, min(32767, (az - self._prev[2]) / dt / 8192.0 * GYRO_FULL))
                self._prev, self._prev_t = (ax, ay, az), now
                with self._lock:
                    self._accel = (ax, ay, az)
                    self._gyro = (gx, gy, gz)
        except Exception as e:
            self.log("[IMU] Col02 读取失败：%r" % (e,))
        finally:
            try:
                h.send_feature_report(ACCEL_DISABLE_REPORT)
            except Exception:
                pass
            try:
                h.close()
            except Exception:
                pass
            self.enabled = False


class SimulatedIMU:
    """用右摇杆倾斜模拟 DS4 重力/姿态输出（软件模拟，非硬件传感器）。

    右摇杆 X/Y 对应横滚/俯仰角（默认最大 ±30°）；左摇杆 X/Y 可叠加偏航/俯仰角速度，
    便于 Steam Input 的体感瞄准。所有轴做一阶低通平滑，避免跳变。
    """

    def __init__(self, sensitivity=0.5, smooth=0.35, gyro_gain=1.0):
        self.sensitivity = max(0.05, min(1.5, float(sensitivity)))
        self.smooth = max(0.05, min(1.0, float(smooth)))
        self.gyro_gain = max(0.0, min(3.0, float(gyro_gain)))
        self._accel = (0.0, 0.0, ACC_1G)
        self._gyro = (0.0, 0.0, 0.0)
        self._last_t = time.time()

    def update(self, axes, buttons=None):
        """axes=(lx,ly,rx,ry) 为 [-1,1] 浮点；返回 (accel, gyro) 三元组。"""
        lx, ly, rx, ry = axes
        now = time.time()
        dt = max(0.004, min(0.25, now - self._last_t))
        self._last_t = now
        max_angle = math.radians(30.0 * self.sensitivity * 2.0)   # sensitivity=0.5 -> ±30°
        roll = max(-1.0, min(1.0, rx)) * max_angle
        pitch = -max(-1.0, min(1.0, ry)) * max_angle
        tx = ACC_1G * math.sin(roll)
        ty = ACC_1G * math.sin(pitch)
        tz = ACC_1G * math.cos(min(math.pi / 2.0, math.hypot(roll, pitch)))
        a = self.smooth
        self._accel = tuple(self._accel[i] * (1 - a) + t * a
                            for i, t in enumerate((tx, ty, tz)))
        # 倾角变化率近似角速度；左摇杆 X 提供额外偏航角速度（体感瞄准）
        gx = (tx - self._accel[0]) / dt / ACC_1G * GYRO_FULL * 0.5
        gy = (ty - self._accel[1]) / dt / ACC_1G * GYRO_FULL * 0.5
        gz = lx * GYRO_FULL * 0.6 * self.gyro_gain
        g = self.smooth
        self._gyro = tuple(self._gyro[i] * (1 - g) + v * g
                           for i, v in enumerate((gx, gy, gz)))
        return (tuple(int(max(-32768, min(32767, v))) for v in self._accel),
                tuple(int(max(-32768, min(32767, v))) for v in self._gyro))
