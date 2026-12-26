#!/usr/bin/env python3
"""跨平台自動聽打、繁體中文校正、NG/空拍剪輯與無損 FCP7 XML / .srt 輸出。

特點：
  - 預設使用 faster-whisper CPU int8 + VAD 靜音過濾（Win10 舊顯卡與 macOS 皆穩定快速）。
  - opencc (s2twp) 轉台灣繁體用語，支援嚴格單行字幕規範（去逗號句號、不拆英文專有名詞）。
  - 自動揪出重講 NG 關鍵句（例：「重講一次」「剪接師重來」）列出審查清單。
  - 自動將超過 max_pause（預設 0.8s）的空白停頓縮短為 keep_breath（預設 0.25s）。
  - 輸出標準 FCP7 XML（可無損匯入 Premiere / DaVinci）與對齊新時間軸的 .srt 字幕。
  - 支援逐字稿 JSON 快取，調整字幕或剪輯門檻不需重跑聽打。

用法：
  python pipeline/transcribe_cut.py --project 20261223_my_video --input "02_qc/pass/VID_0001.mp4"
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from new_project import WORKSPACE_ROOT, create_project  # noqa: E402

NG_KEYWORDS = ["重講一次", "這裡重講", "剪接師", "重來一次", "再來一次", "卡掉", "剛才那句"]


def find_ffprobe() -> str:
    fp = shutil.which("ffprobe")
    if fp:
        return fp
    for cand in (
        Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffprobe.exe",
        Path("/opt/homebrew/bin/ffprobe"),
        Path("/usr/local/bin/ffprobe"),
    ):
        if cand.exists():
            return str(cand)
    winget_pkgs = Path.home() / "AppData/Local/Microsoft/WinGet/Packages"
    if winget_pkgs.is_dir():
        for pkg in sorted(winget_pkgs.glob("Gyan.FFmpeg*"), reverse=True):
            exes = sorted(pkg.rglob("ffprobe.exe"))
            if exes:
                return str(exes[0])
    return "ffprobe"


def probe_video_info(video_path: Path) -> dict:
    ffprobe = find_ffprobe()
    cmd = [
        ffprobe, "-v", "error", "-show_entries",
        "format=duration:stream=codec_type,width,height,r_frame_rate",
        "-of", "json", str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    info = {"duration": 0.0, "width": 1920, "height": 1080, "fps": 30}
    if res.returncode != 0:
        return info
    data = json.loads(res.stdout)
    info["duration"] = float(data.get("format", {}).get("duration", 0.0) or 0.0)
    for st in data.get("streams", []):
        if st.get("codec_type") == "video":
            info["width"] = int(st.get("width", 1920))
            info["height"] = int(st.get("height", 1080))
            rfr = st.get("r_frame_rate", "30/1")
            if "/" in rfr:
                n, d = rfr.split("/", 1)
                if float(d) > 0:
                    info["fps"] = max(1, int(round(float(n) / float(d))))
            break
    return info


def fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    h = ms_total // 3_600_000
    m = (ms_total % 3_600_000) // 60_000
    s = (ms_total % 60_000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def clean_subtitle_text(text: str) -> str:
    t = text.strip()
    t = re.sub(r"[，,。．、；;]+$", "", t)
    t = t.replace("，", " ").replace("。", " ").replace(",", " ")
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t


def split_single_line(text: str, max_chars: int = 18) -> list[str]:
    """嚴格單行切分，不截斷英文專有名詞。"""
    tokens = re.findall(r"[A-Za-z0-9_.\-]+|[^\sA-Za-z0-9_.\-]", text)
    lines: list[str] = []
    cur = ""
    for tok in tokens:
        sep = " " if (cur and re.match(r"^[A-Za-z0-9]", tok) and re.search(r"[A-Za-z0-9]$", cur)) else ""
        if cur and len(cur) + len(sep) + len(tok) > max_chars:
            lines.append(cur.strip())
            cur = tok
        else:
            cur = cur + sep + tok
    if cur.strip():
        lines.append(cur.strip())
    return lines or [text]


def transcribe_with_cache(
    media_path: Path,
    cache_json: Path,
    model_size: str = "small",
    device: str = "cpu",
    compute_type: str = "int8",
) -> list[dict]:
    st = media_path.stat()
    sig = hashlib.sha1(f"{media_path.name}|{st.st_size}|{int(st.st_mtime)}|{model_size}".encode()).hexdigest()[:16]
    if cache_json.exists():
        try:
            cached = json.loads(cache_json.read_text(encoding="utf-8"))
            if cached.get("sig") == sig:
                print(f"使用既有逐字稿快取（跳過重新聽打）：{cache_json.name}")
                return cached["segments"]
        except Exception:
            pass

    from faster_whisper import WhisperModel
    from opencc import OpenCC

    cc = OpenCC("s2twp")
    print(f"啟動 faster-whisper（model={model_size}, device={device}, compute={compute_type}, VAD=True）...")
    model = WhisperModel(model_size, device=device, compute_type=compute_type)
    seg_iter, _ = model.transcribe(
        str(media_path),
        language="zh",
        vad_filter=True,
        word_timestamps=True,
    )
    segments = []
    for seg in seg_iter:
        tw_text = cc.convert(seg.text.strip())
        if not tw_text:
            continue
        segments.append(
            {
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": tw_text,
            }
        )

    cache_json.parent.mkdir(parents=True, exist_ok=True)
    cache_json.write_text(
        json.dumps({"sig": sig, "source": media_path.name, "segments": segments}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return segments


def build_keep_intervals(
    segments: list[dict],
    duration: float,
    max_pause: float = 0.8,
    keep_breath: float = 0.25,
) -> tuple[list[dict], list[dict]]:
    """將相鄰語段間超過 max_pause 的停頓壓縮至 keep_breath，並標記疑似 NG 句。"""
    ng_list = []
    valid = []
    for seg in segments:
        hit = [kw for kw in NG_KEYWORDS if kw in seg["text"]]
        if hit:
            ng_list.append({**seg, "matched_keywords": hit})
            continue
        valid.append(seg)

    if not valid:
        return ([{"in": 0.0, "out": duration}] if duration > 0 else []), ng_list

    pad = keep_breath / 2.0
    intervals: list[dict] = []
    for seg in valid:
        s = max(0.0, seg["start"] - pad)
        e = min(duration, seg["end"] + pad) if duration > 0 else seg["end"] + pad
        if intervals and (s - intervals[-1]["out"]) <= max_pause:
            intervals[-1]["out"] = max(intervals[-1]["out"], e)
        else:
            intervals.append({"in": round(s, 3), "out": round(e, 3)})
    return intervals, ng_list


def remap_subtitles(segments: list[dict], intervals: list[dict], max_chars: int = 18) -> list[dict]:
    """把保留片段的文字對應到粗剪後的新時間軸並套用單行規範。"""
    mapped = []
    cursor = 0.0
    for iv in intervals:
        iv_in, iv_out = iv["in"], iv["out"]
        for seg in segments:
            if any(kw in seg["text"] for kw in NG_KEYWORDS):
                continue
            mid = (seg["start"] + seg["end"]) / 2.0
            if iv_in <= mid <= iv_out:
                ns = cursor + max(0.0, seg["start"] - iv_in)
                ne = cursor + min(iv_out - iv_in, max(0.2, seg["end"] - iv_in))
                clean = clean_subtitle_text(seg["text"])
                if not clean:
                    continue
                parts = split_single_line(clean, max_chars=max_chars)
                dur = max(0.2, ne - ns)
                total_len = max(1, sum(len(p) for p in parts))
                t = ns
                for p in parts:
                    pd = dur * (len(p) / total_len)
                    mapped.append({"start": round(t, 3), "end": round(t + pd, 3), "text": p})
                    t += pd
        cursor += (iv_out - iv_in)
    return mapped


def write_srt(subs: list[dict], out_path: Path) -> None:
    lines = []
    for idx, s in enumerate(subs, 1):
        lines.append(str(idx))
        lines.append(f"{fmt_srt_time(s['start'])} --> {fmt_srt_time(s['end'])}")
        lines.append(s["text"])
        lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def write_fcp7_xml(media_path: Path, intervals: list[dict], info: dict, out_xml: Path) -> None:
    """產出標準 FCP7 XML（Premiere Pro / DaVinci Resolve 可無損匯入）。"""
    fps = info["fps"]
    total_frames = sum(max(1, int(round((iv["out"] - iv["in"]) * fps))) for iv in intervals)
    full_frames = max(1, int(round(info["duration"] * fps)))
    path_url = "file://localhost/" + quote(media_path.resolve().as_posix().lstrip("/"))

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence")
    ET.SubElement(seq, "name").text = f"{media_path.stem}_roughcut"
    ET.SubElement(seq, "duration").text = str(total_frames)
    rate = ET.SubElement(seq, "rate")
    ET.SubElement(rate, "timebase").text = str(fps)
    ET.SubElement(rate, "ntsc").text = "FALSE"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    v_track = ET.SubElement(video, "track")
    audio = ET.SubElement(media, "audio")
    a_track = ET.SubElement(audio, "track")

    file_id = "file-1"
    cursor_f = 0
    for idx, iv in enumerate(intervals, 1):
        in_f = int(round(iv["in"] * fps))
        out_f = int(round(iv["out"] * fps))
        dur_f = max(1, out_f - in_f)

        for trk, prefix in ((v_track, "vclip"), (a_track, "aclip")):
            ci = ET.SubElement(trk, "clipitem", id=f"{prefix}-{idx}")
            ET.SubElement(ci, "name").text = media_path.name
            ET.SubElement(ci, "duration").text = str(full_frames)
            r = ET.SubElement(ci, "rate")
            ET.SubElement(r, "timebase").text = str(fps)
            ET.SubElement(ci, "start").text = str(cursor_f)
            ET.SubElement(ci, "end").text = str(cursor_f + dur_f)
            ET.SubElement(ci, "in").text = str(in_f)
            ET.SubElement(ci, "out").text = str(out_f)
            if idx == 1 and prefix == "vclip":
                f_el = ET.SubElement(ci, "file", id=file_id)
                ET.SubElement(f_el, "name").text = media_path.name
                ET.SubElement(f_el, "pathurl").text = path_url
                fr = ET.SubElement(f_el, "rate")
                ET.SubElement(fr, "timebase").text = str(fps)
                ET.SubElement(f_el, "duration").text = str(full_frames)
            else:
                ET.SubElement(ci, "file", id=file_id)
        cursor_f += dur_f

    out_xml.parent.mkdir(parents=True, exist_ok=True)
    tree = ET.ElementTree(xmeml)
    if hasattr(ET, "indent"):
        ET.indent(tree, space="  ")
    tree.write(out_xml, encoding="utf-8", xml_declaration=True)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="自動聽打、刪 NG/空拍、產出無損 FCP7 XML 與繁中 .srt（Win10 & macOS）")
    parser.add_argument("--project", required=True, help="專案名稱")
    parser.add_argument("--input", required=True, help="輸入影片路徑（相對於專案資料夾或絕對路徑）")
    parser.add_argument("--model", default="small", help="Whisper 模型大小（tiny / base / small / medium）")
    parser.add_argument("--device", default="cpu", help="cpu（預設穩定跨平台）或 cuda")
    parser.add_argument("--compute-type", default="int8", help="int8（預設）或 float16")
    parser.add_argument("--max-pause", type=float, default=0.8, help="超過幾秒的靜音要剪緊（預設 0.8s）")
    parser.add_argument("--keep-breath", type=float, default=0.25, help="保留幾秒自然呼吸（預設 0.25s）")
    parser.add_argument("--max-chars", type=int, default=18, help="單行字幕最大字數（預設 18）")
    parser.add_argument("--workspace", default=str(WORKSPACE_ROOT), help="工作區根目錄")
    args = parser.parse_args()

    proj_root = create_project(args.project, Path(args.workspace))
    in_path = Path(args.input)
    if not in_path.is_absolute():
        in_path = (proj_root / in_path).resolve()
    if not in_path.exists():
        print(f"找不到輸入影片：{in_path}")
        return 1

    audio_dir = proj_root / "04_audio_and_subs"
    xml_dir = proj_root / "07_exports" / "edit_xml_prores"
    info = probe_video_info(in_path)

    cache_json = audio_dir / f"{in_path.stem}_transcript.json"
    segments = transcribe_with_cache(in_path, cache_json, args.model, args.device, args.compute_type)
    intervals, ng_list = build_keep_intervals(segments, info["duration"], args.max_pause, args.keep_breath)
    subs = remap_subtitles(segments, intervals, max_chars=args.max_chars)

    srt_path = audio_dir / f"{in_path.stem}.srt"
    cuts_path = audio_dir / f"{in_path.stem}_cuts.json"
    xml_path = xml_dir / f"{in_path.stem}.xml"

    write_srt(subs, srt_path)
    write_fcp7_xml(in_path, intervals, info, xml_path)
    cuts_path.write_text(
        json.dumps(
            {
                "source": in_path.name,
                "original_duration": round(info["duration"], 3),
                "cut_duration": round(sum(iv["out"] - iv["in"] for iv in intervals), 3),
                "intervals": intervals,
                "ng_flagged": ng_list,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    if ng_list:
        ng_md = [f"# 疑似 NG 重講清單（{in_path.name}）", ""]
        for item in ng_list:
            ng_md.append(f"- `{item['start']:.2f}s ~ {item['end']:.2f}s`：{item['text']}（觸發：{', '.join(item['matched_keywords'])}）")
        (audio_dir / f"{in_path.stem}_ng_review.md").write_text("\n".join(ng_md) + "\n", encoding="utf-8")

    orig_d = info["duration"]
    cut_d = sum(iv["out"] - iv["in"] for iv in intervals)
    print(f"聽打與粗剪規劃完成！原長 {orig_d:.1f}s → 精簡 {cut_d:.1f}s（{len(intervals)} 個切點，標記 NG {len(ng_list)} 段）")
    print(f"  字幕：{srt_path}")
    print(f"  無損時間軸 XML：{xml_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
