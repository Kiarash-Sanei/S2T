"""Live pipeline tests with stand-in engines and a loudness-based detector."""

import itertools
import json
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from s2t.capture import RATE, Chunk, Stream, file_stream
from s2t.engines import Engine, EngineError, Segment, Transcript
from s2t.engines.faster_whisper import FasterWhisper
from s2t.engines.vosk import Vosk
from s2t.engines.whisper_cpp import WhisperCpp
from s2t.live import LiveSession
from s2t.segmenter import Segmenter

LOUD = b"\x00\x20"
QUIET = b"\x00\x00"


def sound(*parts):
    """sound((LOUD, 1.0), (QUIET, 0.5)) -> pcm"""
    return b"".join(sample * round(seconds * RATE) for sample, seconds in parts)


class Loudness:
    def __call__(self, window):
        return 0.9 if window[-1] else 0.0

    def reset(self):
        pass


def cut(pcm, start=0.0, detector=None):
    segmenter = Segmenter("Me", detector or Loudness(), itertools.count(1))
    found = []
    for i in range(0, len(pcm), 3200):
        found += segmenter.feed(Chunk("Me", start + i / 32000, pcm[i : i + 3200]))
    return found + segmenter.flush()


class Segmenting(unittest.TestCase):
    def finals(self, *args, **kwargs):
        return [u for u in cut(*args, **kwargs) if u.final]

    def test_cuts_at_pauses(self):
        found = self.finals(sound((QUIET, 1), (LOUD, 1), (QUIET, 1), (LOUD, 2), (QUIET, 1)))
        self.assertEqual([u.id for u in found], [1, 2])
        self.assertAlmostEqual(found[0].start, 0.7, delta=0.07)
        self.assertAlmostEqual(found[1].start, 2.7, delta=0.07)
        self.assertAlmostEqual(found[0].duration, 0.32 + 1 + 0.64, delta=0.07)

    def test_ignores_clicks_and_short_pauses(self):
        self.assertEqual(self.finals(sound((QUIET, 1), (LOUD, 0.06), (QUIET, 1))), [])
        self.assertEqual(len(self.finals(sound((LOUD, 1), (QUIET, 0.4), (LOUD, 1)))), 1)

    def test_drafts_grow_and_come_before_the_final(self):
        found = cut(sound((LOUD, 2), (QUIET, 1)))
        lengths = [len(u.pcm) for u in found if not u.final]
        self.assertGreater(len(lengths), 3)
        self.assertEqual(lengths, sorted(lengths))
        self.assertTrue(found[-1].final)

    def test_long_speech_is_cut_without_losing_audio(self):
        pcm = sound((LOUD, 45))
        found = self.finals(pcm)
        self.assertGreaterEqual(len(found), 3)
        self.assertLessEqual(max(u.duration for u in found), 20.1)
        self.assertGreater(sum(len(u.pcm) for u in found), len(pcm) - 1024)
        for a, b in itertools.pairwise(found):
            self.assertAlmostEqual(a.start + a.duration, b.start, places=3)

    def test_missing_audio_ends_the_utterance(self):
        segmenter = Segmenter("Me", Loudness(), itertools.count(1))
        segmenter.feed(Chunk("Me", 0.0, sound((LOUD, 1))))
        found = segmenter.feed(Chunk("Me", 5.0, sound((LOUD, 1)))) + segmenter.flush()
        self.assertEqual([round(u.start, 3) for u in found if u.final], [0.0, 5.0])


class FakeEngine(Engine):
    draft_seconds = 0.3

    def __init__(self, name, delay=0.0, broken=None):
        self.name, self.delay, self.broken = name, delay, broken
        self.closed = False

    def problem(self, language=None):
        return "not installed" if self.broken == "problem" else None

    def load(self, language):
        if self.broken == "load":
            raise RuntimeError("out of memory")

    def live(self, key, pcm, language, final):
        time.sleep(self.delay)
        if self.broken == "run":
            raise RuntimeError("lost")
        return [Transcript(self.name, "en", [Segment(0, 1, f"{len(pcm)}")])]

    def close(self):
        self.closed = True


class Live(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def stream(self, name, pcm):
        path = self.dir / f"{name}.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(pcm)
        return Stream(name, file_stream(path).command, live=False)

    def run_session(self, engines, streams):
        results = []
        with LiveSession(engines, "en", streams, Loudness) as session:
            while (result := session.get(timeout=20)) is not None:
                results.append(result)
        self.assertTrue(all(e.closed for e in engines if e.broken != "problem"))
        return session, results

    def test_every_engine_gets_the_same_utterances(self):
        speech = sound((LOUD, 1), (QUIET, 1), (LOUD, 1), (QUIET, 1))
        session, results = self.run_session(
            [FakeEngine("fast"), FakeEngine("slow", 0.2)],
            [self.stream("Me", speech), self.stream("Them", speech)])
        self.assertEqual(session.labels, ["fast", "slow"])
        finals = {n: {(r.utterance, r.speaker, r.text) for r in results
                      if r.final and r.label == n} for n in session.labels}
        self.assertEqual(finals["fast"], finals["slow"])
        self.assertEqual(sorted(s for _, s, _ in finals["fast"]), ["Me", "Me", "Them", "Them"])

    def test_broken_engines_do_not_stop_the_others(self):
        session, results = self.run_session(
            [FakeEngine("ok"), FakeEngine("absent", broken="problem"),
             FakeEngine("big", broken="load"), FakeEngine("bad", broken="run")],
            [self.stream("Me", sound((LOUD, 1), (QUIET, 1)))])
        self.assertEqual(session.failed, {"absent": "not installed", "big": "out of memory"})
        finals = {r.label: r.error for r in results if r.final}
        self.assertEqual(finals, {"ok": None, "bad": "lost"})

    def test_no_working_engine_is_an_error(self):
        engine = FakeEngine("big", broken="load")
        with self.assertRaisesRegex(EngineError, "out of memory"):
            with LiveSession([engine], "en", [], Loudness):
                pass

    def test_stop_keeps_what_was_said(self):
        # Speech that never pauses, as from a live device.
        command = ["sh", "-c", "while :; do head -c 3200 /dev/zero | tr '\\0' ' '; sleep .1; done"]
        with LiveSession([FakeEngine("a")], "en", [Stream("Me", command)], Loudness) as session:
            draft = session.get(timeout=10)
            self.assertFalse(draft.final)
            session.stop()
            results = list(iter(lambda: session.get(timeout=10), None))
        self.assertEqual([r.final for r in results][-1:], [True])
        self.assertIsNone(session.capture_error)

    def test_lost_device_is_reported_after_the_results(self):
        command = ["sh", "-c", "head -c 32000 /dev/zero | tr '\\0' ' '"]
        session, results = self.run_session([FakeEngine("a")], [Stream("Me", command)])
        self.assertTrue(results[-1].final)
        self.assertIn("stopped", str(session.capture_error))

    def test_close_does_not_wait_for_a_backlog(self):
        speech = sound(*[(LOUD, 0.5), (QUIET, 1)] * 20)
        with LiveSession([FakeEngine("slow", 0.5)], "en", [self.stream("Me", speech)],
                         Loudness) as session:
            session.get(timeout=10)
            begin = time.monotonic()
        self.assertLess(time.monotonic() - begin, 3)
        self.assertEqual(threading.active_count(), 1)


class EngineLive(unittest.TestCase):
    def test_faster_whisper_chooses_between_english_and_persian(self):
        engine = FasterWhisper()
        engine._samples = lambda pcm: pcm
        engine._model = mock.Mock()
        engine._model.detect_language.return_value = ("ar", 0.6, [("ar", 0.6), ("fa", 0.3)])
        engine._model.transcribe.side_effect = lambda audio, language: (
            [types.SimpleNamespace(start=0, end=1, text=" x ")],
            types.SimpleNamespace(language=language))
        found = engine.live(1, b"", None, True)[0]
        self.assertEqual((found.language, found.text), ("fa", "x"))

    def test_whisper_cpp_retries_other_languages_as_persian(self):
        engine = WhisperCpp()
        engine.transcribe = mock.Mock(side_effect=lambda pcm, language: [
            Transcript("whisper.cpp", language or "arabic")])
        self.assertEqual(engine.live(1, b"\1\1", None, True)[0].language, "fa")
        self.assertGreaterEqual(len(engine.transcribe.call_args[0][0]), 32000)

    def test_vosk_continues_drafts_and_restarts_when_audio_was_cut(self):
        class Recognizer:
            def __init__(self, model, rate):
                self.heard = 0

            def AcceptWaveform(self, data):
                self.heard += len(data)

            def PartialResult(self):
                return json.dumps({"partial": f"draft {self.heard}"})

            def FinalResult(self):
                return json.dumps({"text": f"final {self.heard}"})

        engine = Vosk()
        engine._models = {"en": object()}
        with mock.patch.dict("sys.modules", vosk=types.SimpleNamespace(KaldiRecognizer=Recognizer)):
            texts = [engine.live(1, bytes(n), "en", f)[0].text
                     for n, f in ((8000, False), (20000, False), (24000, True))]
            self.assertEqual(texts, ["draft 8000", "draft 20000", "final 24000"])
            engine.live(2, bytes(20000), "en", False)
            self.assertEqual(engine.live(2, bytes(12000), "en", True)[0].text, "final 12000")
        self.assertEqual(engine._streams, {})


if __name__ == "__main__":
    unittest.main()
