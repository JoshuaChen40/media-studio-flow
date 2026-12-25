# media-studio-flow — 跨平台影音與照片自動化工作室（Windows 10 & macOS）

一套免寫程式、支援 **Windows 10/11** 與 **macOS** 夥伴共用的照片與影片自動化後製工作區：

- **隨身碟高速低資源匯入**：Win10 自動呼叫原生 `robocopy /J /MT:4`，macOS 呼叫原生 `rsync`，只抓照片與影片、增量續傳。
- **前置質檢＋自動修圖＋軟刪除**：自動偵測過曝、偏暗、模糊、**照片歪斜（無黑邊自動裁切）**與**過黃／過藍色偏**；`01_raw/` 原檔永遠唯讀不動，淘汰僅做軟刪除連結隨時可救回。
- **攝影師風格批次調色**：內建 `@raylivez` 暗調電影城市風系列（`raylivez_moody` / `raylivez_daylight` / `raylivez_night`），另存於獨立 `02_qc/styled/` 不覆蓋乾淨修圖版。
- **自動聽打字幕＋YT 授權配樂混音＋多格式輸出**：`faster-whisper` 繁中字幕、刪空拍與 NG、Premiere/DaVinci 無損 FCP7 `.xml`、YT 授權配樂人聲閃避混音，以及多規格硬體加速輸出。

---

## 快速安裝（夥伴拉下來只要跑一次）

- **Windows 10 / 11**：雙擊執行 `setup_win.cmd`
- **macOS**：終端機執行 `bash setup_mac.sh`

## 說明文件

- 🐣 **不會寫程式／新手先看這份**：[新手快速上手指南.md](新手快速上手指南.md)
- 🛠️ **完整目錄與指令速查**：[工作流架構與操作說明.md](工作流架構與操作說明.md)
- 🤖 **AI 工作區自動化規範**：[skills/video_workflow/SKILL.md](skills/video_workflow/SKILL.md)
- 📚 **延伸研究筆記**：
  - [AntiGravity_控制_Google_Flow_生成影片研究筆記.md](AntiGravity_控制_Google_Flow_生成影片研究筆記.md)
  - [泛科學院_Antigravity_一人自媒體工廠研究筆記.md](泛科學院_Antigravity_一人自媒體工廠研究筆記.md)
