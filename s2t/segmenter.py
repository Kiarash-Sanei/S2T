"""Cut one speaker's audio into utterances at the pauses between them."""

from __future__ import annotations

import importlib.util
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Protocol

from .capture import RATE, SAMPLE_BYTES, Chunk

BYTES_PER_SECOND = RATE * SAMPLE_BYTES
WINDOW = 512 * SAMPLE_BYTES  # 32 ms, the size Silero VAD works on

SPEECH = 0.5  # probability that starts an utterance
SILENCE = 0.35  # probability below which speech may be ending
START_WINDOWS = 4  # speech needed to start (0.13 s)
END_WINDOWS = 20  # silence that ends an utterance (0.64 s)
BEFORE_WINDOWS = 10  # audio kept from before the start (0.32 s)
MAX_WINDOWS = 625  # longest utterance (20 s)
CUT_WINDOWS = 94  # a too long one is cut at the quietest point of its last 3 s
DRAFT_BYTES = BYTES_PER_SECOND * 3 // 10  # growth between drafts
MAX_GAP = 0.3  # seconds of missing audio that end an utterance


class Detector(Protocol):
    """Returns the probability of speech in one window. Keeps state between them."""

    def __call__(self, window: bytes) -> float: ...
    def reset(self) -> None: ...


def detector_problem() -> str | None:
    if importlib.util.find_spec("pysilero_vad") is None:
        from .models import PACKAGE_HINT

        return f"voice detection is not installed; {PACKAGE_HINT}"
    return None


def silero() -> Detector:
    from pysilero_vad import SileroVoiceActivityDetector

    return SileroVoiceActivityDetector()


@dataclass(frozen=True)
class Utterance:
    id: int
    speaker: str
    start: float  # seconds since the capture started
    pcm: bytes = field(repr=False)
    final: bool  # False while the person is still talking
    created: float = field(default_factory=time.monotonic, compare=False)

    @property
    def duration(self) -> float:
        return len(self.pcm) / BYTES_PER_SECOND


class Segmenter:
    def __init__(self, speaker: str, detector: Detector, ids: Iterator[int]):
        self._speaker = speaker
        self._detector = detector
        self._ids = ids
        self._time = 0.0  # end of the audio that went through the detector
        self._rest = b""  # received, but not a whole window yet
        self._reset()

    def _reset(self) -> None:
        self._id: int | None = None  # None between utterances
        self._audio = bytearray()
        self._probabilities: list[float] = []
        self._run = 0  # windows of speech before, or of silence during, an utterance
        self._drafted = 0

    def feed(self, chunk: Chunk) -> list[Utterance]:
        """Add audio; return the utterances that ended, then a draft of an open one."""
        found = []
        if chunk.start - (self._time + len(self._rest) / BYTES_PER_SECOND) > MAX_GAP:
            found += self.flush()
            self._time = chunk.start
        data = self._rest + chunk.pcm
        whole = len(data) // WINDOW * WINDOW
        self._rest = data[whole:]
        for i in range(0, whole, WINDOW):
            found += self._add(data[i : i + WINDOW])
        if self._id is not None and len(self._audio) - self._drafted >= DRAFT_BYTES:
            self._drafted = len(self._audio)
            found.append(self._utterance(self._drafted, final=False))
        return found

    def flush(self) -> list[Utterance]:
        """End the open utterance, for when the audio stops."""
        found = []
        if self._id is not None:
            found.append(self._utterance(len(self._audio), final=True))
        self._rest = b""
        self._reset()
        self._detector.reset()
        return found

    def _add(self, window: bytes) -> list[Utterance]:
        probability = self._detector(window)
        self._time += WINDOW / BYTES_PER_SECOND
        self._audio += window
        self._probabilities.append(probability)

        if self._id is None:
            self._run = self._run + 1 if probability >= SPEECH else 0
            if self._run >= START_WINDOWS:
                self._id = next(self._ids)
                self._run = 0
            else:
                keep = BEFORE_WINDOWS + self._run
                del self._audio[: -keep * WINDOW]
                del self._probabilities[:-keep]
            return []

        self._run = self._run + 1 if probability < SILENCE else 0
        if self._run >= END_WINDOWS:
            ended = self._utterance(len(self._audio), final=True)
            self._reset()
            return [ended]
        if len(self._probabilities) >= MAX_WINDOWS:
            tail = self._probabilities[-CUT_WINDOWS:]
            cut = len(self._probabilities) - len(tail) + tail.index(min(tail)) + 1
            ended = self._utterance(cut * WINDOW, final=True)
            # The person is still talking, so the rest opens the next utterance.
            self._id = next(self._ids)
            del self._audio[: cut * WINDOW]
            del self._probabilities[:cut]
            self._drafted = 0
            return [ended]
        return []

    def _utterance(self, length: int, final: bool) -> Utterance:
        start = self._time - len(self._audio) / BYTES_PER_SECOND
        return Utterance(self._id, self._speaker, max(0.0, start),
                         bytes(self._audio[:length]), final)
