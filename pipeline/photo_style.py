#!/usr/bin/env python3
"""跨平台照片風格調色引擎（Windows 10/11 & macOS 通用）。

核心功能：
  - 讀取 assets_shared/photo_styles/presets.json 的攝影師風格預設（內建 @raylivez 暗調電影城市風系列）。
  - 採用 256 階查找表（LUT）加速與低記憶體多核心平行處理（--workers），支援斷點續跑（--overwrite 可強制重算）。
  - 內建「風格適用性評估（--assess / --suitable-only）」：分析每張質檢通過的照片是否適合重度暗調風格，
    自動區分「建議套用風格」與「建議保留乾淨版（如微光燭光、柔焦特寫、潔白服裝過亮場景）」。
  - 自動讀取 02_qc/fixed/ 與 02_qc/pass/（支援 Windows 指標檔退回 01_raw/，自動略過 _soft_deleted/），
    另存至 02_qc/styled/<風格名稱>/，絕不覆蓋 01_raw/ 與 02_qc/fixed/！

用法：
  # 查看所有可用風格
  python pipeline/photo_style.py --list-styles

  # 先評估專案裡有幾張適合套用 @raylivez 風格、幾張建議保留乾淨版（不輸出風格檔）
  python pipeline/photo_style.py --project 20261226_my_trip --assess

  # 只替「適合風格」的照片套用 @raylivez 並多核心加速輸出
  python pipeline/photo_style.py --project 20261226_my_trip --style raylivez_moody --suitable-only

  # 批次將全部好照片套用風格（支援調整強度與核心數）
  python pipeline/photo_style.py --project 20261226_my_trip --style raylivez_moody --strength 0.85 --workers 4

  # 單張照片套用風格
  python pipeline/photo_style.py --input "photo_fixed.jpg" --style raylivez_moody --out "photo_styled.jpg"
"""
import argparse
import concurrent.futures
import gc
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402
from photo_enhance import (  # noqa: E402
    PHOTO_EXTS,
    load_photo_exif_upright,
    save_before_after_preview,
    save_photo,
)


def load_presets(workspace_root: Path) -> dict:
    p = workspace_root / "assets_shared" / "photo_styles" / "presets.json"
    if not p.exists():
        raise FileNotFoundError(f"找不到風格預設檔：{p}")
    return json.loads(p.read_text(encoding="utf-8-sig"))


def build_tone_lut(black_lift: float, shadow_pull: float, midtone_shift: float, highlight_roll: float) -> np.ndarray:
    """建立 0..1 平滑底片霧面 S 曲線查找表（256 階浮點插值）。"""
    x_pts = np.array([0.0, 0.22, 0.50, 0.78, 1.0], dtype=np.float32)
    y_pts = np.array(
        [
            max(0.0, black_lift),
            np.clip(0.22 + shadow_pull, 0.02, 0.45),
            np.clip(0.50 + midtone_shift, 0.25, 0.75),
            np.clip(0.78 + 0.02, 0.55, 0.95),
            np.clip(highlight_roll, 0.85, 1.0),
        ],
        dtype=np.float32,
    )
    for i in range(1, len(y_pts)):
        if y_pts[i] <= y_pts[i - 1]:
            y_pts[i] = min(1.0, y_pts[i - 1] + 0.02)
    grid = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    lin = np.interp(grid, x_pts, y_pts)
    poly_coef = np.polyfit(x_pts, y_pts, deg=3)
    poly = np.clip(np.polyval(poly_coef, grid), y_pts[0], y_pts[-1])
    lut = np.clip(0.55 * poly + 0.45 * lin, 0.0, 1.0).astype(np.float32)
    return lut


def apply_style_bgr(bgr: np.ndarray, preset: dict, strength: float = 0.85, seed: int = 42) -> np.ndarray:
    """將指定攝影風格套用到 BGR 圖片上（256 階 LUT 數學等價高速版，大幅降低 24MP 記憶體占用）。"""
    strength = float(np.clip(strength, 0.0, 1.25))
    if strength <= 0.001:
        return bgr.copy()

    # 1 & 2. 曝光（EV）＋ 底片霧面 S 曲線合併成單一 256 階 uint8 LUT
    ev = float(preset.get("exposure_ev", 0.0))
    lut_curve = build_tone_lut(
        float(preset.get("black_lift", 0.03)),
        float(preset.get("shadow_pull", -0.05)),
        float(preset.get("midtone_shift", -0.02)),
        float(preset.get("highlight_roll", 0.97)),
    )
    grid = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    if abs(ev) > 1e-4:
        grid = np.clip(grid * (2.0 ** ev), 0.0, 1.0)
    idx_lut = np.clip((grid * 255.0).astype(np.int32), 0, 255)
    combined_u8_lut = np.clip(lut_curve[idx_lut] * 255.0, 0, 255).astype(np.uint8)
    u8_tmp = cv2.LUT(bgr, combined_u8_lut)

    # 3. 選擇性降飽和 ＋ 藍色偏暗青（以 256 階 Hue LUT 執行）
    hsv = cv2.cvtColor(u8_tmp, cv2.COLOR_BGR2HSV)
    h_vals = np.arange(256, dtype=np.float32)
    blue_shift = float(preset.get("blue_teal_shift", -5.0))
    if abs(blue_shift) > 0.1:
        blue_mask = np.clip(1.0 - np.abs(h_vals - 114.0) / 24.0, 0.0, 1.0)
        h_lut = np.mod(h_vals + blue_shift * blue_mask, 180.0).astype(np.uint8)
    else:
        h_lut = np.arange(256, dtype=np.uint8)

    sat_scale = float(preset.get("saturation_scale", 0.80))
    warm_protect = float(preset.get("warm_protect", 0.65))
    warm_mask = np.clip(1.0 - np.abs(h_vals - 16.0) / 14.0, 0.0, 1.0)
    sat_mult_lut = (sat_scale + (1.0 - sat_scale) * warm_protect * warm_mask).astype(np.float32)

    H_ch = hsv[:, :, 0]
    S_ch = hsv[:, :, 1]
    hsv[:, :, 0] = h_lut[H_ch]
    hsv[:, :, 1] = np.clip(S_ch.astype(np.float32) * sat_mult_lut[H_ch], 0.0, 255.0).astype(np.uint8)
    u8_tmp = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    del hsv

    # 4. 建築與街拍微對比質感（Gritty Clarity：僅在 L 通道做溫和 CLAHE）
    clarity = float(preset.get("clarity", 0.25))
    if clarity > 0.01:
        lab = cv2.cvtColor(u8_tmp, cv2.COLOR_BGR2LAB)
        L_orig = lab[:, :, 0]
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
        L_eq = clahe.apply(L_orig)
        lab[:, :, 0] = cv2.addWeighted(L_orig, 1.0 - clarity, L_eq, clarity, 0)
        u8_tmp = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
        del lab

    # 5. 招牌冷暖分離（256 階亮度→BGR偏移查找表）
    luma_u8 = cv2.cvtColor(u8_tmp, cv2.COLOR_BGR2GRAY)
    luma_grid = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    sh_w = np.power(np.clip(1.0 - luma_grid, 0.0, 1.0), 2.1)[:, None]
    hi_w = np.power(np.clip(luma_grid, 0.0, 1.0), 1.6)[:, None]
    sh_tint = np.array(preset.get("shadow_tint_bgr", [0.10, 0.03, -0.05]), dtype=np.float32).reshape((1, 3))
    hi_tint = np.array(preset.get("highlight_tint_bgr", [-0.048, 0.018, 0.058]), dtype=np.float32).reshape((1, 3))
    tint_lut = (sh_w * sh_tint + hi_w * hi_tint) * 255.0

    img = u8_tmp.astype(np.float32)
    img += tint_lut[luma_u8]
    np.clip(img, 0.0, 255.0, out=img)
    del u8_tmp

    # 6. 輕微邊緣暗角（Vignette）
    vig = float(preset.get("vignette", 0.20))
    if vig > 0.01:
        h, w = img.shape[:2]
        ny = ((np.arange(h, dtype=np.float32) - h / 2.0) / max(1.0, h / 2.0))[:, None]
        nx = ((np.arange(w, dtype=np.float32) - w / 2.0) / max(1.0, w / 2.0))[None, :]
        r2 = nx * nx + ny * ny
        vig_mask = np.clip(1.0 - vig * np.clip((r2 - 0.35) / 1.4, 0.0, 1.0), 0.55, 1.0)
        img *= vig_mask[:, :, None]
        del r2, vig_mask

    # 7. 細緻單色底片顆粒（直接生成 float32 避免 24MP float64 記憶體倍增）
    grain = float(preset.get("grain", 0.012))
    if grain > 0.001:
        rng = np.random.default_rng(seed)
        h, w = img.shape[:2]
        mid_w_lut = (1.0 - np.abs(luma_grid - 0.45)) * (grain * 255.0)
        noise = rng.standard_normal(size=(h, w), dtype=np.float32)
        noise *= mid_w_lut[luma_u8]
        img += noise[:, :, None]
        np.clip(img, 0.0, 255.0, out=img)
        del noise

    # 8. 依強度與原圖混合
    styled_u8 = img.astype(np.uint8)
    del img, luma_u8
    if strength <= 1.0:
        return cv2.addWeighted(bgr, 1.0 - strength, styled_u8, strength, 0)
    out = bgr.astype(np.float32) + (styled_u8.astype(np.float32) - bgr.astype(np.float32)) * strength
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def assess_bgr_style_suitability(bgr: np.ndarray) -> dict:
    """分析單張照片是否適合套用 @raylivez 暗調電影風格，並推薦最適合的子風格。"""
    h, w = bgr.shape[:2]
    scale = 640.0 / max(w, h) if max(w, h) > 640 else 1.0
    small = cv2.resize(bgr, (max(2, int(w * scale)), max(2, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    luma_mean = float(np.mean(gray))
    p05, p95 = [float(x) for x in np.percentile(gray, [5, 95])]
    dyn_range = p95 - p05
    over_ratio = float(np.mean(gray >= 245))
    under_ratio = float(np.mean(gray <= 20))
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm_ratio = float(np.mean((H >= 5) & (H <= 32) & (S >= 45) & (V >= 80)))
    highlight_ratio = float(np.mean(V >= 210))

    unsuitable_reasons = []
    if sharpness < 45.0:
        unsuitable_reasons.append(f"清晰度偏軟({sharpness:.0f})")
    if luma_mean < 42.0 or under_ratio >= 0.45:
        unsuitable_reasons.append(f"原圖偏暗易死黑(亮度{luma_mean:.0f})")
    if over_ratio >= 0.24 or luma_mean >= 205.0:
        unsuitable_reasons.append(f"高光過亮不利暗調(亮度{luma_mean:.0f})")
    if dyn_range < 90.0:
        unsuitable_reasons.append(f"反差過平(DR={dyn_range:.0f})")

    style_suitable = len(unsuitable_reasons) == 0
    if not style_suitable:
        recommended_style = "keep_clean"
    elif luma_mean >= 122.0 and under_ratio < 0.12:
        recommended_style = "raylivez_daylight"
    elif luma_mean < 82.0 or (luma_mean < 102.0 and under_ratio >= 0.20):
        recommended_style = "raylivez_night"
    else:
        recommended_style = "raylivez_moody"

    return {
        "luma_mean": round(luma_mean, 1),
        "dyn_range": round(dyn_range, 1),
        "over_ratio": round(over_ratio, 4),
        "under_ratio": round(under_ratio, 4),
        "sharpness": round(sharpness, 1),
        "warm_ratio": round(warm_ratio, 3),
        "highlight_ratio": round(highlight_ratio, 3),
        "style_suitable": style_suitable,
        "recommended_style": recommended_style,
        "unsuitable_reasons": unsuitable_reasons,
    }


def collect_project_good_photos(project_root: Path, include_pass: bool = True) -> list[tuple[Path, Path, str]]:
    """
    收集專案中可供風格調色的照片清單，回傳 [(來源絕對路徑, 相對子路徑, 來源類別)]。
    優先讀取 02_qc/qc_manifest.json（只收 FIXED 與 PASS，自動跳過 SOFT_DELETED）。
    若 PASS 在無硬連結權限環境產生 .pointer.txt，自動安全退回讀取 01_raw/ 原檔（唯讀）。
    """
    manifest_path = project_root / "02_qc" / "qc_manifest.json"
    results: list[tuple[Path, Path, str]] = []

    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for it in manifest.get("items", []):
                if it.get("media_type") != "photo":
                    continue
                st = it.get("status")
                if st == "SOFT_DELETED":
                    continue
                if st == "PASS" and not include_pass:
                    continue
                active = project_root / it["active_rel"]
                raw_abs = project_root / it["raw_rel"]
                raw_rel = Path(it["raw_rel"])
                rel_inside = raw_rel.relative_to("01_raw") if raw_rel.parts and raw_rel.parts[0] == "01_raw" else Path(raw_rel.name)
                if active.exists():
                    results.append((active, rel_inside, st.lower()))
                elif raw_abs.exists():
                    # 當 02_qc/pass/ 為 .pointer.txt 備援時，唯讀讀取 01_raw/
                    results.append((raw_abs, rel_inside, st.lower()))
            if results:
                return results
        except Exception:
            pass

    seen: set[str] = set()
    scan_dirs = [("fixed", project_root / "02_qc" / "fixed")]
    if include_pass:
        scan_dirs.append(("pass", project_root / "02_qc" / "pass"))
    scan_dirs.append(("raw", project_root / "01_raw"))

    for label, d in scan_dirs:
        if not d.is_dir():
            continue
        for fp in sorted(d.rglob("*")):
            if fp.is_file() and not fp.name.startswith("._") and fp.suffix.lower() in PHOTO_EXTS:
                rel = fp.relative_to(d)
                key = rel.as_posix().lower()
                if key in seen:
                    continue
                seen.add(key)
                results.append((fp, rel, label))
    return results


def _assess_one_worker(task: tuple) -> dict | None:
    idx, src_str, rel_str, origin_kind, proj_root_str = task
    cv2.setNumThreads(1)
    src_abs = Path(src_str)
    proj_root = Path(proj_root_str)
    bgr, _ = load_photo_exif_upright(src_abs)
    if bgr is None:
        return None
    metrics = assess_bgr_style_suitability(bgr)
    return {
        "idx": idx,
        "name": src_abs.name,
        "rel_inside": rel_str,
        "source_rel": src_abs.relative_to(proj_root).as_posix(),
        "source_kind": origin_kind,
        **metrics,
    }


def _style_one_worker(task: tuple) -> dict | None:
    (
        idx,
        src_str,
        rel_str,
        origin_kind,
        proj_root_str,
        out_style_dir_str,
        prev_dir_str,
        style_name,
        preset,
        strength,
        overwrite,
        recommended_substyle,
    ) = task
    cv2.setNumThreads(2)

    src_abs = Path(src_str)
    rel_inside = Path(rel_str)
    proj_root = Path(proj_root_str)
    out_style_dir = Path(out_style_dir_str)
    prev_dir = Path(prev_dir_str)

    dst = out_style_dir / rel_inside
    prev_path = prev_dir / f"styled_{style_name}_{src_abs.stem}.jpg"

    src_rel = src_abs.relative_to(proj_root).as_posix()
    dst_rel = dst.relative_to(proj_root).as_posix()
    prev_rel = prev_path.relative_to(proj_root).as_posix()

    if not overwrite and dst.exists() and dst.stat().st_size > 20_000 and prev_path.exists():
        return {
            "source_rel": src_rel,
            "source_kind": origin_kind,
            "recommended_substyle": recommended_substyle,
            "strength": strength,
            "styled_rel": dst_rel,
            "preview_rel": prev_rel,
            "skipped_existing": True,
        }

    bgr, _ = load_photo_exif_upright(src_abs)
    if bgr is None:
        return None

    styled = apply_style_bgr(bgr, preset, strength=strength, seed=100 + idx)
    save_photo(styled, dst)
    save_before_after_preview(bgr, styled, prev_path, label=f"CLEAN | {style_name} ({src_abs.name})")
    del bgr, styled
    gc.collect()

    return {
        "source_rel": src_rel,
        "source_kind": origin_kind,
        "recommended_substyle": recommended_substyle,
        "strength": strength,
        "styled_rel": dst_rel,
        "preview_rel": prev_rel,
        "skipped_existing": False,
    }


def run_assessment(
    proj_root: Path,
    photos: list[tuple[Path, Path, str]],
    workers: int,
    write_outputs: bool = True,
) -> list[dict]:
    tasks = [
        (i + 1, str(src_abs), rel_inside.as_posix(), origin_kind, str(proj_root))
        for i, (src_abs, rel_inside, origin_kind) in enumerate(photos)
    ]
    records: list[dict] = []
    eff_w = min(max(1, workers), len(tasks))
    if eff_w <= 1 or len(tasks) <= 2:
        for t in tasks:
            r = _assess_one_worker(t)
            if r:
                records.append(r)
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=eff_w) as ex:
            for r in ex.map(_assess_one_worker, tasks):
                if r:
                    records.append(r)
    records.sort(key=lambda r: r["idx"])

    if write_outputs:
        qc_dir = proj_root / "02_qc"
        qc_dir.mkdir(parents=True, exist_ok=True)
        suitable_n = sum(1 for r in records if r["style_suitable"])
        counts = Counter(r["recommended_style"] for r in records)
        payload = {
            "project": proj_root.name,
            "updated_at": datetime.now().astimezone().isoformat(),
            "total_good_photos": len(records),
            "suitable_count": suitable_n,
            "keep_clean_count": len(records) - suitable_n,
            "recommended_breakdown": dict(counts),
            "items": records,
        }
        (qc_dir / "style_suitability.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        md_lines = [
            f"# 照片風格適用性評估報告（{proj_root.name}）",
            "",
            f"- **符合 QC 照片**：{len(records)} 張",
            f"- **適合套用 @raylivez 風格**：{suitable_n} 張",
            f"- **建議保留乾淨修圖版**：{len(records) - suitable_n} 張",
            f"- **子風格分布**：`{dict(counts)}`",
            "",
            "> 實戰提醒：即使技術指標適合風格濾鏡，**人物特寫、團體照、潔白服裝舞台**在精選時仍建議逐張比對「乾淨 QC 版 vs 風格版」，挑選膚色與情緒最自然的一版。",
            "",
            "| 檔案 | 判定 | 推薦風格 | 亮度 | 清晰度 | 原因 |",
            "|---|---|---|---:|---:|---|",
        ]
        for r in records:
            badge = "✅ 適合風格" if r["style_suitable"] else "🌿 保留乾淨版"
            md_lines.append(
                f"| `{r['name']}` | {badge} | `{r['recommended_style']}` | {r['luma_mean']:.0f} | "
                f"{r['sharpness']:.0f} | {'；'.join(r['unsuitable_reasons']) or '曝光與反差良好'} |"
            )
        (qc_dir / "style_suitability.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return records


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="照片風格調色引擎（含 @raylivez 暗調電影風與適用性評估，Win10 & macOS）")
    parser.add_argument("--list-styles", action="store_true", help="列出所有可用風格預設")
    parser.add_argument("--project", help="專案名稱（自動將修正與優質照片調色存至 02_qc/styled/<風格>/）")
    parser.add_argument("--style", default="raylivez_moody", help="風格名稱（預設 raylivez_moody）")
    parser.add_argument("--strength", type=float, default=0.85, help="風格強度 0.0~1.2（預設 0.85）")
    parser.add_argument("--only-fixed", action="store_true", help="僅處理 02_qc/fixed/ 的照片（不含 pass/）")
    parser.add_argument("--assess", action="store_true", help="僅評估專案內有幾張照片適合風格調色，不執行輸出")
    parser.add_argument("--suitable-only", action="store_true", help="只替評估為「適合風格」的照片套用調色（微光／柔焦保留乾淨版）")
    parser.add_argument("--workers", type=int, default=None, help="平行處理核心數（預設最多 4 核心）")
    parser.add_argument("--overwrite", action="store_true", help="強制覆寫已存在的風格成品（預設自動斷點續跑略過）")
    parser.add_argument("--input", help="單張照片路徑（單檔模式）")
    parser.add_argument("--out", help="單張照片輸出路徑（單檔模式）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    ws = Path(args.workspace)
    cfg = load_presets(ws)
    styles = cfg.get("styles", {})

    if args.list_styles:
        print("=== 目前可用的照片風格預設 ===")
        for k, v in styles.items():
            print(f"  - {k:<18} | {v.get('label', k)}")
            print(f"    {v.get('summary', '')}")
        return 0

    if not args.assess and args.style not in styles:
        print(f"找不到風格：{args.style}（可用：{', '.join(styles.keys())}）")
        return 1

    # 單張模式
    if args.input:
        src = Path(args.input).expanduser().resolve()
        if not src.exists():
            print(f"找不到照片：{src}")
            return 1
        preset = styles[args.style]
        dst = Path(args.out).expanduser().resolve() if args.out else src.with_name(f"{src.stem}_{args.style}{src.suffix}")
        bgr, _ = load_photo_exif_upright(src)
        if bgr is None:
            print(f"無法讀取照片：{src}")
            return 1
        styled = apply_style_bgr(bgr, preset, strength=args.strength)
        save_photo(styled, dst)
        print(f"風格調色完成（{preset.get('label', args.style)}，強度 {args.strength:.2f}）：{dst}")
        return 0

    if not args.project:
        print("【使用提醒】請指定 --project <專案名> 批次調色／評估，或 --input <照片路徑> 單張調色，或 --list-styles 查看風格。")
        return 1

    t0 = time.perf_counter()
    proj_root = create_project(args.project, ws)
    photos = collect_project_good_photos(proj_root, include_pass=not args.only_fixed)
    if not photos:
        print(f"【提示】專案 {args.project} 中目前沒有可供調色的優質或修復後照片（已略過軟刪除檔案）。")
        return 0

    default_workers = min(4, max(1, os.cpu_count() or 2))
    eff_workers = max(1, int(args.workers)) if args.workers is not None else default_workers

    # 僅評估模式
    if args.assess:
        print(f"正在評估專案 {args.project} 共 {len(photos)} 張 QC 通過照片的風格適用性（{eff_workers} 核心）...")
        recs = run_assessment(proj_root, photos, workers=eff_workers, write_outputs=True)
        suitable_n = sum(1 for r in recs if r["style_suitable"])
        counts = Counter(r["recommended_style"] for r in recs)
        print(f"\n評估完成（耗時 {time.perf_counter()-t0:.1f}s）：")
        print(f"  符合 QC 照片：{len(recs)} 張")
        print(f"  適合套用風格：{suitable_n} 張（分布：{dict(counts)}）")
        print(f"  建議保留乾淨版：{len(recs) - suitable_n} 張")
        print(f"  詳細報告：{proj_root / '02_qc' / 'style_suitability.md'}")
        return 0

    preset = styles[args.style]
    out_style_dir = proj_root / "02_qc" / "styled" / args.style
    out_style_dir.mkdir(parents=True, exist_ok=True)
    prev_dir = proj_root / "02_qc" / "_previews"

    kept_clean_items = []
    target_entries: list[tuple[Path, Path, str, float, str]] = []

    if args.suitable_only:
        print(f"正在評估 {len(photos)} 張照片的風格適用性...")
        recs = run_assessment(proj_root, photos, workers=eff_workers, write_outputs=True)
        rec_map = {r["rel_inside"]: r for r in recs}
        for src_abs, rel_inside, origin_kind in photos:
            r = rec_map.get(rel_inside.as_posix())
            if r and not r["style_suitable"]:
                kept_clean_items.append({
                    "name": src_abs.name,
                    "source_rel": src_abs.relative_to(proj_root).as_posix(),
                    "reasons": r["unsuitable_reasons"],
                })
                continue
            sub = r["recommended_style"] if r else args.style
            eff_str = min(args.strength, 0.65) if sub == "raylivez_daylight" else args.strength
            target_entries.append((src_abs, rel_inside, origin_kind, eff_str, sub))
    else:
        for src_abs, rel_inside, origin_kind in photos:
            target_entries.append((src_abs, rel_inside, origin_kind, args.strength, args.style))

    print(
        f"開始套用風格 [{preset.get('label', args.style)}]（目標 {len(target_entries)} 張，"
        f"保留乾淨版 {len(kept_clean_items)} 張，{eff_workers} 核心平行處理）..."
    )
    print(f"  輸出資料夾：{out_style_dir}（不會覆蓋 01_raw/ 與 02_qc/fixed/）")

    tasks = [
        (
            idx,
            str(src_abs),
            rel_inside.as_posix(),
            origin_kind,
            str(proj_root),
            str(out_style_dir),
            str(prev_dir),
            args.style,
            preset,
            eff_str,
            args.overwrite,
            sub,
        )
        for idx, (src_abs, rel_inside, origin_kind, eff_str, sub) in enumerate(target_entries, 1)
    ]

    records = []
    eff_w = min(eff_workers, max(1, len(tasks)))
    if eff_w <= 1 or len(tasks) <= 2:
        for idx, t in enumerate(tasks, 1):
            r = _style_one_worker(t)
            if r:
                records.append(r)
                tag = "(已存在略過)" if r.get("skipped_existing") else ""
                print(f"  [{idx}/{len(tasks)}] {r['source_rel']} → {r['styled_rel']} {tag}", flush=True)
    else:
        done = 0
        with concurrent.futures.ProcessPoolExecutor(max_workers=eff_w) as ex:
            fut_map = {ex.submit(_style_one_worker, t): t[0] for t in tasks}
            for fut in concurrent.futures.as_completed(fut_map):
                r = fut.result()
                if r:
                    records.append(r)
                done += 1
                if done <= 10 or done % 25 == 0 or done == len(tasks):
                    print(f"  進度：{done}/{len(tasks)}（{time.perf_counter()-t0:.1f}s）", flush=True)
        records.sort(key=lambda r: r["source_rel"])

    now_iso = datetime.now().astimezone().isoformat()
    manifest_out = {
        "project": args.project,
        "style": args.style,
        "style_label": preset.get("label", args.style),
        "strength": args.strength,
        "suitable_only": bool(args.suitable_only),
        "updated_at": now_iso,
        "qc_passed_photos": len(photos),
        "count": len(records),
        "kept_clean_count": len(kept_clean_items),
        "kept_clean_items": kept_clean_items,
        "items": records,
    }
    (out_style_dir / "style_manifest.json").write_text(
        json.dumps(manifest_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md_lines = [
        f"# 照片風格調色報告（{preset.get('label', args.style)}）",
        "",
        f"- **專案**：`{args.project}`",
        f"- **套用風格**：`{args.style}`（基準強度 `{args.strength:.2f}`）",
        f"- **參考風格**：{preset.get('summary', '')}",
        f"- **輸出位置**：`02_qc/styled/{args.style}/`（`01_raw/` 與 `02_qc/fixed/` 均保持原樣）",
        f"- **完成張數**：{len(records)} 張"
        + (f"｜建議保留乾淨版：{len(kept_clean_items)} 張" if kept_clean_items else ""),
        "",
    ]
    if kept_clean_items:
        md_lines.extend([
            "## 保留乾淨修圖版的照片",
            "",
            "| 檔案 | 來源 | 原因 |",
            "|---|---|---|",
        ])
        for k in kept_clean_items:
            md_lines.append(f"| `{k['name']}` | `{k['source_rel']}` | {'；'.join(k['reasons'])} |")
        md_lines.append("")

    md_lines.extend([
        "## 已完成風格調色清單",
        "",
        "| 來源照片 | 強度 | 風格成品 | 前後對比縮圖 |",
        "|---|---:|---|---|",
    ])
    for r in records:
        md_lines.append(f"| `{r['source_rel']}` | {r['strength']:.2f} | `{r['styled_rel']}` | `{r['preview_rel']}` |")
    (out_style_dir / "style_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print(f"\n全部完成（耗時 {time.perf_counter()-t0:.1f}s）！共產出 {len(records)} 張風格照：")
    print(f"  成品資料夾：{out_style_dir}")
    print(f"  對比預覽圖：{prev_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
