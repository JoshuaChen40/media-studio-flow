#!/usr/bin/env python3
"""前置質檢關卡：過曝／偏暗／失焦偵測 → 自動修正 → 軟刪除（硬連結＋清單）。

核心鐵律：
  - 01_raw/ 永遠唯讀原封不動，絕不刪除或覆寫原檔。
  - 優質素材（pass）與淘汰素材（_soft_deleted）預設以硬連結（跨磁碟退回符號連結／指標檔）
    加上 qc_manifest.json 呈現，不佔兩倍硬碟空間，隨時可一鍵救回。
  - 輕度過曝、偏暗或微軟焦素材（fixed）由 FFmpeg / OpenCV 自動修正並輸出至 02_qc/fixed/，
    同時在 02_qc/_previews/ 產出前後對比縮圖供快速確認。

用法：
  python pipeline/media_qc.py --project 20261223_my_video
  python pipeline/media_qc.py --project 20261223_my_video --restore "01_raw/100MEDIA/VID_0001.mp4"
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402
from photo_enhance import (  # noqa: E402
    analyze_color_cast,
    detect_tilt_angle,
    enhance_single_photo,
    load_photo_exif_upright,
)

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".mts", ".m2ts", ".mxf", ".webm", ".m4v", ".3gp"}


def find_ffmpeg() -> str:
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    # Windows winget 預設連結位置備援
    candidate = Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe"
    if candidate.exists():
        return str(candidate)
    raise RuntimeError("找不到 ffmpeg，請先執行 setup_win.cmd（Windows）或 setup_mac.sh（macOS）。")


def file_signature(fp: Path) -> str:
    st = fp.stat()
    raw = f"{fp.name}|{st.st_size}|{int(st.st_mtime)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def safe_link_or_pointer(src: Path, dst: Path) -> str:
    """在 02_qc/pass 或 02_qc/_soft_deleted 建立連結而不複製原檔。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        try:
            os.symlink(src, dst)
            return "symlink"
        except OSError:
            ptr = dst.with_suffix(dst.suffix + ".pointer.txt")
            ptr.write_text(f"Original (read-only): {src.as_posix()}\n", encoding="utf-8")
            return "pointer"


def compute_frame_metrics(bgr: np.ndarray) -> dict:
    h, w = bgr.shape[:2]
    if w > 480:
        scale = 480.0 / w
        bgr = cv2.resize(bgr, (480, max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    total = float(gray.size)
    over_ratio = float(np.sum(gray >= 245) / total)
    under_ratio = float(np.sum(gray <= 18) / total)
    mean_luma = float(np.mean(gray))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return {
        "over_ratio": round(over_ratio, 4),
        "under_ratio": round(under_ratio, 4),
        "mean_luma": round(mean_luma, 2),
        "sharpness": round(lap_var, 2),
    }


def sample_video_frames(video_path: Path, ffmpeg_bin: str, fps: float = 2.0, max_frames: int = 24) -> list[np.ndarray]:
    """低解析度快速抽幀（480px 寬、2fps），大幅加速影片質檢。"""
    w_target = 480
    # 先探測原片長寬比，確保偶數高度
    ffprobe_bin = str(Path(ffmpeg_bin).with_name("ffprobe" + Path(ffmpeg_bin).suffix))
    if not Path(ffprobe_bin).exists():
        ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
    probe = subprocess.run(
        [ffprobe_bin, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video_path)],
        capture_output=True, text=True,
    )
    h_target = 270
    if probe.returncode == 0 and "x" in probe.stdout:
        try:
            vw, vh = [int(x) for x in probe.stdout.strip().splitlines()[0].split("x")[:2]]
            if vw > 0 and vh > 0:
                h_target = max(2, int(round(vh * (w_target / vw))) // 2 * 2)
        except ValueError:
            pass

    cmd = [
        ffmpeg_bin, "-v", "error", "-i", str(video_path),
        "-vf", f"fps={fps},scale={w_target}:{h_target}",
        "-frames:v", str(max_frames),
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        return []

    frame_bytes = w_target * h_target * 3
    count = len(res.stdout) // frame_bytes
    frames = []
    for i in range(count):
        chunk = res.stdout[i * frame_bytes : (i + 1) * frame_bytes]
        arr = np.frombuffer(chunk, dtype=np.uint8).reshape((h_target, w_target, 3)).copy()
        frames.append(arr)
    return frames


def classify_metrics(m: dict, media_type: str = "photo") -> tuple[str, list[str], list[str]]:
    """回傳 (status, reasons, fix_actions)。status 為 PASS / FIXED / SOFT_DELETED。"""
    reasons: list[str] = []
    actions: list[str] = []

    over = m["over_ratio"]
    under = m["under_ratio"]
    luma = m["mean_luma"]
    sharp = m["sharpness"]
    tilt_deg = float(m.get("tilt_deg", 0.0))
    b_shift = float(m.get("b_shift", 0.0))
    a_shift = float(m.get("a_shift", 0.0))
    exif_rotated = bool(m.get("exif_rotated", False))

    # 嚴重瑕疵 → 軟刪除（救不回來）
    if over >= 0.42:
        reasons.append(f"嚴重過曝死白（高光區 {over*100:.1f}%）")
    if luma <= 18.0 or under >= 0.78:
        reasons.append(f"嚴重過暗欠曝（平均亮度 {luma:.1f}）")
    if sharp < 22.0:
        reasons.append(f"嚴重失焦／模糊（清晰度 {sharp:.1f}）")

    if reasons:
        return "SOFT_DELETED", reasons, []

    # 輕度／中度瑕疵 → 自動修正
    if over >= 0.14 or luma >= 215.0:
        reasons.append(f"輕度過曝（高光區 {over*100:.1f}%，亮度 {luma:.1f}）")
        actions.append("recover_highlights")
    elif luma < 58.0 or under >= 0.45:
        reasons.append(f"輕度偏暗（平均亮度 {luma:.1f}）")
        actions.append("lift_shadows")

    if sharp < 55.0:
        reasons.append(f"輕微軟焦（清晰度 {sharp:.1f}）")
        actions.append("mild_sharpen")

    # 照片專屬進階修復：EXIF 方向、歪斜拉正、過黃／過藍色偏白平衡校正
    if media_type == "photo":
        if exif_rotated:
            reasons.append("EXIF 方向旋轉需拉正")
            actions.append("straighten")

        if abs(tilt_deg) >= 1.2:
            reasons.append(f"畫面歪斜（{tilt_deg:+.1f}°）")
            if "straighten" not in actions:
                actions.append("straighten")

        if b_shift >= 7.5:
            reasons.append(f"色偏過黃（b={b_shift:+.1f}）")
            actions.append("fix_white_balance")
        elif b_shift <= -7.5:
            reasons.append(f"色偏過藍（b={b_shift:+.1f}）")
            actions.append("fix_white_balance")
        elif abs(a_shift) >= 6.5:
            reasons.append(f"紅綠色偏（a={a_shift:+.1f}）")
            actions.append("fix_white_balance")

    if actions:
        return "FIXED", reasons, actions
    return "PASS", ["曝光正常、對焦清晰、水平與白平衡良好"], []


def build_ffmpeg_vf(actions: list[str]) -> str:
    filters = []
    if "recover_highlights" in actions:
        filters.append("eq=brightness=-0.08:contrast=1.08:gamma=0.84")
    if "lift_shadows" in actions:
        filters.append("eq=brightness=0.09:contrast=1.06:gamma=1.22")
    if "mild_sharpen" in actions:
        filters.append("unsharp=5:5:0.85:5:5:0.0")
    return ",".join(filters) if filters else "null"


def fix_photo(src: Path, dst: Path, actions: list[str]) -> np.ndarray | None:
    """整合 photo_enhance：自動執行 EXIF/歪斜拉正無黑邊裁切、過黃過藍白平衡校正、曝光與自然銳化潤飾。"""
    _, after, _ = enhance_single_photo(
        src,
        dst,
        recover_highlights=("recover_highlights" in actions),
        lift_shadows=("lift_shadows" in actions),
        mild_sharpen=("mild_sharpen" in actions),
        always_polish=True,
    )
    return after


def fix_video(src: Path, dst: Path, actions: list[str], ffmpeg_bin: str) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    vf = build_ffmpeg_vf(actions)
    cmd = [
        ffmpeg_bin, "-y", "-v", "error", "-i", str(src),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True)
    return res.returncode == 0 and dst.exists()


def save_preview(img_before: np.ndarray, preview_path: Path, img_after: np.ndarray | None = None, label: str = "") -> None:
    def _resize(im: np.ndarray, w: int = 420) -> np.ndarray:
        h, ow = im.shape[:2]
        return cv2.resize(im, (w, max(2, int(h * w / ow))), interpolation=cv2.INTER_AREA)

    b = _resize(img_before)
    if img_after is not None:
        a = _resize(img_after)
        h = min(b.shape[0], a.shape[0])
        canvas = np.hstack([b[:h], a[:h]])
    else:
        canvas = b

    if label:
        cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 28), (20, 20, 20), -1)
        cv2.putText(canvas, label[:60], (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

    preview_path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
    if ok:
        buf.tofile(str(preview_path))


def write_report(project_root: Path, manifest: dict) -> None:
    s = manifest["summary"]
    lines = [
        f"# 素材質檢與軟刪除報告（{manifest['project']}）",
        "",
        f"- **更新時間**：{manifest['updated_at']}",
        f"- **原檔保護**：`01_raw/` 維持唯讀原封不動，沒有任何檔案被硬刪除。",
        f"- **統計**：共 {s['total']} 檔｜🟢 優質 `{s['pass']}`｜🟡 自動修復 `{s['fixed']}`｜🔴 軟刪除隔離 `{s['soft_deleted']}`",
        "",
        "| 狀態 | 類型 | 原始檔案（`01_raw`） | 使用檔案 | 指標（高光% / 亮度 / 清晰度 / 歪斜° / 色偏b） | 判定說明 |",
        "|---|---|---|---|---|---|",
    ]
    badge = {"PASS": "🟢 PASS", "FIXED": "🟡 FIXED", "SOFT_DELETED": "🔴 SOFT_DELETED"}
    for it in manifest["items"]:
        m = it.get("metrics", {})
        metric_str = (
            f"{m.get('over_ratio', 0)*100:.1f}% / {m.get('mean_luma', 0):.0f} / "
            f"{m.get('sharpness', 0):.0f} / {m.get('tilt_deg', 0.0):+.1f}° / {m.get('b_shift', 0.0):+.1f}"
        )
        lines.append(
            f"| {badge.get(it['status'], it['status'])} | {it['media_type']} | `{it['raw_rel']}` | "
            f"`{it['active_rel']}` | {metric_str} | {'；'.join(it['reasons'])} |"
        )
    lines.extend([
        "",
        "## 如何救回被軟刪除的檔案？",
        "若某支被標為 `SOFT_DELETED` 的素材內容很重要，只要跟 AI 說：",
        "> 「幫我把 `<檔案路徑>` 從軟刪除清單救回來」",
        "或執行：",
        "```bash",
        f"python pipeline/media_qc.py --project {manifest['project']} --restore \"01_raw/...\"",
        "```",
    ])
    (project_root / "02_qc" / "qc_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def restore_item(project_root: Path, target_rel: str) -> int:
    manifest_path = project_root / "02_qc" / "qc_manifest.json"
    if not manifest_path.exists():
        print("找不到 02_qc/qc_manifest.json，請先執行質檢。")
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    norm = target_rel.replace("\\", "/").lstrip("./")
    found = None
    for it in manifest["items"]:
        if it["raw_rel"] == norm or it["raw_rel"].endswith("/" + norm) or Path(it["raw_rel"]).name == norm:
            found = it
            break
    if not found:
        print(f"在質檢清單中找不到符合的檔案：{target_rel}")
        return 1

    raw_abs = project_root / found["raw_rel"]
    rel_inside_raw = Path(found["raw_rel"]).relative_to("01_raw")
    old_soft = project_root / "02_qc" / "_soft_deleted" / rel_inside_raw
    if old_soft.exists() or old_soft.is_symlink():
        old_soft.unlink()
    pass_dst = project_root / "02_qc" / "pass" / rel_inside_raw
    link_kind = safe_link_or_pointer(raw_abs, pass_dst)

    found["status"] = "PASS"
    found["active_rel"] = (Path("02_qc/pass") / rel_inside_raw).as_posix()
    found["link_kind"] = link_kind
    found["reasons"].append("使用者手動自軟刪除救回")

    items = manifest["items"]
    manifest["summary"] = {
        "total": len(items),
        "pass": sum(1 for x in items if x["status"] == "PASS"),
        "fixed": sum(1 for x in items if x["status"] == "FIXED"),
        "soft_deleted": sum(1 for x in items if x["status"] == "SOFT_DELETED"),
    }
    manifest["updated_at"] = datetime.now().astimezone().isoformat()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(project_root, manifest)
    print(f"已成功救回：{found['raw_rel']} → {found['active_rel']}")
    return 0


def run_qc(project_name: str, workspace_root: Path, no_fix: bool = False) -> int:
    project_root = create_project(project_name, workspace_root)
    raw_dir = project_root / "01_raw"
    qc_dir = project_root / "02_qc"
    cache_path = project_root / "06_work_cache" / "qc_cache.json"
    ffmpeg_bin = find_ffmpeg()

    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    media_files = sorted(
        p for p in raw_dir.rglob("*")
        if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in (PHOTO_EXTS | VIDEO_EXTS)
    )
    if not media_files:
        print(f"【提示】{raw_dir} 目前沒有照片或影片，請先執行隨身碟匯入（ingest_usb.py）。")
        return 0

    items = []
    print(f"開始質檢 {len(media_files)} 個素材（01_raw 唯讀保護，低解析度快速抽幀）...")
    for idx, fp in enumerate(media_files, 1):
        rel_inside_raw = fp.relative_to(raw_dir)
        raw_rel = (Path("01_raw") / rel_inside_raw).as_posix()
        ext = fp.suffix.lower()
        media_type = "photo" if ext in PHOTO_EXTS else "video"
        sig = file_signature(fp)

        rep_frame = None
        if sig in cache and cache[sig].get("raw_rel") == raw_rel and "b_shift" in cache[sig].get("metrics", {}):
            metrics = cache[sig]["metrics"]
        else:
            if media_type == "photo":
                img, exif_rotated = load_photo_exif_upright(fp)
                if img is None:
                    metrics = {
                        "over_ratio": 0.0, "under_ratio": 1.0, "mean_luma": 0.0,
                        "sharpness": 0.0, "tilt_deg": 0.0, "b_shift": 0.0, "a_shift": 0.0,
                    }
                else:
                    rep_frame = img
                    metrics = compute_frame_metrics(img)
                    tilt_deg, tilt_conf = detect_tilt_angle(img)
                    cast = analyze_color_cast(img)
                    metrics.update({
                        "exif_rotated": exif_rotated,
                        "tilt_deg": tilt_deg,
                        "tilt_conf": tilt_conf,
                        "b_shift": cast["b_shift"],
                        "a_shift": cast["a_shift"],
                    })
            else:
                frames = sample_video_frames(fp, ffmpeg_bin)
                if not frames:
                    metrics = {
                        "over_ratio": 0.0, "under_ratio": 1.0, "mean_luma": 0.0,
                        "sharpness": 0.0, "tilt_deg": 0.0, "b_shift": 0.0, "a_shift": 0.0,
                    }
                else:
                    scored = [compute_frame_metrics(fr) for fr in frames]
                    rep_frame = frames[len(frames) // 2]
                    cast = analyze_color_cast(rep_frame)
                    metrics = {
                        "over_ratio": round(float(np.percentile([x["over_ratio"] for x in scored], 75)), 4),
                        "under_ratio": round(float(np.percentile([x["under_ratio"] for x in scored], 75)), 4),
                        "mean_luma": round(float(np.median([x["mean_luma"] for x in scored])), 2),
                        "sharpness": round(float(np.median([x["sharpness"] for x in scored])), 2),
                        "tilt_deg": 0.0,
                        "b_shift": cast["b_shift"],
                        "a_shift": cast["a_shift"],
                    }
            cache[sig] = {"raw_rel": raw_rel, "metrics": metrics}

        status, reasons, actions = classify_metrics(metrics, media_type=media_type)
        if no_fix and status == "FIXED":
            status = "PASS"
            actions = []

        preview_rel = ""
        link_kind = "none"
        if status == "PASS":
            dst = qc_dir / "pass" / rel_inside_raw
            link_kind = safe_link_or_pointer(fp, dst)
            active_rel = (Path("02_qc/pass") / rel_inside_raw).as_posix()
        elif status == "FIXED":
            dst = qc_dir / "fixed" / rel_inside_raw
            ok_fix = False
            fixed_frame = None
            if media_type == "photo":
                fixed_frame = fix_photo(fp, dst, actions)
                ok_fix = fixed_frame is not None and dst.exists()
            else:
                ok_fix = fix_video(fp, dst, actions, ffmpeg_bin)
                if ok_fix:
                    ff_frames = sample_video_frames(dst, ffmpeg_bin, fps=1.0, max_frames=3)
                    if ff_frames:
                        fixed_frame = ff_frames[len(ff_frames) // 2]
            if ok_fix:
                active_rel = (Path("02_qc/fixed") / rel_inside_raw).as_posix()
                if rep_frame is None and media_type == "photo":
                    rep_frame = cv2.imdecode(np.fromfile(str(fp), dtype=np.uint8), cv2.IMREAD_COLOR)
                elif rep_frame is None and media_type == "video":
                    vf = sample_video_frames(fp, ffmpeg_bin, fps=1.0, max_frames=3)
                    rep_frame = vf[len(vf) // 2] if vf else None
                if rep_frame is not None:
                    pv = qc_dir / "_previews" / f"fixed_{fp.stem}.jpg"
                    save_preview(rep_frame, pv, fixed_frame, label=f"BEFORE | AFTER ({fp.name})")
                    preview_rel = pv.relative_to(project_root).as_posix()
            else:
                # 修復失敗時退回保留原檔連結，避免遺失
                status = "PASS"
                reasons.append("自動修復未成功，保留原檔供人工檢視")
                dst = qc_dir / "pass" / rel_inside_raw
                link_kind = safe_link_or_pointer(fp, dst)
                active_rel = (Path("02_qc/pass") / rel_inside_raw).as_posix()
        else:
            dst = qc_dir / "_soft_deleted" / rel_inside_raw
            link_kind = safe_link_or_pointer(fp, dst)
            active_rel = (Path("02_qc/_soft_deleted") / rel_inside_raw).as_posix()
            if rep_frame is not None:
                pv = qc_dir / "_previews" / f"softdel_{fp.stem}.jpg"
                save_preview(rep_frame, pv, None, label=f"SOFT_DELETED ({fp.name})")
                preview_rel = pv.relative_to(project_root).as_posix()

        print(f"  [{idx}/{len(media_files)}] {status:<12} {raw_rel}  ({'; '.join(reasons)})")
        items.append(
            {
                "raw_rel": raw_rel,
                "active_rel": active_rel,
                "media_type": media_type,
                "status": status,
                "link_kind": link_kind,
                "actions": actions,
                "reasons": reasons,
                "metrics": metrics,
                "preview_rel": preview_rel,
            }
        )

    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {
        "project": project_name,
        "raw_readonly": True,
        "soft_delete": "link_and_manifest_only",
        "updated_at": datetime.now().astimezone().isoformat(),
        "summary": {
            "total": len(items),
            "pass": sum(1 for x in items if x["status"] == "PASS"),
            "fixed": sum(1 for x in items if x["status"] == "FIXED"),
            "soft_deleted": sum(1 for x in items if x["status"] == "SOFT_DELETED"),
        },
        "items": items,
    }
    (qc_dir / "qc_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(project_root, manifest)

    s = manifest["summary"]
    print(f"\n質檢完成！🟢 優質 {s['pass']}｜🟡 自動修復 {s['fixed']}｜🔴 軟刪除 {s['soft_deleted']}")
    print(f"報告路徑：{qc_dir / 'qc_report.md'}")
    print("下一步：請確認 02_qc/qc_report.md 與 00_brief_and_plan/plan_confirm.md，拍板後即可進入剪輯與字幕！")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="前置素材質檢：過曝/模糊偵測、自動修正與軟刪除（Win10 & macOS）")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    parser.add_argument("--no-fix", action="store_true", help="僅檢測分類，不進行自動修復")
    parser.add_argument("--restore", help="從軟刪除清單救回指定檔案（相對路徑或檔名）")
    args = parser.parse_args()

    if args.restore:
        proj_root = Path(args.workspace) / "projects" / args.project
        return restore_item(proj_root, args.restore)
    return run_qc(args.project, Path(args.workspace), no_fix=args.no_fix)


if __name__ == "__main__":
    raise SystemExit(main())
