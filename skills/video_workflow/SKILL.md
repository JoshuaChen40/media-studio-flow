---
name: video-workflow
description: 本工作區專屬影片自動化工作流規範：新手主動引導提醒、隨身碟高速匯入、01_raw 唯讀保護、02_qc 過曝/模糊質檢與軟刪除連結、個人期望與腳本分鏡確認、YT 授權配樂混音、字幕與多格式硬體加速輸出。
---

# 工作區影片自動化標準作業規範

## 新手友善引導原則（必守）

本工作區可能由不熟悉指令或程式的使用者操作。只要使用者沒有指定明確步驟、說「不知道怎麼開始／不會用」、或剛完成其中一個階段，**必須主動用白話提醒下一步怎麼用**：

1. **禁止丟裸指令叫新手自己敲**：一律優先替使用者執行，或提供「可以直接用中文回覆的選項」（例如：1. 偵測隨身碟並匯入、2. 跑素材質檢、3. 討論腳本與輸出格式）。
2. **每階段主動告知「現在在哪一步、下一步要做什麼」**：以 5 步驟進度條提示（① 匯入素材 → ② 質檢與軟刪除確認 → ③ 確認個人期望與腳本分鏡 → ④ 剪輯／配樂／字幕 → ⑤ 多格式輸出）。
3. **主動安撫與防呆提醒**：執行任何篩選或軟刪除前，主動提醒使用者「`01_raw/` 原檔完全不會被刪改，淘汰的只是標記，隨時可救回」。
4. **缺環境時白話引導**：若偵測到尚未安裝 Python、FFmpeg 或 `assets_shared/bgm_yt_library/` 曲庫為空，不要只噴錯誤訊息，必須用白話說明少了什麼、影響哪一步、並主動詢問是否要協助安裝或下載指引。
5. **需要完整範例話術時**：可引導使用者查看工作區根目錄的 [新手快速上手指南.md](file:///c:/antigravity/新手快速上手指南.md)。

## 鐵律（不可違反）

1. **`01_raw/` 永遠唯讀原封不動**：絕不刪除、改名或覆寫 `projects/<project>/01_raw/` 裡的任何原始檔案。
2. **軟刪除僅做連結與清單標記**：質檢結果一律寫入 `02_qc/qc_manifest.json`，並在 `02_qc/pass/` 與 `02_qc/_soft_deleted/` 以 NTFS/APFS 硬連結（或清單標記）呈現，不重複拷貝原檔；只有需要自動修正（過曝／偏暗／軟焦／照片歪斜拉正無黑邊裁切／過黃過藍色偏白平衡校正與潤飾）的檔案才透過 `pipeline/photo_enhance.py` 或 `media_qc.py` 產出新檔到 `02_qc/fixed/`。若使用者要求套用攝影風格（如 `@raylivez` 暗調電影風 `raylivez_moody` / `raylivez_daylight` / `raylivez_night`），一律呼叫 `pipeline/photo_style.py` 另存至 `02_qc/styled/<風格名>/`，絕不覆蓋 `01_raw/` 或 `02_qc/fixed/`。
3. **隨身碟匯入一律呼叫跨平台工具 `pipeline/ingest_usb.py`**（Win10 內部自動呼叫原生 `robocopy /J /MT:4`，macOS 自動呼叫原生 `rsync`；未裝 Python 前可先用 `pipeline/ingest_usb.ps1` 或 `pipeline/ingest_usb_mac.sh`），只複製照片與影片素材。
4. **人工確認關卡**：進剪輯與輸出前，必須讓使用者確認 `00_brief_and_plan/plan_confirm.md`（腳本、分鏡、個人期望、配樂情緒、輸出檔型）。
5. **YT 授權配樂白名單**：只使用 `assets_shared/bgm_yt_library/` 內登記於 `manifest.json` 的安全授權音樂（YT Audio Library / CC0 / CC BY），透過 `pipeline/bgm_ducking.py` 混音自動閃避人聲並寫入 `07_exports/youtube_pack/music_credits.txt`。
6. **跨平台與速度優化優先**：`pipeline/export_video.py` 自動實測最快硬體編碼器（macOS 優先 `h264_videotoolbox`；Win10 依序 `h264_nvenc` → `h264_qsv` → `h264_amf` → `libx264`）；質檢採低解析度抽幀；聽打預設 CPU `int8`＋VAD 跨機零崩潰；中間產物快取於 `06_work_cache/` 支援增量重跑。
