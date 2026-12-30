@echo off
chcp 65001 >nul
title 京造 JZ-V3N 校准模式（打印原始报告）
cd /d "%~dp0"
echo 校准模式：按手柄各键/摇杆，观察下方十六进制报告，用于调整映射偏移量。
echo 按 Ctrl+C 退出。
echo.
python jz_bridge.py --no-xbox
echo.
pause
