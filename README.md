# S2T

A local, offline speech-to-text tool for English and Persian. It transcribes your
microphone, system audio or files with [TinyASR](https://github.com/dkaraush/tinyasr),
the small speech engine that Telegram uses on phones. The model is 32 MB and runs on the
CPU, so no graphics card is needed.

## Usage

Run the setup below first. Without it, `devices` and `record` already work as
`python3 -m s2t record`, given Python 3.12+ and PipeWire.

```bash
.venv/bin/s2t app                      # open the desktop app
.venv/bin/s2t devices                  # list microphones and outputs
.venv/bin/s2t record                   # microphone (Me) + system audio (Them)
.venv/bin/s2t record --source system   # only what the computer is playing
.venv/bin/s2t live                     # transcribe Me and Them as you speak
.venv/bin/s2t live --source system --lang fa
.venv/bin/s2t history                  # past transcripts
.venv/bin/s2t history 3 --srt          # print one of them
.venv/bin/s2t models                   # whether everything is ready
.venv/bin/s2t file talk.mp3            # transcribe a file
.venv/bin/s2t file talk.mp3 --lang fa --out talk.srt   # and save it
```

Recordings are saved as `me.wav` and `them.wav` in `recordings/<time>/`. Use
headphones with both sources, or the microphone also picks up the speakers.

### Desktop app

Choose what to transcribe (microphone, system audio, both, or a file) and the language,
then press Start. Each sentence is a row that fills in while you speak.

- To transcribe a file, drop it anywhere on the window. This switches to **File…** and
  starts right away.
- To correct a sentence, double-click it or press the pencil. Ctrl+Enter keeps the change
  and Escape drops it. An empty text leaves the sentence out.
- The transcript at the bottom is made of all sentences. Copy it, or export it as `.srt`
  or `.txt` (Ctrl+S).

Devices are under the gear button.

### History

Transcripts are saved sentence by sentence, with your corrections. The clock button in the
app opens them again. Transcripts from older versions of S2T, which had several engines,
still show every engine's text next to each other.

The history stays on this computer, in `~/.local/share/s2t/history.sqlite`, readable
only by you. It holds no audio. To save nothing, untick **Save transcripts in the
history** under the gear button, or use `s2t live --no-history` once. `s2t record` and
`s2t file` do not use the history.

### Terminal screen

`s2t live` opens a full screen that shows the text while you speak. Unfinished text is
dim, and the average delay is shown at the top. When you stop, the text stays in the
terminal.

| Key | Does |
|---|---|
| `q` or Ctrl+C | stop, and finish what was already said; again to quit at once |
| ↑ ↓ PgUp PgDn Home End | scroll; End follows the speech again |

Persian needs a terminal with right-to-left support, such as Ubuntu's own.

`--plain` prints finished sentences instead, which is also what happens when the
output goes to a file.

With `--lang auto`, which is the default, the engine tells English and Persian apart. Choose
the language yourself if it is always the same one, as that is a little more accurate.

## Setup

There are two separate scripts. This one sets up what the engine needs: system packages,
Python packages (in `.venv`) and the speech model.

```bash
scripts/setup.sh
```

It lists what it will do and asks before it starts. It downloads about 70 MB, besides
Ubuntu packages that are missing. Run it again to continue after an interruption;
finished parts are skipped. `--no-models` leaves out the speech model.

Every step shows a progress bar, with one below it for each of its parts. If something
fails, the full details are in `setup.log`.

### App menu

This one puts S2T in the app menu, with its icon, and opens it. It downloads nothing and
does not need your password. You can run it before or after `setup.sh`, but it cannot
transcribe until that has run.

```bash
scripts/install-app.sh
```

Run it again if you move the project folder. `--no-open` only installs, and `--remove`
takes S2T out of the menu again.

Tests: `python3 -m unittest discover -s tests`

## License

[GPL-3.0-or-later](LICENSE), the same as TinyASR. [NOTICE.md](NOTICE.md) lists the parts
S2T uses and their licenses.
