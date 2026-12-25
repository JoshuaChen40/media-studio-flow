<#
.SYNOPSIS
    高速、低資源從隨身碟（或指定來源資料夾）匯入所有照片與影片素材至指定專案的 01_raw/
    採用 Windows 原生 Robocopy (/J 非緩衝 I/O 省記憶體 + /MT 多執行緒加速 + 增量續傳防重拷)
.EXAMPLES
    # 1. 列出目前已連接的卸除式隨身碟
    .\pipeline\ingest_usb.ps1 -ListDrives

    # 2. 預覽將複製哪些照片/影片與總容量（不實際寫入）
    .\pipeline\ingest_usb.ps1 -Source "E:\DCIM" -ProjectName "20261222_vlog" -DryRun

    # 3. 正式高速匯入（預設 4 執行緒，適合 USB 3.x 隨身碟且極省 CPU/RAM）
    .\pipeline\ingest_usb.ps1 -Source "E:\DCIM" -ProjectName "20261222_vlog"
#>
param(
    [string]$Source,
    [string]$ProjectName,
    [ValidateRange(1, 16)]
    [int]$Threads = 4,
    [switch]$DryRun,
    [switch]$ListDrives,
    [string]$WorkspaceRoot = (Split-Path -Parent $PSScriptRoot)
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# 支援的照片與影片副檔名清單
$PhotoExts = @("*.jpg", "*.jpeg", "*.png", "*.heic", "*.heif", "*.webp", "*.bmp", "*.tif", "*.tiff", "*.dng", "*.cr2", "*.cr3", "*.nef", "*.arw", "*.rw2", "*.orf", "*.raf")
$VideoExts = @("*.mp4", "*.mov", "*.mkv", "*.avi", "*.mts", "*.m2ts", "*.mxf", "*.webm", "*.m4v", "*.3gp", "*.insv", "*.lrv")
$AllMediaPatterns = $PhotoExts + $VideoExts

$PhotoExtSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($p in $PhotoExts) { [void]$PhotoExtSet.Add($p.TrimStart('*')) }
$VideoExtSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($v in $VideoExts) { [void]$VideoExtSet.Add($v.TrimStart('*')) }

# 列出目前已接上的卸除式磁碟／外接硬碟
if ($ListDrives -or ([string]::IsNullOrWhiteSpace($Source) -and [string]::IsNullOrWhiteSpace($ProjectName))) {
    Write-Host "=== 目前偵測到的卸除式磁碟 / 外接磁碟 ===" -ForegroundColor Cyan
    $drives = Get-CimInstance Win32_LogicalDisk | Where-Object { $_.DriveType -in @(2, 3) -and $_.DeviceID -ne "C:" }
    if (-not $drives) {
        Write-Host "目前未偵測到 C: 以外的外接或隨身碟磁碟機。請插上隨身碟後重試。" -ForegroundColor Yellow
    } else {
        $drives | ForEach-Object {
            $freeGB = if ($_.FreeSpace) { [math]::Round($_.FreeSpace / 1GB, 2) } else { 0 }
            $sizeGB = if ($_.Size) { [math]::Round($_.Size / 1GB, 2) } else { 0 }
            $typeLabel = if ($_.DriveType -eq 2) { "USB 隨身碟" } else { "外接/資料磁碟" }
            Write-Host ("  {0}\  [{1}]  標籤: {2}  容量: {3} GB (剩餘 {4} GB)" -f $_.DeviceID, $typeLabel, $_.VolumeName, $sizeGB, $freeGB)
        }
    }
    if ($ListDrives) { exit 0 }
    if ([string]::IsNullOrWhiteSpace($Source) -or [string]::IsNullOrWhiteSpace($ProjectName)) {
        Write-Host "`n【新手使用提醒】" -ForegroundColor Cyan
        Write-Host "  1. 先看上面列出的隨身碟磁碟機代號（例如 E:\）。" -ForegroundColor White
        Write-Host "  2. 你可以直接跟 Antigravity 說：「幫我把隨身碟 E:\DCIM 匯入到專案 20261222_我的影片」。" -ForegroundColor White
        Write-Host "  3. 或手動執行：.\pipeline\ingest_usb.ps1 -Source 'E:\DCIM' -ProjectName '20261222_my_video'" -ForegroundColor Gray
        Write-Host "  （想先預覽不複製，在最後加上 -DryRun 即可；原檔 01_raw 不會被刪除。）" -ForegroundColor Gray
        exit 0
    }
}

if ([string]::IsNullOrWhiteSpace($Source) -or [string]::IsNullOrWhiteSpace($ProjectName)) {
    Write-Host "`n【使用提醒】需要同時提供「隨身碟資料夾（-Source）」與「專案名稱（-ProjectName）」。" -ForegroundColor Yellow
    Write-Host "  不知道隨身碟代號？先執行：.\pipeline\ingest_usb.ps1 -ListDrives" -ForegroundColor Cyan
    Write-Host "  範例：.\pipeline\ingest_usb.ps1 -Source 'E:\DCIM' -ProjectName '20261222_my_video'" -ForegroundColor Cyan
    exit 1
}

if (-not (Test-Path -LiteralPath $Source -PathType Container)) {
    Write-Host ("`n【找不到資料夾】路徑不存在：{0}" -f $Source) -ForegroundColor Yellow
    Write-Host "  請確認隨身碟已插緊，或執行 .\pipeline\ingest_usb.ps1 -ListDrives 查看正確磁碟機代號。" -ForegroundColor Cyan
    exit 1
}

$resolvedSource = (Resolve-Path -LiteralPath $Source).Path.TrimEnd('\')

# 1. 確保專案目錄結構已建立
$newProjScript = Join-Path $PSScriptRoot "new_project.ps1"
$projectRoot = (& $newProjScript -ProjectName $ProjectName -WorkspaceRoot $WorkspaceRoot | Select-Object -Last 1).Trim()
$destRaw = Join-Path $projectRoot "01_raw"
$cacheDir = Join-Path $projectRoot "06_work_cache"
$logFile = Join-Path $cacheDir "ingest_robocopy.log"

# 2. 快速掃描來源媒體統計與磁碟空間防呆
Write-Host "[1/3] 掃描來源資料夾媒體檔案：$resolvedSource" -ForegroundColor Cyan
$photoCount = 0
$videoCount = 0
$totalBytes = [int64]0

$allFiles = Get-ChildItem -LiteralPath $resolvedSource -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
    $_.Name -notlike "._*" -and
    $_.FullName -notmatch '\\(System Volume Information|\$RECYCLE\.BIN|\.Spotlight-V100|\.Trashes|__MACOSX)(\\|$)'
}

foreach ($f in $allFiles) {
    if ($PhotoExtSet.Contains($f.Extension)) {
        $photoCount++
        $totalBytes += $f.Length
    } elseif ($VideoExtSet.Contains($f.Extension)) {
        $videoCount++
        $totalBytes += $f.Length
    }
}

$totalGB = [math]::Round($totalBytes / 1GB, 3)
$totalMB = [math]::Round($totalBytes / 1MB, 1)
Write-Host ("  找到照片：{0} 張｜影片：{1} 支｜合計：{2} 個媒體檔（約 {3} MB / {4} GB）" -f $photoCount, $videoCount, ($photoCount + $videoCount), $totalMB, $totalGB)

if (($photoCount + $videoCount) -eq 0) {
    Write-Host "來源資料夾中沒有符合的照片或影片素材，結束作業。" -ForegroundColor Yellow
    exit 0
}

# 檢查目標磁碟剩餘空間（保留 10% 安全緩衝）
$destDriveLetter = ([System.IO.Path]::GetPathRoot($destRaw)).Substring(0, 1)
$destDrive = Get-PSDrive -Name $destDriveLetter
$neededBytes = [int64]($totalBytes * 1.1)
if ($destDrive.Free -lt $neededBytes) {
    $freeGB = [math]::Round($destDrive.Free / 1GB, 2)
    throw ("目標磁碟 {0}: 剩餘空間不足！需要至少 {1} GB（含 10% 緩衝），目前僅剩 {2} GB。" -f $destDriveLetter, [math]::Round($neededBytes / 1GB, 2), $freeGB)
}

# 3. 組合 Robocopy 高速低資源指令
#    /S       : 保留子資料夾（略過空資料夾），避免不同資料夾同名照片互相覆蓋
#    /J       : Unbuffered I/O（大影片不吃爆系統 RAM）
#    /MT:N    : 多執行緒高速複製（預設 4，適合 USB 隨身碟避免掉速）
#    /COPY:DAT: 只複製資料、屬性、時間戳（避開 FAT32/exFAT 權限錯誤，並保留拍攝時間）
#    /DCOPY:T : 保留資料夾時間戳
#    /R:2 /W:2: 壞檔最多重試 2 次、每次等 2 秒，不卡死
#    /XD /XF  : 排除系統隱藏垃圾夾與 macOS AppleDouble 檔
$roboArgs = @(
    $resolvedSource,
    $destRaw
) + $AllMediaPatterns + @(
    "/S",
    "/J",
    "/MT:$Threads",
    "/COPY:DAT",
    "/DCOPY:T",
    "/R:2",
    "/W:2",
    "/XD", "System Volume Information", '$RECYCLE.BIN', ".Spotlight-V100", ".Trashes", "__MACOSX",
    "/XF", "._*", "Thumbs.db", ".DS_Store",
    "/NP",
    "/UNILOG+:$logFile"
)

if ($DryRun) {
    $roboArgs += "/L"
    Write-Host "[2/3] DryRun 預覽模式（不寫入任何檔案）..." -ForegroundColor Yellow
} else {
    Write-Host ("[2/3] 開始高速匯入至：{0}（Robocopy /J /MT:{1}，已存在相同檔會自動跳過）..." -f $destRaw, $Threads) -ForegroundColor Green
}

$sw = [System.Diagnostics.Stopwatch]::StartNew()
& robocopy.exe @roboArgs | Out-Null
$exitCode = $LASTEXITCODE
$sw.Stop()

# Robocopy 結束代碼 0~7 皆為成功，>= 8 代表發生錯誤
if ($exitCode -ge 8) {
    throw ("Robocopy 複製發生錯誤（ExitCode={0}），請檢查日誌：{1}" -f $exitCode, $logFile)
}

$elapsedSec = [math]::Round($sw.Elapsed.TotalSeconds, 2)
$speedMBs = if ($elapsedSec -gt 0 -and -not $DryRun) { [math]::Round($totalMB / $elapsedSec, 1) } else { 0 }

# 寫入匯入紀錄（供後續流程追蹤）
if (-not $DryRun) {
    $summaryPath = Join-Path $cacheDir "ingest_summary.json"
    $record = [ordered]@{
        timestamp          = (Get-Date -Format "o")
        project            = $ProjectName
        source             = $resolvedSource
        destination        = $destRaw
        photos_detected    = $photoCount
        videos_detected    = $videoCount
        total_bytes        = $totalBytes
        elapsed_seconds    = $elapsedSec
        robocopy_exit_code = $exitCode
        threads            = $Threads
        log_file           = $logFile
    }
    $history = @()
    if (Test-Path -LiteralPath $summaryPath) {
        try {
            $existing = [System.IO.File]::ReadAllText($summaryPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
            if ($existing -is [System.Array]) { $history = @($existing) } else { $history = @($existing) }
        } catch {
            $history = @()
        }
    }
    $history += $record
    [System.IO.File]::WriteAllText($summaryPath, ($history | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
}

Write-Host "[3/3] 完成！" -ForegroundColor Green
Write-Host ("  專案路徑：{0}" -f $destRaw)
Write-Host ("  耗時：{0} 秒（Robocopy ExitCode={1}{2}）" -f $elapsedSec, $exitCode, $(if (-not $DryRun -and $speedMBs -gt 0) { "，表觀速率 ~$speedMBs MB/s" } else { "" }))
Write-Host ("  詳細紀錄：{0}" -f $logFile)
