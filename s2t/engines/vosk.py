"""Vosk on the CPU.

Vosk cannot detect the language. In auto mode every installed language model
transcribes the audio, giving one transcript each to choose from.
"""

from __future__ import annotations

import importlib.util
import json

from ..capture import RATE
from ..models import PACKAGE_HINT, SETUP_HINT, VOSK
from .base import Engine, Segment, Transcript

BLOCK = 8000  # bytes: a quarter of a second, so sentence ends are noticed


class _Stream:
    """An utterance that is recognized while it is still being spoken."""

    def __init__(self, model):
        import vosk

        self._recognizer = vosk.KaldiRecognizer(model, RATE)
        self._texts: list[str] = []
        self.length = 0  # bytes already recognized

    def text(self, pcm: bytes, final: bool) -> str:
        for i in range(self.length, len(pcm), BLOCK):
            if self._recognizer.AcceptWaveform(pcm[i : i + BLOCK]):
                self._texts.append(json.loads(self._recognizer.Result())["text"])
        self.length = len(pcm)
        if final:
            last = json.loads(self._recognizer.FinalResult())["text"]
        else:
            last = json.loads(self._recognizer.PartialResult())["partial"]
        return " ".join(t for t in (*self._texts, last) if t)


class Vosk(Engine):
    name = "vosk"
    draft_seconds = 0.3

    def __init__(self) -> None:
        self._models: dict[str, object] = {}
        self._streams: dict[tuple[int, str], _Stream] = {}

    @staticmethod
    def _languages(language: str | None) -> list[str]:
        return [language] if language else [k for k, m in VOSK.items() if m.is_ready()]

    def labels(self, language: str | None) -> list[str]:
        return [f"{self.name}-{code}" for code in self._languages(language)]

    def problem(self, language: str | None = None) -> str | None:
        if importlib.util.find_spec("vosk") is None:
            return f"Python package is not installed; {PACKAGE_HINT}"
        if language and not VOSK[language].is_ready():
            return f"model is missing; {SETUP_HINT} {VOSK[language].key}"
        if not self._languages(language):
            return f"models are missing; {SETUP_HINT} vosk-en vosk-fa"
        return None

    def load(self, language: str | None) -> None:
        import vosk

        vosk.SetLogLevel(-1)
        for code in self._languages(language):
            self._models[code] = vosk.Model(model_path=str(VOSK[code].path))

    def transcribe(self, pcm: bytes, language: str | None) -> list[Transcript]:
        codes = [language] if language else list(self._models)
        return [Transcript(f"{self.name}-{c}", c, self._run(self._models[c], pcm))
                for c in codes]

    @staticmethod
    def _run(model, pcm: bytes) -> list[Segment]:
        import vosk

        recognizer = vosk.KaldiRecognizer(model, RATE)
        recognizer.SetWords(True)
        results = []
        for i in range(0, len(pcm), BLOCK):
            if recognizer.AcceptWaveform(pcm[i : i + BLOCK]):
                results.append(json.loads(recognizer.Result()))
        results.append(json.loads(recognizer.FinalResult()))
        return [Segment(r["result"][0]["start"], r["result"][-1]["end"], r["text"])
                for r in results if r.get("text") and r.get("result")]

    def live(self, key: int, pcm: bytes, language: str | None,
             final: bool) -> list[Transcript]:
        found = []
        for code in [language] if language else list(self._models):
            stream = self._streams.pop((key, code), None)
            if stream is None or stream.length > len(pcm):
                stream = _Stream(self._models[code])
            text = stream.text(pcm, final)
            if not final:
                self._streams[key, code] = stream
            segments = [Segment(0.0, len(pcm) / (RATE * 2), text)] if text else []
            found.append(Transcript(f"{self.name}-{code}", code, segments))
        return found

    def close(self) -> None:
        self._streams.clear()
        self._models.clear()
