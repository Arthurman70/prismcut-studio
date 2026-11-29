"""SRT caption/subtitle helpers - Qt-free, no ffmpeg/network involved.
Burn-in (rendering captions into the video) is out of scope for this v1;
this only covers producing/reading a sidecar .srt file, which is what most
platforms (YouTube, editors, players) accept directly."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Segment:
    start: float   # seconds
    end: float     # seconds
    text: str


def _ts(seconds: float) -> str:
    """seconds -> SRT timestamp "HH:MM:SS,mmm"."""
    seconds = max(0.0, seconds)
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_ts(text: str) -> float:
    h, m, rest = text.split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


_SENTENCE_END = (".", "?", "!", "…", "。", "？", "！")


def group_words_into_segments(tokens: list[dict], *, max_gap: float = 0.8,
                              max_chars: int = 84, max_seconds: float = 7.0) -> list[Segment]:
    """Groups word-level tokens into caption-sized Segments, for providers
    (ElevenLabs Scribe) that return only words with start/end seconds.

    Tokens look like {"text", "type": "word"|"spacing"|"audio_event", "start",
    "end", "speaker_id"}. A new segment starts after sentence-ending
    punctuation, after a silence longer than max_gap, when a segment would
    pass max_chars / max_seconds, or when the speaker changes. Non-speech
    audio_event tokens ("(laughter)") are dropped. Text is rebuilt from the
    tokens as given - their own spacing tokens included - rather than joined
    with spaces, so languages written without word spaces aren't broken; only
    when the provider sent NO spacing tokens at all do words get joined with a
    space. Missing start/end times are filled from the neighbouring word
    instead of crashing or producing a negative-length caption."""
    words = [t for t in tokens if (t.get("type") or "word") == "word" and str(t.get("text") or "").strip()]
    if not words:
        return []
    provider_spaces = any(t.get("type") == "spacing" for t in tokens)

    prev_end = 0.0
    timed: dict[int, tuple[float, float]] = {}
    for w in words:
        start = w.get("start")
        end = w.get("end")
        s = float(start) if start is not None else prev_end
        e = float(end) if end is not None else s
        e = max(e, s)
        timed[id(w)] = (s, e)
        prev_end = e

    segments: list[Segment] = []
    parts: list[str] = []
    seg_start = seg_end = 0.0
    seg_speaker = None
    seg_chars = 0

    def flush() -> None:
        nonlocal parts, seg_chars
        text = "".join(parts).strip()
        if text:
            segments.append(Segment(seg_start, seg_end, text))
        parts, seg_chars = [], 0

    pending_space = ""
    for tok in tokens:
        kind = tok.get("type") or "word"
        if kind == "spacing":
            pending_space = str(tok.get("text") or "")
            continue
        if kind != "word":   # audio_event ("(laughter)") or any type we don't know
            continue
        text = str(tok.get("text") or "").strip()
        if not text:
            continue
        s, e = timed[id(tok)]
        speaker = tok.get("speaker_id")
        if parts:
            sep = pending_space if provider_spaces else " "
            too_long = (seg_chars + len(sep) + len(text) > max_chars) or (e - seg_start > max_seconds)
            gap = s - seg_end > max_gap
            changed = speaker is not None and seg_speaker is not None and speaker != seg_speaker
            if too_long or gap or changed:
                flush()
        if not parts:
            seg_start, seg_speaker = s, speaker
            parts.append(text)
            seg_chars = len(text)
        else:
            sep = pending_space if provider_spaces else " "
            parts.append(sep + text)
            seg_chars += len(sep) + len(text)
        seg_end = e
        pending_space = ""
        if text.endswith(_SENTENCE_END):
            flush()
    flush()
    return segments


def format_srt(segments: list[Segment]) -> str:
    blocks = []
    for i, seg in enumerate(segments, 1):
        text = seg.text.strip()
        if not text:
            continue
        blocks.append(f"{i}\n{_ts(seg.start)} --> {_ts(seg.end)}\n{text}\n")
    return "\n".join(blocks)


def write_srt(segments: list[Segment], path) -> None:
    Path(path).write_text(format_srt(segments), encoding="utf-8")


_TIME_LINE = re.compile(r"(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})")


def read_srt(path) -> list[Segment]:
    """Parses an .srt file back into Segments - tolerant of blank-line
    variations between blocks, since not every writer follows the spec's
    exact blank-line convention."""
    raw = Path(path).read_text(encoding="utf-8-sig")
    segments: list[Segment] = []
    block: list[str] = []

    def flush(block: list[str]):
        for i, line in enumerate(block):
            m = _TIME_LINE.search(line)
            if m:
                start, end = _parse_ts(m.group(1)), _parse_ts(m.group(2))
                text = "\n".join(block[i + 1:]).strip()
                if text:
                    segments.append(Segment(start, end, text))
                return

    for line in raw.splitlines():
        if line.strip() == "":
            if block:
                flush(block)
                block = []
        else:
            block.append(line)
    if block:
        flush(block)
    return segments
