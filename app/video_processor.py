from __future__ import annotations

import html
import json
import re
import subprocess
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.config import DOWNLOADS_DIR


@dataclass
class SubtitleCue:
    start: float
    end: float
    text: str
    # (spoken time, word) pairs when the subtitle file has word-level timing (YouTube auto-captions).
    words: List[Tuple[float, str]] = field(default_factory=list)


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


def transcribe_with_whisper(mp4_path: Path, video_id: str, model_size: str = "base",
                            on_progress: Optional[Callable[[float], None]] = None) -> List[SubtitleCue]:
    """Transcribe local MP4 audio using faster-whisper (cached to disk) when YouTube VTT is unavailable."""
    cache_path = DOWNLOADS_DIR / f"{video_id}.whisper.json"
    if cache_path.exists():
        try:
            items = json.loads(cache_path.read_text(encoding="utf-8"))
            return [SubtitleCue(x["start"], x["end"], x["text"], [(at, w) for at, w in x["words"]]) for x in items]
        except Exception:
            pass

    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(mp4_path)],
                             capture_output=True, text=True).stdout.split()
    if streams and "audio" not in streams:
        return []

    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    segments, about = model.transcribe(str(mp4_path), vad_filter=True, beam_size=1, word_timestamps=True)
    cues: List[SubtitleCue] = []
    for seg in segments:
        txt = re.sub(r"\s+", " ", seg.text).strip()
        if txt and seg.end > seg.start + 0.05:
            cues.append(SubtitleCue(start=round(float(seg.start), 2), end=round(float(seg.end), 2), text=txt,
                                    words=[(round(float(w.start), 2), w.word.strip()) for w in seg.words or [] if w.word.strip()]))
        if on_progress and about.duration:
            on_progress(min(1.0, seg.end / about.duration))

    if cues:
        cache_path.write_text(
            json.dumps([{"start": c.start, "end": c.end, "text": c.text, "words": c.words} for c in cues]),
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


_VTT_TIME_RE = re.compile(r"(\d{1,2}:?\d{2}:\d{2}\.\d{3})\s*-->\s*(\d{1,2}:?\d{2}:\d{2}\.\d{3})")
_VTT_WORD_RE = re.compile(r"<(\d{1,2}:\d{2}:\d{2}\.\d{3})>")
MAX_WORD_SECONDS = 1.2  # a longer "word" is really a word followed by silence


def _clean_caption_text(text: str) -> str:
    """Strip tags, speaker markers (>>) and sound labels ([laughter]); show censored words as ****."""
    text = html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")
    text = re.sub(r"\[\s*__\s*\]", "****", text)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    return re.sub(r"\s+", " ", re.sub(r">+\s*", "", text)).strip()


def _parse_word_timed_cues(lines: List[str]) -> List[SubtitleCue]:
    """Parse YouTube auto-captions, where each line scrolls up and is repeated in the following cue."""
    cues: List[SubtitleCue] = []
    previous_line = None
    i = 0
    while i < len(lines):
        m = _VTT_TIME_RE.search(lines[i])
        i += 1
        if not m:
            continue
        start, end = _parse_vtt_timestamp(m.group(1)), _parse_vtt_timestamp(m.group(2))
        while i < len(lines) and lines[i] != "":
            line = lines[i]
            i += 1
            text = _clean_caption_text(line)
            raw_text = re.sub(r"<[^>]+>", "", line).strip()
            if not raw_text or (raw_text == previous_line and "<c>" not in line):
                continue  # blank, or the previous line scrolled up
            previous_line = raw_text
            # "first<t1><c> second</c><t2><c> third</c>" -> [first, t1, second, t2, third]
            parts = _VTT_WORD_RE.split(line)
            timed = [(start, parts[0])] + [(_parse_vtt_timestamp(t), w) for t, w in zip(parts[1::2], parts[2::2])]
            words = [(t, w) for t, chunk in timed for w in _clean_caption_text(chunk).split()]
            if text and words:
                cues.append(SubtitleCue(start=words[0][0], end=min(end, words[-1][0] + MAX_WORD_SECONDS), text=text, words=words))
    for cur, nxt in zip(cues, cues[1:]):
        cur.end = max(cur.words[-1][0] + 0.05, min(cur.end, nxt.start))
    return cues


def timed_words(cues: Sequence[SubtitleCue]) -> List[SubtitleCue]:
    """Flatten cues into one entry per word. Without word timing, words are spread evenly over the cue."""
    out: List[SubtitleCue] = []
    for cue in cues:
        tokens = cue.words
        if not tokens:
            split = cue.text.split()
            tokens = [(cue.start + (cue.end - cue.start) * k / len(split), w) for k, w in enumerate(split)]
        for k, (start, word) in enumerate(tokens):
            end = tokens[k + 1][0] if k + 1 < len(tokens) else cue.end
            if cue.words:
                end = min(end, start + MAX_WORD_SECONDS)
            out.append(SubtitleCue(start=start, end=max(end, start), text=word))
    return out


def ends_sentence(text: str) -> bool:
    return text.rstrip("\"'”’)").endswith((".", "!", "?", "…"))


def parse_vtt_to_cues(vtt_path: Optional[Path]) -> List[SubtitleCue]:
    """Parse a VTT file into deduplicated, clean SubtitleCues."""
    if not vtt_path or not vtt_path.exists():
        return []

    raw = vtt_path.read_text(encoding="utf-8", errors="ignore")
    lines = raw.splitlines()
    if "<c>" in raw:
        return _parse_word_timed_cues(lines)
    cues: List[SubtitleCue] = []

    i = 0
    while i < len(lines):
        m = _VTT_TIME_RE.search(lines[i])
        if m:
            start = _parse_vtt_timestamp(m.group(1))
            end = _parse_vtt_timestamp(m.group(2))
            i += 1
            text_lines: List[str] = []
            while i < len(lines) and lines[i].strip():
                cleaned = _clean_caption_text(lines[i])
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
