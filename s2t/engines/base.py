"""The interface shared by all speech engines."""

from __future__ import annotations

from dataclasses import dataclass, field


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    label: str
    language: str
    segments: list[Segment] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments)


class Engine:
    """Takes 16 kHz mono s16 audio. `language` is "en", "fa" or None for auto."""

    name: str

    def labels(self, language: str | None) -> list[str]:
        """Labels of the transcripts that transcribe() returns."""
        return [self.name]

    def problem(self, language: str | None = None) -> str | None:
        """Why the engine cannot run here, or None if it can."""
        raise NotImplementedError

    def load(self, language: str | None) -> None:
        raise NotImplementedError

    def transcribe(self, pcm: bytes, language: str | None) -> list[Transcript]:
        raise NotImplementedError

    def close(self) -> None:
        """Free the model's memory. Safe to call more than once."""
