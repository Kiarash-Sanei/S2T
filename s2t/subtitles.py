"""Subtitles and plain text from a transcript."""

from __future__ import annotations

from .engine import Segment


def srt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def to_srt(segments: list[Segment]) -> str:
    return "\n".join(
        f"{i}\n{srt_time(s.start)} --> {srt_time(s.end)}\n{s.text}\n"
        for i, s in enumerate(segments, 1)
    )


def to_txt(segments: list[Segment]) -> str:
    return "".join(f"{s.text}\n" for s in segments)
