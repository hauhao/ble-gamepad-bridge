@echo off
chcp 65001 >nul
title 京造 JZ-V3N 手柄驱动安装
echo ============================================================
echo   京东京造 JZ-V3N 手柄 -> Xbox 360 桥接 一键安装
echo ============================================================
echo.

REM 检查管理员权限（安装内核驱动需要）
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [错误] 请右键"以管理员身份运行"本脚本。
    pause
    exit /b 1
)

REM 1. 安装 Python 依赖
echo [1/3] 安装 Python 依赖 (hidapi / vgamepad / pystray / pillow / winrt) ...
python -m pip install --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
if %errorlevel% neq 0 (
    echo [错误] Python 依赖安装失败，请确认已安装 Python 并勾选"加入 PATH"。
    pause
    exit /b 1
)
echo.

REM 2. 检查 ViGEmBus 驱动
echo [2/3] 检查 ViGEmBus 内核驱动 ...
sc query ViGEmBus >nul 2>&1
if %errorlevel% equ 0 (
    sc query ViGEmBus | findstr /i "RUNNING" >nul 2>&1
    if %errorlevel% equ 0 (
        echo [OK] ViGEmBus 已安装且正在运行。
    ) else (
        echo [提示] ViGEmBus 已安装但未运行，尝试启动...
        sc start ViGEmBus
    )
) else (
    echo [提示] 未检测到 ViGEmBus 驱动。
    echo ------------------------------------------------------------
    echo  ViGEmBus 是微软签名的虚拟手柄内核驱动（免费、开源）。
    echo  请手动下载安装一次（之后无需重复）：
    echo    下载地址（任选其一）：
    echo    1. 官方: https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0
    echo       文件: ViGEmBus_1.22.0_x64_x86_arm64.exe
    echo    2. 国内镜像: https://gitcode.com/gh_mirrors/vi/ViGEmBus
    echo  安装完成后重启电脑，再回到本目录双击 run.bat 即可。
    echo ------------------------------------------------------------
)
echo.

REM 3. 启动方式说明
echo [3/3] 启动方式
echo ------------------------------------------------------------
echo  日常使用：双击桌面「京造手柄」快捷方式即可（后台运行，
echo            右下角托盘显示，右键可退出）。
echo  停止：右键托盘图标 -^> 退出，或双击 停止桥接.lnk
echo ------------------------------------------------------------
echo.
echo 完成。
pause
