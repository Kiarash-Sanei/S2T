# Licenses

S2T is free software: you can redistribute it and modify it under the terms of the
GNU General Public License, version 3 or (at your option) any later version. It comes
without any warranty. The full text is in [LICENSE](LICENSE).

S2T uses this license because its speech engine, TinyASR, does. If you give S2T to
others, changed or not, you must give them its source code under the same license.

## What S2T uses

None of these are in this repository. `scripts/setup.sh` downloads them, or installs
them from Ubuntu.

| Part | From | License |
|---|---|---|
| TinyASR engine and `en-fa` model | [TelegramMessenger/TinyASR](https://huggingface.co/TelegramMessenger/TinyASR), [dkaraush/tinyasr](https://github.com/dkaraush/tinyasr) | GPL-3.0-or-later |
| Python package `tinyasr` | [yshalsager/tinyasr-python](https://github.com/yshalsager/tinyasr-python) | GPL-3.0-or-later |
| Voice detection model | [Silero VAD](https://github.com/snakers4/silero-vad) | MIT |
| Python package `pysilero-vad` | [rhasspy/pysilero-vad](https://github.com/rhasspy/pysilero-vad) | MIT |
| Python package `av` | [PyAV](https://github.com/PyAV-Org/PyAV), with FFmpeg libraries | BSD-3-Clause; FFmpeg has its own licenses |

The TinyASR models were trained primarily on
[YODAS v3](https://huggingface.co/datasets/espnet/yodas3) by ESPnet
([CC BY 3.0](https://creativecommons.org/licenses/by/3.0/)), a collection of YouTube
audio with Creative Commons licenses. The sources are named in the dataset's card.
