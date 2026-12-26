#!/usr/bin/env python3
"""跨平台 YT 授權配樂挑選、人聲閃避混音（Audio Ducking）與授權署名自動產生器。

特色：
  - 僅從 assets_shared/bgm_yt_library/ 安全白名單曲庫挑歌（YT Audio Library / CC0 / CC BY）。
  - 自動使用 FFmpeg sidechaincompress：有人說話時自動壓低配樂，無人說話時平滑回升。
  - 自動將配樂循環／淡入淡出對齊影片長度，並將需署名的授權文字寫入 music_credits.txt。

用法：
  python pipeline/bgm_ducking.py --project 20261223_my_video --video "02_qc/pass/VID_0001.mp4" --mood upbeat
  python pipeline/bgm_ducking.py --project 20261223_my_video --video "02_qc/pass/VID_0001.mp4" --bgm "assets_shared/bgm_yt_library/upbeat/demo.mp3"
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def find_ffmpeg() -> tuple[str, str]:
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if not ff:
        for cand in (
            Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe",
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
        ):
            if cand.exists():
                ff = str(cand)
                break
    if not ff:
        winget_pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
        if winget_pkgs.is_dir():
            for pkg in sorted(winget_pkgs.glob("Gyan.FFmpeg*"), reverse=True):
                exes = sorted(pkg.rglob("ffmpeg.exe"))
                if exes:
                    ff = str(exes[0])
                    break
    if not fp and ff:
        sib = Path(ff).with_name("ffprobe" + Path(ff).suffix)
        if sib.exists():
            fp = str(sib)
    if not fp:
        cand = Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffprobe.exe"
        if cand.exists():
            fp = str(cand)
    if not ff:
        raise RuntimeError("找不到 ffmpeg。")
    return ff, fp or "ffprobe"


def probe_duration_and_audio(media_path: Path, ffprobe: str) -> tuple[float, bool]:
    res = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(media_path)],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        return 0.0, False
    data = json.loads(res.stdout)
    dur = float(data.get("format", {}).get("duration", 0.0) or 0.0)
    has_audio = any(st.get("codec_type") == "audio" for st in data.get("streams", []))
    return dur, has_audio


def pick_bgm_track(workspace_root: Path, mood: str | None, explicit_bgm: str | None) -> tuple[Path | None, dict]:
    bgm_root = workspace_root / "assets_shared" / "bgm_yt_library"
    manifest_path = bgm_root / "manifest.json"
    manifest_tracks = []
    if manifest_path.exists():
        try:
            manifest_tracks = json.loads(manifest_path.read_text(encoding="utf-8")).get("tracks", [])
        except Exception:
            manifest_tracks = []

    if explicit_bgm:
        p = Path(explicit_bgm)
        if not p.is_absolute():
            p = (workspace_root / p).resolve()
        if not p.exists():
            raise FileNotFoundError(f"找不到指定配樂：{p}")
        meta = next((t for t in manifest_tracks if Path(t.get("file", "")).name == p.name), {})
        return p, meta or {"title": p.stem, "license": "使用者指定（請確認符合 YT 授權）", "attribution_required": False}

    # 先從 manifest 依 mood 找
    if mood:
        for t in manifest_tracks:
            if t.get("mood", "").lower() == mood.lower():
                cand = bgm_root / t["file"]
                if cand.exists():
                    return cand, t
        # 若 manifest 尚未登記，掃描對應情緒資料夾
        mood_dir = bgm_root / mood
        if mood_dir.is_dir():
            for f in sorted(mood_dir.iterdir()):
                if f.is_file() and f.suffix.lower() in AUDIO_EXTS:
                    return f, {"title": f.stem, "mood": mood, "license": "YT Audio Library / 本機授權曲庫", "attribution_required": False}

    # 最後掃描整個 bgm_yt_library
    for f in sorted(bgm_root.rglob("*")):
        if f.is_file() and f.suffix.lower() in AUDIO_EXTS:
            return f, {"title": f.stem, "license": "YT Audio Library / 本機授權曲庫", "attribution_required": False}

    return None, {}


def mix_with_ducking(
    video_path: Path,
    bgm_path: Path,
    out_video: Path,
    bgm_volume: float = 0.22,
    fade_sec: float = 1.5,
) -> None:
    ffmpeg, ffprobe = find_ffmpeg()
    dur, has_audio = probe_duration_and_audio(video_path, ffprobe)
    if dur <= 0:
        raise RuntimeError(f"無法取得影片長度：{video_path}")

    fade_out_start = max(0.0, dur - fade_sec)
    out_video.parent.mkdir(parents=True, exist_ok=True)

    if has_audio:
        # 有人聲／原音軌：sidechaincompress 自動閃避人聲
        fc = (
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"asplit=2[voice_out][voice_sc];"
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={bgm_volume:.3f},"
            f"afade=t=in:st=0:d={min(fade_sec, dur/3):.2f},"
            f"afade=t=out:st={fade_out_start:.2f}:d={min(fade_sec, dur/3):.2f}[bgm_pre];"
            f"[bgm_pre][voice_sc]sidechaincompress=threshold=0.03:ratio=6:attack=25:release=350[bgm_duck];"
            f"[voice_out][bgm_duck]amix=inputs=2:duration=first:dropout_transition=2,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )
    else:
        # 無原音軌（例：純風景空鏡）：直接鋪設配樂與淡入淡出
        fc = (
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,"
            f"volume={max(bgm_volume, 0.45):.3f},"
            f"afade=t=in:st=0:d={min(fade_sec, dur/3):.2f},"
            f"afade=t=out:st={fade_out_start:.2f}:d={min(fade_sec, dur/3):.2f},"
            f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]"
        )

    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-i", str(video_path),
        "-stream_loop", "-1", "-i", str(bgm_path),
        "-filter_complex", fc,
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        str(out_video),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 混音失敗：{res.stderr.strip()}")


def write_credits(project_root: Path, bgm_path: Path, meta: dict) -> None:
    lines = [
        "=== 本集使用授權配樂清單（YouTube 上架備查） ===",
        f"曲目：{meta.get('title', bgm_path.stem)}",
        f"檔案：{bgm_path.name}",
        f"授權：{meta.get('license', 'YT Audio Library / CC0')}",
        f"需要標註創作者（Attribution）：{'是' if meta.get('attribution_required') else '否'}",
    ]
    if meta.get("attribution_text"):
        lines.extend(["", "【請貼到 YouTube 說明欄】", meta["attribution_text"]])
    text = "\n".join(lines) + "\n"
    (project_root / "04_audio_and_subs" / "music_credits.txt").write_text(text, encoding="utf-8")
    (project_root / "07_exports" / "youtube_pack" / "music_credits.txt").write_text(text, encoding="utf-8")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="YT 授權配樂挑選與人聲閃避混音（Win10 & macOS）")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--video", required=True, help="輸入影片路徑")
    parser.add_argument("--mood", default="calm_explain", help="曲風情緒（upbeat / calm_explain / cinematic）")
    parser.add_argument("--bgm", help="手動指定配樂檔路徑（選填）")
    parser.add_argument("--volume", type=float, default=0.22, help="背景配樂基準音量（預設 0.22）")
    parser.add_argument("--out", help="輸出影片路徑（預設存於 06_work_cache/<stem>_bgm.mp4）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    ws = Path(args.workspace)
    proj_root = create_project(args.project, ws)
    vid = Path(args.video)
    if not vid.is_absolute():
        vid = (proj_root / vid).resolve()
    if not vid.exists():
        print(f"找不到輸入影片：{vid}")
        return 1

    bgm_path, meta = pick_bgm_track(ws, args.mood, args.bgm)
    if not bgm_path:
        print("【新手提醒】assets_shared/bgm_yt_library/ 目前還沒有放任何音樂檔！")
        print("  請到 YouTube Studio → 音樂庫 下載幾首免版稅 MP3，放進：")
        print(f"  {ws / 'assets_shared' / 'bgm_yt_library' / args.mood}")
        print("  放好後再重跑一次即可自動配樂與人聲閃避混音。")
        return 2

    out_path = Path(args.out) if args.out else (proj_root / "06_work_cache" / f"{vid.stem}_bgm.mp4")
    print(f"已選配樂：{bgm_path.name}（{meta.get('license', '授權曲庫')}），開始人聲閃避混音...")
    mix_with_ducking(vid, bgm_path, out_path, bgm_volume=args.volume)
    write_credits(proj_root, bgm_path, meta)
    print(f"混音完成！輸出：{out_path}")
    print(f"授權紀錄已自動寫入：{proj_root / '07_exports' / 'youtube_pack' / 'music_credits.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
