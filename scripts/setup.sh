#!/usr/bin/env bash
# Set up everything S2T needs: system packages, Python packages and the speech model.
# This is the only part of the project that downloads. Safe to run again: finished
# parts are skipped, interrupted downloads continue, and every model file is
# checksummed. Details of every step go to setup.log.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/setup.sh [--yes] [--no-models]

Sets up TinyASR, the speech engine for English and Persian. It runs on the CPU.
The model is 32 MB, and the Python packages are about 35 MB.

  --no-models      set up the programs only, without the speech model
  --yes            do not ask before starting
  S2T_MODELS=DIR   save the model somewhere other than models/
EOF
}

REPO=https://huggingface.co/TelegramMessenger/TinyASR/resolve/7a22af6ecb5b28aab96afb92be6b528b079a4d7d

# path in models/ | bytes | sha256 | URL
FILES="
tinyasr/en-fa.tzf.gz|30111631|026ec5da9f9eede7619f2c18e1fe2766a389dd6368f998572d2edc7cb9e36411|$REPO/models/en-fa.tzf.gz
tinyasr/silero_vad.onnx.gz|1936861|4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13|$REPO/models/silero_vad.onnx.gz
"

size_of() { if [[ -f $1 ]]; then stat -c %s "$1"; else echo 0; fi; }

# Progress display
#
# Every step has a bar, and below it one bar for each of its sections. A section
# counts towards its step by its weight. Without a terminal, only finished sections
# are printed. What the tools themselves say goes to the log file.

LOG=/dev/null
job=          # process that is running now
fancy=false   # whether bars can be drawn
drawing=false # whether the cursor is on an unfinished line
full='#' empty='-'
step=0 steps=0 step_title= step_total=1 step_done=0
section= weight=0 percent=0 finished=0 began=0 mark=1 tick=0

die() {
    if $drawing; then printf '\n'; fi
    drawing=false
    echo "error: $*" >&2
    exit 1
}

fail() { # like die, with the end of the log
    if $drawing; then printf '\n'; fi
    drawing=false
    echo "Last lines of $LOG:" >&2
    tail -n 12 "$LOG" | tr '\r' '\n' | tail -n 12 | sed 's/^/  | /' >&2
    die "$@"
}

kill_tree() {
    local child
    for child in $(pgrep -P "$1"); do kill_tree "$child"; done
    kill "$1" 2>/dev/null || true
}

cleanup() {
    if $drawing; then printf '\n'; fi
    if $fancy; then printf '\e[?25h'; fi # show the cursor again
    if [[ -n $job ]]; then
        kill_tree "$job"
        if kill -0 "$job" 2>/dev/null || [[ -e /proc/$job ]]; then
            echo "Waiting for the current part to stop..."
        fi
        wait "$job" 2>/dev/null || true
    fi
}

bar() { # percent, or -1 for a moving block when the end is not known
    local i text=
    for (( i = 0; i < 20; i++ )); do
        if (( $1 < 0 ? (i + 20 - tick % 20) % 20 < 4 : i < $1 / 5 )); then
            text+=$full
        else
            text+=$empty
        fi
    done
    printf '%s' "$text"
}

show() { # percent or -1, details
    $fancy || return 0
    local now=$1 rows=24 cols=80 line number='  ...' up=$((finished + 1)) total
    read -r rows cols < <(stty size 2>/dev/null </dev/tty) || true
    tick=$((tick + 1))
    if (( now >= 0 )); then
        if (( now > 100 )); then now=100; fi
        # Never go back, as when a tool starts counting again for its next part.
        if (( now < percent )); then now=$percent; fi
        percent=$now
        printf -v number '%4d%%' "$now"
    fi
    printf -v line '  %-28.28s %s%s  %s' "$section" "$(bar "$now")" "$number" "$2"
    printf '\r%s\e[K' "${line:0:cols - 1}"
    drawing=true
    # The step's own line is above its sections, if it is still on the screen.
    if (( rows > up )); then
        total=$(((step_done * 100 + weight * percent) / step_total))
        printf -v line 'Step %d of %d: %-17.17s %s%4d%%' \
            "$step" "$steps" "$step_title" "$(bar "$total")" "$total"
        printf '\e[%dA\r%s\e[K\e[%dB\r' "$up" "${line:0:cols - 1}" "$up"
    fi
}

begin_step() { # title, sum of the weights of its sections
    step=$((step + 1)) step_title=$1 step_total=$2 step_done=0 finished=0
    printf '\nStep %d of %d: %s\n' "$step" "$steps" "$step_title"
}

begin_section() { # title, weight
    section=$1 weight=$2 percent=0 began=$SECONDS
    mark=$(($(size_of "$LOG") + 1)) # where its part of the log starts
    show 0 ""
}

end_section() { # optional details
    percent=100
    if $fancy; then
        show 100 "${1:-done}"
        printf '\n'
        drawing=false
    else
        echo "  $section: ${1:-done}"
    fi
    finished=$((finished + 1))
    step_done=$((step_done + weight))
    weight=0
}

run() { # function that shows the progress, command...
    local watch=$1 status=0
    shift
    "$@" >>"$LOG" 2>&1 </dev/null &
    job=$!
    while kill -0 "$job" 2>/dev/null; do
        $watch || true
        sleep 0.2
    done
    wait "$job" || status=$?
    job=
    return "$status"
}

said() { tail -c "+$mark" "$LOG" | tr '\r' '\n'; } # the log of this section

watch_time() { show -1 "$((SECONDS - began))s"; }

amount() { # done, total, done at the start -> "120/554 MB, 11 MB/s, 1m left"
    local seconds=$((SECONDS - began)) speed left
    printf '%d/%d MB' $(($1 / 1000000)) $((($2 + 999999) / 1000000))
    (( seconds >= 2 && $1 > $3 )) || return 0
    speed=$((($1 - $3) / seconds))
    left=$((($2 - $1) / (speed + 1)))
    if (( speed >= 1000000 )); then
        printf ', %d MB/s' $((speed / 1000000))
    else
        printf ', %d kB/s' $((speed / 1000))
    fi
    if (( left >= 60 )); then printf ', %dm left' $((left / 60)); else printf ', %ds left' "$left"; fi
}

# Step: system packages

watch_apt() { # lines such as "dlstatus:3:41.6:Retrieving file 3 of 5"
    local found value text
    found=$(said | grep -aE '^(dlstatus|pmstatus):' | tail -n 1 || true)
    if [[ -z $found ]]; then watch_time; return; fi
    IFS=: read -r _ _ value text <<<"$found"
    show "${value%%.*}" "$text"
}

apt() { sudo env DEBIAN_FRONTEND=noninteractive apt-get -o APT::Status-Fd=1 "$@"; }

setup_system() {
    begin_step "System packages" 100
    begin_section "Update package lists" 10
    run watch_apt apt update || fail "could not update the package lists"
    end_section
    begin_section "Download packages" 45
    run watch_apt apt install -y --download-only "${missing[@]}" ||
        fail "could not download the system packages"
    end_section
    begin_section "Install packages" 45
    run watch_apt apt install -y "${missing[@]}" || fail "could not install the system packages"
    end_section
}

# Step: Python packages

watch_pip() {
    local name current total sum installing
    if [[ $section == Install* ]]; then watch_time; return; fi
    read -r installing sum current total name < <(said | awk '
        /^ *Downloading / { sum += current; current = total = 0; name = $2; sub(/-.*/, "", name) }
        /^Progress [0-9]+ of [0-9]+$/ { current = $2; total = $4 }
        /^Installing collected packages/ { installing = 1 }
        END { printf "%d %.0f %.0f %.0f %s\n", installing, sum + current, current, total, name }')
    if (( installing )); then
        end_section
        begin_section "Install packages" 20
    elif [[ -z $name ]]; then
        watch_time
    else
        # pip does not tell the total, so it is estimated; the end is always reached.
        now=$((sum * 100 / python_bytes))
        show $((now > 99 ? 99 : now)) "$name $((current / 1000000))/$(((total + 999999) / 1000000)) MB"
    fi
}

setup_python() {
    begin_step "Python packages" 100
    begin_section "Create .venv" 10
    if [[ -x $ROOT/.venv/bin/python ]]; then
        end_section "already there"
    else
        # The desktop app uses the GTK packages of the system.
        run watch_time python3 -m venv "$ROOT/.venv" --system-site-packages ||
            fail "could not create .venv"
        end_section
    fi
    begin_section "Download packages" 70
    run watch_pip "$ROOT/.venv/bin/python" -m pip install --no-input --progress-bar raw \
        --disable-pip-version-check --only-binary tinyasr --editable "$ROOT" ||
        fail "could not install the Python packages. Run the script again to retry."
    if [[ $section == Download* ]]; then # it was too quick to notice
        end_section
        begin_section "Install packages" 20
    fi
    end_section
}

# Step: model. Each file has one bar: downloading, then checking.

watch_download() {
    local have
    have=$(size_of "$part")
    show $((have * share_download / bytes)) "$(amount "$have" "$bytes" "$before")"
}

watch_check() { # how far the program has read the file
    local link position
    for link in "/proc/$job/fd/"*; do
        if [[ $(readlink "$link") == "$(realpath "$part")" ]]; then
            read -r _ position <"/proc/$job/fdinfo/${link##*/}"
            show $((share_download + position * (share_check - share_download) / bytes)) "checking"
            return
        fi
    done 2>/dev/null
    show "$share_download" "checking"
}

checksum_ok() { # file, sha256
    local actual
    run watch_check sha256sum "$1"
    actual=$(tail -n 1 "$LOG")
    [[ ${actual%% *} == "$2" ]]
}

fetch() { # path, checksum, url; the size is in $bytes
    local target=$DIR/$1
    part=$target.part
    mkdir -p "$(dirname "$target")"
    if (( $(size_of "$part") > bytes )); then rm -f "$part"; fi
    before=$(size_of "$part")
    if (( before < bytes )); then
        run watch_download curl --silent --show-error --fail --location --proto '=http,https' \
            --retry 5 --retry-delay 3 --connect-timeout 30 --continue-at - \
            --output "$part" "$3" ||
            fail "download of $1 stopped. Run the script again to continue it."
    fi
    if ! checksum_ok "$part" "$2"; then
        rm -f "$part"
        die "$1 is damaged and was removed. Run the script again."
    fi
    mv "$part" "$target"
}

setup_models() {
    local item total=0 path checksum url
    share_download=90 share_check=100 # how far the bar is after each part
    for item in "${todo[@]}"; do
        IFS='|' read -r _ bytes _ <<<"$item"
        total=$((total + bytes / 1000 + 1))
    done
    begin_step "Speech model" "$total"
    for item in "${todo[@]}"; do
        IFS='|' read -r path bytes checksum url <<<"$item"
        begin_section "${path##*/}" $((bytes / 1000 + 1))
        fetch "$path" "$checksum" "$url"
        end_section
    done
}

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DIR=${S2T_MODELS:-$ROOT/models}
yes=false
models=true
for arg in "$@"; do
    case $arg in
        -h | --help) usage; exit ;;
        -y | --yes) yes=true ;;
        --no-models) models=false ;;
        *) usage >&2; die "unknown argument: $arg" ;;
    esac
done
(( EUID != 0 )) || die "run this without sudo; it asks for it only where needed"

# System packages
needed=(curl ffmpeg gir1.2-adw-1 gir1.2-gtk-4.0 pipewire-bin python3-gi python3-venv)
missing=()
for package in "${needed[@]}"; do
    [[ $(dpkg-query -W -f '${Status}' "$package" 2>/dev/null) == *" installed" ]] ||
        missing+=("$package")
done

# Speech model
mkdir -p "$DIR"
todo=()
download=0
while IFS='|' read -r path bytes checksum url; do
    [[ -n $path ]] && $models || continue
    if [[ -e $DIR/$path ]]; then
        echo "Already there: $path"
        continue
    fi
    todo+=("$path|$bytes|$checksum|$url")
    left=$((bytes - $(size_of "$DIR/$path.part")))
    (( left >= 0 )) || left=$bytes
    download=$((download + left))
done <<<"$FILES"

free=$(df --output=avail -B1 "$DIR" | tail -n 1)
python_bytes=36000000
echo "This will set up TinyASR, the speech engine for English and Persian:"
if (( ${#missing[@]} )); then echo "  System packages (asks for your password): ${missing[*]}"; fi
echo "  Python packages in .venv: about $((python_bytes / 1000000)) MB the first time"
if (( ${#todo[@]} )); then
    echo "  Speech model: $((download / 1000000)) MB to download into $DIR"
elif $models; then
    echo "  Speech model: nothing to download"
else
    echo "  Speech model: skipped"
fi
(( free > download )) || die "not enough disk space for the speech model"
if ! $yes; then
    [[ -t 0 ]] || die "add --yes to start without being asked"
    read -r -p "Continue? [y/N] " answer
    [[ $answer == [yY]* ]] || { echo "Cancelled."; exit 1; }
fi

LOG=$ROOT/setup.log
: >"$LOG"
trap cleanup EXIT
trap 'exit 130' INT TERM
if [[ -t 1 && ${TERM:-dumb} != dumb ]]; then
    fancy=true
    if [[ ${LC_ALL:-${LC_CTYPE:-${LANG:-}}} == *[Uu][Tt][Ff]* ]]; then full='█' empty='░'; fi
fi
export LC_ALL=C.UTF-8 # so that the messages of the tools can be recognized

steps=1
if (( ${#missing[@]} )); then
    steps=$((steps + 1))
    sudo -v || die "the system packages cannot be installed without your password"
fi
if (( ${#todo[@]} )); then steps=$((steps + 1)); fi
if $fancy; then printf '\e[?25l'; fi # hide the cursor

if (( ${#missing[@]} )); then setup_system; fi
setup_python
if (( ${#todo[@]} )); then setup_models; fi

printf '\nFinished in %dm %02ds.\n\n' $((SECONDS / 60)) $((SECONDS % 60))
"$ROOT/.venv/bin/s2t" models
