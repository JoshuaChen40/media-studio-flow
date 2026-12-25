<#
.SYNOPSIS
    建立標準化影片專案資料夾結構（00_brief_and_plan ~ 07_exports）
.EXAMPLE
    .\pipeline\new_project.ps1 -ProjectName "20261222_demo"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ProjectName,

    [string]$WorkspaceRoot = (Split-Path -Parent $PSScriptRoot)
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# 基本名稱淨化，避免非法檔名字元
$safeName = $ProjectName.Trim() -replace '[\\/:*?"<>|]', '_'
if ([string]::IsNullOrWhiteSpace($safeName)) {
    throw "ProjectName 不可為空。"
}

$projectRoot = Join-Path (Join-Path $WorkspaceRoot "projects") $safeName

$dirs = @(
    "00_brief_and_plan",
    "01_raw",
    "02_qc\pass",
    "02_qc\fixed",
    "02_qc\styled",
    "02_qc\_soft_deleted",
    "02_qc\_previews",
    "03_ai_generated",
    "04_audio_and_subs",
    "05_graphics",
    "06_work_cache",
    "07_exports\yt_16x9",
    "07_exports\shorts_9x16",
    "07_exports\edit_xml_prores",
    "07_exports\preview_light",
    "07_exports\youtube_pack"
)

foreach ($d in $dirs) {
    $full = Join-Path $projectRoot $d
    if (-not (Test-Path -LiteralPath $full)) {
        New-Item -ItemType Directory -Path $full -Force | Out-Null
    }
}

# 建立預設個人期望與分鏡確認單（若不存在）
$planPath = Join-Path $projectRoot "00_brief_and_plan\plan_confirm.md"
if (-not (Test-Path -LiteralPath $planPath)) {
    $planTemplate = @"
# 影片企劃、分鏡與個人期望確認單

- **專案名稱**：$safeName
- **建立時間**：$(Get-Date -Format "yyyy-MM-dd HH:mm")
- **確認狀態**：[ ] 待使用者確認 / [ ] 已拍板開工

---

## 1. 個人期望與核心設定
- **影片主題與核心訊息**：
- **目標觀眾**：
- **影片節奏**：[ ] 明快緊湊（刪空拍留 0.25s） / [ ] 舒緩自然 / [ ] 紀錄片感
- **畫面風格**：[ ] 寫實原色 / [ ] 暖色電影感 / [ ] 教學清晰明亮
- **配樂情緒（YT 授權曲庫）**：[ ] 輕快 upbeat / [ ] 知識解說 calm_explain / [ ] 電影感 cinematic / [ ] 無配樂
- **字幕需求**：[ ] 外掛 .srt（YT CC） / [ ] 硬燒繁中字幕 / [ ] 兩者都要

## 2. 期望輸出檔案類別（可複選，對應 pipeline/export_profiles.json）
- [ ] `yt_16x9_1080p`（YouTube 橫式 1080p MP4）
- [ ] `yt_16x9_4k`（YouTube 橫式 4K MP4）
- [ ] `shorts_9x16`（直式短影音 1080x1920 MP4）
- [ ] `edit_fcp7_xml`（Premiere / DaVinci 無損時間軸 XML + .srt）
- [ ] `preview_720p`（輕量快速預覽 MP4）
- [ ] `audio_mp3`（純音訊檔）

## 3. 素材質檢規則（01_raw 唯讀保護，不硬刪任何原檔）
- `02_qc/pass/`：優質素材（硬連結／清單引用，零重複空間）
- `02_qc/fixed/`：輕度過曝、偏暗或微軟焦之自動修復版
- `02_qc/_soft_deleted/`：嚴重過曝死白、嚴重失焦或無聲廢片（軟刪除標記，隨時可救回）

## 4. 腳本與分鏡摘要
（完成 02_qc 質檢後，由 Agent 依優質素材摘要填入並交由使用者拍板）
"@
    [System.IO.File]::WriteAllText($planPath, $planTemplate, (New-Object System.Text.UTF8Encoding($false)))
}

# 建立空白 qc_manifest.json（若不存在）
$qcManifestPath = Join-Path $projectRoot "02_qc\qc_manifest.json"
if (-not (Test-Path -LiteralPath $qcManifestPath)) {
    $initManifest = @{
        project        = $safeName
        raw_readonly   = $true
        soft_delete    = "link_and_manifest_only"
        updated_at     = (Get-Date -Format "o")
        summary        = @{ total = 0; pass = 0; fixed = 0; soft_deleted = 0 }
        items          = @()
    } | ConvertTo-Json -Depth 5
    [System.IO.File]::WriteAllText($qcManifestPath, $initManifest, (New-Object System.Text.UTF8Encoding($false)))
}

Write-Output $projectRoot
