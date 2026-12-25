"""Transcribe live audio with several engines at once."""

from __future__ import annotations

import itertools
import queue
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from .capture import SILENCE_DB, Capture, CaptureError, Stream, level_db
from .engines import Engine, EngineError
from .segmenter import Detector, Segmenter, Utterance, detector_problem, silero

STALL_SECONDS = 1.0


@dataclass(frozen=True)
class Result:
    utterance: int
    speaker: str
    start: float
    end: float
    label: str  # which transcript this is, such as "whisper.cpp" or "vosk-fa"
    text: str
    language: str
    final: bool
    latency: float  # seconds between the audio being ready and this text
    error: str | None = None


def gpu_memory() -> tuple[int, int] | None:
    """Used and total GPU memory in MB."""
    try:
        answer = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.splitlines()[0]
        used, total = answer.split(",")
        return int(used), int(total)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def memory_warning(engines: list[Engine], language: str | None) -> str | None:
    """A warning if the usable engines probably do not fit on the GPU together."""
    needed = sum(e.gpu_mb for e in engines if not e.problem(language))
    memory = gpu_memory() if needed else None
    if memory is None or memory[1] - memory[0] >= needed:
        return None
    return (f"about {needed} MB of GPU memory is needed, but only "
            f"{memory[1] - memory[0]} MB is free. If loading fails, close other "
            "programs or use fewer engines.")


class _Worker(threading.Thread):
    """Runs one engine. Final utterances are never skipped; drafts are."""

    def __init__(self, engine: Engine, language: str | None,
                 emit: Callable[[Result], None]):
        super().__init__(name=engine.name, daemon=True)
        self.engine = engine
        self.error: str | None = None
        self.ready = threading.Event()
        self._language = language
        self._emit = emit
        self._changed = threading.Condition()
        self._finals: deque[Utterance] = deque()
        self._drafts: dict[int, Utterance] = {}  # only the newest of each
        self._drafted: dict[int, float] = {}  # seconds covered by the last draft
        self._finishing = False

    def submit(self, utterance: Utterance) -> None:
        with self._changed:
            if utterance.final:
                self._drafts.pop(utterance.id, None)
                self._finals.append(utterance)
            else:
                self._drafts[utterance.id] = utterance
            self._changed.notify()

    def finish(self, now: bool = False) -> None:
        """Stop once the final utterances are done, or without doing them."""
        with self._changed:
            self._finishing = True
            self._drafts.clear()
            if now:
                self._finals.clear()
            self._changed.notify()

    def _next(self) -> Utterance | None:
        with self._changed:
            while True:
                if self._finals:
                    utterance = self._finals.popleft()
                    self._drafted.pop(utterance.id, None)
                    return utterance
                if self._finishing:
                    return None
                for key, draft in self._drafts.items():
                    if (draft.duration - self._drafted.get(key, 0.0)
                            >= self.engine.draft_seconds):
                        self._drafted[key] = draft.duration
                        return self._drafts.pop(key)
                self._changed.wait()

    def run(self) -> None:
        try:
            self.engine.load(self._language)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            self.engine.close()
            return
        finally:
            self.ready.set()
        try:
            while (utterance := self._next()) is not None:
                self._transcribe(utterance)
        finally:
            self.engine.close()

    def _transcribe(self, u: Utterance) -> None:
        error = None
        try:
            found = [(t.label, t.text, t.language) for t in
                     self.engine.live(u.id, u.pcm, self._language, u.final)]
        except Exception as exc:
            if not u.final:
                return  # the final text may still work
            error = str(exc) or type(exc).__name__
            found = [(label, "", "") for label in self.engine.labels(self._language)]
        latency = time.monotonic() - u.created
        for label, text, language in found:
            self._emit(Result(u.id, u.speaker, u.start, u.start + u.duration, label,
                              text, language, u.final, latency, error))


class LiveSession:
    """Use as a context manager: entering loads the engines, then starts listening.

    Call get() for results until it returns None. stop() ends the listening; the
    results for everything said until then still arrive.
    """

    def __init__(self, engines: list[Engine], language: str | None,
                 streams: list[Stream],
                 make_detector: Callable[[], Detector] | None = None):
        self._engines = engines
        self._language = language
        self._streams = streams
        self._make_detector = make_detector
        self._results: queue.Queue[Result | None] = queue.Queue()
        self._stop = threading.Event()
        self._workers: list[_Worker] = []
        self._capture: Capture | None = None
        self._listener: threading.Thread | None = None
        self.failed: dict[str, str] = {}  # engine name -> why it is not taking part
        self.labels: list[str] = []  # of the final results each utterance gets
        self.levels = {s.label: SILENCE_DB for s in streams}  # loudness now, in dB
        self.capture_error: CaptureError | None = None

    def __enter__(self) -> LiveSession:
        if self._make_detector is None and (problem := detector_problem()):
            raise EngineError(problem)
        make_detector = self._make_detector or silero
        try:
            self._load()
            ids = itertools.count(1)
            segmenters = {s.label: Segmenter(s.label, make_detector(), ids)
                          for s in self._streams}
            self._capture = Capture(self._streams)
            self._capture.__enter__()
            self._listener = threading.Thread(
                target=self._listen, args=(segmenters,), daemon=True)
            self._listener.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _load(self) -> None:
        for engine in self._engines:
            if problem := engine.problem(self._language):
                self.failed[engine.name] = problem
                continue
            worker = _Worker(engine, self._language, self._results.put)
            self._workers.append(worker)
            worker.start()
        for worker in self._workers:
            worker.ready.wait()
            if worker.error:
                self.failed[worker.engine.name] = worker.error
        self._workers = [w for w in self._workers if not w.error]
        if not self._workers:
            reasons = "".join(f"\n  {name}: {why}" for name, why in self.failed.items())
            raise EngineError(f"no engine can run{reasons}")
        self.labels = [x for w in self._workers for x in w.engine.labels(self._language)]

    def _listen(self, segmenters: dict[str, Segmenter]) -> None:
        heard = dict.fromkeys(segmenters, time.monotonic())

        def submit(utterances: list[Utterance]) -> None:
            for utterance in utterances:
                for worker in self._workers:
                    worker.submit(utterance)

        try:
            for chunk in self._capture.chunks(timeout=0.2):
                if self._stop.is_set():
                    break
                now = time.monotonic()
                if chunk:
                    heard[chunk.label] = now
                    self.levels[chunk.label] = level_db(chunk.pcm)
                    submit(segmenters[chunk.label].feed(chunk))
                for label, last in heard.items():
                    # A disconnected device sends nothing, not even silence.
                    if now - last > STALL_SECONDS:
                        submit(segmenters[label].flush())
                        heard[label] = now
                        self.levels[label] = SILENCE_DB
        except CaptureError as exc:
            self.capture_error = exc
        except Exception as exc:
            self.capture_error = CaptureError(f"listening failed: {exc}")
        finally:
            for segmenter in segmenters.values():
                submit(segmenter.flush())
            self._capture.close()
            for worker in self._workers:
                worker.finish()
            for worker in self._workers:
                worker.join()
            self._results.put(None)

    def get(self, timeout: float | None = None) -> Result | None:
        """The next result, or None at the end. Raises queue.Empty on a timeout."""
        return self._results.get(timeout=timeout)

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        """Stop at once, dropping what is not transcribed yet."""
        self._stop.set()
        for worker in self._workers:
            worker.finish(now=True)
        for worker in self._workers:
            worker.join(timeout=10)
            if worker.is_alive():
                worker.engine.close()  # ends a request that hangs
        if self._listener is not None:
            self._listener.join(timeout=10)
        if self._capture is not None:
            self._capture.close()
