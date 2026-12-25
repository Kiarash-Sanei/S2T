"""Engine tests with stand-ins: no models, GPU or speech packages are needed."""

import contextlib
import io
import os
import sys
import tempfile
import textwrap
import unittest
import wave
from pathlib import Path
from unittest import mock

from s2t import cli, models
from s2t.engines import ENGINES, Segment, Transcript
from s2t.session import compare, to_srt

FAKE_NUMPY = """
float32 = "float32"
class A(list):
    def astype(self, t): return self
    def __truediv__(self, n): return A(x / n for x in self)
def frombuffer(data, dtype):
    from array import array
    return A(array("h", data))
"""
FAKE_FASTER_WHISPER = """
from types import SimpleNamespace as N
class WhisperModel:
    def __init__(self, path, device, compute_type, local_files_only):
        assert local_files_only and device == "cuda"
    def transcribe(self, audio, language, multilingual, vad_filter):
        assert multilingual == (language is None) and max(audio) <= 1
        return iter([N(start=0.0, end=1.5, text=" سلام دنیا"), N(start=1.5, end=2, text=" ")]), \\
            N(language=language or "fa")
"""
FAKE_VOSK = """
import json
def SetLogLevel(n): pass
class Model:
    def __init__(self, model_path): self.path = model_path
class KaldiRecognizer:
    def __init__(self, model, rate): self.n = 0
    def SetWords(self, on): pass
    def AcceptWaveform(self, data):
        self.n += 1
        return self.n == 2
    def Result(self): return json.dumps({"text": "one two", "result": [
        {"word": "one", "start": 0.1, "end": 0.2}, {"word": "two", "start": 0.3, "end": 0.4}]})
    def FinalResult(self): return '{"text": ""}'
"""
FAKE_SERVER = """
import json, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
if "crash" in __file__: sys.exit("error: failed to load model")
args = sys.argv[1:]
assert args[args.index("--host") + 1] == "127.0.0.1"
begin = time.time()
class H(BaseHTTPRequestHandler):
    def answer(self, code, data):
        self.send_response(code); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        self.answer(200 if time.time() - begin > .3 else 404, b"{}")
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert b"verbose_json" in body and b"RIFF" in body
        lang = "persian" if b"\\r\\n\\r\\nauto\\r\\n" in body else "english"
        self.answer(200, json.dumps({"language": lang, "segments": [
            {"start": 0, "end": 1.25, "text": " hello"}]}).encode())
HTTPServer(("127.0.0.1", int(args[args.index("--port") + 1])), H).serve_forever()
"""


class WithStandIns(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        packages = self.dir / "packages"
        packages.mkdir()
        for name, code in (("numpy", FAKE_NUMPY), ("faster_whisper", FAKE_FASTER_WHISPER),
                           ("vosk", FAKE_VOSK)):
            (packages / f"{name}.py").write_text(textwrap.dedent(code))
        for model in models.ALL:
            path = self.dir / "models" / model.folder
            path.mkdir(parents=True)
            for file in model.files:
                (path / file).touch()
        self.server = self.make_server("server")
        self.audio = self.dir / "talk.wav"
        with wave.open(str(self.audio), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(bytes(64000))

        for patch in (
            mock.patch.object(sys, "path", [str(packages), *sys.path]),
            mock.patch.dict(sys.modules),
            # A dead proxy proves that requests to the local server bypass it.
            mock.patch.dict(os.environ, S2T_MODELS=str(self.dir / "models"),
                            S2T_WHISPER_SERVER=str(self.server),
                            http_proxy="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        for name in ("numpy", "faster_whisper", "vosk"):
            sys.modules.pop(name, None)

    def make_server(self, name):
        path = self.dir / name
        path.write_text(f"#!{sys.executable}\n{FAKE_SERVER}")
        path.chmod(0o755)
        return path

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_all_engines_in_auto_mode(self):
        outcomes = list(compare([e() for e in ENGINES.values()], bytes(64000), None))
        self.assertEqual([o.error for o in outcomes], [None] * 3)
        found = [(t.label, t.language, t.text) for o in outcomes for t in o.transcripts]
        self.assertEqual(found, [
            ("faster-whisper", "fa", "سلام دنیا"), ("whisper.cpp", "fa", "hello"),
            ("vosk-en", "en", "one two"), ("vosk-fa", "fa", "one two")])
        self.assertEqual(outcomes[2].transcripts[0].segments, [Segment(0.1, 0.4, "one two")])

    def test_one_failure_does_not_stop_the_others(self):
        os.environ["S2T_WHISPER_SERVER"] = str(self.make_server("crash"))
        outcomes = list(compare([e() for e in ENGINES.values()], bytes(64000), "en"))
        self.assertIn("failed to load model", outcomes[1].error)
        self.assertEqual([bool(o.error) for o in outcomes], [False, True, False])

    def test_server_is_stopped(self):
        engine = ENGINES["whisper.cpp"]()
        engine.load("en")
        process = engine._process
        engine.close()
        self.assertIsNotNone(process.poll())

    def test_file_command_saves_each_result(self):
        out = self.dir / "out" / "talk.srt"
        code, text, _ = self.run_cli("file", self.audio, "--lang", "fa", "--out", out)
        self.assertEqual(code, 0)
        self.assertIn("سلام دنیا", text)
        self.assertEqual({p.name for p in out.parent.iterdir()}, {
            "talk.faster-whisper.srt", "talk.whisper.cpp.srt", "talk.vosk-fa.srt"})
        code, _, err = self.run_cli("file", self.audio, "--lang", "fa", "--out", out)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_missing_models_are_reported(self):
        os.environ["S2T_MODELS"] = str(self.dir / "nothing")
        code, _, err = self.run_cli("file", self.audio)
        self.assertEqual(code, 1)
        self.assertEqual(err.count("download_models.sh"), 3)


class Srt(unittest.TestCase):
    def test_srt(self):
        self.assertEqual(to_srt([Segment(3661.0015, 3662.9999, "hi")]),
                         "1\n01:01:01,002 --> 01:01:03,000\nhi\n")
        self.assertEqual(Transcript("x", "en").text, "")


if __name__ == "__main__":
    unittest.main()
