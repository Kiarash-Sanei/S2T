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
    gpu_mb = 0  # rough GPU memory needed
    draft_seconds = 1.5  # new speech needed before a draft is worth making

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

    def live(self, key: int, pcm: bytes, language: str | None,
             final: bool) -> list[Transcript]:
        """Transcribe one utterance of at most about 20 seconds.

        Called with a growing `pcm` for the same `key` while the person talks, and
        a last time with final=True. The final audio can be shorter than a draft.
        """
        return self.transcribe(pcm, language)

    def close(self) -> None:
        """Free the model's memory. Safe to call more than once."""
