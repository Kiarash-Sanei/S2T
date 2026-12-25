"""faster-whisper on the GPU."""

from __future__ import annotations

import ctypes
import importlib.util
from pathlib import Path

from ..models import FASTER_WHISPER, PACKAGE_HINT, SETUP_HINT
from .base import Engine, Segment, Transcript


def _preload_cuda() -> None:
    """Load the cuBLAS that pip installs, which is not on the library path.

    Without the package, a system-wide CUDA installation is used instead.
    """
    try:
        spec = importlib.util.find_spec("nvidia.cublas")
    except ModuleNotFoundError:
        return
    for folder in (spec.submodule_search_locations or []) if spec else []:
        # libcublas needs libcublasLt, so that one goes first.
        for name in ("libcublasLt.so.12", "libcublas.so.12"):
            library = Path(folder, "lib", name)
            if library.is_file():
                ctypes.CDLL(str(library), mode=ctypes.RTLD_GLOBAL)


class FasterWhisper(Engine):
    name = "faster-whisper"
    gpu_mb = 3000

    def __init__(self, device: str = "cuda", compute_type: str = "int8_float16"):
        self._device = device
        self._compute_type = compute_type
        self._model = None

    def problem(self, language: str | None = None) -> str | None:
        if importlib.util.find_spec("faster_whisper") is None:
            return f"Python package is not installed; {PACKAGE_HINT}"
        if not FASTER_WHISPER.is_ready():
            return f"model is missing; {SETUP_HINT} {FASTER_WHISPER.key}"
        return None

    def load(self, language: str | None) -> None:
        if self._device == "cuda":
            _preload_cuda()
        from faster_whisper import WhisperModel

        # A local folder with every file present is never fetched from the network.
        self._model = WhisperModel(
            str(FASTER_WHISPER.path), device=self._device,
            compute_type=self._compute_type, local_files_only=True,
        )

    @staticmethod
    def _samples(pcm: bytes):
        import numpy

        return numpy.frombuffer(pcm, dtype="<i2").astype(numpy.float32) / 32768

    def _result(self, segments, info) -> list[Transcript]:
        found = [Segment(s.start, s.end, s.text.strip()) for s in segments]
        return [Transcript(self.name, info.language, [s for s in found if s.text])]

    def transcribe(self, pcm: bytes, language: str | None) -> list[Transcript]:
        audio = self._samples(pcm)
        # Without a fixed language, detect it again as the recording goes on, so
        # speech that switches between English and Persian is handled.
        return self._result(*self._model.transcribe(
            audio, language=language, multilingual=language is None, vad_filter=True
        ))

    def live(self, key: int, pcm: bytes, language: str | None,
             final: bool) -> list[Transcript]:
        audio = self._samples(pcm)
        if language is None:
            # Short Persian speech is easily taken for Arabic or Urdu, so choose
            # only between the two languages that are possible here.
            chances = dict(self._model.detect_language(audio)[2])
            language = max(("en", "fa"), key=lambda code: chances.get(code, 0.0))
        return self._result(*self._model.transcribe(audio, language=language))

    def close(self) -> None:
        self._model = None
