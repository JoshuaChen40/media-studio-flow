#!/usr/bin/env python3
"""跨平台照片視覺精選、品質審查與多組 TOP N 精選包輸出引擎（Windows 10/11 & macOS 通用）。

核心功能（5 個子指令）：
  1. sheets      : 產出帶編號與檔名標籤的 Contact Sheets（預設 6x5），供全活動快速一覽。
  2. compare     : 產出高解析度「CLEAN QC | STYLED」逐張左右對比圖，避免盲套風格濾鏡。
  3. zoom-faces  : 產出放大臉部／上半身檢視條，嚴格把關「零閉眼、零瞇眼、零難看表情」。
  4. exclude     : 管理永久排除紀錄（02_qc/_curation/excluded.json），確保淘汰照絕不被補回。
  5. export-pack : 依 JSON 精選清單輸出獨立 TOP N／主題精選資料夾（自動防呆擋下排除清單照片），
                   同步生成動態列數的總覽拼圖（<pack>_showcase.jpg）與圖文說明（README.md）。

用法範例：
  # 1. 產出全活動 Contact Sheets
  python pipeline/photo_curate.py sheets --project 2026chrismas

  # 2. 針對候選名單產出乾淨版 vs 風格版高解析左右對比圖
  python pipeline/photo_curate.py compare --project 2026chrismas --files DSC_9238.JPG DSC_9301.JPG

  # 3. 放大臉部檢查舞團／團體照是否有閉眼
  python pipeline/photo_curate.py zoom-faces --project 2026chrismas --files DSC_9398.JPG DSC_9405.JPG

  # 4. 登記或查詢永久排除清單
  python pipeline/photo_curate.py exclude --project 2026chrismas --add DSC_9541.JPG --reason "人物閉眼"
  python pipeline/photo_curate.py exclude --project 2026chrismas --list

  # 5. 輸出 TOP12 / 主題精選包（自動檢查排除清單、複製檔案、產出總覽拼圖與 README.md）
  python pipeline/photo_curate.py export-pack --project 2026chrismas --spec my_pack.json
"""
import argparse
import json
import math
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402
from photo_enhance import PHOTO_EXTS, load_photo_exif_upright, save_photo  # noqa: E402
from photo_style import collect_project_good_photos  # noqa: E402


def _default_exclude_path(proj_root: Path) -> Path:
    return proj_root / "02_qc" / "_curation" / "excluded.json"


def load_excluded(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and "items" in data:
            return {k: v for k, v in data["items"].items()}
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def save_excluded(path: Path, items: dict[str, dict], project_name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "project": project_name,
        "updated_at": datetime.now().astimezone().isoformat(),
        "count": len(items),
        "items": dict(sorted(items.items())),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _find_in_dir(base_dir: Path, filename: str) -> Path | None:
    if not base_dir.is_dir():
        return None
    direct = base_dir / filename
    if direct.exists():
        return direct
    target = Path(filename).name.lower()
    for p in base_dir.rglob("*"):
        if p.is_file() and p.name.lower() == target:
            return p
    return None


def resolve_photo_source(proj_root: Path, filename: str, source: str = "clean", style: str = "raylivez_moody") -> Path | None:
    """
    依來源規則解析照片實際路徑：
      - "rescued"          : 02_qc/rescued_custom/
      - "fixed"            : 02_qc/fixed/
      - "pass"             : 02_qc/pass/ → 退回 01_raw/
      - "clean" (預設)     : 依序 rescued_custom → fixed → pass → 01_raw
      - "styled" 或 "styled:<style_name>" : 02_qc/styled/<style_name>/
      - "raw"              : 01_raw/
      - 直接路徑（相對專案根目錄或絕對路徑）
    """
    src_norm = (source or "clean").strip()
    if src_norm.startswith("styled:"):
        st_name = src_norm.split(":", 1)[1].strip() or style
        return _find_in_dir(proj_root / "02_qc" / "styled" / st_name, filename)
    if src_norm == "styled":
        return _find_in_dir(proj_root / "02_qc" / "styled" / style, filename)
    if src_norm == "rescued":
        return _find_in_dir(proj_root / "02_qc" / "rescued_custom", filename)
    if src_norm == "fixed":
        return _find_in_dir(proj_root / "02_qc" / "fixed", filename)
    if src_norm == "pass":
        return _find_in_dir(proj_root / "02_qc" / "pass", filename) or _find_in_dir(proj_root / "01_raw", filename)
    if src_norm == "raw":
        return _find_in_dir(proj_root / "01_raw", filename)
    if src_norm == "clean":
        for d in (
            proj_root / "02_qc" / "rescued_custom",
            proj_root / "02_qc" / "fixed",
            proj_root / "02_qc" / "pass",
            proj_root / "01_raw",
        ):
            found = _find_in_dir(d, filename)
            if found:
                return found
        return None
    # 明確路徑
    p = Path(src_norm)
    if not p.is_absolute():
        p = proj_root / p
    if p.is_file():
        return p
    if p.is_dir():
        return _find_in_dir(p, filename)
    return None


def _letterbox_tile(bgr: np.ndarray, tw: int, th: int, header_h: int = 26, label: str = "", color=(220, 240, 255)) -> np.ndarray:
    h, w = bgr.shape[:2]
    sc = min(tw / max(1, w), th / max(1, h))
    nw, nh = max(2, int(w * sc)), max(2, int(h * sc))
    rs = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
    tile = np.full((th + header_h, tw, 3), 24, dtype=np.uint8)
    y0 = header_h + (th - nh) // 2
    x0 = (tw - nw) // 2
    tile[y0 : y0 + nh, x0 : x0 + nw] = rs
    if label:
        cv2.putText(tile, label[:46], (6, header_h - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 1, cv2.LINE_AA)
    return tile


def cmd_sheets(args: argparse.Namespace) -> int:
    proj_root = create_project(args.project, Path(args.workspace))
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (proj_root / "02_qc" / "_curation" / "contact_sheets")
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.files:
        photo_list = []
        for f in args.files:
            p = resolve_photo_source(proj_root, f, source="clean")
            if p:
                photo_list.append((p, p.name))
    else:
        good = collect_project_good_photos(proj_root, include_pass=True)
        photo_list = [(src_abs, src_abs.name) for src_abs, _, _ in good]

    if not photo_list:
        print("找不到可製作 Contact Sheet 的照片。")
        return 1

    cols = max(1, int(args.cols))
    rows = max(1, int(args.rows))
    per_sheet = cols * rows
    tw, th, hh = 320, 214, 26
    n_sheets = math.ceil(len(photo_list) / per_sheet)

    print(f"正在產出 {n_sheets} 張 Contact Sheets（共 {len(photo_list)} 張照片，每張 {cols}x{rows}）...")
    for s in range(n_sheets):
        chunk = photo_list[s * per_sheet : (s + 1) * per_sheet]
        actual_rows = math.ceil(len(chunk) / cols)
        canvas = np.full((actual_rows * (th + hh), cols * tw, 3), 18, dtype=np.uint8)
        for j, (fp, name) in enumerate(chunk):
            bgr, _ = load_photo_exif_upright(fp)
            if bgr is None:
                continue
            global_idx = s * per_sheet + j + 1
            tile = _letterbox_tile(bgr, tw, th, header_h=hh, label=f"#{global_idx:03d} {name}")
            r, c = divmod(j, cols)
            canvas[r * (th + hh) : (r + 1) * (th + hh), c * tw : (c + 1) * tw] = tile
        out_p = out_dir / f"sheet_{s+1:02d}.jpg"
        save_photo(canvas, out_p, quality=86)
        print(f"  產出：{out_p}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    proj_root = create_project(args.project, Path(args.workspace))
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (proj_root / "02_qc" / "_curation" / "clean_vs_styled")
    out_dir.mkdir(parents=True, exist_ok=True)
    style = args.style

    files = list(args.files or [])
    if not files:
        styled_dir = proj_root / "02_qc" / "styled" / style
        if styled_dir.is_dir():
            files = sorted(p.name for p in styled_dir.rglob("*") if p.is_file() and p.suffix.lower() in PHOTO_EXTS)
    if not files:
        print(f"找不到可供比對的照片（請以 --files 指定檔名，或確認 02_qc/styled/{style}/ 已存在）。")
        return 1

    per_sheet = max(1, int(args.per_sheet))
    tw, th, hh = 640, 426, 30
    n_sheets = math.ceil(len(files) / per_sheet)
    print(f"正在產出 {n_sheets} 張 Clean vs {style} 左右對比表（共 {len(files)} 張）...")

    for s in range(n_sheets):
        chunk = files[s * per_sheet : (s + 1) * per_sheet]
        rows_arr = []
        for idx_in_chunk, fname in enumerate(chunk, 1):
            clean_p = resolve_photo_source(proj_root, fname, source="clean")
            styled_p = resolve_photo_source(proj_root, fname, source=f"styled:{style}")
            clean_im = load_photo_exif_upright(clean_p)[0] if clean_p else None
            styled_im = load_photo_exif_upright(styled_p)[0] if styled_p else None

            if clean_im is None and styled_im is None:
                continue
            if clean_im is None:
                clean_im = np.full((th, tw, 3), 32, dtype=np.uint8)
                cv2.putText(clean_im, "NO CLEAN FILE", (40, th // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (120, 120, 255), 2)
            if styled_im is None:
                styled_im = np.full((th, tw, 3), 32, dtype=np.uint8)
                cv2.putText(styled_im, f"NO {style}", (40, th // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (160, 160, 160), 2)

            left = _letterbox_tile(
                clean_im, tw, th, header_h=hh,
                label=f"{fname} | CLEAN ({clean_p.parent.name if clean_p else 'N/A'})",
                color=(150, 255, 180),
            )
            right = _letterbox_tile(
                styled_im, tw, th, header_h=hh,
                label=f"{fname} | STYLED ({style})",
                color=(255, 220, 150),
            )
            rows_arr.append(np.hstack([left, right]))

        if rows_arr:
            canvas = np.vstack(rows_arr)
            out_p = out_dir / f"compare_{s+1:02d}.jpg"
            save_photo(canvas, out_p, quality=88)
            print(f"  產出：{out_p}")
    return 0


def cmd_zoom_faces(args: argparse.Namespace) -> int:
    proj_root = create_project(args.project, Path(args.workspace))
    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (proj_root / "02_qc" / "_curation" / "face_zoom")
    out_dir.mkdir(parents=True, exist_ok=True)

    crop_parts = [float(x.strip()) for x in args.crop.split(",")]
    if len(crop_parts) != 4:
        print("--crop 必須為 4 個 0..1 比例值：x0,y0,x1,y1")
        return 1
    cx0, cy0, cx1, cy1 = crop_parts

    tiles = []
    tw, th, hh = 820, 460, 32
    for fname in args.files:
        src_p = resolve_photo_source(proj_root, fname, source=args.source)
        if src_p is None:
            print(f"  [略過] 找不到照片：{fname}")
            continue
        bgr, _ = load_photo_exif_upright(src_p)
        if bgr is None:
            continue
        h, w = bgr.shape[:2]
        x0, x1 = int(w * cx0), int(w * cx1)
        y0, y1 = int(h * cy0), int(h * cy1)
        crop = bgr[max(0, y0) : max(y0 + 2, y1), max(0, x0) : max(x0 + 2, x1)]
        gray = cv2.cvtColor(cv2.resize(crop, (min(800, crop.shape[1]), max(2, int(crop.shape[0] * min(800, crop.shape[1]) / max(1, crop.shape[1]))))), cv2.COLOR_BGR2GRAY)
        sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        tile = _letterbox_tile(
            crop, tw, th, header_h=hh,
            label=f"FACE CHECK: {fname} ({w}x{h}, sharp={sharp:.0f})",
            color=(175, 240, 255),
        )
        tiles.append(tile)

    if not tiles:
        print("沒有可檢視的照片。")
        return 1

    cols = max(1, int(args.cols))
    per_sheet = cols * max(1, int(args.rows))
    n_sheets = math.ceil(len(tiles) / per_sheet)
    for s in range(n_sheets):
        chunk = tiles[s * per_sheet : (s + 1) * per_sheet]
        actual_rows = math.ceil(len(chunk) / cols)
        canvas = np.full((actual_rows * (th + hh), cols * tw, 3), 18, dtype=np.uint8)
        for j, tile in enumerate(chunk):
            r, c = divmod(j, cols)
            canvas[r * (th + hh) : (r + 1) * (th + hh), c * tw : (c + 1) * tw] = tile
        out_p = out_dir / f"face_zoom_{s+1:02d}.jpg"
        save_photo(canvas, out_p, quality=92)
        print(f"產出臉部／眼神放大檢視圖：{out_p}")
    return 0


def cmd_exclude(args: argparse.Namespace) -> int:
    proj_root = create_project(args.project, Path(args.workspace))
    ex_path = Path(args.exclude_file).expanduser().resolve() if args.exclude_file else _default_exclude_path(proj_root)
    items = load_excluded(ex_path)

    changed = False
    if args.add:
        now = datetime.now().astimezone().isoformat()
        for fn in args.add:
            key = Path(fn).name
            items[key] = {"reason": args.reason or "使用者指定移除", "updated_at": now}
            print(f"已加入永久排除清單：{key}（原因：{items[key]['reason']}）")
            changed = True

    if args.remove:
        for fn in args.remove:
            key = Path(fn).name
            if key in items:
                del items[key]
                print(f"已從排除清單移除（恢復可選）：{key}")
                changed = True
            else:
                print(f"排除清單中無此檔案：{key}")

    if changed:
        save_excluded(ex_path, items, args.project)
        print(f"已更新排除紀錄：{ex_path}")

    if args.list or not changed:
        print(f"=== 專案 {args.project} 永久排除清單（共 {len(items)} 張）===")
        for k, v in sorted(items.items()):
            reason = v.get("reason", "") if isinstance(v, dict) else str(v)
            print(f"  - {k:<18} | {reason}")
    return 0


def cmd_export_pack(args: argparse.Namespace) -> int:
    proj_root = create_project(args.project, Path(args.workspace))
    spec_path = Path(args.spec).expanduser().resolve()
    if not spec_path.exists():
        print(f"找不到精選規格檔：{spec_path}")
        return 1

    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    pack_name = args.pack_name or spec.get("pack_name") or spec_path.stem
    title = spec.get("title") or pack_name
    description = spec.get("description") or ""
    entries = spec.get("items", [])
    if not entries:
        print("精選規格檔中沒有任何照片項目（items 為空）。")
        return 1

    # 強制防呆：檢查是否誤選任何在永久排除清單內的照片
    ex_path = Path(args.exclude_file).expanduser().resolve() if args.exclude_file else _default_exclude_path(proj_root)
    excluded = load_excluded(ex_path)
    if not args.ignore_excluded and excluded:
        conflicts = []
        for e in entries:
            fn = Path(e["file"]).name
            if fn in excluded:
                reason = excluded[fn].get("reason", "") if isinstance(excluded[fn], dict) else str(excluded[fn])
                conflicts.append((fn, reason))
        if conflicts:
            print("【防呆攔截】精選清單包含已登記於永久排除清單（excluded.json）的照片，已停止輸出：")
            for fn, r in conflicts:
                print(f"  - {fn}（排除原因：{r}）")
            print("請先更換照片，或先以 `photo_curate.py exclude --remove <檔名>` 解除排除後再輸出。")
            return 2

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else (proj_root / "07_exports" / pack_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    exported = []
    tiles = []
    tw, th, hh = 420, 280, 28
    missing = []

    for idx, e in enumerate(entries, 1):
        fname = Path(e["file"]).name
        src_kind = e.get("source", "clean")
        src_p = resolve_photo_source(proj_root, fname, source=src_kind)
        if src_p is None or not src_p.exists():
            missing.append((fname, src_kind))
            continue

        dst_name = f"{idx:02d}_{fname}"
        dst_p = out_dir / dst_name
        shutil.copy2(src_p, dst_p)

        bgr, _ = load_photo_exif_upright(dst_p)
        if bgr is not None:
            seg = e.get("segment", "")
            lbl = f"{idx:02d} {fname} [{src_kind}]"
            tiles.append(_letterbox_tile(bgr, tw, th, header_h=hh, label=lbl, color=(235, 245, 255)))

        exported.append({
            "num": idx,
            "file": fname,
            "export_name": dst_name,
            "source": src_kind,
            "source_path": src_p.relative_to(proj_root).as_posix() if proj_root in src_p.parents else str(src_p),
            "segment": e.get("segment", "未分類"),
            "caption": e.get("caption", ""),
            "note": e.get("note", ""),
        })

    if missing:
        print("【警告】以下檔案找不到來源，未匯出：")
        for fn, sk in missing:
            print(f"  - {fn} (source={sk})")

    if not exported:
        print("沒有任何照片成功匯出。")
        return 1

    # 動態列數產出總覽拼圖（絕不因張數變動而報錯！）
    cols = max(1, int(args.cols))
    actual_rows = math.ceil(len(tiles) / cols)
    canvas = np.full((actual_rows * (th + hh), cols * tw, 3), 18, dtype=np.uint8)
    for j, tile in enumerate(tiles):
        r, c = divmod(j, cols)
        canvas[r * (th + hh) : (r + 1) * (th + hh), c * tw : (c + 1) * tw] = tile
    showcase_path = out_dir / f"{pack_name}_showcase.jpg"
    save_photo(canvas, showcase_path, quality=90)

    # 產出 README.md
    seg_counts = Counter(x["segment"] for x in exported)
    src_counts = Counter(x["source"] for x in exported)
    md_lines = [
        f"# {title}（共 {len(exported)} 張）",
        "",
        f"- **更新時間**：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}",
        f"- **總覽拼圖**：`{showcase_path.name}`",
    ]
    if description:
        md_lines.append(f"- **精選說明**：{description}")
    md_lines.extend([
        f"- **環節分布**：{'、'.join(f'{k} {v} 張' for k, v in seg_counts.items())}",
        f"- **版本來源**：{'、'.join(f'{k} {v} 張' for k, v in src_counts.items())}",
        "",
        "| 編號 | 檔名 | 環節 | 版本來源 | 說明 |",
        "|---:|---|---|---|---|",
    ])
    for x in exported:
        desc_col = " — ".join(p for p in [x["caption"], x["note"]] if p)
        md_lines.append(f"| {x['num']:02d} | `{x['export_name']}` | {x['segment']} | `{x['source']}` | {desc_col} |")

    readme_path = out_dir / "README.md"
    readme_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print(f"精選包輸出完成（共 {len(exported)} 張）：{out_dir}")
    print(f"  總覽拼圖：{showcase_path}")
    print(f"  說明文件：{readme_path}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="照片視覺精選、臉部審查、排除清單與多組 TOP N 精選包輸出工具")
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. sheets
    p_sh = sub.add_parser("sheets", help="產出帶檔名標籤的 Contact Sheets")
    p_sh.add_argument("--project", required=True)
    p_sh.add_argument("--files", nargs="*", help="可選：只針對特定檔名製作")
    p_sh.add_argument("--cols", type=int, default=6)
    p_sh.add_argument("--rows", type=int, default=5)
    p_sh.add_argument("--out-dir", help="自訂輸出資料夾")
    p_sh.add_argument("--workspace", default=str(WORKSPACE_ROOT))
    p_sh.set_defaults(func=cmd_sheets)

    # 2. compare
    p_cmp = sub.add_parser("compare", help="產出 Clean QC vs Styled 高解析左右對比圖")
    p_cmp.add_argument("--project", required=True)
    p_cmp.add_argument("--files", nargs="*", help="欲比對的檔名（省略則比對全部已風格化照片）")
    p_cmp.add_argument("--style", default="raylivez_moody")
    p_cmp.add_argument("--per-sheet", type=int, default=4, help="每張對比圖放幾組（預設 4 組）")
    p_cmp.add_argument("--out-dir", help="自訂輸出資料夾")
    p_cmp.add_argument("--workspace", default=str(WORKSPACE_ROOT))
    p_cmp.set_defaults(func=cmd_compare)

    # 3. zoom-faces
    p_zf = sub.add_parser("zoom-faces", help="產出臉部／上半身放大檢視圖（防閉眼、防怪表情）")
    p_zf.add_argument("--project", required=True)
    p_zf.add_argument("--files", nargs="+", required=True, help="欲放大檢視的檔名")
    p_zf.add_argument("--source", default="clean", help="照片來源（clean / fixed / pass / raw / styled）")
    p_zf.add_argument("--crop", default="0.05,0.08,0.95,0.68", help="臉部放大裁切比例 x0,y0,x1,y1")
    p_zf.add_argument("--cols", type=int, default=2)
    p_zf.add_argument("--rows", type=int, default=3)
    p_zf.add_argument("--out-dir", help="自訂輸出資料夾")
    p_zf.add_argument("--workspace", default=str(WORKSPACE_ROOT))
    p_zf.set_defaults(func=cmd_zoom_faces)

    # 4. exclude
    p_ex = sub.add_parser("exclude", help="管理專案永久排除清單（excluded.json）")
    p_ex.add_argument("--project", required=True)
    p_ex.add_argument("--add", nargs="+", help="新增永久排除的檔名")
    p_ex.add_argument("--reason", default="", help="排除原因（例：人物閉眼、構圖沒重點）")
    p_ex.add_argument("--remove", nargs="+", help="從排除清單移出（恢復可選）")
    p_ex.add_argument("--list", action="store_true", help="列出所有永久排除檔案")
    p_ex.add_argument("--exclude-file", help="自訂排除清單 JSON 路徑")
    p_ex.add_argument("--workspace", default=str(WORKSPACE_ROOT))
    p_ex.set_defaults(func=cmd_exclude)

    # 5. export-pack
    p_exp = sub.add_parser("export-pack", help="依 JSON 規格輸出獨立 TOP N／主題精選包（自動防呆與產出拼圖＋README）")
    p_exp.add_argument("--project", required=True)
    p_exp.add_argument("--spec", required=True, help="精選清單 JSON 檔路徑")
    p_exp.add_argument("--pack-name", help="精選資料夾名稱（覆寫 spec 內的 pack_name）")
    p_exp.add_argument("--cols", type=int, default=4, help="總覽拼圖每列張數（預設 4）")
    p_exp.add_argument("--out-dir", help="自訂輸出資料夾（預設 07_exports/<pack_name>/）")
    p_exp.add_argument("--exclude-file", help="自訂排除清單 JSON 路徑")
    p_exp.add_argument("--ignore-excluded", action="store_true", help="忽略排除清單防呆檢查")
    p_exp.add_argument("--workspace", default=str(WORKSPACE_ROOT))
    p_exp.set_defaults(func=cmd_export_pack)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
