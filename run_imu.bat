@echo off
chcp 65001 >nul
title 京造 JZ-V3N 手柄桥接（DS4 体感模式）
cd /d "%~dp0"
echo 正在以 DualShock 4 + IMU 模式启动桥接...
echo 右摇杆倾斜将映射为 DS4 重力/姿态输入；震动曲线与 Xbox 360 模式一致。
echo 关闭此窗口或按 Ctrl+C 退出。
echo.
python -u jz_bridge.py --imu
echo.
pause
