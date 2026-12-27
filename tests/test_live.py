"""Live pipeline tests with a stand-in engine and a loudness-based detector."""

import itertools
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

from s2t.capture import RATE, Chunk, Stream, file_stream
from s2t.engine import Engine, EngineError, Segment, Transcript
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
    name = "fake"
    draft_seconds = 0.3

    def __init__(self, delay=0.0, broken=None):
        self.delay, self.broken = delay, broken
        self.closed = False

    def problem(self):
        return "not installed" if self.broken == "problem" else None

    def load(self):
        if self.broken == "load":
            raise RuntimeError("out of memory")

    def transcribe(self, pcm, language):
        time.sleep(self.delay)
        if self.broken == "run":
            raise RuntimeError("lost")
        return Transcript("en", [Segment(0, 1, f"{len(pcm)}")])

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

    def run_session(self, engine, streams):
        results = []
        with LiveSession(engine, "en", streams, Loudness) as session:
            while (result := session.get(timeout=20)) is not None:
                results.append(result)
        self.assertTrue(engine.closed)
        return session, results

    def test_both_speakers_are_transcribed(self):
        speech = sound((LOUD, 1), (QUIET, 1), (LOUD, 1), (QUIET, 1))
        session, results = self.run_session(
            FakeEngine(), [self.stream("Me", speech), self.stream("Them", speech)])
        finals = [r for r in results if r.final]
        self.assertEqual(sorted(r.speaker for r in finals), ["Me", "Me", "Them", "Them"])
        self.assertEqual({r.label for r in results}, set(session.labels))
        self.assertTrue(all(r.text and r.language == "en" for r in finals))

    def test_failure_on_one_utterance_is_reported(self):
        _, results = self.run_session(
            FakeEngine(broken="run"), [self.stream("Me", sound((LOUD, 1), (QUIET, 1)))])
        self.assertEqual([(r.final, r.error) for r in results], [(True, "lost")])

    def test_no_working_engine_is_an_error(self):
        for broken, message in (("load", "out of memory"), ("problem", "not installed")):
            with self.assertRaisesRegex(EngineError, message):
                with LiveSession(FakeEngine(broken=broken), "en", [], Loudness):
                    pass
        self.assertEqual(threading.active_count(), 1)

    def test_stop_keeps_what_was_said(self):
        # Speech that never pauses, as from a live device.
        command = ["sh", "-c", "while :; do head -c 3200 /dev/zero | tr '\\0' ' '; sleep .1; done"]
        with LiveSession(FakeEngine(), "en", [Stream("Me", command)], Loudness) as session:
            draft = session.get(timeout=10)
            self.assertFalse(draft.final)
            session.stop()
            results = list(iter(lambda: session.get(timeout=10), None))
        self.assertEqual([r.final for r in results][-1:], [True])
        self.assertIsNone(session.capture_error)

    def test_lost_device_is_reported_after_the_results(self):
        command = ["sh", "-c", "head -c 32000 /dev/zero | tr '\\0' ' '"]
        session, results = self.run_session(FakeEngine(), [Stream("Me", command)])
        self.assertTrue(results[-1].final)
        self.assertIn("stopped", str(session.capture_error))

    def test_close_does_not_wait_for_a_backlog(self):
        speech = sound(*[(LOUD, 0.5), (QUIET, 1)] * 20)
        with LiveSession(FakeEngine(0.5), "en", [self.stream("Me", speech)], Loudness) as session:
            session.get(timeout=10)
            begin = time.monotonic()
        self.assertLess(time.monotonic() - begin, 3)
        self.assertEqual(threading.active_count(), 1)


if __name__ == "__main__":
    unittest.main()
