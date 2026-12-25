#!/usr/bin/env python3
"""跨平台透明底 PNG 字卡／章節卡生成器（Windows 10/11 & macOS 通用）。

策略：
  1. 優先讀取 assets_shared/brand_kit/ 內的共用字型（確保 Win10 與 macOS 夥伴字型一致）。
  2. 若無共用字型，自動回退至系統預設繁體中文字型（Win10 微軟正黑體 / macOS 蘋方）。
  3. 預設使用 Pillow 直接高速產出 1920x1080 透明底 RGBA PNG（免瀏覽器開機延遲、Win/Mac 一致）；
     亦可指定 --html 透過無頭 Edge/Chrome 算圖自訂網頁字卡。

用法：
  python pipeline/render_cards.py --project 20261223_my_video --mode chapter --title "第一章：開箱實測" --subtitle "3 分鐘看懂核心重點"
  python pipeline/render_cards.py --project 20261223_my_video --mode callout --title "重點整理" --subtitle "原檔永遠保留於 01_raw"
"""
import argparse
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402


def find_cjk_font(workspace_root: Path) -> Path | None:
    brand_dir = workspace_root / "assets_shared" / "brand_kit"
    if brand_dir.is_dir():
        for ext in ("*.otf", "*.ttf", "*.ttc"):
            found = sorted(brand_dir.glob(ext))
            if found:
                return found[0]

    os_name = platform.system()
    candidates = []
    if os_name == "Windows":
        candidates = [
            Path("C:/Windows/Fonts/msjhbd.ttc"),
            Path("C:/Windows/Fonts/msjh.ttc"),
            Path("C:/Windows/Fonts/mingliu.ttc"),
            Path("C:/Windows/Fonts/kaiu.ttf"),
        ]
    elif os_name == "Darwin":
        candidates = [
            Path("/System/Library/Fonts/PingFang.ttc"),
            Path("/System/Library/Fonts/STHeiti Medium.ttc"),
            Path("/Library/Fonts/Arial Unicode.ttf"),
        ]
    else:
        candidates = [
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
        ]
    for c in candidates:
        if c.exists():
            return c
    return None


def find_headless_browser() -> str | None:
    os_name = platform.system()
    if os_name == "Windows":
        cands = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ]
    elif os_name == "Darwin":
        cands = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        cands = [shutil.which("chromium"), shutil.which("google-chrome"), shutil.which("microsoft-edge")]
    for c in cands:
        if c and Path(c).exists():
            return str(c)
    return None


def load_font(font_path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if font_path and font_path.exists():
        try:
            return ImageFont.truetype(str(font_path), size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def render_chapter_png(out_path: Path, title: str, subtitle: str, font_path: Path | None, accent: tuple[int, int, int]) -> None:
    w, h = 1920, 1080
    img = Image.new("RGBA", (w, h), (15, 23, 42, 240))
    draw = ImageDraw.Draw(img)

    # 裝飾色條
    draw.rounded_rectangle([(180, 410), (196, 670)], radius=8, fill=(*accent, 255))
    f_title = load_font(font_path, 86)
    f_sub = load_font(font_path, 46)

    draw.text((235, 430), title, font=f_title, fill=(255, 255, 255, 255))
    if subtitle:
        draw.text((238, 560), subtitle, font=f_sub, fill=(203, 213, 225, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")


def render_callout_png(out_path: Path, title: str, subtitle: str, font_path: Path | None, accent: tuple[int, int, int]) -> None:
    """避開畫面中央主持人的左側半透明重點字卡（1920x1080 透明底）。"""
    w, h = 1920, 1080
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    box = (80, 220, 740, 440)
    draw.rounded_rectangle(box, radius=24, fill=(15, 23, 42, 215), outline=(*accent, 255), width=4)
    draw.rounded_rectangle((80, 220, 102, 440), radius=10, fill=(*accent, 255))

    f_title = load_font(font_path, 44)
    f_sub = load_font(font_path, 32)
    draw.text((130, 258), title, font=f_title, fill=(255, 255, 255, 255))
    if subtitle:
        draw.text((130, 336), subtitle, font=f_sub, fill=(226, 232, 240, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")


def render_html_headless(html_file: Path, out_path: Path) -> bool:
    browser = find_headless_browser()
    if not browser:
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--default-background-color=00000000",
        "--window-size=1920,1080",
        f"--screenshot={out_path.resolve()}",
        html_file.resolve().as_uri(),
    ]
    res = subprocess.run(cmd, capture_output=True)
    return res.returncode == 0 and out_path.exists()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="跨平台 1920x1080 透明 PNG 字卡與章節卡生成器")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--mode", choices=["chapter", "callout", "html"], default="callout")
    parser.add_argument("--title", default="", help="主標題文字")
    parser.add_argument("--subtitle", default="", help="副標題／補充文字")
    parser.add_argument("--html", help="當 mode=html 時指定 HTML 檔案")
    parser.add_argument("--out", help="輸出檔名（預設存於 05_graphics/）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    ws = Path(args.workspace)
    proj_root = create_project(args.project, ws)
    gdir = proj_root / "05_graphics"
    out_path = Path(args.out) if args.out else (gdir / f"{args.mode}_card.png")
    if not out_path.is_absolute():
        out_path = gdir / out_path

    font_path = find_cjk_font(ws)
    accent = (16, 185, 129)  # 清爽翡翠綠

    if args.mode == "html":
        if not args.html:
            print("mode=html 需要指定 --html 檔案路徑。")
            return 1
        ok = render_html_headless(Path(args.html), out_path)
        if not ok:
            print("無頭瀏覽器算圖失敗，請改用 --mode chapter 或 --mode callout（Pillow 跨平台算圖）。")
            return 1
    elif args.mode == "chapter":
        render_chapter_png(out_path, args.title or "章節標題", args.subtitle, font_path, accent)
    else:
        render_callout_png(out_path, args.title or "重點字卡", args.subtitle, font_path, accent)

    print(f"字卡已生成：{out_path}（字型：{font_path.name if font_path else '系統預設'}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
