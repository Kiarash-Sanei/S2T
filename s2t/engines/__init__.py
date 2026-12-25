"""Speech engines."""

from .base import Engine, EngineError, Segment, Transcript
from .faster_whisper import FasterWhisper
from .vosk import Vosk
from .whisper_cpp import WhisperCpp

ENGINES: dict[str, type[Engine]] = {e.name: e for e in (FasterWhisper, WhisperCpp, Vosk)}

__all__ = ["ENGINES", "Engine", "EngineError", "Segment", "Transcript"]
