#!/usr/bin/env bash
# Put S2T in the app menu, with its icon, and open it. This downloads and installs
# nothing else: the engines and models come from setup.sh, before or after this.
# Safe to run again, and needed again if the project folder is moved.
set -euo pipefail

usage() {
    cat <<'END'
Usage: scripts/install-app.sh [--no-open | --remove]

  --no-open   install and check the app, but do not open it
  --remove    take S2T out of the app menu; the project, the models and the
              history are kept
END
}

die() { echo "error: $*" >&2; exit 1; }
ok() { echo "  ok: $*"; }

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ID=local.s2t.App
SHARE=${XDG_DATA_HOME:-$HOME/.local/share}
ENTRY=$SHARE/applications/$ID.desktop
ICON=$SHARE/icons/hicolor/scalable/apps/$ID.svg

refresh() { # tell the desktop about the change; it also notices by itself, later
    if command -v update-desktop-database >/dev/null; then
        update-desktop-database -q "$SHARE/applications" || true
    fi
    touch "$SHARE/icons/hicolor" 2>/dev/null || true
}

is_open() {
    [[ $(gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner "$ID" 2>/dev/null) == "(true,)" ]]
}

open=true
remove=false
for arg in "$@"; do
    case $arg in
        -h | --help) usage; exit ;;
        --no-open) open=false ;;
        --remove) remove=true ;;
        *) usage >&2; die "unknown argument: $arg" ;;
    esac
done
(( EUID != 0 )) || die "run this without sudo; it installs for your user only"

if $remove; then
    rm -f "$ENTRY" "$ICON"
    refresh
    echo "S2T is no longer in the app menu."
    exit
fi

# Check first, so that a broken app does not get into the menu.
python=$ROOT/.venv/bin/python
[[ -x $python ]] || python=python3
PYTHONPATH=$ROOT "$python" -c 'import s2t.app' ||
    die "the app cannot start. It needs: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1"
ok "app and GTK"

mkdir -p "$(dirname "$ENTRY")" "$(dirname "$ICON")"
cp "$ROOT/data/$ID.svg" "$ICON"
ok "icon"
# In this file a % has to be doubled.
while IFS= read -r line; do
    printf '%s\n' "${line//@OPEN@/"${ROOT//\%/%%}/scripts/open-app.sh"}"
done <"$ROOT/data/$ID.desktop" >"$ENTRY"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$ENTRY" || die "the menu entry is not valid"
fi
refresh
ok "menu entry"

if $open && [[ -n ${WAYLAND_DISPLAY:-}${DISPLAY:-} ]] && command -v gtk-launch >/dev/null &&
    command -v gdbus >/dev/null; then
    gtk-launch "$ID" || die "the menu entry could not be opened"
    for (( i = 0; i < 75; i++ )); do
        if is_open; then break; fi
        sleep 0.2
    done
    is_open || die "the app did not open. Try: $ROOT/scripts/open-app.sh"
    ok "opened from its menu entry"
fi

printf '\nS2T is in the app menu. Press the Super key and type S2T.\n'
