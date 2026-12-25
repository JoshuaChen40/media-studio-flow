#!/usr/bin/env python3
"""跨平台照片自動後製修復引擎（Windows 10/11 & macOS 通用）。

核心功能：
  1. EXIF 方向自動拉正（手機／相機直拍橫拍不倒轉）
  2. 照片歪斜自動偵測與拉正（±1.2° ~ ±15° 地平線／建築線加權投票）＋ 最大內接矩形無黑邊裁切
  3. 過黃／過藍色偏自動校正（CIE LAB 空間＋中調權重平滑白平衡，保留自然氛圍不死灰）
  4. 曝光拉回、局部對比（輕度 CLAHE）、自然鮮豔度與銳化潤飾，把問題照變成可直接用的好照片
  5. 嚴守「01_raw/ 唯讀保護」，所有修復結果輸出至 02_qc/fixed/（或指定路徑），並產出 BEFORE | AFTER 對比縮圖

用法：
  # 批次檢查並後製整個專案內所有需要修正的照片
  python pipeline/photo_enhance.py --project 20261223_my_video

  # 單張照片後製（支援手動指定旋轉角度或白平衡強度）
  python pipeline/photo_enhance.py --input "photo.jpg" --out "photo_fixed.jpg"
  python pipeline/photo_enhance.py --input "photo.jpg" --out "photo_fixed.jpg" --angle -3.5 --wb-strength 0.85
"""
import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def load_photo_exif_upright(path: Path) -> tuple[np.ndarray | None, bool]:
    """讀取照片並自動依 EXIF 方向拉正，回傳 (BGR ndarray, 是否曾旋轉EXIF)。"""
    try:
        with Image.open(path) as pil_im:
            exif = pil_im.getexif()
            orient = exif.get(274, 1) if exif else 1
            exif_rotated = orient not in (1, None)
            upright = ImageOps.exif_transpose(pil_im)
            rgb = np.array(upright.convert("RGB"))
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            return bgr, exif_rotated
    except Exception:
        arr = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        return arr, False


def save_photo(bgr: np.ndarray, dst: Path, quality: int = 93) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = dst.suffix.lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        ext = ".jpg"
    params = []
    if ext in {".jpg", ".jpeg"}:
        params = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
    elif ext == ".webp":
        params = [int(cv2.IMWRITE_WEBP_QUALITY), quality]
    ok, buf = cv2.imencode(ext, bgr, params)
    if ok:
        buf.tofile(str(dst))
    return bool(ok)


def detect_tilt_angle(bgr: np.ndarray, max_angle: float = 15.0) -> tuple[float, float]:
    """
    偵測照片整體歪斜角度（度）。
    回傳 (tilt_deg, confidence)：
      - tilt_deg > 0 代表畫面順時針傾斜（右側偏低），需逆時針旋轉 +tilt_deg 拉正
      - tilt_deg < 0 代表畫面逆時針傾斜（左側偏低），需順時針旋轉 tilt_deg 拉正
      - confidence 為 0~1 的共識信度；信度不足時回傳 (0.0, 0.0) 避免誤轉抽象畫面
    """
    h, w = bgr.shape[:2]
    scale = 960.0 / max(w, h) if max(w, h) > 960 else 1.0
    if scale < 1.0:
        small = cv2.resize(bgr, (max(2, int(w * scale)), max(2, int(h * scale))), interpolation=cv2.INTER_AREA)
    else:
        small = bgr

    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    med = float(np.median(blur))
    low = int(max(15, min(80, 0.66 * med)))
    high = int(max(60, min(200, 1.33 * med)))
    edges = cv2.Canny(blur, low, high)

    min_len = max(36, int(min(sh, sw) * 0.12))
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=50, minLineLength=min_len, maxLineGap=14)
    if lines is None or len(lines) == 0:
        return 0.0, 0.0

    angles = []
    weights = []
    lengths = []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        dx = float(x2 - x1)
        dy = float(y2 - y1)
        length = math.hypot(dx, dy)
        if length < min_len:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        # 正規化到 [-90, 90]
        if ang > 90.0:
            ang -= 180.0
        elif ang < -90.0:
            ang += 180.0

        cand = None
        if abs(ang) <= max_angle:
            cand = ang
        elif abs(abs(ang) - 90.0) <= max_angle:
            cand = (ang - 90.0) if ang > 0 else (ang + 90.0)

        if cand is not None:
            angles.append(cand)
            weights.append(length * length)
            lengths.append(length)

    if not angles:
        return 0.0, 0.0

    ang_arr = np.array(angles, dtype=np.float64)
    w_arr = np.array(weights, dtype=np.float64)
    len_arr = np.array(lengths, dtype=np.float64)

    # 加權中位數
    order = np.argsort(ang_arr)
    ang_s = ang_arr[order]
    w_s = w_arr[order]
    cum = np.cumsum(w_s)
    med_idx = int(np.searchsorted(cum, 0.5 * cum[-1]))
    w_median = float(ang_s[min(med_idx, len(ang_s) - 1)])

    # 共識群組檢查（±2.5° 內）
    inlier_mask = np.abs(ang_arr - w_median) <= 2.5
    inlier_weight = float(np.sum(w_arr[inlier_mask]))
    total_weight = float(np.sum(w_arr))
    inlier_len_sum = float(np.sum(len_arr[inlier_mask]))

    confidence = inlier_weight / max(1e-6, total_weight)
    if confidence < 0.45 or inlier_len_sum < min(sh, sw) * 0.45:
        return 0.0, round(confidence, 3)

    refined = float(np.sum(ang_arr[inlier_mask] * w_arr[inlier_mask]) / max(1e-6, inlier_weight))
    return round(refined, 2), round(confidence, 3)


def largest_rotated_rect(w: int, h: int, angle_rad: float) -> tuple[int, int]:
    """計算旋轉後完全不含黑邊的最大內接矩形尺寸 (wr, hr)。"""
    angle_rad = abs(angle_rad)
    if angle_rad < 1e-6:
        return w, h
    width_is_longer = w >= h
    side_long, side_short = (float(w), float(h)) if width_is_longer else (float(h), float(w))
    sin_a = abs(math.sin(angle_rad))
    cos_a = abs(math.cos(angle_rad))
    if side_short <= 2.0 * sin_a * cos_a * side_long or abs(sin_a - cos_a) < 1e-10:
        x = 0.5 * side_short
        wr, hr = (x / sin_a, x / cos_a) if width_is_longer else (x / cos_a, x / sin_a)
    else:
        cos_2a = cos_a * cos_a - sin_a * sin_a
        wr = (w * cos_a - h * sin_a) / cos_2a
        hr = (h * cos_a - w * sin_a) / cos_2a
    return max(2, min(w, int(math.floor(wr)))), max(2, min(h, int(math.floor(hr))))


def straighten_photo(bgr: np.ndarray, tilt_deg: float) -> np.ndarray:
    """依 tilt_deg 旋轉照片並自動裁除四角黑邊。"""
    if abs(tilt_deg) < 0.3:
        return bgr
    h, w = bgr.shape[:2]
    center = (w / 2.0, h / 2.0)
    rot_mat = cv2.getRotationMatrix2D(center, tilt_deg, 1.0)
    rotated = cv2.warpAffine(
        bgr, rot_mat, (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REFLECT_101,
    )
    cw, ch = largest_rotated_rect(w, h, math.radians(abs(tilt_deg)))
    x0 = max(0, (w - cw) // 2)
    y0 = max(0, (h - ch) // 2)
    return rotated[y0 : y0 + ch, x0 : x0 + cw].copy()


def analyze_color_cast(bgr: np.ndarray) -> dict:
    """
    在 CIE LAB 空間分析色偏：
      - b_shift > 0：偏黃／過暖（>= +7.5 判過黃）
      - b_shift < 0：偏藍／過冷（<= -7.5 判過藍）
      - a_shift > 0：偏洋紅；< 0：偏綠
    """
    h, w = bgr.shape[:2]
    if max(w, h) > 640:
        s = 640.0 / max(w, h)
        small = cv2.resize(bgr, (max(2, int(w * s)), max(2, int(h * s))), interpolation=cv2.INTER_AREA)
    else:
        small = bgr

    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, A, B = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    # 只取中調有效像素（排除純黑陰影與死白高光）
    valid = (L >= 25.0) & (L <= 240.0)
    if int(np.sum(valid)) < 100:
        valid = np.ones_like(L, dtype=bool)

    a_shift = float(np.mean(A[valid]) - 128.0)
    b_shift = float(np.mean(B[valid]) - 128.0)
    cast_label = "neutral"
    if b_shift >= 7.5:
        cast_label = "too_yellow"
    elif b_shift <= -7.5:
        cast_label = "too_blue"
    elif a_shift <= -6.5:
        cast_label = "too_green"
    elif a_shift >= 7.5:
        cast_label = "too_magenta"

    return {
        "a_shift": round(a_shift, 2),
        "b_shift": round(b_shift, 2),
        "cast_label": cast_label,
    }


def fix_color_cast_lab(
    bgr: np.ndarray,
    a_shift: float,
    b_shift: float,
    wb_strength: float = 0.80,
) -> np.ndarray:
    """自然 LAB 白平衡修正：依色偏嚴重度自適應調整力度，保護高光與暗部不死灰。"""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, A, B = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    # 平滑亮度權重：中調維持滿額度，僅在極端純白與純黑處平滑衰減
    w_l = np.sin(np.clip(L / 255.0, 0.0, 1.0) * math.pi)
    w_l = np.clip(np.power(np.clip(w_l, 0.0, 1.0), 0.45), 0.0, 1.0)

    if abs(b_shift) >= 4.0:
        # 輕微色偏保留適度氛圍；重度過黃／過藍（|b| >= 18）提高校正力度至 ~92%
        eff_b = min(0.94, wb_strength + (0.14 if abs(b_shift) >= 18.0 else 0.04))
        B = B - (b_shift * eff_b) * w_l
    if abs(a_shift) >= 4.0:
        eff_a = min(0.88, wb_strength * 0.78 + (0.10 if abs(a_shift) >= 14.0 else 0.0))
        A = A - (a_shift * eff_a) * w_l

    lab[:, :, 1] = np.clip(A, 0.0, 255.0)
    lab[:, :, 2] = np.clip(B, 0.0, 255.0)
    return cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2BGR)


def polish_photo(
    bgr: np.ndarray,
    recover_highlights: bool = False,
    lift_shadows: bool = False,
    sharpen_amount: float = 0.38,
    clahe_blend: float = 0.30,
) -> np.ndarray:
    """細緻後製潤飾：曝光拉回 + 溫和局部對比（CLAHE）+ 微自然鮮豔度 + 銳化。"""
    out = bgr.astype(np.float32) / 255.0
    if recover_highlights:
        out = np.clip(np.power(np.clip(out - 0.04, 0.0, 1.0), 1.16) * 1.04, 0.0, 1.0)
    if lift_shadows:
        out = np.clip(np.power(np.clip(out + 0.035, 0.0, 1.0), 0.82) * 1.04, 0.0, 1.0)
    u8 = (out * 255.0).astype(np.uint8)

    # 1. 溫和 CLAHE（只在 L 亮度層做，不破壞膚色與白平衡）
    if clahe_blend > 0:
        lab = cv2.cvtColor(u8, cv2.COLOR_BGR2LAB)
        L_orig = lab[:, :, 0]
        clahe = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8))
        L_eq = clahe.apply(L_orig)
        lab[:, :, 0] = cv2.addWeighted(L_orig, 1.0 - clahe_blend, L_eq, clahe_blend, 0)
        u8 = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    # 2. 自然鮮豔度（只輕微提升低飽和區域，避免原本已鮮豔處爆色）
    hsv = cv2.cvtColor(u8, cv2.COLOR_BGR2HSV).astype(np.float32)
    S = hsv[:, :, 1] / 255.0
    boost = 0.08 * (1.0 - S)
    hsv[:, :, 1] = np.clip((S + S * boost) * 255.0, 0.0, 255.0)
    u8 = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    # 3. 自然銳化（Unsharp Mask）
    if sharpen_amount > 0:
        blur = cv2.GaussianBlur(u8, (0, 0), 1.2)
        u8 = cv2.addWeighted(u8, 1.0 + sharpen_amount, blur, -sharpen_amount, 0)

    return u8


def enhance_single_photo(
    src: Path,
    dst: Path,
    force_angle: float | None = None,
    wb_strength: float = 0.80,
    recover_highlights: bool = False,
    lift_shadows: bool = False,
    mild_sharpen: bool = False,
    always_polish: bool = True,
) -> tuple[np.ndarray | None, np.ndarray | None, dict]:
    """
    完整後製單張照片。
    回傳 (原圖BGR, 後製圖BGR, 詳細處理報告 dict)。
    """
    orig_bgr, exif_rotated = load_photo_exif_upright(src)
    if orig_bgr is None:
        return None, None, {"error": "無法讀取照片"}

    work = orig_bgr.copy()
    applied: list[str] = []
    if exif_rotated:
        applied.append("EXIF方向自動拉正")

    # 1. 歪斜偵測與無黑邊拉正
    if force_angle is not None:
        tilt_deg, tilt_conf = float(force_angle), 1.0
    else:
        tilt_deg, tilt_conf = detect_tilt_angle(work)

    if abs(tilt_deg) >= 1.2 or (force_angle is not None and abs(force_angle) >= 0.3):
        work = straighten_photo(work, tilt_deg)
        applied.append(f"歪斜拉正（{tilt_deg:+.1f}° 並無黑邊裁切）")

    # 2. 過黃／過藍色偏偵測與 LAB 自然白平衡校正
    cast_before = analyze_color_cast(work)
    b_shift = cast_before["b_shift"]
    a_shift = cast_before["a_shift"]
    if abs(b_shift) >= 7.5 or abs(a_shift) >= 6.5:
        work = fix_color_cast_lab(work, a_shift, b_shift, wb_strength=wb_strength)
        if b_shift >= 7.5:
            applied.append(f"修正過黃色偏（b={b_shift:+.1f}）")
        elif b_shift <= -7.5:
            applied.append(f"修正過藍色偏（b={b_shift:+.1f}）")
        else:
            applied.append(f"修正紅綠色偏（a={a_shift:+.1f}）")

    # 3. 曝光、局部對比與銳化潤飾
    if always_polish or recover_highlights or lift_shadows or mild_sharpen:
        sharp_amt = 0.55 if mild_sharpen else 0.32
        work = polish_photo(
            work,
            recover_highlights=recover_highlights,
            lift_shadows=lift_shadows,
            sharpen_amount=sharp_amt,
            clahe_blend=0.28,
        )
        if recover_highlights:
            applied.append("高光過曝拉回")
        if lift_shadows:
            applied.append("暗部提亮")
        applied.append("對比與自然銳化潤飾")

    cast_after = analyze_color_cast(work)
    save_photo(work, dst)
    info = {
        "exif_rotated": exif_rotated,
        "tilt_deg": tilt_deg,
        "tilt_conf": tilt_conf,
        "cast_before": cast_before,
        "cast_after": cast_after,
        "applied": applied,
    }
    return orig_bgr, work, info


def save_before_after_preview(before: np.ndarray, after: np.ndarray, preview_path: Path, label: str = "") -> None:
    def _fit(im: np.ndarray, w: int = 440) -> np.ndarray:
        h, ow = im.shape[:2]
        return cv2.resize(im, (w, max(2, int(h * w / ow))), interpolation=cv2.INTER_AREA)

    b = _fit(before)
    a = _fit(after)
    h = min(b.shape[0], a.shape[0])
    canvas = np.hstack([b[:h], a[:h]])
    if label:
        cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 28), (20, 20, 20), -1)
        cv2.putText(canvas, label[:72], (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
    save_photo(canvas, preview_path, quality=84)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="照片歪斜拉正＋過黃/過藍白平衡校正＋後製潤飾（Win10 & macOS）")
    parser.add_argument("--project", help="批次後製指定專案 01_raw/ 中的照片（輸出至 02_qc/fixed/）")
    parser.add_argument("--input", help="單張照片路徑")
    parser.add_argument("--out", help="單張照片輸出路徑")
    parser.add_argument("--angle", type=float, default=None, help="手動指定旋轉角度（度，選填）")
    parser.add_argument("--wb-strength", type=float, default=0.80, help="白平衡校正強度 0.0~1.0（預設 0.80）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    if args.input:
        src = Path(args.input).expanduser().resolve()
        if not src.exists():
            print(f"找不到照片：{src}")
            return 1
        dst = Path(args.out).expanduser().resolve() if args.out else src.with_name(f"{src.stem}_enhanced{src.suffix}")
        before, after, info = enhance_single_photo(src, dst, force_angle=args.angle, wb_strength=args.wb_strength)
        if after is None:
            print(f"處理失敗：{info}")
            return 1
        print(f"後製完成：{dst}")
        print(f"  套用項目：{'、'.join(info['applied'])}")
        print(f"  色偏變化：b={info['cast_before']['b_shift']:+.1f} → {info['cast_after']['b_shift']:+.1f}")
        return 0

    if not args.project:
        print("【使用提醒】請指定 --project <專案名> 批次後製，或指定 --input <照片路徑> 單張後製。")
        return 1

    proj_root = create_project(args.project, Path(args.workspace))
    raw_dir = proj_root / "01_raw"
    fixed_dir = proj_root / "02_qc" / "fixed"
    prev_dir = proj_root / "02_qc" / "_previews"

    photos = sorted(
        p for p in raw_dir.rglob("*")
        if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in PHOTO_EXTS
    )
    if not photos:
        print(f"【提示】{raw_dir} 目前沒有照片可後製。")
        return 0

    results = []
    print(f"開始批次後製 {len(photos)} 張照片（01_raw 唯讀保護，輸出至 02_qc/fixed/）...")
    for idx, fp in enumerate(photos, 1):
        rel = fp.relative_to(raw_dir)
        dst = fixed_dir / rel
        before, after, info = enhance_single_photo(fp, dst, force_angle=args.angle, wb_strength=args.wb_strength)
        if before is not None and after is not None:
            save_before_after_preview(before, after, prev_dir / f"photo_enhanced_{fp.stem}.jpg", label=f"BEFORE | AFTER ({fp.name})")
            print(
                f"  [{idx}/{len(photos)}] {rel.as_posix()} → {'、'.join(info['applied'])} "
                f"(b: {info['cast_before']['b_shift']:+.1f} -> {info['cast_after']['b_shift']:+.1f})"
            )
            results.append({"raw_rel": (Path("01_raw") / rel).as_posix(), "fixed_rel": (Path("02_qc/fixed") / rel).as_posix(), **info})

    out_log = proj_root / "02_qc" / "photo_enhance_report.json"
    out_log.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n照片後製完成！對比預覽圖已存於：{prev_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
