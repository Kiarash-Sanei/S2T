"""Where the model lives and whether it is present. Never downloads anything;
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
    folder: str
    files: tuple[str, ...]
    download_mb: int

    @property
    def path(self) -> Path:
        return models_dir() / self.folder

    def is_ready(self) -> bool:
        return all((self.path / f).is_file() for f in self.files)


# The recognizer for English and Persian, and the voice detector it needs.
MODEL = Model("tinyasr", ("en-fa.tzf.gz", "silero_vad.onnx.gz"), 32)
