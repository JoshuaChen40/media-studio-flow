#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "========================================================"
echo "  影音自動化工作區 - macOS 一鍵環境安裝"
echo "========================================================"
echo ""

if ! command -v brew >/dev/null 2>&1; then
  echo "[提示] 尚未偵測到 Homebrew，請先安裝 Homebrew（https://brew.sh/）："
  echo '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  echo "安裝完畢後再重新執行：bash setup_mac.sh"
  exit 1
fi

if ! command -v python3.12 >/dev/null 2>&1 && ! command -v python3 >/dev/null 2>&1; then
  echo "[1/4] 正在透過 Homebrew 安裝 Python 3.12..."
  brew install python@3.12
else
  echo "[1/4] 已偵測到 Python 3。"
fi

PY_BIN="$(command -v python3.12 || command -v python3)"
echo "      使用 Python: ${PY_BIN}"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[2/4] 正在透過 Homebrew 安裝 FFmpeg..."
  brew install ffmpeg
else
  echo "[2/4] 已偵測到 FFmpeg: $(command -v ffmpeg)"
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[3/4] 正在建立獨立虛擬環境 .venv..."
  "${PY_BIN}" -m venv .venv
else
  echo "[3/4] 虛擬環境 .venv 已存在。"
fi

echo "[4/4] 正在安裝跨平台影音套件（opencv / faster-whisper / opencc / pillow）..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

echo ""
echo "========================================================"
echo "  安裝完成！接下來請打開「新手快速上手指南.md」跟著步驟操作。"
echo "========================================================"
