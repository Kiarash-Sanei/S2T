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
from .engines import ENGINES, EngineError
from .history import LANGUAGE_NAMES, History, Recorder, picks_text
from .live import LiveSession, Result, gpu_memory, memory_warning
from .meter import METER_FLOOR_DB, meter
from .models import ALL, SETUP_HINT, models_dir
from .segmenter import detector_problem
from .session import compare, to_srt, to_txt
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
    language = None if args.lang == "auto" else args.lang
    engines = [ENGINES[name]() for name in args.engine or ENGINES]

    outputs = {}
    if args.out:
        if args.out.suffix not in (".srt", ".txt"):
            raise CaptureError("--out must end in .srt or .txt")
        for label in (label for e in engines for label in e.labels(language)):
            outputs[label] = args.out.with_name(f"{args.out.stem}.{label}{args.out.suffix}")
            if outputs[label].exists():
                raise CaptureError(f"{outputs[label]} already exists")

    # Checked first, so a long file is not decoded for nothing.
    problems = {e.name: e.problem(language) for e in engines}
    if all(problems.values()):
        for name, problem in problems.items():
            print(f"{name}: {problem}", file=sys.stderr)
        raise CaptureError("no engine can run yet")

    with Capture([file_stream(args.path)]) as capture:
        pcm = b"".join(chunk.pcm for chunk in capture.chunks())
    if not pcm:
        raise CaptureError(f"no audio in {args.path}")
    print(f"{args.path}: {len(pcm) / (RATE * SAMPLE_BYTES):.1f}s of audio")

    succeeded = False
    for outcome in compare(engines, pcm, language):
        if outcome.error:
            print(f"\n── {outcome.engine} ── failed: {outcome.error}", flush=True)
            continue
        succeeded = True
        for transcript in outcome.transcripts:
            print(f"\n── {transcript.label} ── {transcript.language}, "
                  f"{outcome.run_seconds:.1f}s (+{outcome.load_seconds:.1f}s loading)")
            print(transcript.text or "(no speech found)", flush=True)
            if transcript.label in outputs:
                path = outputs[transcript.label]
                convert = to_srt if path.suffix == ".srt" else to_txt
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(convert(transcript.segments), encoding="utf-8")
                print(f"saved to {path}")
    return 0 if succeeded else 1


def print_utterance(results: list[Result]) -> None:
    first = results[0]
    print(f"\n[{clock(first.start)}-{clock(first.end)}] {first.speaker}")
    for r in results:
        text = f"failed: {r.error}" if r.error else r.text or "(no speech found)"
        print(f"  {r.label:<15}{r.latency:5.1f}s  {text}", flush=True)


def cmd_live(args: argparse.Namespace) -> int:
    language = None if args.lang == "auto" else args.lang
    engines = [ENGINES[name]() for name in args.engine or ENGINES]
    streams = open_streams(args)

    if warning := memory_warning(engines, language):
        print(f"warning: {warning}", file=sys.stderr)

    history = None if args.no_history else open_history()
    print("Loading the engines...", flush=True)
    with LiveSession(engines, language, streams) as session:
        for name, why in session.failed.items():
            print(f"{name} is not taking part: {why}", file=sys.stderr)
        if memory := gpu_memory():
            print(f"GPU memory in use: {memory[0]} of {memory[1]} MB")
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
    # Terminals reorder right-to-left text over the whole line, which would mix up
    # columns next to each other. So use columns only when no Persian is expected.
    stacked = args.layout == "lines" or (args.layout is None and args.lang != "en")
    note = args.lang
    if session.failed:
        note += f"  not running: {', '.join(session.failed)}"
    screen, finished = show(session, stacked, note, history, args.source, args.lang)
    # The screen is gone now, so leave the text in the terminal.
    for row in screen.board.rows:
        results = [row.results[x] for x in session.labels
                   if x in row.results and row.results[x].final]
        if results:
            print_utterance(results)
    if not finished:
        print("\nStopped without the last results.")
    report(screen.recorder)
    return finished


def live_plain(session: LiveSession, args: argparse.Namespace,
               history: History | None) -> bool:
    """Print each utterance once every engine is done with it."""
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
            row = document.add(result)
            recorder.save([row])
            if len(row.results) == len(session.labels):
                print_utterance([row.results[label] for label in session.labels])


def cmd_history(args: argparse.Namespace) -> int:
    try:
        history = History()
        if args.id is not None:
            document = history.load(args.id)
            if document is None:
                raise EngineError(f"there is no session {args.id} in the history")
            print(document.to_srt() if args.srt else document.to_txt(), end="")
            return 0
        sessions, picks = history.sessions(), history.picks()
    except (sqlite3.Error, OSError) as exc:
        raise EngineError(f"cannot read the history: {exc}") from exc
    for s in sessions:
        preview = s.preview if len(s.preview) <= 50 else f"{s.preview[:49]}…"
        print(f"{s.id:>5}  {s.started:%Y-%m-%d %H:%M}  {s.source}, "
              f"{LANGUAGE_NAMES.get(s.language, s.language)}, sentences: {s.sentences}  {preview}")
    if not sessions:
        print("The history is empty.")
    if picks:
        print("\nPicked by hand")
        for line in picks_text(picks):
            print(f"  {line}")
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    try:
        from .app import main as run_app
    except (ImportError, ValueError) as exc:
        raise EngineError(f"the desktop app needs GTK ({exc}); {SETUP_HINT}") from exc
    return run_app()


def cmd_models(args: argparse.Namespace) -> int:
    print(f"Models in {models_dir()}")
    for model in ALL:
        state = "ready" if model.is_ready() else f"missing ({model.download_mb} MB download)"
        print(f"  {model.key:<15} {state}")
    print("\nEngines")
    for name, engine in ENGINES.items():
        print(f"  {name:<15} {engine().problem() or 'ready'}")
    print(f"  {'live speech':<15} {detector_problem() or 'ready'}")
    if not all(m.is_ready() for m in ALL):
        print(f"\nTo set up what is missing, {SETUP_HINT}")
    return 0


def add_source_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", choices=("mic", "system", "both"), default="both")
    parser.add_argument("--mic", metavar="NAME", help="microphone name from `s2t devices`")
    parser.add_argument("--system", metavar="NAME", help="output name from `s2t devices`")


def add_engine_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--lang", choices=("auto", "en", "fa"), default="auto")
    parser.add_argument("--engine", choices=tuple(ENGINES), action="append",
                        help="use only this engine; can be repeated")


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

    file = commands.add_parser("file", help="transcribe a file with every engine")
    file.add_argument("path", type=Path)
    add_engine_options(file)
    file.add_argument("--out", type=Path, metavar="NAME.srt|NAME.txt",
                      help="also save each result, as NAME.<engine>.srt or .txt")
    file.set_defaults(run=cmd_file)

    live = commands.add_parser("live", help="transcribe speech as it happens")
    add_source_options(live)
    add_engine_options(live)
    live.add_argument("--layout", choices=("columns", "lines"),
                      help="engines side by side, or one per line (default: columns "
                           "for --lang en, otherwise lines)")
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

    models = commands.add_parser("models", help="show which models and engines are ready")
    models.set_defaults(run=cmd_models)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (CaptureError, EngineError) as exc:
        print(f"s2t: {exc}", file=sys.stderr)
        return 1
