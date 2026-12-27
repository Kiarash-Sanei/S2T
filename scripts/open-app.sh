#!/usr/bin/env bash
# Opens the desktop app; the app menu entry runs this. Without setup.sh it uses the
# system's Python: the window works then, but the speech engine is not ready.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python=$ROOT/.venv/bin/python
[[ -x $python ]] || python=python3
export PYTHONPATH=$ROOT${PYTHONPATH:+:$PYTHONPATH}
exec "$python" -m s2t app
