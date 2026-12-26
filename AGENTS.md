# media-studio-flow 工作區自動化總規範（Windows 10/11 & macOS 跨平台）

本檔案位於專案根目錄，供 Antigravity 在任何新電腦開啟本工作區時自動載入核心守則與技能索引。

## 核心鐵律（所有任務必守）

1. **`01_raw/` 永遠唯讀原封不動**：絕不刪除、改名或覆寫任何專案 `projects/<project>/01_raw/` 內的原始照片或影片。
2. **優先使用專案內跨平台腳本（`pipeline/*.py`）**：
   - 本工作區虛擬環境為 `.venv`（Windows：`.venv\Scripts\python.exe`，macOS：`.venv/bin/python`）。
   - 所有路徑一律使用相對路徑與 `pathlib.Path`，確保 Windows 10/11 與 macOS 皆可直接執行。
   - 不任意新增 `requirements.txt` 以外的第三方套件依賴。
3. **新手友善引導**：面對非工程師使用者時，主動用白話繁體中文說明進度與選項，優先代為執行並產出對比預覽圖／總覽拼圖，不丟裸指令讓使用者手敲。
4. **單次原檔直出與視覺審查**：客製修圖一律從 `01_raw/` 透過 `pipeline/photo_rescue.py` 單次處理並以 4:4:4 輸出；照片精選一律透過 `pipeline/photo_curate.py` 檢查 Clean vs Styled、放大臉部確認無閉眼，並維護永久排除清單 `excluded.json`。

## 工作區技能索引（由 `.agents/skills.json` 自動載入）

- **`skills/video_workflow/SKILL.md`**：隨身碟匯入、前置質檢、風格調色、影片聽打粗剪、YT 授權配樂混音、硬體加速多格式輸出與新手引導總規範。
- **`skills/photo_curation/SKILL.md`**：活動照片精選、Clean vs Styled 比對、零閉眼臉部審查、單次原檔線性光救援與多組 TOP N／主題精選包輸出規範。
