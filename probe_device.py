# -*- coding: utf-8 -*-
"""新手柄探测工具：帮用户把任意 HID 游戏手柄加入 devices.ini。

用法：
    python probe_device.py --list                 # 列出本机 HID 手柄及匹配的档案
    python probe_device.py --dump 20BC:505E       # 打印 HID 描述符、解析出的布局、实时报告
    python probe_device.py --gatt 80E4DA196644    # 扫描 BLE 私有 GATT 服务/特征
    python probe_device.py --dump 20BC:505E --gatt 80E4DA196644 --out 新手柄.ini
"""

import argparse
import os
import sys
import time

try:
    import hid
except ImportError:
    print("[错误] 缺少 hidapi，请先运行 install.bat")
    sys.exit(1)

import device_profiles as dp


def _path(d):
    p = d.get("path", b"")
    return p.decode("utf-8", "ignore") if isinstance(p, bytes) else str(p)


def _serial(d):
    return str(d.get("serial_number") or "")


def list_devices(profiles):
    devs = [d for d in hid.enumerate()
            if d.get("usage_page") in (0x0001, None) and d.get("usage") in (0x04, 0x05)]
    if not devs:
        print("未发现 HID 游戏手柄（请先按任意键唤醒手柄）。")
        return []
    for i, d in enumerate(devs):
        p, exact = dp.match_profile(d, profiles)
        native = dp.should_skip_native(d, p)
        print("[%d] %04X:%04X  %s" % (i, d["vendor_id"], d["product_id"],
                                      d.get("product_string") or "(无产品名)"))
        print("    usage=%02X/%02X  序列号=%s  档案=%s%s%s"
              % (d.get("usage_page", 0), d.get("usage", 0), _serial(d) or "-",
                 p.name, "（精确匹配）" if exact else "（通用兜底）",
              "  [Windows 原生 XInput，桥接默认跳过]" if native else ""))
    return devs


def dump_device(dev, profile, seconds=3.0):
    print("\n=== 设备详情 ===")
    print("VID:PID   = %04X:%04X" % (dev["vendor_id"], dev["product_id"]))
    print("产品名    = %s" % (dev.get("product_string") or "-"))
    print("序列号    = %s" % (_serial(dev) or "-"))
    print("路径      = %s" % _path(dev))
    print("命中档案  = %s  (%s)" % (profile.name, profile.note or "内置/自定义"))
    h = hid.device()
    try:
        h.open_path(dev["path"])
        raw = h.get_report_descriptor()
        print("\n=== HID 报告描述符 (%d 字节) ===" % len(raw or b""))
        print(" ".join("%02X" % b for b in (raw or b"")))
        layouts = dp.parse_hid_descriptor(raw, profile.button_map)
        print("\n=== 自动解析出的输入报告布局 ===")
        for rid, lay in layouts.items():
            print("  report_id=0x%02X  %s" % (rid, lay.describe()))
            for usage, f in lay.axis_map.items():
                print("    axis %-4s usage=0x%02X bit=%d size=%d logical=[%d,%d]"
                      % (lay.axis_role[usage], usage, f.bit, f.size,
                         f.logical_min, f.logical_max))
            print("    buttons=%s" % [(b[0], b[3]) for b in lay.buttons][:24])
            print("    hats=%s" % [(h0[0], h0[1]) for h0 in lay.hats])
        lay = dp.load_layout(dev, profile)
        print("\n=== 实时报告（请按几个按键 / 拨动摇杆，%0.1f 秒）===" % seconds)
        t0 = time.time()
        seen = 0
        while time.time() - t0 < seconds:
            try:
                data = h.read(64, timeout_ms=100)
            except Exception as e:
                print("  读取失败：%s" % e)
                break
            if not data:
                continue
            seen += 1
            if seen <= 12:
                print("  RAW %s" % " ".join("%02X" % b for b in data))
                if profile.input == "jz_v3n":
                    import jz_bridge
                    print("      ->", jz_bridge.parse_report(data))
                elif lay:
                    print("      ->", dp.parse_report_generic(data, lay))
        print("  共收到 %d 条报告。" % seen)
    except Exception as e:
        print("[错误] 打开设备失败：%s" % e)
    finally:
        try:
            h.close()
        except Exception:
            pass
    return layouts


def scan_gatt(addr):
    print("\n=== 扫描 BLE GATT 服务/特征（地址 %s）===" % addr)
    try:
        import asyncio
        from winrt.windows.devices.bluetooth import BluetoothLEDevice, BluetoothCacheMode
        from winrt.windows.devices.bluetooth.genericattributeprofile import GattSession
    except Exception as e:
        print("  WinRT 蓝牙不可用：%s" % e)
        return
    try:
        a = int(str(addr).replace("-", "").replace(":", "")[-12:], 16)
    except ValueError:
        print("  地址格式错误，应为 12 位十六进制（如 80E4DA196644）")
        return

    async def go():
        try:
            dev = await asyncio.wait_for(BluetoothLEDevice.from_bluetooth_address_async(a), 5.0)
            if dev is None:
                print("  未找到该蓝牙设备")
                return
            print("  连接状态：%s" % dev.connection_status)
            if int(dev.connection_status) != 1:
                print("  设备未连接，请先唤醒/连接手柄")
                return
            await asyncio.sleep(0.3)
            sess = await asyncio.wait_for(GattSession.from_device_id_async(dev.bluetooth_device_id), 5.0)
            sess.maintain_connection = True
            res = await asyncio.wait_for(dev.get_gatt_services_async(BluetoothCacheMode.UNCACHED), 8.0)
            print("  服务数：%d" % len(res.services))
            for s in res.services:
                print("  SERVICE %s" % s.uuid)
                cr = await asyncio.wait_for(s.get_characteristics_async(BluetoothCacheMode.UNCACHED), 8.0)
                for c in cr.characteristics:
                    print("    CHAR %s  props=%s" % (c.uuid, c.characteristic_properties))
        except Exception as e:
            print("  扫描失败：%s" % e)

    asyncio.run(go())


def write_template(dev, profile, path):
    lines = [
        "",
        "[%s_custom]" % (dev.get("product_string") or "controller").lower().replace(" ", "_"),
        "vid = %04X" % dev["vendor_id"],
        "pid = %04X" % dev["product_id"],
        "priority = 110",
        "input = hid",
        "rumble = %s" % (profile.rumble if profile.rumble != "none" else "none"),
        "erm_curve = 0",
        "audio_haptic = 0",
        "note = 由 probe_device.py 生成，请按实测帧补全",
    ]
    if profile.rumble == "hid":
        lines += ["hid_rumble_mode = output", "frame = %s" % " ".join(
            x if isinstance(x, str) else "%02X" % x for x in profile.frame)]
    elif profile.rumble == "gatt":
        lines += ["gatt_svc = %s" % profile.gatt_svc, "gatt_chr = %s" % profile.gatt_chr,
                  "frame = %s" % " ".join(x if isinstance(x, str) else "%02X" % x for x in profile.frame)]
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n已追加档案模板到 %s" % path)


def main():
    ap = argparse.ArgumentParser(description="通用手柄探测工具")
    ap.add_argument("--list", action="store_true", help="列出本机 HID 手柄")
    ap.add_argument("--dump", metavar="VID:PID", help="探测指定手柄的 HID 描述符与实时报告")
    ap.add_argument("--index", type=int, default=None, help="配合 --list 的下标选择设备")
    ap.add_argument("--gatt", metavar="ADDR", help="扫描 BLE GATT 服务/特征（12 位地址）")
    ap.add_argument("--seconds", type=float, default=3.0, help="报告采集时长（秒）")
    ap.add_argument("--out", metavar="INI", help="把档案模板追加到指定 ini 文件")
    args = ap.parse_args()

    profiles = dp.load_profiles()
    devs = list_devices(profiles) if (args.list or args.dump or args.index is not None) else []
    if args.dump or args.index is not None:
        if args.index is not None:
            if not (0 <= args.index < len(devs)):
                print("下标超出范围")
                return
            dev = devs[args.index]
        else:
            try:
                vid, pid = (int(x, 16) for x in args.dump.split(":"))
            except ValueError:
                print("VID:PID 格式错误，例如 20BC:505E")
                return
            dev = next((d for d in devs if d["vendor_id"] == vid and d["product_id"] == pid), None)
            if dev is None:
                print("未找到 %04X:%04X，请先运行 --list 确认" % (vid, pid))
                return
        profile, _ = dp.match_profile(dev, profiles)
        dump_device(dev, profile, args.seconds)
        if args.out:
            write_template(dev, profile, args.out)
    if args.gatt:
        scan_gatt(args.gatt)
    if not (args.list or args.dump or args.index is not None or args.gatt):
        ap.print_help()


if __name__ == "__main__":
    main()
