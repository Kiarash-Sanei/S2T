#!/usr/bin/env bash
# Set up everything S2T needs: system packages, Python packages, the whisper.cpp
# build and the speech models. This is the only part of the project that downloads.
# Safe to run again: finished parts are skipped, interrupted downloads continue,
# and every model file is checksummed.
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

die() { echo "error: $*" >&2; exit 1; }

size_of() { if [[ -f $1 ]]; then stat -c %s "$1"; else echo 0; fi; }

checksum_ok() { # file, kind:hash
    local actual
    case ${2%%:*} in
        sha256) actual=$(sha256sum "$1") ;;
        md5) actual=$(md5sum "$1") ;;
        git) actual=$(git hash-object --no-filters "$1") ;;
        *) die "unknown checksum type in $2" ;;
    esac
    [[ ${actual%% *} == "${2#*:}" ]]
}

fetch() { # path, bytes, checksum, url
    local target=$DIR/$1 part=$DIR/$1.part
    mkdir -p "$(dirname "$target")"
    if (( $(size_of "$part") > $2 )); then rm -f "$part"; fi
    if (( $(size_of "$part") < $2 )); then
        echo "Downloading $1"
        curl --fail --location --proto '=http,https' --retry 5 --retry-delay 3 \
            --connect-timeout 30 --continue-at - --output "$part" "$4" ||
            die "download of $1 stopped. Run the script again to continue it."
    fi
    echo "Checking $1"
    if ! checksum_ok "$part" "$3"; then
        rm -f "$part"
        die "$1 is damaged and was removed. Run the script again."
    fi
    mv "$part" "$target"
}

unpack() { # zip path; the zip holds one folder with the zip's name
    local zip=$DIR/$1 name=${1%.zip} temp
    echo "Unpacking $1"
    temp=$(mktemp -d "$DIR/.unpack-XXXXXX")
    if ! unzip -q "$zip" -d "$temp" || [[ ! -d $temp/$name ]]; then
        rm -rf "$temp"
        die "could not unpack $1"
    fi
    mv "$temp/$name" "$DIR/$name"
    rm -rf "$temp" "$zip"
}

setup_python() {
    echo "Installing Python packages into .venv"
    # The desktop app uses the GTK packages of the system.
    [[ -x $ROOT/.venv/bin/python ]] || python3 -m venv "$ROOT/.venv" --system-site-packages
    "$ROOT/.venv/bin/python" -m pip install --quiet --editable "$ROOT[$extras]"
}

setup_launcher() { # an entry in the app menu
    local share=${XDG_DATA_HOME:-$HOME/.local/share} id=local.s2t.App
    echo "Adding S2T to the app menu"
    mkdir -p "$share/applications" "$share/icons/hicolor/scalable/apps"
    cp "$ROOT/data/$id.svg" "$share/icons/hicolor/scalable/apps/$id.svg"
    # In this file a % has to be doubled.
    while IFS= read -r line; do
        printf '%s\n' "${line//@S2T@/"${ROOT//\%/%%}/.venv/bin/s2t"}"
    done <"$ROOT/data/$id.desktop" >"$share/applications/$id.desktop"
}

setup_whisper_cpp() {
    local source=$ROOT/vendor/whisper.cpp
    if [[ -x $source/build/bin/whisper-server ]]; then
        echo "Already there: whisper-server"
        return
    fi
    if [[ ! -d $source ]]; then
        echo "Downloading the whisper.cpp source"
        rm -rf "$source.part"
        git clone --quiet --depth 1 --branch "$WHISPER_CPP_TAG" \
            https://github.com/ggml-org/whisper.cpp "$source.part"
        [[ $(git -C "$source.part" rev-parse HEAD) == "$WHISPER_CPP_COMMIT" ]] ||
            die "the whisper.cpp source is not the expected version"
        mv "$source.part" "$source"
    fi
    echo "Building whisper.cpp for the GPU (a few minutes)"
    # Vulkan runs on NVIDIA cards too and does not need the 2.5 GB CUDA toolkit.
    cmake -S "$source" -B "$source/build" -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release >/dev/null
    cmake --build "$source/build" --target whisper-server --parallel "$(( ($(nproc) + 1) / 2 ))"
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
if wants whisper.cpp; then needed+=(cmake g++ glslc libvulkan-dev spirv-headers); fi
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
if wants faster-whisper; then size="about 700 MB"; else size="under 50 MB"; fi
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

if (( ${#missing[@]} )); then
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
fi
setup_python
setup_launcher
if wants whisper.cpp; then setup_whisper_cpp; fi
for item in "${todo[@]}"; do
    IFS='|' read -r path bytes checksum url <<<"$item"
    [[ -f $DIR/$path ]] || fetch "$path" "$bytes" "$checksum" "$url"
    if [[ $path == *.zip ]]; then unpack "$path"; fi
done
echo
"$ROOT/.venv/bin/s2t" models
