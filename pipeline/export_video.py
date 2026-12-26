#!/usr/bin/env python3
"""跨平台硬體加速多格式影片輸出引擎（Windows 10/11 & macOS 通用）。

特點：
  - 自動偵測並實測本機最快可用硬體編碼器：
      macOS   : h264_videotoolbox → libx264
      Windows : h264_nvenc → h264_qsv → h264_amf → libx264
    並將探測結果快取於 06_work_cache/encoder_cache.json 避免重複測試。
  - 完整解決 Windows 10 FFmpeg 中文路徑燒字幕崩潰問題：
    一律將 .srt 與字型複製至純 ASCII 暫存目錄，以相對檔名執行。
  - 支援單次輸出多種格式（依 pipeline/export_profiles.json）：
      yt_16x9_1080p / yt_16x9_4k / shorts_9x16 / edit_prores / preview_720p / audio_mp3

用法：
  python pipeline/export_video.py --project 20261223_my_video --input "06_work_cache/VID_0001_bgm.mp4" --profiles yt_16x9_1080p shorts_9x16
  python pipeline/export_video.py --project 20261223_my_video --input "02_qc/pass/VID_0001.mp4" --srt "04_audio_and_subs/VID_0001.srt" --profiles yt_16x9_1080p preview_720p
"""
import argparse
import json
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402


def find_ffmpeg() -> str:
    ff = shutil.which("ffmpeg")
    if ff:
        return ff
    for cand in (
        Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe",
        Path("/opt/homebrew/bin/ffmpeg"),
        Path("/usr/local/bin/ffmpeg"),
    ):
        if cand.exists():
            return str(cand)
    winget_pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    if winget_pkgs.is_dir():
        for pkg in sorted(winget_pkgs.glob("Gyan.FFmpeg*"), reverse=True):
            exes = sorted(pkg.rglob("ffmpeg.exe"))
            if exes:
                return str(exes[0])
    raise RuntimeError("找不到 ffmpeg，請先執行 setup_win.cmd（Win10）或 setup_mac.sh（macOS）。")


def probe_best_h264_encoder(ffmpeg_bin: str, profiles_cfg: dict, cache_file: Path) -> str:
    os_name = platform.system()
    if cache_file.exists():
        try:
            c = json.loads(cache_file.read_text(encoding="utf-8"))
            if c.get("os") == os_name and c.get("encoder"):
                return c["encoder"]
        except Exception:
            pass

    prio_map = profiles_cfg.get("hardware_encoder_priority", {})
    candidates = prio_map.get(os_name, ["libx264"]) if isinstance(prio_map, dict) else list(prio_map)
    if "libx264" not in candidates:
        candidates.append("libx264")

    chosen = "libx264"
    for enc in candidates:
        if enc == "libx264":
            chosen = "libx264"
            break
        cmd = [
            ffmpeg_bin, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2:r=30",
            "-c:v", enc, "-f", "null", "-",
        ]
        res = subprocess.run(cmd, capture_output=True)
        if res.returncode == 0:
            chosen = enc
            break

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"os": os_name, "encoder": chosen}, indent=2), encoding="utf-8")
    return chosen


def encoder_quality_args(encoder: str) -> list[str]:
    if encoder == "h264_videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-q:v", "65", "-pix_fmt", "yuv420p"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", "-pix_fmt", "yuv420p"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", "22", "-pix_fmt", "yuv420p"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "balanced", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]


def build_scale_filter(w: int, h: int, is_vertical: bool) -> str:
    if is_vertical:
        # 橫轉直不裁切主體：背景放大模糊填滿＋前景置中等比縮放
        return (
            f"split[bg][fg];"
            f"[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=24:4[bgb];"
            f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2"
        )
    return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black"


def export_one_profile(
    ffmpeg_bin: str,
    input_video: Path,
    profile_name: str,
    prof: dict,
    out_dir: Path,
    stem: str,
    encoder: str,
    srt_path: Path | None,
    burn_subtitles: bool,
    overlay_png: Path | None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    container = prof.get("container", "mp4")

    if container == "mp3":
        out_file = out_dir / f"{stem}_{profile_name}.mp3"
        lufs = prof.get("audio_lufs", -16)
        ab = prof.get("audio_bitrate", "192k")
        cmd = [
            ffmpeg_bin, "-y", "-v", "error", "-i", str(input_video),
            "-vn", "-af", f"loudnorm=I={lufs}:TP=-1.5:LRA=11",
            "-c:a", "libmp3lame", "-b:a", ab, str(out_file),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"輸出 {profile_name} 失敗：{res.stderr.strip()}")
        return out_file

    if container == "xml":
        print(f"  [略過] {profile_name} 請由 pipeline/transcribe_cut.py 產出無損 FCP7 XML。")
        return out_dir

    out_file = out_dir / f"{stem}_{profile_name}.{container}"
    w = int(prof.get("width", 1920))
    h = int(prof.get("height", 1080))
    fps = int(prof.get("fps", 30))
    lufs = prof.get("audio_lufs", -14)
    ab = prof.get("audio_bitrate", "192k")
    is_vertical = h > w

    should_burn = burn_subtitles or (prof.get("subtitles") == "burn_in")
    use_srt = srt_path if (srt_path and srt_path.exists() and should_burn) else None

    # 複製字幕到純 ASCII 暫存目錄，避免 Windows 10 FFmpeg 中文路徑問題
    with tempfile.TemporaryDirectory(prefix="agy_exp_") as tmpdir:
        tmp = Path(tmpdir)
        sub_filter = ""
        if use_srt:
            ascii_srt = tmp / "subs.srt"
            shutil.copy2(use_srt, ascii_srt)
            font_size = 18 if not is_vertical else 15
            margin_v = 36 if not is_vertical else 160
            sub_filter = (
                f",subtitles=subs.srt:force_style='FontSize={font_size},"
                f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Shadow=1,MarginV={margin_v}'"
            )

        inputs = ["-i", str(input_video)]
        if overlay_png and overlay_png.exists():
            inputs += ["-i", str(overlay_png)]

        if is_vertical:
            fc = f"[0:v]{build_scale_filter(w, h, True)},fps={fps}{sub_filter}[vout]"
            if overlay_png and overlay_png.exists():
                fc = (
                    f"[0:v]{build_scale_filter(w, h, True)},fps={fps}[vbase];"
                    f"[1:v]scale={w}:-1[ov];"
                    f"[vbase][ov]overlay=0:0{sub_filter}[vout]"
                )
        else:
            if overlay_png and overlay_png.exists():
                fc = (
                    f"[0:v]{build_scale_filter(w, h, False)},fps={fps}[vbase];"
                    f"[1:v]scale={w}:{h}[ov];"
                    f"[vbase][ov]overlay=0:0{sub_filter}[vout]"
                )
            else:
                fc = f"[0:v]{build_scale_filter(w, h, False)},fps={fps}{sub_filter}[vout]"

        if container == "mov" and prof.get("codec") == "prores_ks":
            v_args = ["-c:v", "prores_ks", "-profile:v", str(prof.get("profile", 2)), "-pix_fmt", "yuv422p10le"]
            a_args = ["-c:a", "pcm_s16le"]
        else:
            v_args = encoder_quality_args(encoder)
            a_args = ["-af", f"loudnorm=I={lufs}:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", ab]

        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            *inputs,
            "-filter_complex", fc,
            "-map", "[vout]", "-map", "0:a?",
            *v_args, *a_args,
        ]
        if prof.get("faststart") and container == "mp4":
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(out_file.resolve()))

        res = subprocess.run(cmd, cwd=str(tmp), capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"輸出 {profile_name} 失敗：{res.stderr.strip()}")

    # 若有字幕，也同步複製外掛 .srt 到同資料夾與 youtube_pack
    if srt_path and srt_path.exists():
        shutil.copy2(srt_path, out_dir / f"{stem}_{profile_name}.srt")

    return out_file


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="跨平台硬體加速多格式影片輸出引擎（Win10 & macOS）")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--input", required=True, help="輸入影片路徑")
    parser.add_argument("--profiles", nargs="+", default=["yt_16x9_1080p"], help="欲輸出的格式清單（可複選）")
    parser.add_argument("--srt", help="選填：字幕 .srt 路徑")
    parser.add_argument("--burn-subtitles", action="store_true", help="是否硬燒字幕進畫面")
    parser.add_argument("--overlay", help="選填：1920x1080 透明 PNG 字卡路徑")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    ws = Path(args.workspace)
    proj_root = create_project(args.project, ws)
    profiles_path = ws / "pipeline" / "export_profiles.json"
    profiles_cfg = json.loads(profiles_path.read_text(encoding="utf-8"))
    all_profiles = profiles_cfg["profiles"]

    in_vid = Path(args.input)
    if not in_vid.is_absolute():
        in_vid = (proj_root / in_vid).resolve()
    if not in_vid.exists():
        print(f"找不到輸入影片：{in_vid}")
        return 1

    srt_path = None
    if args.srt:
        sp = Path(args.srt)
        srt_path = sp if sp.is_absolute() else (proj_root / sp).resolve()

    ov_path = None
    if args.overlay:
        op = Path(args.overlay)
        ov_path = op if op.is_absolute() else (proj_root / op).resolve()

    ffmpeg_bin = find_ffmpeg()
    enc_cache = proj_root / "06_work_cache" / "encoder_cache.json"
    encoder = probe_best_h264_encoder(ffmpeg_bin, profiles_cfg, enc_cache)
    print(f"本機最佳編碼器（{platform.system()}）：{encoder}")

    for pname in args.profiles:
        if pname not in all_profiles:
            print(f"【警告】未知的輸出格式：{pname}（可用：{', '.join(all_profiles.keys())}）")
            continue
        prof = all_profiles[pname]
        out_dir = proj_root / "07_exports" / prof.get("output_subdir", "preview_light")
        print(f"正在輸出 [{pname}]：{prof.get('label', pname)}...")
        out_file = export_one_profile(
            ffmpeg_bin, in_vid, pname, prof, out_dir, in_vid.stem,
            encoder, srt_path, args.burn_subtitles, ov_path,
        )
        print(f"  完成 → {out_file}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
