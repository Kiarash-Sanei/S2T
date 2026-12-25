# S2T

A local, offline speech-to-text tool for English and Persian. It compares three
engines (faster-whisper, whisper.cpp and Vosk) side by side, from your microphone,
from system audio, or from files.

Status: audio capture works. File and live transcription are written but not yet
tried with real models. There is no desktop app yet. See [PLAN.md](PLAN.md).

## Usage

Run the setup below first. Without it, `devices` and `record` already work as
`python3 -m s2t record`, given Python 3.12+ and PipeWire.

```bash
.venv/bin/s2t devices                  # list microphones and outputs
.venv/bin/s2t record                   # microphone (Me) + system audio (Them)
.venv/bin/s2t record --source system   # only what the computer is playing
.venv/bin/s2t live                     # transcribe Me and Them as you speak
.venv/bin/s2t live --source system --lang fa --engine faster-whisper
.venv/bin/s2t models                   # which models and engines are ready
.venv/bin/s2t file talk.mp3            # transcribe with every engine
.venv/bin/s2t file talk.mp3 --lang fa --out talk.srt   # and save each result
```

Recordings are saved as `me.wav` and `them.wav` in `recordings/<time>/`. Use
headphones with both sources, or the microphone also picks up the speakers.

`live` prints each sentence once every engine is done with it, with the time each one
took. Ctrl+C finishes what was already said; a second Ctrl+C quits at once.

With `--lang auto`, Vosk gives one result per language because it cannot detect it.

## Setup

One script sets up everything: system packages, Python packages (in `.venv`), the
whisper.cpp build and the speech models.

```bash
scripts/setup.sh
```

It lists what it will do and asks before it starts. The full setup downloads about
8 GB and needs up to 16 GB of disk space. Run it again to continue after an
interruption; finished parts are skipped.

| Command | Sets up |
|---|---|
| `scripts/setup.sh` | everything |
| `scripts/setup.sh faster-whisper` | one engine with its model (also `whisper.cpp`, `vosk-en`, `vosk-fa`) |
| `scripts/setup.sh --no-models` | the programs only, without the speech models |

Each engine works on its own, so you can start with one. The Whisper engines need an
NVIDIA GPU with its driver installed; the CUDA toolkit is not needed.

Tests: `python3 -m unittest discover -s tests`
