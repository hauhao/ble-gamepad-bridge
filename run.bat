@echo off
chcp 65001 >nul
title 京造 JZ-V3N 手柄桥接
cd /d "%~dp0"
echo 正在启动桥接程序（保持此窗口打开，按 Ctrl+C 退出）...
echo 提示：若后台已有桥接进程在跑，请先在任务管理器结束 pythonw.exe 再运行本窗口。
echo.
python -u jz_bridge.py
echo.
pause
