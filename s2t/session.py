"""Run several engines on the same audio."""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from .engines import Engine, Segment, Transcript


@dataclass(frozen=True)
class Outcome:
    engine: str
    transcripts: list[Transcript] = field(default_factory=list)
    load_seconds: float = 0.0
    run_seconds: float = 0.0
    error: str | None = None


def compare(engines: Iterable[Engine], pcm: bytes, language: str | None) -> Iterator[Outcome]:
    """Yield each engine's outcome as soon as it is done.

    The engines run one after another and free their memory in between, so they
    do not have to fit on the GPU together. One failing does not stop the others.
    """
    for engine in engines:
        if problem := engine.problem(language):
            yield Outcome(engine.name, error=problem)
            continue
        try:
            begin = time.monotonic()
            engine.load(language)
            loaded = time.monotonic()
            transcripts = engine.transcribe(pcm, language)
            outcome = Outcome(engine.name, transcripts, loaded - begin,
                              time.monotonic() - loaded)
        except Exception as exc:  # engines raise all kinds of errors
            outcome = Outcome(engine.name, error=str(exc) or type(exc).__name__)
        finally:
            engine.close()
        yield outcome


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
