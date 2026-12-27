# S2T — Plan

A local, offline speech-to-text tool for **English and Persian (فارسی)**. It uses no cloud
APIs and no tokens. The only engine is TinyASR.

> Status: all milestones are written. The first versions compared faster-whisper,
> whisper.cpp and Vosk; TinyASR replaced all three because it is far smaller and needs no
> GPU.

## Target machine

| Item | Value |
|---|---|
| OS | Ubuntu 26.04 LTS |
| Audio | PipeWire (`pw-record` available, no `pactl`) |
| Python | System 3.14, in a virtual environment. All packages have wheels for it |

## Engine

| Item | Value |
|---|---|
| Engine | TinyASR (Rust), through the Python package `tinyasr` |
| Model | `en-fa`, 30 MB, for both languages; the Persian-only model was not better in our test |
| Runs on | CPU, 4 threads: about 0.2 s for 10 s of speech |
| Live | The whole sentence is transcribed again every ~0.5 s, and once more at the pause |
| License | GPL-3.0-or-later, so S2T has it too |

TinyASR's own streaming mode is not used: it was more than ten times slower here, and its
authors say it is less accurate than the full pass.

Two things are done around it, in `engine.py`. Quiet audio is made louder first, because
words are missed in it otherwise. When nothing is recognized, it tries again without the
first second, which rarely makes it miss everything.

The model does not learn from use, and audio never leaves the machine.

## Architecture

```
Audio source ──► Capture ──► Segmenter (Silero VAD) ──► TinyASR ──► Desktop app / Terminal
(mic / system /                cuts speech at pauses                       │
 both / file)                                                          History
```

A file given to `s2t file` skips the segmenter and is transcribed as a whole.

## Audio capture (PipeWire)

- **Mic:** the default (or a chosen) input source
- **System:** the monitor of the output sink (anything playing: calls, videos)
- **Both:** mic and system are captured as **two separate streams, labelled "Me" and
  "Them"**. Each stream has its own segmenter, and rows show the speaker label.
- **File:** any audio or video file, decoded by ffmpeg
- Everything is normalized to 16 kHz mono s16 (`pw-record --rate 16000 --channels 1`)

## Language

English / فارسی / Auto. In Auto mode the engine tells the two languages apart.

## Desktop app (GTK 4 and libadwaita, already part of Ubuntu; no web)

- Top bar: source (Mic / System / Both / File), language, Start / Stop, level meters
- Main area: one row per sentence, with the time and speaker (Me/Them)
  - Draft text is grey and turns black when final. Persian is rendered right-to-left
  - Double-click to edit
  - Old transcripts of several engines have one column for each, to pick from
- Bottom: the final transcript assembled from the sentences
- Export to `.txt` / `.srt`, and copy to clipboard
- History in local SQLite: sessions, text and corrections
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

The live screen uses Python's own `curses`, so it needs no package. The app is the main
place for reading Persian.

## Layout

```
S2T/
  s2t/
    capture.py      PipeWire mic / system audio / file, Me and Them streams
    segmenter.py    cuts speech into sentences (Silero VAD)
    engine.py       TinyASR
    live.py         runs the engine on live audio
    subtitles.py    SRT and text output
    board.py        sentences, edits, transcript
    app.py          GTK desktop app
    tui.py          terminal screen
    history.py      past transcripts (SQLite)
    models.py       where the model is, and whether it is present
    cli.py
  data/             app menu entry and icon
  scripts/setup.sh  installs and downloads everything
  scripts/install-app.sh  puts the app in the app menu; downloads nothing
  scripts/open-app.sh  what the app menu entry runs
  models/           git-ignored
```

## Milestones

1. ✅ Capture: mic, system monitor and both, with level meters (`s2t devices`, test recording)
2. ✅ Transcribing a file, with output in the terminal
3. ✅ Live segmenter and transcription
4. ✅ Terminal live UI
5. ✅ Desktop app: sentences, editing, export
6. ✅ History, `.desktop` launcher
7. ✅ TinyASR as the only engine
