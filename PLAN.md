# S2T — Plan

A local, offline speech-to-text tool for **English and Persian (فارسی)**. It runs three
engines on the same audio and shows their outputs side by side so you can pick the
best one. It uses no cloud APIs and no tokens.

> Status: milestones 1 (audio capture), 2 (engines on a file), 3 (live),
> 4 (terminal screen), 5 (desktop app) and 6 (history, launcher) are all written.
> The engines are tested only with stand-ins: no packages or models are installed yet.

## Target machine

| Item | Value |
|---|---|
| OS | Ubuntu 26.04 LTS |
| GPU | NVIDIA GeForce RTX 4060 Laptop, **8 GB VRAM**, driver 580 |
| Audio | PipeWire (`pw-record` available, no `pactl`) |
| Python | System 3.14, in a virtual environment. All packages have wheels for it |
| GPU libraries | faster-whisper uses the pip cuBLAS wheel. whisper.cpp is built with Vulkan (5 MB of packages), because Ubuntu's CUDA toolkit is 2.5 GB and does not support GCC 15 |

## Engines

| Engine | Runs on | Model | Live behaviour |
|---|---|---|---|
| faster-whisper | GPU (CUDA) | `large-v3`, `int8_float16` (~3 GB VRAM) | Draft every ~1.5 s, final at each pause |
| whisper.cpp | GPU (Vulkan build) | `large-v3-turbo` GGML q5 (~2 GB VRAM) | Same as faster-whisper |
| Vosk | CPU | `vosk-model-en-us-0.22` + `vosk-model-fa-0.42` | True streaming, words appear instantly |

8 GB of VRAM (shared with the desktop) is too little for two fp16 `large-v3` models at
once, so the defaults are quantized. Model choice is configurable per engine.

None of the engines train or learn from use. They are pretrained models used for
inference only, and audio never leaves the machine. Fine-tuning is out of scope.

## Architecture

```
Audio source ──► Capture ──► Shared segmenter (Silero VAD) ──► same chunk to all 3 engines
(mic / system /                cuts speech at pauses           ├─ faster-whisper (GPU)
 both / file)                                                  ├─ whisper.cpp   (GPU)
                                                               └─ Vosk          (CPU)
                                                                      │
                                     Results aligned per segment ─────┴─► Desktop app / Terminal
```

One VAD cuts the audio into segments, and each segment goes to all three engines.
Each sentence becomes one row with three versions, so the user picks the best
version **for each sentence**.

## Audio capture (PipeWire)

- **Mic:** the default (or a chosen) input source
- **System:** the monitor of the output sink (anything playing: calls, videos)
- **Both:** mic and system are captured as **two separate streams, labelled "Me" and
  "Them"**. Each stream has its own segmenter, and rows show the speaker label.
- **File:** any audio or video file, decoded by ffmpeg
- Everything is normalized to 16 kHz mono s16 (`pw-record --rate 16000 --channels 1`)

## Language

English / فارسی / Auto. In Auto mode Whisper detects the language per segment, and
Vosk runs both its English and Persian models (it cannot detect language itself).

## Desktop app (GTK 4 and libadwaita, already part of Ubuntu; no web)

- Top bar: source (Mic / System / Both / File), language, Start / Stop, level meters
- Main area: a table with one row per segment. Columns: time, speaker (Me/Them),
  faster-whisper, whisper.cpp, Vosk
  - Draft text is grey and turns black when final. Persian is rendered right-to-left
  - Click a cell to pick it for that row, double-click to edit it
  - "Use this column for all"
- Per-engine latency is shown
- Bottom: the final transcript assembled from the picked cells
- Export to `.txt` / `.srt`, and copy to clipboard
- History in local SQLite: sessions, all outputs, picks, and per-language win stats
- `.desktop` launcher in the Ubuntu app menu

## Terminal

```
s2t live --source mic|system|both --lang en|fa|auto
s2t file recording.mp3 --lang auto --out result.srt
s2t devices
s2t record --source mic|system|both    # WAV files + level meters
s2t models                             # what is ready; never downloads
scripts/setup.sh                       # the only thing that downloads
scripts/install-app.sh                 # the app menu entry and icon
```

The live screen uses Python's own `curses`, so it needs no package. Engines are in
columns for English and one per line otherwise, because terminals reorder a whole line
that contains Persian. The app is the main place for reading Persian.

## Layout

```
S2T/
  s2t/
    capture.py      PipeWire mic / system audio / file, Me and Them streams
    segmenter.py    cuts speech into sentences (Silero VAD)
    engines/        base.py, faster_whisper.py, whisper_cpp.py, vosk.py
    live.py         runs the engines in parallel on live audio
    session.py      runs the engines on a whole file, SRT output
    board.py        results per sentence, picks, edits, transcript
    app.py          GTK desktop app
    tui.py          terminal screen
    history.py      past transcripts and pick statistics (SQLite)
    models.py       where the models are, and whether they are present
    cli.py
  data/             app menu entry and icon
  scripts/setup.sh  installs and downloads everything
  scripts/install-app.sh  puts the app in the app menu; downloads nothing
  scripts/open-app.sh  what the app menu entry runs
  models/           git-ignored
```

## Milestones

1. ✅ Capture: mic, system monitor and both, with level meters (`s2t devices`, test recording)
2. ✅ The three engines transcribing a file, with output in the terminal
3. ✅ Live segmenter, with the engines running in parallel and VRAM checked
4. ✅ Terminal live UI
5. ✅ Desktop app: comparison table, picking, editing, export
6. ✅ History, `.desktop` launcher
