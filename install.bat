@echo off
chcp 65001 >nul
title BLE Gamepad Bridge - Setup
echo ============================================================
echo   BLE Gamepad Bridge - Dependency Installer
echo ============================================================
echo.

REM Check administrator privileges (needed for kernel driver check / install)
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERROR] Please run this script as Administrator.
    pause
    exit /b 1
)

echo [1/3] Installing Python dependencies from requirements.txt ...
python -m pip install -r "%~dp0requirements.txt"
if %errorlevel% neq 0 (
    echo [ERROR] Dependency installation failed.
    echo         Make sure Python 3.10+ is installed and added to PATH.
    pause
    exit /b 1
)
echo.

echo [2/3] Checking ViGEmBus kernel driver ...
sc query ViGEmBus >nul 2>&1
if %errorlevel% equ 0 (
    sc query ViGEmBus | findstr /i "RUNNING" >nul 2>&1
    if %errorlevel% equ 0 (
        echo [OK] ViGEmBus is installed and running.
    ) else (
        echo [INFO] ViGEmBus is installed but not running; starting ...
        sc start ViGEmBus
    )
) else (
    echo [INFO] ViGEmBus not detected.
    echo ------------------------------------------------------------
    echo  ViGEmBus is an open-source virtual gamepad kernel driver
    echo  by Nefarius Software Solutions. Install it once from the
    echo  official release page, then reboot:
    echo    https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0
    echo    File: ViGEmBus_1.22.0_x64_x86_arm64.exe
    echo ------------------------------------------------------------
)
echo.

echo [3/3] Quick start
echo ------------------------------------------------------------
echo  Start : double-click 启动桥接.vbs  (tray icon appears)
echo  Stop  : right-click tray icon -^> Exit, or double-click 停止桥接.vbs
echo ------------------------------------------------------------
echo.
echo Done.
pause
