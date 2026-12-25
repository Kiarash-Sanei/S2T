# S2T

A local, offline speech-to-text tool for English and Persian. It compares three
engines (faster-whisper, whisper.cpp and Vosk) side by side, from your microphone,
from system audio, or from files.

Status: everything below is written, but transcription has not been tried with real
models yet. See [PLAN.md](PLAN.md).

## Usage

Run the setup below first. Without it, `devices` and `record` already work as
`python3 -m s2t record`, given Python 3.12+ and PipeWire.

```bash
.venv/bin/s2t app                      # open the desktop app
.venv/bin/s2t devices                  # list microphones and outputs
.venv/bin/s2t record                   # microphone (Me) + system audio (Them)
.venv/bin/s2t record --source system   # only what the computer is playing
.venv/bin/s2t live                     # transcribe Me and Them as you speak
.venv/bin/s2t live --source system --lang fa --engine faster-whisper
.venv/bin/s2t history                  # past transcripts and your picks
.venv/bin/s2t history 3 --srt          # print one of them
.venv/bin/s2t models                   # which models and engines are ready
.venv/bin/s2t file talk.mp3            # transcribe with every engine
.venv/bin/s2t file talk.mp3 --lang fa --out talk.srt   # and save each result
```

Recordings are saved as `me.wav` and `them.wav` in `recordings/<time>/`. Use
headphones with both sources, or the microphone also picks up the speakers.

### Desktop app

Choose what to transcribe (microphone, system audio, both, or a file) and the language,
then press Start. Each sentence is a row with every engine's version next to each other.

- Click a version to use it. **Use for all** above a column uses that engine everywhere,
  except in sentences you edited.
- Double-click the chosen version, or press the pencil, to correct it. Ctrl+Enter keeps
  the change and Escape drops it. An empty text leaves the sentence out.
- The transcript at the bottom is made of your choices. Copy it, or export it as `.srt`
  or `.txt` (Ctrl+S).

Devices and engines are under the gear button.

### History

Transcripts are saved sentence by sentence, with every engine's version, your picks and
your corrections. The clock button in the app opens them again. It also shows which
engine you pick most for each language, counting only sentences where you clicked or
edited a version.

The history stays on this computer, in `~/.local/share/s2t/history.sqlite`, readable
only by you. It holds no audio. To save nothing, untick **Save transcripts in the
history** under the gear button, or use `s2t live --no-history` once. `s2t record` and
`s2t file` do not use the history.

### Terminal screen

`s2t live` opens a full screen that compares the engines while you speak. Unfinished text
is dim, and each engine's average delay is shown at the top. When you stop, the text
stays in the terminal.

| Key | Does |
|---|---|
| `q` or Ctrl+C | stop, and finish what was already said; again to quit at once |
| ↑ ↓ PgUp PgDn Home End | scroll; End follows the speech again |
| `v` | switch between columns and one engine per line |

With `--lang en` the engines are in columns. Otherwise each has its own line, because
terminals reorder a whole line that contains Persian and would mix up the columns.
Persian needs a terminal with right-to-left support, such as Ubuntu's own.

`--plain` prints finished sentences instead, which is also what happens when the
output goes to a file.

With `--lang auto`, Vosk gives one result per language because it cannot detect it.

## Setup

There are two separate scripts. This one sets up what the engines need: system packages,
Python packages (in `.venv`), the whisper.cpp build and the speech models.

```bash
scripts/setup.sh
```

It lists what it will do and asks before it starts. The full setup downloads about
8 GB and needs up to 16 GB of disk space. Run it again to continue after an
interruption; finished parts are skipped.

Every step shows a progress bar, with one below it for each of its parts. If something
fails, the full details are in `setup.log`.

| Command | Sets up |
|---|---|
| `scripts/setup.sh` | everything |
| `scripts/setup.sh faster-whisper` | one engine with its model (also `whisper.cpp`, `vosk-en`, `vosk-fa`) |
| `scripts/setup.sh --no-models` | the programs only, without the speech models |

Each engine works on its own, so you can start with one. The Whisper engines need an
NVIDIA GPU with its driver installed; the CUDA toolkit is not needed.

### App menu

This one puts S2T in the app menu, with its icon, and opens it. It downloads nothing and
does not need your password. You can run it before or after `setup.sh`, but no engine is
ready until that has run.

```bash
scripts/install-app.sh
```

Run it again if you move the project folder. `--no-open` only installs, and `--remove`
takes S2T out of the menu again.

Tests: `python3 -m unittest discover -s tests`
