#!/usr/bin/env bash
# macOS 免 Python 也能直接跑的隨身碟高速匯入工具（使用系統內建 rsync）
# 用法：
#   bash pipeline/ingest_usb_mac.sh --list
#   bash pipeline/ingest_usb_mac.sh "/Volumes/USB/DCIM" "20261223_my_video"
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
WORKSPACE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [ "${1:-}" = "--list" ] || [ $# -lt 2 ]; then
  echo "=== 目前 macOS 偵測到的外接隨身碟（/Volumes/）==="
  ls -1 /Volumes | grep -v "^Macintosh HD$" || echo "  （尚未偵測到外接隨身碟）"
  echo ""
  echo "【新手使用提醒】"
  echo '  1. 直接跟 Antigravity 說：「幫我把 /Volumes/隨身碟名/DCIM 匯入到專案 20261223_我的影片」'
  echo '  2. 或手動執行：bash pipeline/ingest_usb_mac.sh "/Volumes/隨身碟名/DCIM" "20261223_my_video"'
  exit 0
fi

SOURCE_DIR="$1"
PROJECT_NAME="$2"

if [ ! -d "${SOURCE_DIR}" ]; then
  echo "【找不到資料夾】${SOURCE_DIR} 不存在，請確認隨身碟已插妥。"
  exit 1
fi

DEST_RAW="${WORKSPACE_ROOT}/projects/${PROJECT_NAME}/01_raw"
mkdir -p "${DEST_RAW}" "${WORKSPACE_ROOT}/projects/${PROJECT_NAME}/06_work_cache"

echo "正在使用 macOS 原生 rsync 高速匯入照片與影片至：${DEST_RAW} ..."
rsync -rt --prune-empty-dirs \
  --exclude='._*' --exclude='.DS_Store' --exclude='Thumbs.db' \
  --exclude='.Spotlight-V100' --exclude='.Trashes' --exclude='__MACOSX' \
  --include='*/' \
  --include='*.jpg' --include='*.JPG' --include='*.jpeg' --include='*.JPEG' \
  --include='*.png' --include='*.PNG' --include='*.heic' --include='*.HEIC' \
  --include='*.webp' --include='*.dng' --include='*.DNG' --include='*.cr2' --include='*.cr3' \
  --include='*.nef' --include='*.arw' --include='*.ARW' --include='*.rw2' \
  --include='*.mp4' --include='*.MP4' --include='*.mov' --include='*.MOV' \
  --include='*.mkv' --include='*.avi' --include='*.mts' --include='*.m2ts' \
  --include='*.mxf' --include='*.webm' --include='*.m4v' --include='*.insv' \
  --exclude='*' \
  "${SOURCE_DIR%/}/" "${DEST_RAW}/"

echo "匯入完成！原始素材已安全保存於：${DEST_RAW}"
