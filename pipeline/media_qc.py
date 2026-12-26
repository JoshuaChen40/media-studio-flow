#!/usr/bin/env python3
"""前置質檢關卡：過曝／偏暗／失焦偵測 → 自動修正 → 軟刪除（硬連結＋清單）。

核心鐵律：
  - 01_raw/ 永遠唯讀原封不動，絕不刪除或覆寫原檔。
  - 優質素材（pass）與淘汰素材（_soft_deleted）預設以硬連結（跨磁碟退回符號連結／指標檔）
    加上 qc_manifest.json 呈現，不佔兩倍硬碟空間，隨時可一鍵救回。
  - 輕度過曝、偏暗、微軟焦、安全範圍內歪斜或色偏素材（fixed）由 FFmpeg / OpenCV 自動修正並輸出至 02_qc/fixed/，
    同時在 02_qc/_previews/ 產出前後對比縮圖供快速確認。
  - 支援多核心平行處理（--workers，預設最多 4 核心兼顧 24MP 記憶體安全）與「可救援微光氛圍照」偵測提示。

用法：
  python pipeline/media_qc.py --project 20261223_my_video
  python pipeline/media_qc.py --project 20261223_my_video --workers 4
  python pipeline/media_qc.py --project 20261223_my_video --restore "01_raw/100MEDIA/VID_0001.mp4"
"""
import argparse
import concurrent.futures
import gc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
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
    is_safe_auto_straighten,
    load_photo_exif_upright,
)

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".mts", ".m2ts", ".mxf", ".webm", ".m4v", ".3gp"}


def find_ffmpeg() -> str:
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    # Windows WinGet Links 與 Packages/Gyan.FFmpeg* 完整備援
    candidates = [
        Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe",
        Path("/opt/homebrew/bin/ffmpeg"),
        Path("/usr/local/bin/ffmpeg"),
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    winget_pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    if winget_pkgs.is_dir():
        for pkg in sorted(winget_pkgs.glob("Gyan.FFmpeg*"), reverse=True):
            for exe in sorted(pkg.rglob("ffmpeg.exe")):
                if exe.is_file():
                    return str(exe)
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
    ptr = dst.with_suffix(dst.suffix + ".pointer.txt")
    if ptr.exists():
        ptr.unlink()
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        try:
            os.symlink(src, dst)
            return "symlink"
        except OSError:
            ptr.write_text(f"Original (read-only): {src.as_posix()}\n", encoding="utf-8")
            return "pointer"


def compute_frame_metrics(bgr: np.ndarray) -> dict:
    h, w = bgr.shape[:2]
    if w > 480:
        scale = 480.0 / w
        small = cv2.resize(bgr, (480, max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
    else:
        small = bgr
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    total = float(gray.size)
    over_ratio = float(np.sum(gray >= 245) / total)
    under_ratio = float(np.sum(gray <= 18) / total)
    mean_luma = float(np.mean(gray))
    p995_luma = float(np.percentile(gray, 99.5))
    lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return {
        "width": int(w),
        "height": int(h),
        "over_ratio": round(over_ratio, 4),
        "under_ratio": round(under_ratio, 4),
        "mean_luma": round(mean_luma, 2),
        "p995_luma": round(p995_luma, 2),
        "sharpness": round(lap_var, 2),
    }


def sample_video_frames(video_path: Path, ffmpeg_bin: str, fps: float = 2.0, max_frames: int = 24) -> list[np.ndarray]:
    """低解析度快速抽幀（480px 寬、2fps），大幅加速影片質檢。"""
    w_target = 480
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


def is_rescuable_lowlight(m: dict, media_type: str = "photo") -> bool:
    """判斷被判為過暗軟刪除的照片，是否具有可線性光救援的微光／燭光氛圍。"""
    if media_type != "photo":
        return False
    over = float(m.get("over_ratio", 0.0))
    luma = float(m.get("mean_luma", 0.0))
    under = float(m.get("under_ratio", 0.0))
    p995 = float(m.get("p995_luma", 0.0))
    sharp = float(m.get("sharpness", 0.0))
    if over >= 0.42:
        return False
    is_dark = (luma <= 18.0 or under >= 0.78)
    if not is_dark:
        return False
    # 具備足夠高光光源（如燭火／舞台光）或本身有一定清晰度，即值得人工檢視以線性白平衡救援
    return (p995 >= 85.0 and sharp >= 16.0) or (sharp >= 22.0 and luma >= 4.0)


def classify_metrics(m: dict, media_type: str = "photo", no_straighten: bool = False) -> tuple[str, list[str], list[str]]:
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
    w = int(m.get("width", 0))
    h = int(m.get("height", 0))

    # 嚴重瑕疵 → 軟刪除（救不回來，或微光需客製線性救援）
    if over >= 0.42:
        reasons.append(f"嚴重過曝死白（高光區 {over*100:.1f}%）")
    if luma <= 18.0 or under >= 0.78:
        reasons.append(f"嚴重過暗欠曝（平均亮度 {luma:.1f}）")
    if sharp < 22.0:
        reasons.append(f"嚴重失焦／模糊（清晰度 {sharp:.1f}）")

    if reasons:
        if is_rescuable_lowlight(m, media_type=media_type):
            reasons.append("疑似可客製救援之燭光／微光氛圍照（建議檢視並用 photo_rescue.py 救援）")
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

    # 照片專屬進階修復：EXIF 方向、安全範圍歪斜拉正、過黃／過藍色偏白平衡校正
    if media_type == "photo":
        if exif_rotated:
            reasons.append("EXIF 方向旋轉需拉正")
            actions.append("straighten")

        if not no_straighten and abs(tilt_deg) >= 1.2:
            safe_ok = True
            if w > 0 and h > 0:
                safe_ok, _ = is_safe_auto_straighten(w, h, tilt_deg)
            else:
                safe_ok = abs(tilt_deg) <= 6.5
            if safe_ok:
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


def fix_photo(
    src: Path,
    dst: Path,
    actions: list[str],
    no_straighten: bool = False,
    preloaded_bgr: np.ndarray | None = None,
    preloaded_exif_rotated: bool | None = None,
    precomputed_tilt: tuple[float, float] | None = None,
    precomputed_cast: dict | None = None,
) -> np.ndarray | None:
    """整合 photo_enhance：單次解碼完成 EXIF/安全歪斜拉正、LAB 白平衡、曝光與自然銳化潤飾。"""
    _, after, _ = enhance_single_photo(
        src,
        dst,
        no_straighten=no_straighten,
        recover_highlights=("recover_highlights" in actions),
        lift_shadows=("lift_shadows" in actions),
        mild_sharpen=("mild_sharpen" in actions),
        always_polish=True,
        preloaded_bgr=preloaded_bgr,
        preloaded_exif_rotated=preloaded_exif_rotated,
        precomputed_tilt=precomputed_tilt,
        precomputed_cast=precomputed_cast,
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


def _process_one_media(task: tuple) -> tuple[str, dict, dict]:
    """單一素材質檢與修復工作函式（可供單執行緒或多核心 ProcessPool 執行）。"""
    (
        idx,
        fp_str,
        raw_dir_str,
        project_root_str,
        ffmpeg_bin,
        cached_metrics,
        no_fix,
        no_straighten,
    ) = task
    cv2.setNumThreads(2)

    fp = Path(fp_str)
    raw_dir = Path(raw_dir_str)
    project_root = Path(project_root_str)
    qc_dir = project_root / "02_qc"

    rel_inside_raw = fp.relative_to(raw_dir)
    raw_rel = (Path("01_raw") / rel_inside_raw).as_posix()
    ext = fp.suffix.lower()
    media_type = "photo" if ext in PHOTO_EXTS else "video"
    sig = file_signature(fp)

    rep_frame = None
    exif_rotated = False
    precomputed_tilt: tuple[float, float] | None = None
    precomputed_cast: dict | None = None

    if cached_metrics is not None and "b_shift" in cached_metrics and "p995_luma" in cached_metrics:
        metrics = cached_metrics
        exif_rotated = bool(metrics.get("exif_rotated", False))
        precomputed_tilt = (float(metrics.get("tilt_deg", 0.0)), float(metrics.get("tilt_conf", 0.0)))
        precomputed_cast = {
            "a_shift": float(metrics.get("a_shift", 0.0)),
            "b_shift": float(metrics.get("b_shift", 0.0)),
        }
    else:
        if media_type == "photo":
            img, exif_rotated = load_photo_exif_upright(fp)
            if img is None:
                metrics = {
                    "width": 0, "height": 0, "over_ratio": 0.0, "under_ratio": 1.0,
                    "mean_luma": 0.0, "p995_luma": 0.0, "sharpness": 0.0,
                    "tilt_deg": 0.0, "tilt_conf": 0.0, "b_shift": 0.0, "a_shift": 0.0,
                    "exif_rotated": False,
                }
            else:
                rep_frame = img
                metrics = compute_frame_metrics(img)
                tilt_deg, tilt_conf = detect_tilt_angle(img)
                cast = analyze_color_cast(img)
                precomputed_tilt = (tilt_deg, tilt_conf)
                precomputed_cast = cast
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
                    "width": 0, "height": 0, "over_ratio": 0.0, "under_ratio": 1.0,
                    "mean_luma": 0.0, "p995_luma": 0.0, "sharpness": 0.0,
                    "tilt_deg": 0.0, "tilt_conf": 0.0, "b_shift": 0.0, "a_shift": 0.0,
                }
            else:
                scored = [compute_frame_metrics(fr) for fr in frames]
                rep_frame = frames[len(frames) // 2]
                cast = analyze_color_cast(rep_frame)
                metrics = {
                    "width": scored[0]["width"],
                    "height": scored[0]["height"],
                    "over_ratio": round(float(np.percentile([x["over_ratio"] for x in scored], 75)), 4),
                    "under_ratio": round(float(np.percentile([x["under_ratio"] for x in scored], 75)), 4),
                    "mean_luma": round(float(np.median([x["mean_luma"] for x in scored])), 2),
                    "p995_luma": round(float(np.median([x["p995_luma"] for x in scored])), 2),
                    "sharpness": round(float(np.median([x["sharpness"] for x in scored])), 2),
                    "tilt_deg": 0.0,
                    "tilt_conf": 0.0,
                    "b_shift": cast["b_shift"],
                    "a_shift": cast["a_shift"],
                }

    status, reasons, actions = classify_metrics(metrics, media_type=media_type, no_straighten=no_straighten)
    rescuable_flag = (status == "SOFT_DELETED" and is_rescuable_lowlight(metrics, media_type=media_type))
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
            if rep_frame is None:
                rep_frame, exif_rotated = load_photo_exif_upright(fp)
            fixed_frame = fix_photo(
                fp,
                dst,
                actions,
                no_straighten=no_straighten,
                preloaded_bgr=rep_frame,
                preloaded_exif_rotated=exif_rotated,
                precomputed_tilt=precomputed_tilt,
                precomputed_cast=precomputed_cast,
            )
            ok_fix = fixed_frame is not None and dst.exists()
        else:
            ok_fix = fix_video(fp, dst, actions, ffmpeg_bin)
            if ok_fix:
                ff_frames = sample_video_frames(dst, ffmpeg_bin, fps=1.0, max_frames=3)
                if ff_frames:
                    fixed_frame = ff_frames[len(ff_frames) // 2]
        if ok_fix:
            active_rel = (Path("02_qc/fixed") / rel_inside_raw).as_posix()
            if rep_frame is None and media_type == "video":
                vf = sample_video_frames(fp, ffmpeg_bin, fps=1.0, max_frames=3)
                rep_frame = vf[len(vf) // 2] if vf else None
            if rep_frame is not None:
                pv = qc_dir / "_previews" / f"fixed_{fp.stem}.jpg"
                save_preview(rep_frame, pv, fixed_frame, label=f"BEFORE | AFTER ({fp.name})")
                preview_rel = pv.relative_to(project_root).as_posix()
        else:
            status = "PASS"
            reasons.append("自動修復未成功，保留原檔供人工檢視")
            dst = qc_dir / "pass" / rel_inside_raw
            link_kind = safe_link_or_pointer(fp, dst)
            active_rel = (Path("02_qc/pass") / rel_inside_raw).as_posix()
    else:
        dst = qc_dir / "_soft_deleted" / rel_inside_raw
        link_kind = safe_link_or_pointer(fp, dst)
        active_rel = (Path("02_qc/_soft_deleted") / rel_inside_raw).as_posix()
        if rep_frame is None and media_type == "photo":
            rep_frame, _ = load_photo_exif_upright(fp)
        if rep_frame is not None:
            pv = qc_dir / "_previews" / f"softdel_{fp.stem}.jpg"
            tag = "SOFT_DELETED (RESCUABLE)" if rescuable_flag else "SOFT_DELETED"
            save_preview(rep_frame, pv, None, label=f"{tag} ({fp.name})")
            preview_rel = pv.relative_to(project_root).as_posix()

    item = {
        "raw_rel": raw_rel,
        "active_rel": active_rel,
        "media_type": media_type,
        "status": status,
        "link_kind": link_kind,
        "rescuable_lowlight": rescuable_flag,
        "actions": actions,
        "reasons": reasons,
        "metrics": metrics,
        "preview_rel": preview_rel,
    }
    cache_entry = {"raw_rel": raw_rel, "metrics": metrics}
    del rep_frame
    gc.collect()
    return sig, cache_entry, item


def write_report(project_root: Path, manifest: dict) -> None:
    s = manifest["summary"]
    rescuable_items = [x for x in manifest["items"] if x.get("status") == "SOFT_DELETED" and x.get("rescuable_lowlight")]
    lines = [
        f"# 素材質檢與軟刪除報告（{manifest['project']}）",
        "",
        f"- **更新時間**：{manifest['updated_at']}",
        f"- **原檔保護**：`01_raw/` 維持唯讀原封不動，沒有任何檔案被硬刪除。",
        f"- **統計**：共 {s['total']} 檔｜🟢 優質 `{s['pass']}`｜🟡 自動修復 `{s['fixed']}`｜🔴 軟刪除隔離 `{s['soft_deleted']}`"
        + (f"（其中 🕯️ `{len(rescuable_items)}` 張具燭光／微光可救援潛力）" if rescuable_items else ""),
        "",
    ]
    if rescuable_items:
        names = " ".join(Path(x["raw_rel"]).name for x in rescuable_items[:10])
        lines.extend([
            "## 🕯️ 疑似可救援的微光／燭光氛圍照",
            "以下檔案因整體偏暗被軟刪除，但畫面保有燭光／舞台高光與細節，建議檢視縮圖後以線性白平衡客製救援：",
            "```bash",
            f"python pipeline/photo_rescue.py --project {manifest['project']} --preset candlelight_rescue --files {names}",
            "```",
            "",
        ])

    lines.extend([
        "| 狀態 | 類型 | 原始檔案（`01_raw`） | 使用檔案 | 指標（高光% / 亮度 / 清晰度 / 歪斜° / 色偏b） | 判定說明 |",
        "|---|---|---|---|---|---|",
    ])
    badge = {"PASS": "🟢 PASS", "FIXED": "🟡 FIXED", "SOFT_DELETED": "🔴 SOFT_DELETED"}
    for it in manifest["items"]:
        m = it.get("metrics", {})
        metric_str = (
            f"{m.get('over_ratio', 0)*100:.1f}% / {m.get('mean_luma', 0):.0f} / "
            f"{m.get('sharpness', 0):.0f} / {m.get('tilt_deg', 0.0):+.1f}° / {m.get('b_shift', 0.0):+.1f}"
        )
        st_label = badge.get(it["status"], it["status"])
        if it.get("status") == "SOFT_DELETED" and it.get("rescuable_lowlight"):
            st_label = "🕯️ SOFT_DEL(可救援)"
        lines.append(
            f"| {st_label} | {it['media_type']} | `{it['raw_rel']}` | "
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
    for p in (old_soft, old_soft.with_suffix(old_soft.suffix + ".pointer.txt")):
        if p.exists() or p.is_symlink():
            p.unlink()
    pass_dst = project_root / "02_qc" / "pass" / rel_inside_raw
    link_kind = safe_link_or_pointer(raw_abs, pass_dst)

    found["status"] = "PASS"
    found["active_rel"] = (Path("02_qc/pass") / rel_inside_raw).as_posix()
    found["link_kind"] = link_kind
    found["rescuable_lowlight"] = False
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


def run_qc(
    project_name: str,
    workspace_root: Path,
    no_fix: bool = False,
    no_straighten: bool = False,
    workers: int | None = None,
) -> int:
    t0 = time.perf_counter()
    project_root = create_project(project_name, workspace_root)
    raw_dir = project_root / "01_raw"
    qc_dir = project_root / "02_qc"
    cache_path = project_root / "06_work_cache" / "qc_cache.json"

    media_files = sorted(
        p for p in raw_dir.rglob("*")
        if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in (PHOTO_EXTS | VIDEO_EXTS)
    )
    if not media_files:
        print(f"【提示】{raw_dir} 目前沒有照片或影片，請先執行隨身碟匯入（ingest_usb.py）。")
        return 0

    has_video = any(p.suffix.lower() in VIDEO_EXTS for p in media_files)
    ffmpeg_bin = ""
    if has_video:
        ffmpeg_bin = find_ffmpeg()
    else:
        try:
            ffmpeg_bin = find_ffmpeg()
        except RuntimeError:
            ffmpeg_bin = ""

    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    default_workers = min(4, max(1, os.cpu_count() or 2))
    eff_workers = max(1, int(workers)) if workers is not None else default_workers
    eff_workers = min(eff_workers, len(media_files))

    tasks = []
    for idx, fp in enumerate(media_files, 1):
        rel_inside_raw = fp.relative_to(raw_dir)
        raw_rel = (Path("01_raw") / rel_inside_raw).as_posix()
        sig = file_signature(fp)
        cached_m = cache[sig]["metrics"] if (sig in cache and cache[sig].get("raw_rel") == raw_rel) else None
        tasks.append((
            idx,
            str(fp),
            str(raw_dir),
            str(project_root),
            ffmpeg_bin,
            cached_m,
            no_fix,
            no_straighten,
        ))

    items = []
    print(f"開始質檢 {len(media_files)} 個素材（01_raw 唯讀保護，{eff_workers} 執行緒平行處理）...")
    if eff_workers <= 1 or len(tasks) <= 2:
        for idx, t in enumerate(tasks, 1):
            sig, centry, it = _process_one_media(t)
            cache[sig] = centry
            items.append(it)
            print(f"  [{idx}/{len(tasks)}] {it['status']:<12} {it['raw_rel']}  ({'; '.join(it['reasons'])})", flush=True)
    else:
        done = 0
        with concurrent.futures.ProcessPoolExecutor(max_workers=eff_workers) as ex:
            fut_map = {ex.submit(_process_one_media, t): t[0] for t in tasks}
            for fut in concurrent.futures.as_completed(fut_map):
                sig, centry, it = fut.result()
                cache[sig] = centry
                items.append(it)
                done += 1
                if done <= 10 or done % 25 == 0 or done == len(tasks):
                    print(
                        f"  [{done}/{len(tasks)}] {it['status']:<12} {it['raw_rel']}  "
                        f"({time.perf_counter()-t0:.1f}s)",
                        flush=True,
                    )
        items.sort(key=lambda x: x["raw_rel"])

    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    rescuable_n = sum(1 for x in items if x.get("status") == "SOFT_DELETED" and x.get("rescuable_lowlight"))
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
            "rescuable_lowlight": rescuable_n,
        },
        "items": items,
    }
    (qc_dir / "qc_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(project_root, manifest)

    s = manifest["summary"]
    elapsed = time.perf_counter() - t0
    print(f"\n質檢完成（耗時 {elapsed:.1f}s）！🟢 優質 {s['pass']}｜🟡 自動修復 {s['fixed']}｜🔴 軟刪除 {s['soft_deleted']}")
    if rescuable_n:
        print(f"  🕯️ 其中 {rescuable_n} 張微光／燭光軟刪除照具備救援潛力，詳見 qc_report.md！")
    print(f"報告路徑：{qc_dir / 'qc_report.md'}")
    print("下一步：請確認 02_qc/qc_report.md 與 00_brief_and_plan/plan_confirm.md，拍板後即可進入風格調色、精選或剪輯！")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="前置素材質檢：過曝/模糊偵測、安全自動修正與軟刪除（Win10 & macOS）")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    parser.add_argument("--no-fix", action="store_true", help="僅檢測分類，不進行自動修復")
    parser.add_argument("--no-straighten", action="store_true", help="關閉照片自動歪斜旋轉")
    parser.add_argument("--workers", type=int, default=None, help="平行處理核心數（預設最多 4 核心）")
    parser.add_argument("--restore", help="從軟刪除清單救回指定檔案（相對路徑或檔名）")
    args = parser.parse_args()

    if args.restore:
        proj_root = Path(args.workspace) / "projects" / args.project
        return restore_item(proj_root, args.restore)
    return run_qc(
        args.project,
        Path(args.workspace),
        no_fix=args.no_fix,
        no_straighten=args.no_straighten,
        workers=args.workers,
    )


if __name__ == "__main__":
    raise SystemExit(main())
