# media-studio-flow — 跨平台影音與照片自動化工作室（Windows 10/11 & macOS）

一套免寫程式、支援 **Windows 10/11** 與 **macOS** 夥伴共用、換電腦 `git clone` 即可直接啟用 AI 技能的自動化影音與照片後製工作區：

- **隨身碟高速低資源匯入**：Win10 自動呼叫原生 `robocopy /J /MT:4`，macOS 呼叫原生 `rsync`，只抓照片與影片、增量續傳。
- **多核心前置質檢＋安全自動修圖＋軟刪除**：自動偵測過曝、偏暗、模糊、**照片歪斜安全拉正（內建防透視誤裁保護）**與**過黃／過藍色偏**；`01_raw/` 原檔永遠唯讀不動，淘汰僅做軟刪除連結隨時可救回，並自動標註具救援潛力的燭光／微光氛圍照。
- **風格適用性評估＋高速 LUT 批次調色**：先評估幾張照片適合風格、幾張建議保留乾淨版；內建 `@raylivez` 暗調電影城市風系列（`raylivez_moody` / `raylivez_daylight` / `raylivez_night`），另存於獨立 `02_qc/styled/` 不覆蓋乾淨修圖版，支援斷點續跑。
- **單次原檔客製救援引擎（`photo_rescue.py`）**：真線性光白平衡＋Filmic 高光柔肩（燭光暗照提亮不發黃不過曝）、高 ISO 絲滑 NLM 降噪＋Sobel 邊緣銳化、舞台紫紅／藍黃混光調和、構圖裁切與局部燈具壓暗，一律從 `01_raw/` 單次 4:4:4 直出並附量化健檢。
- **視覺精選與多組精選包引擎（`photo_curate.py`）**：全活動 Contact Sheets、Clean vs Styled 逐張對比、放大臉部零閉眼把關、永久排除清單（`excluded.json`）防呆，以及一鍵輸出多組 TOP N／主題精選資料夾＋動態總覽拼圖與 `README.md`。
- **自動聽打字幕＋YT 授權配樂混音＋多格式輸出**：`faster-whisper` 繁中字幕、刪空拍與 NG、Premiere/DaVinci 無損 FCP7 `.xml`、YT 授權配樂人聲閃避混音，以及多規格硬體加速輸出。

---

## 快速安裝（換新電腦或夥伴拉下來只要跑一次）

1. `git clone` 本專案到電腦上。
2. **Windows 10 / 11**：雙擊執行 `setup_win.cmd`
   **macOS**：終端機執行 `bash setup_mac.sh`
3. 用 Antigravity 開啟本資料夾，根目錄的 [AGENTS.md](AGENTS.md) 與 [.agents/skills.json](.agents/skills.json) 會自動載入所有工作流與精選技能，立刻就能用中文對話操作！

## 說明文件

- 🐣 **不會寫程式／新手先看這份**：[新手快速上手指南.md](新手快速上手指南.md)
- 🛠️ **完整目錄與指令速查**：[工作流架構與操作說明.md](工作流架構與操作說明.md)
- 🤖 **AI 工作區總規範與技能**：
  - [AGENTS.md](AGENTS.md)（工作區自動載入守則）
  - [skills/video_workflow/SKILL.md](skills/video_workflow/SKILL.md)（影音與照片總流程規範）
  - [skills/photo_curation/SKILL.md](skills/photo_curation/SKILL.md)（活動照片精選、零閉眼審查與單次原檔救援規範）
- 📚 **延伸研究筆記**：
  - [AntiGravity_控制_Google_Flow_生成影片研究筆記.md](AntiGravity_控制_Google_Flow_生成影片研究筆記.md)
  - [泛科學院_Antigravity_一人自媒體工廠研究筆記.md](泛科學院_Antigravity_一人自媒體工廠研究筆記.md)
