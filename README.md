# S2T

A local, offline speech-to-text tool for English and Persian. It compares three
engines (faster-whisper, whisper.cpp and Vosk) side by side, from your microphone,
from system audio, or from files.

Status: audio capture works; transcription is not built yet. See [PLAN.md](PLAN.md).

## Usage

Needs Python 3.12+, PipeWire (`pw-record`, `pw-dump`) and ffmpeg. No Python packages yet.

```bash
python3 -m s2t devices                  # list microphones and outputs
python3 -m s2t record                   # microphone (Me) + system audio (Them)
python3 -m s2t record --source system   # only what the computer is playing
```

Recordings are saved as `me.wav` and `them.wav` in `recordings/<time>/`. Use
headphones with both sources, or the microphone also picks up the speakers.

Tests: `python3 -m unittest discover -s tests`
