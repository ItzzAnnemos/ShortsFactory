from __future__ import annotations

import html
import json
import re
import subprocess
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.config import DOWNLOADS_DIR


@dataclass
class SubtitleCue:
    start: float
    end: float
    text: str


@dataclass
class VideoMetadata:
    video_id: str
    title: str
    duration: float
    uploader: str
    thumbnail: str
    webpage_url: str
    heatmap: List[Dict[str, float]] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    estimated_download_bytes: Optional[int] = None


@dataclass
class DownloadProgress:
    """One yt-dlp progress update for a single stream (video or audio)."""

    format_id: str
    status: str  # "downloading" | "finished" | ...
    downloaded_bytes: Optional[float] = None
    total_bytes: Optional[float] = None  # exact or estimated
    speed: Optional[float] = None  # bytes/second
    eta: Optional[float] = None  # seconds
    fragment_index: Optional[int] = None
    fragment_count: Optional[int] = None

    @property
    def fraction(self) -> Optional[float]:
        if self.status == "finished":
            return 1.0
        if self.downloaded_bytes is not None and self.total_bytes:
            return max(0.0, min(1.0, self.downloaded_bytes / self.total_bytes))
        if self.fragment_index is not None and self.fragment_count:
            return max(0.0, min(1.0, self.fragment_index / self.fragment_count))
        return None


# Machine-readable progress lines (one per update thanks to --newline). "NA" marks missing values.
PROGRESS_PREFIX = "SFPROG|"
PROGRESS_TEMPLATE = (
    "download:" + PROGRESS_PREFIX
    + "%(info.format_id)s|%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s"
    "|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s"
    "|%(progress.fragment_index)s|%(progress.fragment_count)s"
)
_FORMATS_LINE_RE = re.compile(r"Downloading \d+ format\(s\): (\S+)")


def _num(value: str) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None  # "NA", "None", ""


def parse_progress_line(line: str) -> Optional[DownloadProgress]:
    if not line.startswith(PROGRESS_PREFIX):
        return None
    parts = line[len(PROGRESS_PREFIX):].strip().split("|")
    if len(parts) != 9:
        return None
    fmt, status, done, total, total_est, speed, eta, frag_i, frag_n = parts
    frag_index, frag_count = _num(frag_i), _num(frag_n)
    return DownloadProgress(
        format_id=fmt,
        status=status,
        downloaded_bytes=_num(done),
        total_bytes=_num(total) or _num(total_est),
        speed=_num(speed),
        eta=_num(eta),
        fragment_index=int(frag_index) if frag_index is not None else None,
        fragment_count=int(frag_count) if frag_count is not None else None,
    )


ProgressCallback = Callable[[DownloadProgress, int, int], None]


def _run_streaming(cmd: List[str], on_line: Callable[[str], None]) -> None:
    """Run a command, feeding each output line to ``on_line`` as it is printed."""
    tail: deque = deque(maxlen=40)
    # stderr is merged into stdout: reading two pipes sequentially can deadlock.
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\n")
        if not line.startswith(PROGRESS_PREFIX):
            tail.append(line)
        try:
            on_line(line)
        except Exception:
            pass  # a progress-reporting problem must never break the download
    rc = proc.wait()
    if rc != 0:
        errors = [ln for ln in tail if "ERROR" in ln] or list(tail)[-5:]
        raise RuntimeError(f"Command failed ({' '.join(cmd[:3])}): {' '.join(errors).strip()}")


def _estimate_download_bytes(info: Dict[str, Any]) -> Optional[int]:
    """Approximate size of the formats download_video_and_subs selects (best ≤1080p mp4 + m4a audio)."""
    duration = float(info.get("duration") or 0)

    def size(f: Dict[str, Any], rate_key: str) -> Optional[float]:
        exact = f.get("filesize") or f.get("filesize_approx")
        if exact:
            return float(exact)
        rate = f.get(rate_key) or f.get("tbr")
        return float(rate) * 1000 / 8 * duration if rate and duration else None

    formats = info.get("formats") or []
    videos = [f for f in formats if f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")
              and f.get("ext") == "mp4" and (f.get("height") or 0) <= 1080]
    audios = [f for f in formats if f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")
              and f.get("ext") == "m4a"]
    if not videos:
        return None
    best_video = max(videos, key=lambda f: ((f.get("height") or 0), (f.get("tbr") or 0)))
    best_audio = max(audios, key=lambda f: (f.get("abr") or f.get("tbr") or 0)) if audios else None
    total = (size(best_video, "vbr") or 0) + ((size(best_audio, "abr") or 0) if best_audio else 0)
    return int(total) or None


def _run(cmd: List[str], timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Command timed out after {timeout:.0f}s ({' '.join(cmd[:3])})")
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed ({' '.join(cmd[:3])}): {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def check_dependencies() -> dict[str, bool]:
    """Check whether yt-dlp and ffmpeg are installed on PATH."""
    import shutil

    return {
        "yt_dlp": shutil.which("yt-dlp") is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
    }


def fetch_video_metadata(youtube_url: str, timeout: Optional[float] = None) -> VideoMetadata:
    """Fetch YouTube video metadata without downloading the video."""
    proc = _run([
        "yt-dlp",
        "--dump-json",
        "--no-playlist",
        "--no-warnings",
        youtube_url,
    ], timeout=timeout)
    info = json.loads(proc.stdout.splitlines()[0])
    return VideoMetadata(
        video_id=info.get("id", "video"),
        title=info.get("title", "Untitled Video"),
        duration=float(info.get("duration") or 0),
        uploader=info.get("uploader", ""),
        thumbnail=info.get("thumbnail", ""),
        webpage_url=info.get("webpage_url", youtube_url),
        heatmap=info.get("heatmap") or [],
        tags=(info.get("tags") or [])[:10],
        estimated_download_bytes=_estimate_download_bytes(info),
    )


def download_video_and_subs(
    youtube_url: str, video_id: str, on_progress: Optional[ProgressCallback] = None
) -> Tuple[Path, Optional[Path]]:
    """Download source MP4 (cached) and English VTT subtitles if available."""
    mp4_path = DOWNLOADS_DIR / f"{video_id}.mp4"
    sub_base = DOWNLOADS_DIR / f"{video_id}"

    if not mp4_path.exists():
        streams: List[str] = []  # format ids in download order (video, then audio)
        expected = {"count": 1}

        def handle(line: str) -> None:
            m = _FORMATS_LINE_RE.search(line)
            if m:
                expected["count"] = max(1, len(m.group(1).split("+")))
                return
            prog = parse_progress_line(line)
            if prog is None or on_progress is None:
                return
            if prog.format_id not in streams:
                streams.append(prog.format_id)
            on_progress(prog, streams.index(prog.format_id) + 1, max(expected["count"], len(streams)))

        _run_streaming([
            "yt-dlp",
            "--no-playlist",
            "--retries", "5",
            "--fragment-retries", "5",
            "--newline",
            "--progress",
            "--progress-template", PROGRESS_TEMPLATE,
            "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
            "--merge-output-format", "mp4",
            "-o", str(mp4_path),
            youtube_url,
        ], handle)

    vtt_path = _find_existing_vtt(video_id)
    if vtt_path is None:
        # Best-effort subtitle download (don't fail if YouTube returns 429 or no subs exist)
        subprocess.run(
            [
                "yt-dlp",
                "--no-playlist",
                "--skip-download",
                "--write-auto-sub",
                "--write-sub",
                "--sub-langs", "en-orig,en,en-US,en-GB",
                "--sub-format", "vtt",
                "-o", str(sub_base),
                youtube_url,
            ],
            capture_output=True,
            text=True,
        )
        vtt_path = _find_existing_vtt(video_id)

    return mp4_path, vtt_path


def transcribe_with_whisper(mp4_path: Path, video_id: str, model_size: str = "base") -> List[SubtitleCue]:
    """Transcribe local MP4 audio using faster-whisper (cached to disk) when YouTube VTT is unavailable."""
    cache_path = DOWNLOADS_DIR / f"{video_id}.whisper.json"
    if cache_path.exists():
        try:
            items = json.loads(cache_path.read_text(encoding="utf-8"))
            return [SubtitleCue(start=x["start"], end=x["end"], text=x["text"]) for x in items]
        except Exception:
            pass

    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(mp4_path), vad_filter=True, beam_size=1)
    cues: List[SubtitleCue] = []
    for seg in segments:
        txt = re.sub(r"\s+", " ", seg.text).strip()
        if txt and seg.end > seg.start + 0.05:
            cues.append(SubtitleCue(start=round(float(seg.start), 2), end=round(float(seg.end), 2), text=txt))

    if cues:
        cache_path.write_text(
            json.dumps([{"start": c.start, "end": c.end, "text": c.text} for c in cues]),
            encoding="utf-8",
        )
    return cues


def _find_existing_vtt(video_id: str) -> Optional[Path]:
    matches = sorted(DOWNLOADS_DIR.glob(f"{video_id}*.vtt"))
    return matches[0] if matches else None


def _parse_vtt_timestamp(ts: str) -> float:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return float(parts[0])


def parse_vtt_to_cues(vtt_path: Optional[Path]) -> List[SubtitleCue]:
    """Parse a VTT file into deduplicated, clean SubtitleCues."""
    if not vtt_path or not vtt_path.exists():
        return []

    raw = vtt_path.read_text(encoding="utf-8", errors="ignore")
    lines = raw.splitlines()
    cues: List[SubtitleCue] = []
    time_re = re.compile(r"(\d{1,2}:?\d{2}:\d{2}\.\d{3})\s*-->\s*(\d{1,2}:?\d{2}:\d{2}\.\d{3})")

    i = 0
    while i < len(lines):
        m = time_re.search(lines[i])
        if m:
            start = _parse_vtt_timestamp(m.group(1))
            end = _parse_vtt_timestamp(m.group(2))
            i += 1
            text_lines: List[str] = []
            while i < len(lines) and lines[i].strip():
                cleaned = re.sub(r"<[^>]+>", "", lines[i])
                cleaned = html.unescape(cleaned)
                cleaned = re.sub(r">+\s*", "", cleaned).strip()
                if cleaned:
                    text_lines.append(cleaned)
                i += 1
            text = " ".join(text_lines).strip()
            text = re.sub(r"\s+", " ", text)
            # YouTube auto-subs often emit rolling 2-line cues where line 1 repeats previous cue
            if text and end > start + 0.05:
                if cues and cues[-1].text == text:
                    cues[-1].end = max(cues[-1].end, end)
                else:
                    cues.append(SubtitleCue(start=start, end=end, text=text))
        else:
            i += 1

    return cues


def format_transcript_for_llm(cues: List[SubtitleCue]) -> str:
    """Format subtitle cues into a compact timestamped transcript for Gemini fallback."""
    return "\n".join(f"[{c.start:.1f}s - {c.end:.1f}s] {c.text}" for c in cues)


def _chunk_cues_for_shorts(cues: List[SubtitleCue], clip_start: float, clip_end: float, max_words: int = 5) -> List[SubtitleCue]:
    """Slice and split cues into punchy 3-5 word chunks relative to clip_start."""
    chunked: List[SubtitleCue] = []
    for cue in cues:
        if cue.end <= clip_start or cue.start >= clip_end:
            continue
        rel_start = max(0.0, cue.start - clip_start)
        rel_end = min(clip_end - clip_start, cue.end - clip_start)
        if rel_end - rel_start < 0.1:
            continue

        words = cue.text.split()
        if not words:
            continue
        if len(words) <= max_words:
            chunked.append(SubtitleCue(start=rel_start, end=rel_end, text=cue.text))
        else:
            total_dur = rel_end - rel_start
            num_chunks = (len(words) + max_words - 1) // max_words
            chunk_dur = total_dur / num_chunks
            for idx in range(num_chunks):
                sub_words = words[idx * max_words : (idx + 1) * max_words]
                c_start = rel_start + idx * chunk_dur
                c_end = rel_start + (idx + 1) * chunk_dur
                chunked.append(SubtitleCue(start=c_start, end=c_end, text=" ".join(sub_words)))
    return chunked


def _format_ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def generate_ass_subtitles(cues: List[SubtitleCue], clip_start: float, clip_end: float, ass_path: Path) -> Optional[Path]:
    """Generate an OpusClip-style ASS subtitle file for a 1080x1920 vertical clip."""
    chunks = _chunk_cues_for_shorts(cues, clip_start, clip_end, max_words=5)
    if not chunks:
        return None

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,74,&H0000E5FF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,3,2,60,60,340,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    for c in chunks:
        safe_text = c.text.upper().replace("{", "(").replace("}", ")")
        events.append(f"Dialogue: 0,{_format_ass_time(c.start)},{_format_ass_time(c.end)},Default,,0,0,0,,{safe_text}")

    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return ass_path


def _ffmpeg_has_ass() -> bool:
    proc = subprocess.run(["ffmpeg", "-filters"], capture_output=True, text=True)
    return " ass " in proc.stdout or "\tass " in proc.stdout


def _load_caption_font(size: int = 58):
    from PIL import ImageFont

    candidates = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _render_caption_pngs(
    cues: List[SubtitleCue],
    clip_start: float,
    clip_end: float,
    out_dir: Path,
) -> List[Tuple[float, float, Path]]:
    """Render transparent 1080x280 PNG caption cards for ffmpeg overlay (works without libass)."""
    from PIL import Image, ImageDraw

    chunks = _chunk_cues_for_shorts(cues, clip_start, clip_end, max_words=5)
    if not chunks:
        return []

    out_dir.mkdir(parents=True, exist_ok=True)
    font = _load_caption_font(56)
    overlays: List[Tuple[float, float, Path]] = []

    for idx, chunk in enumerate(chunks[:60]):  # cap filter graph size at 60 cards
        text = chunk.text.upper().strip()
        if not text:
            continue
        img = Image.new("RGBA", (1080, 280), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        # Wrap into max 2 lines if wide
        words = text.split()
        lines: List[str] = []
        cur = ""
        for w in words:
            test = f"{cur} {w}".strip()
            bbox = draw.textbbox((0, 0), test, font=font, stroke_width=5)
            if bbox[2] - bbox[0] > 940 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = test
        if cur:
            lines.append(cur)
        lines = lines[:2]

        line_heights = []
        line_widths = []
        for ln in lines:
            bb = draw.textbbox((0, 0), ln, font=font, stroke_width=5)
            line_widths.append(bb[2] - bb[0])
            line_heights.append(bb[3] - bb[1])

        total_h = sum(line_heights) + max(0, len(lines) - 1) * 14
        max_w = max(line_widths) if line_widths else 0

        # Subtle rounded dark pill behind text
        pill_pad_x, pill_pad_y = 32, 20
        box_x0 = (1080 - max_w) // 2 - pill_pad_x
        box_y0 = (280 - total_h) // 2 - pill_pad_y
        box_x1 = (1080 + max_w) // 2 + pill_pad_x
        box_y1 = (280 + total_h) // 2 + pill_pad_y
        draw.rounded_rectangle([box_x0, box_y0, box_x1, box_y1], radius=24, fill=(10, 10, 14, 165))

        y = (280 - total_h) // 2
        for ln, lw, lh in zip(lines, line_widths, line_heights):
            x = (1080 - lw) // 2
            draw.text(
                (x, y),
                ln,
                font=font,
                fill=(255, 224, 51, 255),
                stroke_width=5,
                stroke_fill=(0, 0, 0, 255),
            )
            y += lh + 14

        png_path = out_dir / f"cap_{idx}.png"
        img.save(png_path, "PNG")
        overlays.append((chunk.start, chunk.end, png_path))

    return overlays


def render_clip(
    source_mp4: Path,
    start_sec: float,
    end_sec: float,
    output_mp4: Path,
    thumb_jpg: Path,
    framing: str = "crop",
    ass_path: Optional[Path] = None,
    cues: Optional[List[SubtitleCue]] = None,
) -> None:
    """Cut and render a 1080x1920 vertical short with optional burned-in captions."""
    duration = max(1.0, end_sec - start_sec)

    if framing == "blur":
        base_filter = (
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5[bg_blur];"
            "[fg]scale=1080:-2[fg_scaled];"
            "[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2"
        )
    else:
        # Default: center 9:16 crop
        base_filter = "[0:v]scale=-2:1920,crop=1080:1920"

    extra_inputs: List[str] = []
    if ass_path and ass_path.exists() and _ffmpeg_has_ass():
        escaped_ass = str(ass_path).replace("\\", "/").replace(":", "\\:")
        vf_complex = f"{base_filter},ass='{escaped_ass}'[vout]"
    elif cues:
        cap_dir = output_mp4.parent / f".caps_{output_mp4.stem}"
        overlays = _render_caption_pngs(cues, start_sec, end_sec, cap_dir)
        if overlays:
            filter_parts = [f"{base_filter}[v0]"]
            prev = "v0"
            for idx, (c_start, c_end, png_path) in enumerate(overlays):
                extra_inputs.extend(["-i", str(png_path)])
                nxt = "vout" if idx == len(overlays) - 1 else f"v{idx + 1}"
                filter_parts.append(
                    f"[{prev}][{idx + 1}:v]overlay=(W-w)/2:1340:enable='between(t,{c_start:.2f},{c_end:.2f})'[{nxt}]"
                )
                prev = nxt
            vf_complex = ";".join(filter_parts)
        else:
            vf_complex = f"{base_filter}[vout]"
    else:
        vf_complex = f"{base_filter}[vout]"

    _run([
        "ffmpeg",
        "-y",
        "-ss", f"{start_sec:.2f}",
        "-t", f"{duration:.2f}",
        "-i", str(source_mp4),
        *extra_inputs,
        "-filter_complex", vf_complex,
        "-map", "[vout]",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(output_mp4),
    ])

    # Generate preview thumbnail 1s into the rendered clip
    thumb_offset = min(1.0, duration / 2.0)
    _run([
        "ffmpeg",
        "-y",
        "-ss", f"{thumb_offset:.2f}",
        "-i", str(output_mp4),
        "-vframes", "1",
        "-q:v", "3",
        str(thumb_jpg),
    ])
