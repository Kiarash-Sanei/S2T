"""Transcribe live audio as it is spoken."""

from __future__ import annotations

import itertools
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from .capture import SILENCE_DB, Capture, CaptureError, Stream, level_db
from .engine import Engine, EngineError
from .segmenter import Detector, Segmenter, Utterance, detector_problem, silero

STALL_SECONDS = 1.0


@dataclass(frozen=True)
class Result:
    utterance: int
    speaker: str
    start: float
    end: float
    label: str  # the engine that heard it
    text: str
    language: str
    final: bool
    latency: float  # seconds between the audio being ready and this text
    error: str | None = None


class _Worker(threading.Thread):
    """Runs the engine. Final utterances are never skipped; drafts are."""

    def __init__(self, engine: Engine, language: str | None,
                 emit: Callable[[Result], None]):
        super().__init__(daemon=True)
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
            self.engine.load()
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
        text, language, error = "", "", None
        try:
            found = self.engine.transcribe(u.pcm, self._language)
            text, language = found.text, found.language
        except Exception as exc:
            if not u.final:
                return  # the final text may still work
            error = str(exc) or type(exc).__name__
        self._emit(Result(u.id, u.speaker, u.start, u.start + u.duration, self.engine.name,
                          text, language, u.final, time.monotonic() - u.created, error))


class LiveSession:
    """Use as a context manager: entering loads the engine, then starts listening.

    Call get() for results until it returns None. stop() ends the listening; the
    results for everything said until then still arrive.
    """

    def __init__(self, engine: Engine, language: str | None,
                 streams: list[Stream],
                 make_detector: Callable[[], Detector] | None = None):
        self._streams = streams
        self._make_detector = make_detector
        self._results: queue.Queue[Result | None] = queue.Queue()
        self._worker = _Worker(engine, language, self._results.put)
        self._stop = threading.Event()
        self._capture: Capture | None = None
        self._listener: threading.Thread | None = None
        self.labels = [engine.name]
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
        if problem := self._worker.engine.problem():
            raise EngineError(problem)
        self._worker.start()
        self._worker.ready.wait()
        if self._worker.error:
            raise EngineError(f"the speech engine cannot start: {self._worker.error}")

    def _listen(self, segmenters: dict[str, Segmenter]) -> None:
        heard = dict.fromkeys(segmenters, time.monotonic())

        def submit(utterances: list[Utterance]) -> None:
            for utterance in utterances:
                self._worker.submit(utterance)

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
            self._worker.finish()
            self._worker.join()
            self._results.put(None)

    def get(self, timeout: float | None = None) -> Result | None:
        """The next result, or None at the end. Raises queue.Empty on a timeout."""
        return self._results.get(timeout=timeout)

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> None:
        """Stop at once, dropping what is not transcribed yet."""
        self._stop.set()
        self._worker.finish(now=True)
        if self._worker.ident is not None:  # it was started
            self._worker.join(timeout=10)
        if self._listener is not None:
            self._listener.join(timeout=10)
        if self._capture is not None:
            self._capture.close()
