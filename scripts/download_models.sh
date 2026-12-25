#!/usr/bin/env bash
# Download the speech models into models/. Nothing else in this project downloads.
# Interrupted downloads continue where they stopped; every file is checksummed.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/download_models.sh [--yes] [MODEL...]

Models (all of them if none is named):
  faster-whisper   Whisper large-v3                   3.1 GB
  whisper.cpp      Whisper large-v3-turbo, compressed 0.6 GB
  vosk-en          Vosk English                       1.9 GB
  vosk-fa          Vosk Persian                       1.7 GB

  --yes            do not ask before downloading
  S2T_MODELS=DIR   save somewhere other than models/
EOF
}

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

yes=false
wanted=()
for arg in "$@"; do
    case $arg in
        -h | --help) usage; exit ;;
        -y | --yes) yes=true ;;
        faster-whisper | whisper.cpp | vosk-en | vosk-fa) wanted+=("$arg") ;;
        *) usage >&2; die "unknown argument: $arg" ;;
    esac
done
(( ${#wanted[@]} )) || wanted=(faster-whisper whisper.cpp vosk-en vosk-fa)

for tool in curl unzip git sha256sum md5sum; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
done

DIR=${S2T_MODELS:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/models}
mkdir -p "$DIR"

todo=()
download=0
space=0
while IFS='|' read -r model path bytes checksum url; do
    [[ -n $model && " ${wanted[*]} " == *" $model "* ]] || continue
    if [[ -e $DIR/${path%.zip} ]]; then
        echo "Already there: ${path%.zip}"
        continue
    fi
    todo+=("$path|$bytes|$checksum|$url")
    left=$bytes
    if [[ -f $DIR/$path ]]; then left=0; else left=$((bytes - $(size_of "$DIR/$path.part"))); fi
    (( left >= 0 )) || left=$bytes
    download=$((download + left))
    space=$((space + left))
    # Unpacked Vosk models are larger than the zip; allow twice its size.
    if [[ $path == *.zip ]]; then space=$((space + 2 * bytes)); fi
done <<<"$FILES"

if (( ${#todo[@]} == 0 )); then echo "Nothing to download."; exit; fi

free=$(df --output=avail -B1 "$DIR" | tail -n 1)
echo "To download: $((download / 1000000)) MB into $DIR"
echo "Disk space:  up to $((space / 1000000)) MB needed, $((free / 1000000)) MB free"
(( free > space )) || die "not enough disk space"
if ! $yes; then
    [[ -t 0 ]] || die "add --yes to download without being asked"
    read -r -p "Continue? [y/N] " answer
    [[ $answer == [yY]* ]] || { echo "Cancelled."; exit 1; }
fi

for item in "${todo[@]}"; do
    IFS='|' read -r path bytes checksum url <<<"$item"
    [[ -f $DIR/$path ]] || fetch "$path" "$bytes" "$checksum" "$url"
    if [[ $path == *.zip ]]; then unpack "$path"; fi
done
echo "Done. Check with: python3 -m s2t models"
