"""Engine tests with a stand-in for TinyASR: no model or speech package is needed."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from s2t import cli
from s2t.engine import Engine, Segment, louder, sentences
from s2t.models import MODEL
from s2t.subtitles import to_srt

# Hears one Persian and one English word for each second of audio, but nothing at all
# in audio that starts with the sample 7.
FAKE_TINYASR = """
import wave
from types import SimpleNamespace as N
class Model:
    def __init__(self, model, *, vad, offline, threads):
        assert offline and model.is_file() and vad.is_file()
    def transcribe(self, path, *, language):
        with wave.open(path) as file:
            assert file.getparams()[:3] == (1, 2, 16000)
            pcm = file.readframes(file.getnframes())
        words = [N(text=t, start=i + .1, end=i + .5, join=False)
                 for i in range(len(pcm) // 32000) for t in ("سلام",)]
        if pcm[:2] == b"\\7\\0": words = []
        pieces = (N(language=language or "fa", words=tuple(words)),
                  N(language="en", words=(N(text="hi.", start=9.0, end=9.5, join=False),) if words else ()))
        return N(pieces=pieces, words=tuple(w for p in pieces for w in p.words))
"""


def word(text, start, end, join=False):
    return SimpleNamespace(text=text, start=start, end=end, join=join)


class WithStandIn(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        (self.dir / "packages").mkdir()
        (self.dir / "packages/tinyasr.py").write_text(FAKE_TINYASR)
        for file in MODEL.files:
            path = self.dir / "models" / MODEL.folder / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.audio = self.dir / "talk.wav"
        with wave.open(str(self.audio), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(bytes(64000))
        for patch in (
            mock.patch.object(sys, "path", [str(self.dir / "packages"), *sys.path]),
            mock.patch.dict(sys.modules),
            mock.patch.dict(os.environ, S2T_MODELS=str(self.dir / "models")),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        sys.modules.pop("tinyasr", None)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def transcribe(self, pcm, language=None):
        engine = Engine()
        self.assertIsNone(engine.problem())
        engine.load()
        files = len(os.listdir("/proc/self/fd"))
        found = engine.transcribe(pcm, language)
        self.assertEqual(len(os.listdir("/proc/self/fd")), files)
        engine.close()
        engine.close()
        return found

    def test_transcribes_with_the_language_of_most_words(self):
        found = self.transcribe(bytes(64000))
        self.assertEqual((found.language, found.text), ("fa", "سلام سلام hi."))
        self.assertEqual(found.segments[0], Segment(0.1, 1.5, "سلام سلام"))
        self.assertEqual(self.transcribe(bytes(32000), "en").language, "en")

    def test_tries_again_without_the_start_when_nothing_was_heard(self):
        found = self.transcribe(b"\7\0" + b"\0\x40" * 47999)
        self.assertEqual(found.text, "سلام سلام hi.")
        self.assertAlmostEqual(found.segments[0].start, 1.1)  # times stay right
        silent = self.transcribe(b"\7\0" + b"\0\x40" * 100)
        self.assertEqual((silent.language, silent.segments), ("auto", []))

    def test_file_command_saves_the_result(self):
        out = self.dir / "out" / "talk.srt"
        code, text, _ = self.run_cli("file", self.audio, "--lang", "fa", "--out", out)
        self.assertEqual(code, 0)
        self.assertIn("Persian", text)
        self.assertIn("سلام سلام\nhi.\n", text)
        self.assertEqual([p.name for p in out.parent.iterdir()], ["talk.srt"])
        self.assertIn("-->", out.read_text(encoding="utf-8"))
        code, _, err = self.run_cli("file", self.audio, "--out", out)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_missing_parts_are_reported(self):
        self.assertIn("ready", self.run_cli("models")[1])
        os.environ["S2T_MODELS"] = str(self.dir / "nothing")
        code, _, err = self.run_cli("file", self.audio)
        self.assertEqual(code, 1)
        self.assertIn("setup.sh", err)
        self.assertIn("missing (32 MB download)", self.run_cli("models")[1])

    def test_failure_is_an_error_message(self):
        (self.dir / "packages/tinyasr.py").write_text("raise RuntimeError('bad file')")
        code, _, err = self.run_cli("file", self.audio)
        self.assertEqual(code, 1)
        self.assertIn("bad file", err)


class Parts(unittest.TestCase):
    def test_only_quiet_audio_is_made_louder(self):
        quiet = array("h", [0, 200, -400]).tobytes()
        self.assertEqual(array("h", louder(quiet)).tolist(), [0, 8000, -16000])
        self.assertEqual(array("h", louder(array("h", [1, -2]).tobytes())).tolist(), [100, -200])
        for same in (b"", bytes(8), array("h", [-32768, 5]).tobytes()):
            self.assertEqual(louder(same), same)

    def test_sentences(self):
        self.assertEqual(sentences([]), [])
        found = sentences([
            word("Is", 0, .2), word("it", .3, .4), word("?", .4, .4, join=True),
            word("Yes", .5, .7), word("later", 3, 3.4)], offset=1)
        self.assertEqual(found, [Segment(1, 1.4, "Is it?"), Segment(1.5, 1.7, "Yes"),
                                 Segment(4, 4.4, "later")])
        long = sentences([word("word", i / 2, i / 2 + .4) for i in range(60)])
        self.assertTrue(all(s.end - s.start <= 7.5 and len(s.text) <= 84 for s in long))
        self.assertEqual(" ".join(s.text for s in long), " ".join(["word"] * 60))

    def test_srt(self):
        self.assertEqual(to_srt([Segment(3661.0015, 3662.9999, "hi")]),
                         "1\n01:01:01,002 --> 01:01:03,000\nhi\n")


if __name__ == "__main__":
    unittest.main()
