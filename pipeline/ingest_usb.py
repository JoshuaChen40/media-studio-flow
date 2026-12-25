#!/usr/bin/env python3
"""跨平台隨身碟高速、低資源媒體匯入工具（Windows 10/11 & macOS 通用）。

- Windows 10/11：呼叫原生 robocopy.exe（/J 非緩衝 I/O 省 RAM + /MT:4 多執行緒 + 增量續傳）
- macOS：呼叫原生 rsync（低資源增量續傳）並自動掃描 /Volumes/ 隨身碟
- 僅複製照片與影片素材，自動排除系統垃圾檔；目標 01_raw/ 保留子資料夾不覆蓋同名檔。

用法：
  python pipeline/ingest_usb.py --list-drives
  python pipeline/ingest_usb.py --source "E:\\DCIM" --project 20261223_vlog --dry-run
  python pipeline/ingest_usb.py --source "/Volumes/USB/DCIM" --project 20261223_vlog
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402

PHOTO_EXTS = {
    ".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp",
    ".tif", ".tiff", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".rw2", ".orf", ".raf",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".mts", ".m2ts", ".mxf",
    ".webm", ".m4v", ".3gp", ".insv", ".lrv",
}
IGNORE_DIRS = {
    "System Volume Information", "$RECYCLE.BIN", ".Spotlight-V100",
    ".Trashes", "__MACOSX", ".fseventsd",
}
IGNORE_FILES = {"Thumbs.db", ".DS_Store"}


def list_external_drives() -> None:
    os_name = platform.system()
    print("=== 目前偵測到的卸除式磁碟 / 外接磁碟 ===")
    if os_name == "Windows":
        cmd = [
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_LogicalDisk | Where-Object { $_.DriveType -in @(2,3) -and $_.DeviceID -ne 'C:' } | "
            "ForEach-Object { $f=[math]::Round($_.FreeSpace/1GB,2); $s=[math]::Round($_.Size/1GB,2); "
            "$t=if($_.DriveType -eq 2){'USB 隨身碟'}else{'外接/資料磁碟'}; "
            "Write-Output ('  ' + $_.DeviceID + '\\  [' + $t + ']  標籤: ' + $_.VolumeName + '  容量: ' + $s + ' GB (剩餘 ' + $f + ' GB)') }",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = res.stdout.strip()
        print(out if out else "  目前未偵測到 C: 以外的隨身碟或外接磁碟，請插上隨身碟後重試。")
    elif os_name == "Darwin":
        vols = Path("/Volumes")
        found = []
        if vols.exists():
            for p in sorted(vols.iterdir()):
                if p.name.startswith(".") or p.name == "Macintosh HD":
                    continue
                if p.is_dir():
                    try:
                        usage = shutil.disk_usage(p)
                        found.append(
                            f"  {p}  容量: {usage.total / (1024**3):.2f} GB (剩餘 {usage.free / (1024**3):.2f} GB)"
                        )
                    except OSError:
                        found.append(f"  {p}")
        print("\n".join(found) if found else "  目前在 /Volumes/ 下未偵測到外接隨身碟，請插上隨身碟後重試。")
    else:
        print("  請檢查 /media 或 /mnt 下的掛載路徑。")


def scan_media(source: Path) -> tuple[list[Path], int, int, int]:
    files: list[Path] = []
    photos = 0
    videos = 0
    total_bytes = 0
    for root, dirs, filenames in os.walk(source):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
        for fname in filenames:
            if fname.startswith("._") or fname in IGNORE_FILES:
                continue
            ext = Path(fname).suffix.lower()
            if ext in PHOTO_EXTS or ext in VIDEO_EXTS:
                fp = Path(root) / fname
                try:
                    sz = fp.stat().st_size
                except OSError:
                    continue
                files.append(fp)
                total_bytes += sz
                if ext in PHOTO_EXTS:
                    photos += 1
                else:
                    videos += 1
    return files, photos, videos, total_bytes


def copy_windows_robocopy(source: Path, dest: Path, threads: int, dry_run: bool, log_file: Path) -> int:
    patterns = [f"*{ext}" for ext in sorted(PHOTO_EXTS | VIDEO_EXTS)]
    cmd = [
        "robocopy.exe",
        str(source),
        str(dest),
        *patterns,
        "/S",
        "/J",
        f"/MT:{threads}",
        "/COPY:DAT",
        "/DCOPY:T",
        "/R:2",
        "/W:2",
        "/XD", "System Volume Information", "$RECYCLE.BIN", ".Spotlight-V100", ".Trashes", "__MACOSX",
        "/XF", "._*", "Thumbs.db", ".DS_Store",
        "/NP",
        f"/UNILOG+:{log_file}",
    ]
    if dry_run:
        cmd.append("/L")
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode >= 8:
        raise RuntimeError(f"Robocopy 發生錯誤（ExitCode={res.returncode}），請檢查：{log_file}")
    return res.returncode


def copy_macos_rsync(source: Path, dest: Path, files: list[Path], dry_run: bool, log_file: Path) -> int:
    rsync_bin = shutil.which("rsync")
    if rsync_bin:
        rel_list = log_file.parent / "ingest_filelist.txt"
        rel_lines = [fp.relative_to(source).as_posix() for fp in files]
        rel_list.write_text("\n".join(rel_lines) + "\n", encoding="utf-8")
        cmd = [
            rsync_bin,
            "-rt",
            "--files-from", str(rel_list),
            str(source) + "/",
            str(dest) + "/",
        ]
        if dry_run:
            cmd.insert(1, "-n")
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        log_file.write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
        if res.returncode != 0:
            raise RuntimeError(f"rsync 發生錯誤（ExitCode={res.returncode}）：{res.stderr.strip()}")
        return res.returncode

    # 純 Python 串流增量備援（無 rsync 時仍可用）
    copied = 0
    for fp in files:
        rel = fp.relative_to(source)
        target = dest / rel
        if target.exists():
            s1, s2 = fp.stat(), target.stat()
            if s1.st_size == s2.st_size and abs(s1.st_mtime - s2.st_mtime) < 2:
                continue
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, target)
            copied += 1
    log_file.write_text(f"Python fallback copied {copied} files.\n", encoding="utf-8")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="隨身碟高速低資源媒體匯入（Win10 & macOS 通用）")
    parser.add_argument("--list-drives", action="store_true", help="列出目前接上的隨身碟")
    parser.add_argument("--source", help="隨身碟來源資料夾路徑（例：E:\\DCIM 或 /Volumes/USB/DCIM）")
    parser.add_argument("--project", help="目標專案名稱（例：20261223_my_video）")
    parser.add_argument("--threads", type=int, default=4, help="Windows Robocopy 執行緒數（預設 4）")
    parser.add_argument("--dry-run", action="store_true", help="只預覽統計，不實際複製")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    if args.list_drives or (not args.source and not args.project):
        list_external_drives()
        if not args.list_drives:
            print("\n【新手使用提醒】")
            print("  1. 先看上面列出的隨身碟路徑（Win10 如 E:\\，Mac 如 /Volumes/USB）。")
            print("  2. 直接跟 Antigravity 說：「幫我把隨身碟的資料夾匯入到專案 20261223_我的影片」。")
            print("  3. 原檔存入 01_raw/ 後會永久唯讀保護，不會被刪除。")
        return 0

    if not args.source or not args.project:
        print("【使用提醒】請同時提供 --source（隨身碟資料夾）與 --project（專案名稱）。")
        print("  不知道隨身碟路徑？先跑：python pipeline/ingest_usb.py --list-drives")
        return 1

    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        print(f"【找不到資料夾】路徑不存在：{source}")
        print("  請確認隨身碟已插緊，或跑 --list-drives 查看正確磁碟路徑。")
        return 1

    project_root = create_project(args.project, Path(args.workspace))
    dest_raw = project_root / "01_raw"
    cache_dir = project_root / "06_work_cache"
    log_file = cache_dir / "ingest.log"

    print(f"[1/3] 掃描來源資料夾媒體檔案：{source}")
    files, photos, videos, total_bytes = scan_media(source)
    total_mb = total_bytes / (1024 ** 2)
    total_gb = total_bytes / (1024 ** 3)
    print(f"  找到照片：{photos} 張｜影片：{videos} 支｜合計：{len(files)} 個媒體檔（約 {total_mb:.1f} MB / {total_gb:.3f} GB）")

    if not files:
        print("來源資料夾中沒有符合的照片或影片素材，結束作業。")
        return 0

    free_bytes = shutil.disk_usage(dest_raw).free
    needed_bytes = int(total_bytes * 1.1)
    if free_bytes < needed_bytes:
        print(
            f"【空間不足】目標磁碟需要至少 {needed_bytes / (1024**3):.2f} GB（含 10% 緩衝），"
            f"目前僅剩 {free_bytes / (1024**3):.2f} GB。"
        )
        return 2

    mode_label = "DryRun 預覽模式（不寫入檔案）" if args.dry_run else f"開始高速匯入至：{dest_raw}"
    print(f"[2/3] {mode_label}（已存在相同檔會自動跳過）...")

    t0 = time.perf_counter()
    if platform.system() == "Windows":
        exit_code = copy_windows_robocopy(source, dest_raw, max(1, min(16, args.threads)), args.dry_run, log_file)
        engine = f"robocopy /J /MT:{args.threads}"
    else:
        exit_code = copy_macos_rsync(source, dest_raw, files, args.dry_run, log_file)
        engine = "rsync"
    elapsed = round(time.perf_counter() - t0, 2)

    if not args.dry_run:
        summary_path = cache_dir / "ingest_summary.json"
        history = []
        if summary_path.exists():
            try:
                old = json.loads(summary_path.read_text(encoding="utf-8"))
                history = old if isinstance(old, list) else [old]
            except Exception:
                history = []
        history.append(
            {
                "timestamp": datetime.now().astimezone().isoformat(),
                "os": platform.system(),
                "engine": engine,
                "project": args.project,
                "source": source.as_posix(),
                "destination_rel": "01_raw",
                "photos_detected": photos,
                "videos_detected": videos,
                "total_bytes": total_bytes,
                "elapsed_seconds": elapsed,
                "exit_code": exit_code,
            }
        )
        summary_path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    speed = f"，表觀速率 ~{total_mb / elapsed:.1f} MB/s" if (elapsed > 0 and not args.dry_run and total_mb > 0) else ""
    print("[3/3] 完成！")
    print(f"  專案路徑：{dest_raw}")
    print(f"  引擎：{engine}｜耗時：{elapsed} 秒{speed}")
    print(f"  下一步：可請 AI 執行「02_qc 過曝／模糊自動質檢與軟刪除」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
