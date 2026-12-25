# S2T

A local, offline speech-to-text tool for English and Persian. It compares three
engines (faster-whisper, whisper.cpp and Vosk) side by side, from your microphone,
from system audio, or from files.

Status: audio capture works. The engines are written but not yet tried with real
models. There is no live transcription or desktop app yet. See [PLAN.md](PLAN.md).

## Usage

Needs Python 3.12+, PipeWire (`pw-record`, `pw-dump`) and ffmpeg. Recording needs
nothing else; transcribing needs the setup below.

```bash
python3 -m s2t devices                  # list microphones and outputs
python3 -m s2t record                   # microphone (Me) + system audio (Them)
python3 -m s2t record --source system   # only what the computer is playing
python3 -m s2t models                   # which models and engines are ready
python3 -m s2t file talk.mp3            # transcribe with every engine
python3 -m s2t file talk.mp3 --lang fa --out talk.srt   # and save each result
```

Recordings are saved as `me.wav` and `them.wav` in `recordings/<time>/`. Use
headphones with both sources, or the microphone also picks up the speakers.

With `--lang auto`, Vosk gives one result per language because it cannot detect it.

## Setup for transcribing

Each engine works on its own, so you can start with one.

1. Python packages for faster-whisper and Vosk (about 0.7 GB):

   ```bash
   python3 -m venv .venv && .venv/bin/pip install -e '.[engines]'
   ```

   Then use `.venv/bin/s2t` in place of `python3 -m s2t`.

2. whisper.cpp, built for the GPU. This needs the NVIDIA CUDA toolkit (`nvcc`):

   ```bash
   git clone --depth 1 --branch v1.9.6 https://github.com/ggml-org/whisper.cpp vendor/whisper.cpp
   cmake -S vendor/whisper.cpp -B vendor/whisper.cpp/build -DGGML_CUDA=ON -DCMAKE_BUILD_TYPE=Release
   cmake --build vendor/whisper.cpp/build -j 4 --target whisper-server
   ```

3. Models (7.2 GB in total). The script asks before it starts, and continues an
   interrupted download when run again:

   ```bash
   scripts/download_models.sh                  # all of them
   scripts/download_models.sh faster-whisper   # or only some
   ```

Tests: `python3 -m unittest discover -s tests`
