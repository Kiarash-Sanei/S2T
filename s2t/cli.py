"""Command line entry point."""

from __future__ import annotations

import argparse
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

from .capture import (
    RATE,
    SAMPLE_BYTES,
    SILENCE_DB,
    Capture,
    CaptureError,
    level_db,
    list_devices,
    live_stream,
)

METER_WIDTH = 20
METER_FLOOR_DB = -60.0
STALL_SECONDS = 1.0


def meter(db: float) -> str:
    filled = round((1 - max(db, METER_FLOOR_DB) / METER_FLOOR_DB) * METER_WIDTH)
    return "█" * filled + "░" * (METER_WIDTH - filled)


def cmd_devices(args: argparse.Namespace) -> int:
    devices = list_devices()
    for kind, title in (("mic", "Microphones (Me)"), ("system", "System audio (Them)")):
        print(title)
        found = [d for d in devices if d.kind == kind]
        for device in found:
            print(f"  {'*' if device.is_default else ' '} {device.description}")
            print(f"      {device.name}")
        if not found:
            print("    none")
    print("\n* = default")
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    if args.mic and args.source == "system":
        raise CaptureError("--mic needs --source mic or both")
    if args.system and args.source == "mic":
        raise CaptureError("--system needs --source system or both")

    streams = []
    if args.source in ("mic", "both"):
        streams.append(live_stream("mic", args.mic))
    if args.source in ("system", "both"):
        streams.append(live_stream("system", args.system))

    out = args.out or Path("recordings") / datetime.now().strftime("%Y%m%d-%H%M%S")
    paths = {s.label: out / f"{s.label.lower()}.wav" for s in streams}
    for path in paths.values():
        if path.exists():
            raise CaptureError(f"{path} already exists")
    out.mkdir(parents=True, exist_ok=True)

    show_meter = sys.stdout.isatty()
    levels = {s.label: METER_FLOOR_DB for s in streams}
    peaks = {s.label: SILENCE_DB for s in streams}
    seconds = {s.label: 0.0 for s in streams}
    files: dict[str, wave.Wave_write] = {}
    elapsed = 0.0
    print("Recording. Press Ctrl+C to stop.")
    try:
        for label, path in paths.items():
            files[label] = wave.open(str(path), "wb")
            files[label].setnchannels(1)
            files[label].setsampwidth(SAMPLE_BYTES)
            files[label].setframerate(RATE)
        with Capture(streams) as capture:
            begin = time.monotonic()
            for chunk in capture.chunks(timeout=0.2):
                if chunk:
                    # Fill gaps with silence so both files share one timeline.
                    pad = round((chunk.start - seconds[chunk.label]) * RATE)
                    if pad > 0:
                        files[chunk.label].writeframes(bytes(pad * SAMPLE_BYTES))
                    files[chunk.label].writeframes(chunk.pcm)
                    seconds[chunk.label] = chunk.start + chunk.duration
                    levels[chunk.label] = level_db(chunk.pcm)
                    peaks[chunk.label] = max(peaks[chunk.label], levels[chunk.label])
                elapsed = time.monotonic() - begin
                for label in levels:
                    if elapsed - seconds[label] > STALL_SECONDS:
                        levels[label] = METER_FLOOR_DB
                if show_meter:
                    bars = "  ".join(f"{k} {meter(v)}" for k, v in levels.items())
                    print(f"\r{elapsed:6.1f}s  {bars}", end="", flush=True)
                if args.seconds and elapsed >= args.seconds:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        for file in files.values():
            file.close()
        if show_meter:
            print()

    for label, path in paths.items():
        print(f"{label}: {path}  {seconds[label]:.1f}s, loudest {peaks[label]:.0f} dB")
        if elapsed - seconds[label] > STALL_SECONDS:
            print(f"  warning: no audio from {label} after {seconds[label]:.1f}s; "
                  "was the device disconnected?", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="s2t", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    devices = commands.add_parser("devices", help="list microphones and system audio")
    devices.set_defaults(run=cmd_devices)

    record = commands.add_parser("record", help="record to WAV with level meters")
    record.add_argument("--source", choices=("mic", "system", "both"), default="both")
    record.add_argument("--mic", metavar="NAME", help="microphone name from `s2t devices`")
    record.add_argument("--system", metavar="NAME", help="output name from `s2t devices`")
    record.add_argument("--seconds", type=float, help="stop after this many seconds")
    record.add_argument("--out", type=Path, help="folder (default: recordings/<time>)")
    record.set_defaults(run=cmd_record)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except CaptureError as exc:
        print(f"s2t: {exc}", file=sys.stderr)
        return 1
