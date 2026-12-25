#!/usr/bin/env python3
"""跨平台照片風格調色引擎（Windows 10/11 & macOS 通用）。

核心功能：
  - 讀取 assets_shared/photo_styles/presets.json 的攝影師風格預設（內建 @raylivez 暗調電影城市風系列）。
  - 自動讀取專案中已質檢／修正好的照片（02_qc/fixed/ 與 02_qc/pass/，自動略過 _soft_deleted/），
    套用風格調色後另存至 02_qc/styled/<風格名稱>/，絕不覆蓋 01_raw/ 與 02_qc/fixed/！
  - 同步在 02_qc/_previews/ 產出「CLEAN | STYLED」左右對比預覽圖與 style_report.md。
  - 支援自訂強度（--strength 0.0 ~ 1.2，預設 0.85），也支援單張照片直接套用。

用法：
  # 查看所有可用風格
  python pipeline/photo_style.py --list-styles

  # 批次將專案內所有修正好的好照片套用 @raylivez 風格並存到 02_qc/styled/raylivez_moody/
  python pipeline/photo_style.py --project 20261226_my_trip --style raylivez_moody

  # 調整風格強度（例如輕一點 0.65）
  python pipeline/photo_style.py --project 20261226_my_trip --style raylivez_moody --strength 0.65

  # 單張照片套用風格
  python pipeline/photo_style.py --input "photo_fixed.jpg" --style raylivez_moody --out "photo_styled.jpg"
"""
import argparse
import json
import sys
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
    return json.loads(p.read_text(encoding="utf-8"))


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
    # 確保單調遞增避免反相色階
    for i in range(1, len(y_pts)):
        if y_pts[i] <= y_pts[i - 1]:
            y_pts[i] = min(1.0, y_pts[i - 1] + 0.02)
    grid = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    # 平滑三次多項式近似＋線性混合，確保無振盪過衝
    lin = np.interp(grid, x_pts, y_pts)
    poly_coef = np.polyfit(x_pts, y_pts, deg=3)
    poly = np.clip(np.polyval(poly_coef, grid), y_pts[0], y_pts[-1])
    lut = np.clip(0.55 * poly + 0.45 * lin, 0.0, 1.0).astype(np.float32)
    return lut


def apply_style_bgr(bgr: np.ndarray, preset: dict, strength: float = 0.85, seed: int = 42) -> np.ndarray:
    """將指定攝影風格套用到 BGR 圖片上（浮點運算零色帶，支援強度平滑混合）。"""
    strength = float(np.clip(strength, 0.0, 1.25))
    if strength <= 0.001:
        return bgr.copy()

    orig_f = bgr.astype(np.float32) / 255.0
    img = orig_f.copy()

    # 1. 微調曝光（EV）
    ev = float(preset.get("exposure_ev", 0.0))
    if abs(ev) > 1e-4:
        img = np.clip(img * (2.0 ** ev), 0.0, 1.0)

    # 2. 底片霧面 S 曲線（Matte Fade + 暗部張力）
    lut = build_tone_lut(
        float(preset.get("black_lift", 0.03)),
        float(preset.get("shadow_pull", -0.05)),
        float(preset.get("midtone_shift", -0.02)),
        float(preset.get("highlight_roll", 0.97)),
    )
    idx = np.clip((img * 255.0).astype(np.int32), 0, 255)
    img = lut[idx]

    # 3. 選擇性降飽和（先讓環境雜色退後，同時保護暖燈／膚色不發灰）＋ 藍色略偏暗青
    u8_tmp = (img * 255.0).astype(np.uint8)
    hsv = cv2.cvtColor(u8_tmp, cv2.COLOR_BGR2HSV).astype(np.float32)
    H, S = hsv[:, :, 0], hsv[:, :, 1]

    # 藍色相校準（OpenCV H 範圍 0..179，藍色約 95..135）
    blue_shift = float(preset.get("blue_teal_shift", -5.0))
    if abs(blue_shift) > 0.1:
        blue_mask = np.clip(1.0 - np.abs(H - 114.0) / 24.0, 0.0, 1.0)
        H = np.mod(H + blue_shift * blue_mask, 180.0)

    # 暖色／膚色保護區（OpenCV H 約 5..28，對應 10°..56° 橘紅／暖金）
    sat_scale = float(preset.get("saturation_scale", 0.80))
    warm_protect = float(preset.get("warm_protect", 0.65))
    warm_mask = np.clip(1.0 - np.abs(H - 16.0) / 14.0, 0.0, 1.0)
    eff_sat_scale = sat_scale + (1.0 - sat_scale) * warm_protect * warm_mask
    S = np.clip(S * eff_sat_scale, 0.0, 255.0)

    hsv[:, :, 0] = H
    hsv[:, :, 1] = S
    u8_tmp = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    # 4. 建築與街拍微對比質感（Gritty Clarity：僅在 L 通道做溫和 CLAHE）
    clarity = float(preset.get("clarity", 0.25))
    if clarity > 0.01:
        lab = cv2.cvtColor(u8_tmp, cv2.COLOR_BGR2LAB)
        L_orig = lab[:, :, 0]
        clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
        L_eq = clahe.apply(L_orig)
        lab[:, :, 0] = cv2.addWeighted(L_orig, 1.0 - clarity, L_eq, clarity, 0)
        u8_tmp = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    img = u8_tmp.astype(np.float32) / 255.0

    # 5. 招牌冷暖分離（放在去雜色之後，避免高光暖金與暗部冷藍被降飽和稀釋）
    luma = 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]
    shadow_mask = np.power(np.clip(1.0 - luma, 0.0, 1.0), 2.1)[:, :, None]
    highlight_mask = np.power(np.clip(luma, 0.0, 1.0), 1.6)[:, :, None]

    sh_tint = np.array(preset.get("shadow_tint_bgr", [0.10, 0.03, -0.05]), dtype=np.float32).reshape((1, 1, 3))
    hi_tint = np.array(preset.get("highlight_tint_bgr", [-0.048, 0.018, 0.058]), dtype=np.float32).reshape((1, 1, 3))
    img = np.clip(img + shadow_mask * sh_tint + highlight_mask * hi_tint, 0.0, 1.0)

    # 6. 輕微邊緣暗角（Vignette）
    vig = float(preset.get("vignette", 0.20))
    if vig > 0.01:
        h, w = img.shape[:2]
        yy, xx = np.ogrid[:h, :w]
        ny = (yy - h / 2.0) / max(1.0, h / 2.0)
        nx = (xx - w / 2.0) / max(1.0, w / 2.0)
        r2 = nx * nx + ny * ny
        vig_mask = np.clip(1.0 - vig * np.clip((r2 - 0.35) / 1.4, 0.0, 1.0), 0.55, 1.0).astype(np.float32)
        img = img * vig_mask[:, :, None]

    # 7. 細緻單色底片顆粒（可重現隨機種子）
    grain = float(preset.get("grain", 0.012))
    if grain > 0.001:
        rng = np.random.default_rng(seed)
        h, w = img.shape[:2]
        noise = rng.normal(0.0, grain, size=(h, w, 1)).astype(np.float32)
        # 亮部顆粒少一點、中暗部略顯底片質感
        mid_w = (1.0 - np.abs(luma - 0.45))[:, :, None]
        img = np.clip(img + noise * mid_w, 0.0, 1.0)

    # 8. 依強度與原圖混合（strength > 1.0 時略微加深但安全裁切）
    if strength <= 1.0:
        blended = orig_f * (1.0 - strength) + img * strength
    else:
        blended = orig_f + (img - orig_f) * strength

    return (np.clip(blended, 0.0, 1.0) * 255.0).astype(np.uint8)


def collect_project_good_photos(project_root: Path, include_pass: bool = True) -> list[tuple[Path, Path, str]]:
    """
    收集專案中可供風格調色的照片清單，回傳 [(來源絕對路徑, 相對子路徑, 來源類別)]。
    優先讀取 02_qc/qc_manifest.json（只收 FIXED 與 PASS，自動跳過 SOFT_DELETED）。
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
                raw_rel = Path(it["raw_rel"])
                rel_inside = raw_rel.relative_to("01_raw") if raw_rel.parts and raw_rel.parts[0] == "01_raw" else Path(raw_rel.name)
                if active.exists():
                    results.append((active, rel_inside, st.lower()))
            if results:
                return results
        except Exception:
            pass

    # 若尚未跑過 media_qc，依序掃描 fixed → pass → raw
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
        if results and label in ("fixed", "pass"):
            continue
    return results


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="照片風格調色引擎（含 @raylivez 暗調電影風，Win10 & macOS 通用）")
    parser.add_argument("--list-styles", action="store_true", help="列出所有可用風格預設")
    parser.add_argument("--project", help="專案名稱（自動將修正與優質照片調色存至 02_qc/styled/<風格>/）")
    parser.add_argument("--style", default="raylivez_moody", help="風格名稱（預設 raylivez_moody）")
    parser.add_argument("--strength", type=float, default=0.85, help="風格強度 0.0~1.2（預設 0.85）")
    parser.add_argument("--only-fixed", action="store_true", help="僅處理 02_qc/fixed/ 的照片（不含 pass/）")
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

    if args.style not in styles:
        print(f"找不到風格：{args.style}（可用：{', '.join(styles.keys())}）")
        return 1

    preset = styles[args.style]

    # 單張模式
    if args.input:
        src = Path(args.input).expanduser().resolve()
        if not src.exists():
            print(f"找不到照片：{src}")
            return 1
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
        print("【使用提醒】請指定 --project <專案名> 批次調色，或 --input <照片路徑> 單張調色，或 --list-styles 查看所有風格。")
        return 1

    proj_root = create_project(args.project, ws)
    photos = collect_project_good_photos(proj_root, include_pass=not args.only_fixed)
    if not photos:
        print(f"【提示】專案 {args.project} 中目前沒有可供調色的優質或修復後照片（已略過軟刪除檔案）。")
        return 0

    out_style_dir = proj_root / "02_qc" / "styled" / args.style
    out_style_dir.mkdir(parents=True, exist_ok=True)
    prev_dir = proj_root / "02_qc" / "_previews"

    print(f"開始套用風格 [{preset.get('label', args.style)}]（強度 {args.strength:.2f}），共 {len(photos)} 張照片...")
    print(f"  輸出資料夾：{out_style_dir}（不會覆蓋 01_raw/ 與 02_qc/fixed/）")

    records = []
    for idx, (src_abs, rel_inside, origin_kind) in enumerate(photos, 1):
        bgr, _ = load_photo_exif_upright(src_abs)
        if bgr is None:
            continue
        styled = apply_style_bgr(bgr, preset, strength=args.strength, seed=100 + idx)
        dst = out_style_dir / rel_inside
        save_photo(styled, dst)

        prev_path = prev_dir / f"styled_{args.style}_{src_abs.stem}.jpg"
        save_before_after_preview(bgr, styled, prev_path, label=f"CLEAN | {args.style} ({src_abs.name})")

        src_rel = src_abs.relative_to(proj_root).as_posix()
        dst_rel = dst.relative_to(proj_root).as_posix()
        print(f"  [{idx}/{len(photos)}] {src_rel} → {dst_rel}")
        records.append(
            {
                "source_rel": src_rel,
                "source_kind": origin_kind,
                "styled_rel": dst_rel,
                "preview_rel": prev_path.relative_to(proj_root).as_posix(),
            }
        )

    now_iso = datetime.now().astimezone().isoformat()
    manifest_out = {
        "project": args.project,
        "style": args.style,
        "style_label": preset.get("label", args.style),
        "strength": args.strength,
        "updated_at": now_iso,
        "count": len(records),
        "items": records,
    }
    (out_style_dir / "style_manifest.json").write_text(
        json.dumps(manifest_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md_lines = [
        f"# 照片風格調色報告（{preset.get('label', args.style)}）",
        "",
        f"- **專案**：`{args.project}`",
        f"- **套用風格**：`{args.style}`（強度 `{args.strength:.2f}`）",
        f"- **參考風格**：{preset.get('summary', '')}",
        f"- **輸出位置**：`02_qc/styled/{args.style}/`（`01_raw/` 與 `02_qc/fixed/` 均保持原樣）",
        f"- **完成張數**：{len(records)} 張",
        "",
        "| 來源照片 | 風格成品 | 前後對比縮圖 |",
        "|---|---|---|",
    ]
    for r in records:
        md_lines.append(f"| `{r['source_rel']}` | `{r['styled_rel']}` | `{r['preview_rel']}` |")
    (out_style_dir / "style_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print(f"\n全部完成！共產出 {len(records)} 張風格照：")
    print(f"  成品資料夾：{out_style_dir}")
    print(f"  對比預覽圖：{prev_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
