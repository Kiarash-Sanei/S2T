#!/usr/bin/env bash
# Set up everything S2T needs: system packages, Python packages, the whisper.cpp
# build and the speech models. This is the only part of the project that downloads.
# Safe to run again: finished parts are skipped, interrupted downloads continue,
# and every model file is checksummed. Details of every step go to setup.log.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/setup.sh [--yes] [--no-models] [PART...]

Parts (all of them if none is named), each with what it needs to run:
  faster-whisper   Whisper large-v3 on the GPU           3.8 GB
  whisper.cpp      Whisper large-v3-turbo on the GPU     0.6 GB
  vosk-en          Vosk English on the CPU               1.9 GB
  vosk-fa          Vosk Persian on the CPU               1.7 GB

  --no-models      set up the programs only, without the speech models
  --yes            do not ask before starting
  S2T_MODELS=DIR   save the models somewhere other than models/
EOF
}

WHISPER_CPP_TAG=v1.9.6
WHISPER_CPP_COMMIT=96ec4d9823e9d0211944172da35f9f29134af990

HF=https://huggingface.co
FW=$HF/Systran/faster-whisper-large-v3/resolve/edaa852ec7e145841d8ffdb056a99866b5f0a478
CPP=$HF/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1
VOSK=https://alphacephei.com/vosk/models

# model | path in models/ | bytes | checksum | URL
# A path ending in .zip is unpacked and then deleted.
FILES="
faster-whisper|faster-whisper-large-v3/config.json|2394|git:75336feae814999bae6ccccdecf177639ffc6f9d|$FW/config.json
faster-whisper|faster-whisper-large-v3/preprocessor_config.json|340|git:931c77a740890c46365c7ae0c9d350ba3cca908f|$FW/preprocessor_config.json
faster-whisper|faster-whisper-large-v3/tokenizer.json|2480617|git:3a5e2ba63acdcac9a19ba56cf9bd27f185bfff61|$FW/tokenizer.json
faster-whisper|faster-whisper-large-v3/vocabulary.json|1068114|git:0adcd01e7c237205d593b707e66dd5d7bc785d2d|$FW/vocabulary.json
faster-whisper|faster-whisper-large-v3/model.bin|3087284237|sha256:69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1|$FW/model.bin
whisper.cpp|whisper.cpp/ggml-large-v3-turbo-q5_0.bin|574041195|sha256:394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2|$CPP/ggml-large-v3-turbo-q5_0.bin
vosk-en|vosk-model-en-us-0.22.zip|1913365522|md5:228741ed058893e403dce60bdd659f42|$VOSK/vosk-model-en-us-0.22.zip
vosk-fa|vosk-model-fa-0.42.zip|1667089770|md5:c47c8e497e35e5e3a27cb71c4f0af275|$VOSK/vosk-model-fa-0.42.zip
"

size_of() { if [[ -f $1 ]]; then stat -c %s "$1"; else echo 0; fi; }

# Progress display
#
# Every step has a bar, and below it one bar for each of its sections. A section
# counts towards its step by its weight. Without a terminal, only finished sections
# are printed. What the tools themselves say goes to the log file.

LOG=/dev/null
job=          # process that is running now
temp=         # folder to remove if the script stops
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
    if [[ -n $temp ]]; then rm -rf "$temp"; fi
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

watch_percent() { # the last "45%" that was printed, as by git and cmake
    local found
    found=$(said | grep -aoE "$pattern *[0-9]+%" | tail -n 1 | grep -oE '[0-9]+%' || true)
    if [[ -n $found ]]; then show "${found%\%}" "$((SECONDS - began))s"; else watch_time; fi
}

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
        --disable-pip-version-check --editable "$ROOT[$extras]" ||
        fail "could not install the Python packages. Run the script again to retry."
    if [[ $section == Download* ]]; then # it was too quick to notice
        end_section
        begin_section "Install packages" 20
    fi
    end_section
}

# Step: app menu

setup_launcher() {
    local share=${XDG_DATA_HOME:-$HOME/.local/share} id=local.s2t.App
    begin_step "App menu" 2
    begin_section "Icon" 1
    mkdir -p "$share/applications" "$share/icons/hicolor/scalable/apps"
    cp "$ROOT/data/$id.svg" "$share/icons/hicolor/scalable/apps/$id.svg"
    end_section
    begin_section "Menu entry" 1
    # In this file a % has to be doubled.
    while IFS= read -r line; do
        printf '%s\n' "${line//@S2T@/"${ROOT//\%/%%}/.venv/bin/s2t"}"
    done <"$ROOT/data/$id.desktop" >"$share/applications/$id.desktop"
    end_section
}

# Step: whisper.cpp

setup_whisper_cpp() {
    local source=$ROOT/vendor/whisper.cpp
    begin_step "whisper.cpp" 100
    if [[ -x $source/build/bin/whisper-server ]]; then
        begin_section "whisper-server" 100
        end_section "already there"
        return
    fi
    begin_section "Download source" 15
    if [[ -d $source ]]; then
        end_section "already there"
    else
        rm -rf "$source.part"
        pattern='Receiving objects:'
        run watch_percent git clone --progress --depth 1 --branch "$WHISPER_CPP_TAG" \
            https://github.com/ggml-org/whisper.cpp "$source.part" ||
            fail "could not download the whisper.cpp source"
        [[ $(git -C "$source.part" rev-parse HEAD) == "$WHISPER_CPP_COMMIT" ]] ||
            die "the whisper.cpp source is not the expected version"
        mv "$source.part" "$source"
        end_section
    fi
    begin_section "Prepare the build" 5
    # Vulkan runs on NVIDIA cards too and does not need the 2.5 GB CUDA toolkit.
    run watch_time cmake -S "$source" -B "$source/build" -G "Unix Makefiles" \
        -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release || fail "could not prepare the build"
    end_section
    begin_section "Build for the GPU" 80
    pattern='^\['
    run watch_percent cmake --build "$source/build" --target whisper-server \
        --parallel "$(( ($(nproc) + 1) / 2 ))" || fail "could not build whisper.cpp"
    end_section
}

# Step: models. Each file has one bar: downloading, then checking and unpacking.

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

watch_unpack() {
    local have
    have=$(du -sb "$temp" | cut -f 1)
    show $((share_check + have * (100 - share_check) / unpacked)) "unpacking"
}

checksum_ok() { # file, kind:hash
    local actual
    case ${2%%:*} in
        sha256) run watch_check sha256sum "$1" ;;
        md5) run watch_check md5sum "$1" ;;
        git) run watch_check git hash-object --no-filters "$1" ;;
        *) die "unknown checksum type in $2" ;;
    esac
    actual=$(tail -n 1 "$LOG")
    [[ ${actual%% *} == "${2#*:}" ]]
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

unpack() { # zip path; the zip holds one folder with the zip's name
    local zip=$DIR/$1 name=${1%.zip}
    unpacked=$(unzip -l "$zip" | tail -n 1 | awk '{ print $1 + 1 }')
    temp=$(mktemp -d "$DIR/.unpack-XXXXXX")
    if ! run watch_unpack unzip -q "$zip" -d "$temp" || [[ ! -d $temp/$name ]]; then
        fail "could not unpack $1"
    fi
    mv "$temp/$name" "$DIR/$name"
    rm -rf "$temp" "$zip"
    temp=
}

setup_models() {
    local item total=0 path checksum url
    for item in "${todo[@]}"; do
        IFS='|' read -r _ bytes _ <<<"$item"
        total=$((total + bytes / 1000 + 1))
    done
    begin_step "Models" "$total"
    for item in "${todo[@]}"; do
        IFS='|' read -r path bytes checksum url <<<"$item"
        # How far the bar is after downloading, and after checking.
        share_download=90 share_check=100
        if [[ $path == *.zip ]]; then share_download=75 share_check=82; fi
        begin_section "${path##*/}" $((bytes / 1000 + 1))
        [[ -f $DIR/$path ]] || fetch "$path" "$checksum" "$url"
        if [[ $path == *.zip ]]; then unpack "$path"; fi
        end_section
    done
}

wants() { [[ " ${wanted[*]} " == *" $1 "* ]]; }

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DIR=${S2T_MODELS:-$ROOT/models}
yes=false
models=true
wanted=()
for arg in "$@"; do
    case $arg in
        -h | --help) usage; exit ;;
        -y | --yes) yes=true ;;
        --no-models) models=false ;;
        faster-whisper | whisper.cpp | vosk-en | vosk-fa) wanted+=("$arg") ;;
        *) usage >&2; die "unknown argument: $arg" ;;
    esac
done
(( ${#wanted[@]} )) || wanted=(faster-whisper whisper.cpp vosk-en vosk-fa)
(( EUID != 0 )) || die "run this without sudo; it asks for it only where needed"

# System packages
needed=(curl ffmpeg gir1.2-adw-1 gir1.2-gtk-4.0 git pipewire-bin python3-gi python3-venv unzip)
if wants whisper.cpp; then needed+=(cmake g++ glslc libvulkan-dev make spirv-headers); fi
missing=()
for package in "${needed[@]}"; do
    [[ $(dpkg-query -W -f '${Status}' "$package" 2>/dev/null) == *" installed" ]] ||
        missing+=("$package")
done

# Python packages
extras=live
if wants faster-whisper; then extras+=,faster-whisper; fi
if wants vosk-en || wants vosk-fa; then extras+=,vosk; fi

# Models
mkdir -p "$DIR"
todo=()
download=0
space=0
while IFS='|' read -r model path bytes checksum url; do
    [[ -n $model ]] && $models && wants "$model" || continue
    if [[ -e $DIR/${path%.zip} ]]; then
        echo "Already there: ${path%.zip}"
        continue
    fi
    todo+=("$path|$bytes|$checksum|$url")
    if [[ -f $DIR/$path ]]; then left=0; else left=$((bytes - $(size_of "$DIR/$path.part"))); fi
    (( left >= 0 )) || left=$bytes
    download=$((download + left))
    space=$((space + left))
    # Unpacked Vosk models are larger than the zip; allow twice its size.
    if [[ $path == *.zip ]]; then space=$((space + 2 * bytes)); fi
done <<<"$FILES"

free=$(df --output=avail -B1 "$DIR" | tail -n 1)
echo "This will set up: ${wanted[*]}"
if (( ${#missing[@]} )); then echo "  System packages (asks for your password): ${missing[*]}"; fi
if wants faster-whisper; then
    size="about 700 MB" python_bytes=670000000
else
    size="under 50 MB" python_bytes=12000000
fi
echo "  Python packages in .venv: $size the first time"
echo "  S2T in the app menu"
if wants whisper.cpp; then echo "  whisper.cpp: downloaded and built in vendor/"; fi
if (( ${#todo[@]} )); then
    echo "  Models: $((download / 1000000)) MB to download into $DIR"
    echo "          up to $((space / 1000000)) MB of disk space needed, $((free / 1000000)) MB free"
elif $models; then
    echo "  Models: nothing to download"
else
    echo "  Models: skipped"
fi
(( free > space )) || die "not enough disk space for the models"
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

steps=2
if (( ${#missing[@]} )); then
    steps=$((steps + 1))
    sudo -v || die "the system packages cannot be installed without your password"
fi
if wants whisper.cpp; then steps=$((steps + 1)); fi
if (( ${#todo[@]} )); then steps=$((steps + 1)); fi
if $fancy; then printf '\e[?25l'; fi # hide the cursor

if (( ${#missing[@]} )); then setup_system; fi
setup_python
setup_launcher
if wants whisper.cpp; then setup_whisper_cpp; fi
if (( ${#todo[@]} )); then setup_models; fi

printf '\nFinished in %dm %02ds.\n\n' $((SECONDS / 60)) $((SECONDS % 60))
"$ROOT/.venv/bin/s2t" models
