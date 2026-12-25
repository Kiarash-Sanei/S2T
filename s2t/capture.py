"""Audio capture: microphone, system audio, both, or a file.

Every source yields 16 kHz mono signed 16-bit chunks. The microphone is
labelled "Me" and system audio "Them"; they are never mixed.
"""

from __future__ import annotations

import json
import math
import queue
import subprocess
import tempfile
import threading
import time
from array import array
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

RATE = 16_000
SAMPLE_BYTES = 2
CHUNK_BYTES = RATE // 10 * SAMPLE_BYTES  # 100 ms

ME = "Me"
THEM = "Them"
FILE = "File"

SILENCE_DB = -96.0
MAX_DRIFT = 0.5  # seconds a live stream may lag the clock before it is resynced


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class Device:
    name: str
    description: str
    kind: str  # "mic" or "system"
    is_default: bool


@dataclass(frozen=True)
class Chunk:
    label: str
    start: float  # seconds since the capture started
    pcm: bytes

    @property
    def duration(self) -> float:
        return len(self.pcm) / (RATE * SAMPLE_BYTES)


def level_db(pcm: bytes) -> float:
    """RMS level in dBFS: 0 is full scale, SILENCE_DB is silence."""
    samples = array("h", pcm)
    if not samples:
        return SILENCE_DB
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return max(SILENCE_DB, 20 * math.log10(rms / 32768)) if rms else SILENCE_DB


def parse_devices(objects: list[dict]) -> list[Device]:
    """Extract the audio inputs and outputs from `pw-dump` output."""
    defaults: dict[str, str] = {}
    for obj in objects:
        if (obj.get("props") or {}).get("metadata.name") != "default":
            continue
        for item in obj.get("metadata") or []:
            if isinstance(item.get("value"), dict):
                defaults[item.get("key")] = item["value"].get("name")

    devices = []
    for obj in objects:
        props = (obj.get("info") or {}).get("props") or {}
        media_class = str(props.get("media.class", ""))
        if media_class.startswith("Audio/Source"):
            kind, key = "mic", "default.audio.source"
        elif media_class == "Audio/Sink":
            kind, key = "system", "default.audio.sink"
        else:
            continue
        name = props.get("node.name")
        if name:
            description = props.get("node.description") or name
            devices.append(Device(name, description, kind, defaults.get(key) == name))
    return devices


def list_devices() -> list[Device]:
    try:
        result = subprocess.run(
            ["pw-dump"], capture_output=True, text=True, check=True, timeout=10
        )
        return parse_devices(json.loads(result.stdout))
    except FileNotFoundError:
        raise CaptureError("pw-dump not found; install pipewire-bin") from None
    except (subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise CaptureError(f"could not list PipeWire devices: {exc}") from exc


@dataclass(frozen=True)
class Stream:
    label: str
    command: list[str]
    live: bool = True


def live_stream(kind: str, device: str | None = None) -> Stream:
    """Capture an input ("mic") or whatever an output is playing ("system").

    Without a device, PipeWire follows the default one, so capture continues
    when headphones are plugged in. A named device never falls back to another:
    otherwise a missing output could silently become the microphone.
    """
    found = [d for d in list_devices() if d.kind == kind]
    if device is None and not found:
        raise CaptureError(f"no {kind} audio device found")
    if device is not None and device not in {d.name for d in found}:
        raise CaptureError(f"no {kind} device named {device!r}; see `s2t devices`")

    props: dict[str, object] = {"node.name": f"s2t-{kind}"}
    if kind == "system":
        props["stream.capture.sink"] = True
    command = ["pw-record", "--raw", "--format", "s16", "--rate", str(RATE),
               "--channels", "1", "--latency", "50ms"]
    if device is not None:
        props["node.dont-fallback"] = True
        # Without linger, WirePlumber destroys the stream if its first lookup of
        # the device fails, which happens even for devices that exist.
        props["node.linger"] = True
        command += ["--target", device]
    command += ["--properties", json.dumps(props), "-"]
    return Stream(ME if kind == "mic" else THEM, command)


def file_stream(path: str | Path) -> Stream:
    path = Path(path).resolve()
    if not path.is_file():
        raise CaptureError(f"file not found: {path}")
    return Stream(FILE, [
        "ffmpeg", "-nostdin", "-v", "error", "-i", f"file:{path}", "-vn",
        "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-",
    ], live=False)


class Capture:
    """Run one or more streams and iterate over their chunks as they arrive."""

    def __init__(self, streams: list[Stream]):
        self._streams = streams
        # Bounded, so decoding a long file cannot fill the memory.
        self._queue: queue.Queue[Chunk | CaptureError | None] = queue.Queue(600)
        self._stop = threading.Event()
        self._processes: list[subprocess.Popen] = []
        self._threads: list[threading.Thread] = []

    def __enter__(self) -> Capture:
        self._t0 = time.monotonic()
        try:
            for stream in self._streams:
                self._start(stream)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _start(self, stream: Stream) -> None:
        errors = tempfile.TemporaryFile()
        try:
            # A new session keeps Ctrl+C from reaching the recorder directly.
            process = subprocess.Popen(
                stream.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=errors, start_new_session=True,
            )
        except FileNotFoundError:
            errors.close()
            raise CaptureError(f"{stream.command[0]} not found") from None
        self._processes.append(process)
        thread = threading.Thread(
            target=self._read, args=(stream, process, errors), daemon=True
        )
        self._threads.append(thread)
        thread.start()

    def _put(self, item: Chunk | CaptureError | None) -> None:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def _read(self, stream: Stream, process: subprocess.Popen, errors) -> None:
        position = 0.0 if not stream.live else None
        with errors, process.stdout as out:
            while pcm := out.read(CHUNK_BYTES):
                pcm = pcm[: len(pcm) // SAMPLE_BYTES * SAMPLE_BYTES]
                length = len(pcm) / (RATE * SAMPLE_BYTES)
                if stream.live:
                    # A shared clock keeps Me/Them lined up, also after a dropout.
                    clock = max(0.0, time.monotonic() - self._t0 - length)
                    if position is None or clock - position > MAX_DRIFT:
                        position = clock
                self._put(Chunk(stream.label, position, pcm))
                position += length
            code = process.wait()
            if (stream.live or code) and not self._stop.is_set():
                errors.seek(0)
                detail = errors.read().decode(errors="replace").strip()
                self._put(CaptureError(
                    f"{stream.label}: {stream.command[0]} stopped (exit {code}) {detail}".strip()
                ))
            else:
                self._put(None)

    def chunks(self, timeout: float | None = None) -> Iterator[Chunk | None]:
        """Yield chunks until every stream ends.

        With a timeout, yield None whenever nothing arrived for that long, so
        the caller can still react (a stalled device produces no audio at all).
        """
        remaining = len(self._streams)
        while remaining:
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                yield None
                continue
            if isinstance(item, CaptureError):
                raise item
            if item is None:
                remaining -= 1
            else:
                yield item

    def close(self) -> None:
        self._stop.set()
        for process in self._processes:
            if process.poll() is None:
                process.terminate()
        for process in self._processes:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for thread in self._threads:
            thread.join(timeout=2)
