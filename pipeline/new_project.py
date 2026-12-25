#!/usr/bin/env python3
"""跨平台建立標準化影片專案資料夾結構（Windows 10/11 & macOS 通用）。

用法：
  python pipeline/new_project.py --project 20261223_my_video
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]', "_", name.strip())
    if not cleaned:
        raise ValueError("專案名稱不可為空。")
    return cleaned


def create_project(project_name: str, workspace_root: Path = WORKSPACE_ROOT) -> Path:
    safe_name = sanitize_name(project_name)
    project_root = workspace_root / "projects" / safe_name

    subdirs = [
        "00_brief_and_plan",
        "01_raw",
        "02_qc/pass",
        "02_qc/fixed",
        "02_qc/styled",
        "02_qc/_soft_deleted",
        "02_qc/_previews",
        "03_ai_generated",
        "04_audio_and_subs",
        "05_graphics",
        "06_work_cache",
        "07_exports/yt_16x9",
        "07_exports/shorts_9x16",
        "07_exports/edit_xml_prores",
        "07_exports/preview_light",
        "07_exports/youtube_pack",
    ]
    for d in subdirs:
        (project_root / d).mkdir(parents=True, exist_ok=True)

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    now_iso = datetime.now().astimezone().isoformat()

    plan_path = project_root / "00_brief_and_plan" / "plan_confirm.md"
    if not plan_path.exists():
        plan_path.write_text(
            f"""# 影片企劃、分鏡與個人期望確認單

- **專案名稱**：{safe_name}
- **建立時間**：{now_str}
- **確認狀態**：[ ] 待使用者確認 / [ ] 已拍板開工

---

## 1. 個人期望與核心設定
- **影片主題與核心訊息**：
- **目標觀眾**：
- **影片節奏**：[ ] 明快緊湊（刪空拍留 0.25s） / [ ] 舒緩自然 / [ ] 紀錄片感
- **畫面風格**：[ ] 寫實原色 / [ ] Raylivez 暗調電影城市風（`raylivez_moody`） / [ ] Raylivez 日常輕暗調（`raylivez_daylight`） / [ ] Raylivez 濃郁雨夜（`raylivez_night`） / [ ] 暖色電影感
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
- `02_qc/fixed/`：輕度過曝、偏暗、軟焦、歪斜或過黃過藍之自動修復版（乾淨基底）
- `02_qc/styled/<風格名>/`：將優質與修復照片套用攝影風格（如 `raylivez_moody`）後另存的成品資料夾
- `02_qc/_soft_deleted/`：嚴重過曝死白、嚴重失焦或無聲廢片（軟刪除標記，隨時可救回）

## 4. 腳本與分鏡摘要
（完成 02_qc 質檢後，由 AI 依優質素材摘要填入並交由使用者拍板）
""",
            encoding="utf-8",
        )

    qc_manifest = project_root / "02_qc" / "qc_manifest.json"
    if not qc_manifest.exists():
        qc_manifest.write_text(
            json.dumps(
                {
                    "project": safe_name,
                    "raw_readonly": True,
                    "soft_delete": "link_and_manifest_only",
                    "updated_at": now_iso,
                    "summary": {"total": 0, "pass": 0, "fixed": 0, "soft_deleted": 0},
                    "items": [],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return project_root


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="建立標準化影片專案資料夾（Win10 & macOS 通用）")
    parser.add_argument("--project", required=True, help="專案名稱（例如 20261223_my_video）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    root = create_project(args.project, Path(args.workspace))
    print(f"已建立專案資料夾：{root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
