@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

echo ========================================================
echo   影音自動化工作區 - Windows 10/11 一鍵環境安裝
echo ========================================================
echo.

cd /d "%~dp0"

set "PY_BIN="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_BIN=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY_BIN if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_BIN=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY_BIN if exist "C:\Program Files\Python312\python.exe" set "PY_BIN=C:\Program Files\Python312\python.exe"

if not defined PY_BIN (
    echo [1/4] 正在透過 winget 安裝 Python 3.12...
    winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_BIN=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    if not defined PY_BIN if exist "C:\Program Files\Python312\python.exe" set "PY_BIN=C:\Program Files\Python312\python.exe"
) else (
    echo [1/4] 已偵測到 Python: %PY_BIN%
)

if not defined PY_BIN (
    echo [錯誤] 找不到 Python 3.12，請重開此視窗或至 https://www.python.org/downloads/ 手動安裝。
    pause
    exit /b 1
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [2/4] 正在透過 winget 安裝 FFmpeg...
    winget install --id Gyan.FFmpeg --exact --silent --accept-package-agreements --accept-source-agreements
) else (
    echo [2/4] 已偵測到 FFmpeg。
)

if not exist ".venv\Scripts\python.exe" (
    echo [3/4] 正在建立獨立虛擬環境 .venv...
    "%PY_BIN%" -m venv .venv
) else (
    echo [3/4] 虛擬環境 .venv 已存在。
)

echo [4/4] 正在安裝跨平台影音套件（opencv / faster-whisper / opencc / pillow）...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt

echo.
echo ========================================================
echo   安裝完成！接下來請打開「新手快速上手指南.md」跟著步驟操作。
echo ========================================================
pause
