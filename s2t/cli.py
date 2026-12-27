"""Command line entry point."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

from .board import Document, clock
from .capture import (
    RATE,
    SAMPLE_BYTES,
    SILENCE_DB,
    Capture,
    CaptureError,
    Stream,
    file_stream,
    level_db,
    list_devices,
    live_stream,
)
from .engine import Engine, EngineError
from .history import LANGUAGE_NAMES, History, Recorder
from .live import LiveSession, Result
from .meter import METER_FLOOR_DB, meter
from .models import MODEL, SETUP_HINT
from .segmenter import detector_problem
from .subtitles import to_srt, to_txt
from .tui import show

STALL_SECONDS = 1.0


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


def open_streams(args: argparse.Namespace) -> list[Stream]:
    if args.mic and args.source == "system":
        raise CaptureError("--mic needs --source mic or both")
    if args.system and args.source == "mic":
        raise CaptureError("--system needs --source system or both")

    streams = []
    if args.source in ("mic", "both"):
        streams.append(live_stream("mic", args.mic))
    if args.source in ("system", "both"):
        streams.append(live_stream("system", args.system))
    return streams


def cmd_record(args: argparse.Namespace) -> int:
    streams = open_streams(args)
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


def cmd_file(args: argparse.Namespace) -> int:
    if args.out:
        if args.out.suffix not in (".srt", ".txt"):
            raise CaptureError("--out must end in .srt or .txt")
        if args.out.exists():
            raise CaptureError(f"{args.out} already exists")
    # Checked first, so a long file is not decoded for nothing.
    engine = Engine()
    if problem := engine.problem():
        raise EngineError(problem)

    with Capture([file_stream(args.path)]) as capture:
        pcm = b"".join(chunk.pcm for chunk in capture.chunks())
    if not pcm:
        raise CaptureError(f"no audio in {args.path}")
    print(f"{args.path}: {len(pcm) / (RATE * SAMPLE_BYTES):.1f}s of audio", flush=True)

    begin = time.monotonic()
    try:
        engine.load()
        transcript = engine.transcribe(pcm, None if args.lang == "auto" else args.lang)
    except Exception as exc:  # the engine can raise all kinds of errors
        raise EngineError(f"transcribing failed: {exc or type(exc).__name__}") from exc
    finally:
        engine.close()
    language = LANGUAGE_NAMES.get(transcript.language, transcript.language)
    print(f"{language}, transcribed in {time.monotonic() - begin:.1f}s\n")
    print(to_txt(transcript.segments) or "(no speech found)\n", end="", flush=True)
    if args.out:
        convert = to_srt if args.out.suffix == ".srt" else to_txt
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(convert(transcript.segments), encoding="utf-8")
        print(f"\nSaved to {args.out}")
    return 0


def print_result(r: Result) -> None:
    text = f"failed: {r.error}" if r.error else r.text or "(no speech found)"
    print(f"\n[{clock(r.start)}-{clock(r.end)}] {r.speaker}\n  {text}", flush=True)


def cmd_live(args: argparse.Namespace) -> int:
    language = None if args.lang == "auto" else args.lang
    streams = open_streams(args)
    history = None if args.no_history else open_history()
    print("Loading the engine...", flush=True)
    with LiveSession(Engine(), language, streams) as session:
        if sys.stdout.isatty() and sys.stdin.isatty() and not args.plain:
            finished = live_screen(session, args, history)
        else:
            finished = live_plain(session, args, history)
        if session.capture_error:
            raise session.capture_error
    return 0 if finished else 130


def open_history() -> History | None:
    """The history if it can and may be used; not having it stops nothing."""
    try:
        history = History()
        return history if history.enabled else None
    except (sqlite3.Error, OSError) as exc:
        print(f"warning: this will not be in the history: {exc}", file=sys.stderr)
        return None


def report(recorder: Recorder) -> None:
    if recorder.problem:
        print(f"warning: the history is not complete: {recorder.problem}", file=sys.stderr)
    elif recorder.id is not None:
        print(f"\nSaved in the history as {recorder.id}.")


def live_screen(session: LiveSession, args: argparse.Namespace,
                history: History | None) -> bool:
    screen, finished = show(session, history, args.source, args.lang)
    # The screen is gone now, so leave the text in the terminal.
    for row in screen.board.rows:
        for result in row.results.values():
            if result.final:
                print_result(result)
    if not finished:
        print("\nStopped without the last results.")
    report(screen.recorder)
    return finished


def live_plain(session: LiveSession, args: argparse.Namespace,
               history: History | None) -> bool:
    """Print each utterance once it is finished."""
    print("Listening. Press Ctrl+C to stop.", flush=True)
    document = Document(session.labels)
    recorder = Recorder(history, document, args.source, args.lang)
    stopping = False
    while True:
        try:
            result = session.get()
        except KeyboardInterrupt:
            if stopping:
                print("\nStopped without the last results.")
                report(recorder)
                return False
            stopping = True
            session.stop()
            print("\nFinishing. Press Ctrl+C again to quit now.", flush=True)
            continue
        if result is None:
            report(recorder)
            return True
        if result.final:
            recorder.save([document.add(result)])
            print_result(result)


def cmd_history(args: argparse.Namespace) -> int:
    try:
        history = History()
        if args.id is not None:
            document = history.load(args.id)
            if document is None:
                raise EngineError(f"there is no session {args.id} in the history")
            print(document.to_srt() if args.srt else document.to_txt(), end="")
            return 0
        sessions = history.sessions()
    except (sqlite3.Error, OSError) as exc:
        raise EngineError(f"cannot read the history: {exc}") from exc
    for s in sessions:
        preview = s.preview if len(s.preview) <= 50 else f"{s.preview[:49]}…"
        print(f"{s.id:>5}  {s.started:%Y-%m-%d %H:%M}  {s.source}, "
              f"{LANGUAGE_NAMES.get(s.language, s.language)}, sentences: {s.sentences}  {preview}")
    if not sessions:
        print("The history is empty.")
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    try:
        from .app import main as run_app
    except (ImportError, ValueError) as exc:
        raise EngineError(f"the desktop app needs GTK ({exc}); {SETUP_HINT}") from exc
    return run_app()


def cmd_models(args: argparse.Namespace) -> int:
    state = "ready" if MODEL.is_ready() else f"missing ({MODEL.download_mb} MB download)"
    engine, voice = Engine().problem(), detector_problem()
    print(f"Model in {MODEL.path}: {state}")
    print(f"  {'speech engine':<15} {engine or 'ready'}")
    print(f"  {'live speech':<15} {voice or 'ready'}")
    if engine or voice:
        print(f"\nTo set up what is missing, {SETUP_HINT}")
    return 0


def add_source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", choices=("mic", "system", "both"), default="both")
    parser.add_argument("--mic", metavar="NAME", help="microphone name from `s2t devices`")
    parser.add_argument("--system", metavar="NAME", help="output name from `s2t devices`")


def add_language_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--lang", choices=("auto", "en", "fa"), default="auto")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="s2t", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    devices = commands.add_parser("devices", help="list microphones and system audio")
    devices.set_defaults(run=cmd_devices)

    record = commands.add_parser("record", help="record to WAV with level meters")
    add_source_options(record)
    record.add_argument("--seconds", type=float, help="stop after this many seconds")
    record.add_argument("--out", type=Path, help="folder (default: recordings/<time>)")
    record.set_defaults(run=cmd_record)

    file = commands.add_parser("file", help="transcribe a file")
    file.add_argument("path", type=Path)
    add_language_option(file)
    file.add_argument("--out", type=Path, metavar="NAME.srt|NAME.txt",
                      help="also save the result")
    file.set_defaults(run=cmd_file)

    live = commands.add_parser("live", help="transcribe speech as it happens")
    add_source_options(live)
    add_language_option(live)
    live.add_argument("--plain", action="store_true",
                      help="print finished sentences instead of the full screen")
    live.add_argument("--no-history", action="store_true",
                      help="do not save this session in the history")
    live.set_defaults(run=cmd_live)

    history = commands.add_parser("history", help="show past transcripts")
    history.add_argument("id", type=int, nargs="?", help="print this session's transcript")
    history.add_argument("--srt", action="store_true", help="print it as subtitles")
    history.set_defaults(run=cmd_history)

    app = commands.add_parser("app", help="open the desktop app")
    app.set_defaults(run=cmd_app)

    models = commands.add_parser("models", help="show whether the model and the engine are ready")
    models.set_defaults(run=cmd_models)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (CaptureError, EngineError) as exc:
        print(f"s2t: {exc}", file=sys.stderr)
        return 1
