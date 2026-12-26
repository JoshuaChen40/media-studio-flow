---
name: photo-curation
description: >-
  活動照片視覺精選、單次原檔線性光救援與多組精選包（TOP 30 / TOP 12 / 主題 TOP N）作業規範。
  當使用者要求「挑最感動的 N 張照片」、「救援偏暗／燭光照片」、「檢查閉眼與瑕疵」、
  「比較原圖修圖版與風格版」、「微調構圖／局部壓暗／高 ISO 降噪」或「輸出多組主題精選資料夾」時啟用。
---

# 活動照片精選、單次原檔救援與多包輸出標準規範

本規範彙整實戰檢驗過的照片精選與客製修圖鐵律，搭配 `pipeline/photo_rescue.py` 與 `pipeline/photo_curate.py` 執行，確保跨平台（Windows 10/11 & macOS）輸出水準一致。

---

## 一、鐵律（不可違反）

1. **`01_raw/` 永遠唯讀原封不動**：任何精選、裁切、調色或救援都絕不覆寫或刪除 `01_raw/`。
2. **所有客製修圖一律「單次原檔直出」**：當使用者要求重新裁切、局部壓暗、降噪或調色時，**嚴禁對已壓縮過的 `02_qc/fixed/` 或 `07_exports/` 反覆二改存檔**（會讓高 ISO 噪點粗糙化）。必須透過 `pipeline/photo_rescue.py` 直接從 `01_raw/` 一次完成裁切 → 降噪 → 線性白平衡 → Filmic 高光壓縮 → 邊緣門控銳化，以 Pillow JPEG 4:4:4（`quality=96`）輸出。
3. **禁止盲目整批套用重度風格濾鏡**：
   - 先執行 `python pipeline/photo_style.py --project <專案> --assess` 統計適用張數。
   - 精選時**必須逐張比對「乾淨 QC 版 vs 風格版」**（`photo_curate.py compare`），選較自然耐看的版本。
   - 潔白服裝舞團、溫馨人像特寫、明亮團體合照通常保留乾淨修圖版（或 `clean_white_stage`）較佳；暗場氛圍大景／燭光全景較適合風格版。
4. **嚴格人像與眼神把關（零閉眼原則）**：
   - 任何含有人物的候選照（尤其舞團、拉筋操、戲劇、團體、親子特寫）放進精選前，**必須執行 `photo_curate.py zoom-faces` 並實際肉眼檢視放大圖**。
   - 嚴禁納入：主角閉眼／瞇眼、講話嘴型怪異、前景黑影人頭擋住主角、邊緣人物被誤切半張臉或失焦模糊的照片。
5. **全活動環節覆蓋**：
   - 先用 `photo_curate.py sheets` 生成全活動 Contact Sheets 掌握時間軸，確保每個主要環節（例如：開場、敬拜、舞團／健身操、戲劇、信息／分享、燭光、合照與團契）至少有 1 張生動或溫馨的代表照。
6. **永久排除防呆**：
   - 只要使用者點名移除或否決某張照片，**立刻**呼叫 `photo_curate.py exclude --project <專案> --add <檔名> --reason "<原因>"` 寫入 `02_qc/_curation/excluded.json`。
   - 補齊缺額或輸出新精選包時，絕不可再次選入已排除照片（`export-pack` 亦會自動攔截）；除非使用者明確要求「加回來」，才以 `--remove` 解除。

---

## 二、標準執行流程

### 階段 A：低光／燭光與特殊問題照救援（`pipeline/photo_rescue.py`）
1. 檢查 `02_qc/qc_report.md` 中標記為 `🕯️ SOFT_DEL(可救援)` 的微光氛圍照，或使用者指定的特定編號。
2. 依場景選用對應預設，從 `01_raw/` 單次直出：
   - 燭光／極暗微光：`--preset candlelight_rescue`（真線性光冷調白平衡 + Filmic 柔肩，絕不在 sRGB 硬拉以免整張發黃爆紅）
   - 潔白服裝舞台：`--preset clean_white_stage`
   - 舞台紫紅 LED 溢色：`--preset purple_stage_tame`
   - 牆面藍黃混光：`--preset harmonize_blue_led`
   - 高 ISO（6400–12800）粗糙／需裁切與局部壓暗：`--preset high_iso_silky` 搭配 `--crop` 與 `--spot-darken`
3. **自我檢討關卡**：產出後必須檢視 `BEFORE | AFTER` 對比圖與工具印出的量化指標：
   - 確認 `R>=250` 與 `G>=250` 接近 `0.00%`（無臉頰／白衣過曝點）
   - 確認 `LAB b` 落於自然暖白區間（避免 `> +16` 發黃）
   - 若某張救援後畫質仍不達標，誠實回報並以 `--revert-soft-delete <檔名>` 乾淨退回軟刪除。

### 階段 B：全活動精選與逐張審查（`pipeline/photo_curate.py`）
1. **建立全覽**：`python pipeline/photo_curate.py sheets --project <專案>`
2. **Clean vs Styled 逐張比對**：`python pipeline/photo_curate.py compare --project <專案> --files ...`
3. **放大臉部／眼神檢核**：`python pipeline/photo_curate.py zoom-faces --project <專案> --files ...`
4. **維護排除清單**：`python pipeline/photo_curate.py exclude --project <專案> --add ... --reason "..."`

### 階段 C：多組精選包輸出（TOP 30+ / TOP 12 / 主題 TOP N）
1. 將定案名單、每張選用的版本來源（`fixed` / `pass` / `rescued` / `styled:raylivez_moody`）、活動環節與簡短說明整理成規格 JSON。
2. 執行輸出：
   ```bash
   python pipeline/photo_curate.py export-pack --project <專案> --spec <spec.json> --pack-name TOP12
   ```
3. 工具會自動檢查排除清單、複製編號照片至 `07_exports/<pack_name>/`、動態計算列數生成 `<pack_name>_showcase.jpg` 總覽拼圖與 `README.md`。
4. 交付前務必開啟 `<pack_name>_showcase.jpg` 最後目視確認無誤，再以可點擊檔案連結回報使用者。
