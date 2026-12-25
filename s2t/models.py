"""Where the models live and whether they are present. Never downloads anything;
that is done only by scripts/setup.sh, which the user runs."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETUP_HINT = "run scripts/setup.sh"
PACKAGE_HINT = "run scripts/setup.sh, then use .venv/bin/s2t"


def models_dir() -> Path:
    return Path(os.environ.get("S2T_MODELS") or ROOT / "models")


@dataclass(frozen=True)
class Model:
    key: str  # also the name used by setup.sh
    folder: str
    files: tuple[str, ...]  # empty when the whole folder is unpacked at once
    download_mb: int

    @property
    def path(self) -> Path:
        return models_dir() / self.folder

    def is_ready(self) -> bool:
        return self.path.is_dir() and all((self.path / f).is_file() for f in self.files)


FASTER_WHISPER = Model(
    "faster-whisper", "faster-whisper-large-v3",
    ("model.bin", "config.json", "preprocessor_config.json", "tokenizer.json",
     "vocabulary.json"), 3091)
WHISPER_CPP = Model(
    "whisper.cpp", "whisper.cpp", ("ggml-large-v3-turbo-q5_0.bin",), 574)
VOSK = {
    "en": Model("vosk-en", "vosk-model-en-us-0.22", (), 1913),
    "fa": Model("vosk-fa", "vosk-model-fa-0.42", (), 1667),
}
ALL = (FASTER_WHISPER, WHISPER_CPP, *VOSK.values())
