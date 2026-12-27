"""The speech engine: TinyASR, the small on-device recognizer made for Telegram.

It runs on the CPU. One model understands English and Persian and tells them apart.
"""

from __future__ import annotations

import importlib.util
import os
import wave
from array import array
from collections import Counter
from dataclasses import dataclass, field

from .capture import RATE, SAMPLE_BYTES
from .models import MODEL, PACKAGE_HINT, SETUP_HINT

THREADS = min(4, os.cpu_count() or 1)  # more does not make it faster
LOUD = 16000  # quiet audio is made louder until its peak is here (half of the maximum)
MAX_GAIN = 100
RETRY_SECONDS = 1  # left out of the start when nothing was recognized

# Where a long recording is split into sentences for subtitles.
SENTENCE_ENDS = (".", "!", "?", "؟", "…")
PAUSE = 1.0  # seconds
MAX_SECONDS = 7.0
MAX_LETTERS = 84  # two lines of subtitles


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    language: str
    segments: list[Segment] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments)


class Engine:
    """Takes 16 kHz mono s16 audio. `language` is "en", "fa" or None for auto."""

    name = "tinyasr"
    draft_seconds = 0.5  # new speech needed before a draft is worth making

    def __init__(self) -> None:
        self._model = None

    def problem(self) -> str | None:
        """Why the engine cannot run here, or None if it can."""
        if importlib.util.find_spec("tinyasr") is None:
            return f"Python package is not installed; {PACKAGE_HINT}"
        if not MODEL.is_ready():
            return f"model is missing; {SETUP_HINT}"
        return None

    def load(self) -> None:
        from tinyasr import Model

        recognizer, voice = (MODEL.path / name for name in MODEL.files)
        # Offline, so that it never downloads anything itself.
        self._model = Model(recognizer, vad=voice, offline=True, threads=THREADS)

    def transcribe(self, pcm: bytes, language: str | None) -> Transcript:
        pcm = louder(pcm)
        found, skipped = self._run(pcm, language), 0
        if not found.words and len(pcm) > 2 * RETRY_SECONDS * RATE * SAMPLE_BYTES:
            # Rarely the start of the audio makes it miss everything after it.
            skipped = RETRY_SECONDS
            found = self._run(pcm[skipped * RATE * SAMPLE_BYTES:], language)
        counts = Counter(piece.language for piece in found.pieces for _ in piece.words)
        return Transcript(max(counts, key=counts.get, default=language or "auto"),
                          sentences(found.words, skipped))

    def _run(self, pcm: bytes, language: str | None):
        # TinyASR reads files only. This one is in memory, so no audio gets on the disk.
        with open(os.memfd_create("s2t"), "wb") as file:
            with wave.open(file, "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(SAMPLE_BYTES)
                out.setframerate(RATE)
                out.writeframes(pcm)
            file.flush()
            return self._model.transcribe(f"/proc/self/fd/{file.fileno()}", language=language)

    def close(self) -> None:
        """Free the model's memory. Safe to call more than once."""
        self._model = None


def louder(pcm: bytes) -> bytes:
    """Raise quiet audio, in which TinyASR misses words. Loud audio is not changed."""
    samples = array("h", pcm)
    peak = max(max(samples, default=0), -min(samples, default=0))
    if not 0 < peak < LOUD:
        return pcm
    gain = min(LOUD / peak, MAX_GAIN)
    return array("h", (int(x * gain) for x in samples)).tobytes()


def sentences(words, offset: float = 0.0) -> list[Segment]:
    """Put words together, cut at sentence ends, pauses and the length of a subtitle."""
    found: list[Segment] = []
    text, start, end = "", 0.0, 0.0
    for word in words:
        if text and not word.join and (
                text.endswith(SENTENCE_ENDS) or word.start - end > PAUSE
                or word.end - start > MAX_SECONDS
                or len(text) + len(word.text) >= MAX_LETTERS):
            found.append(Segment(start + offset, end + offset, text))
            text = ""
        if text:
            text += word.text if word.join else f" {word.text}"
        else:
            text, start = word.text, word.start
        end = max(word.end, word.start)
    if text:
        found.append(Segment(start + offset, end + offset, text))
    return found
