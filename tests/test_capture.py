import math
import tempfile
import unittest
import wave
from array import array
from pathlib import Path

from s2t.capture import (
    RATE, SILENCE_DB, Capture, CaptureError, Stream, file_stream, level_db, parse_devices,
)


def node(media_class, name):
    return {"info": {"props": {"media.class": media_class, "node.name": name}}}


class Devices(unittest.TestCase):
    def test_kinds_and_defaults(self):
        found = parse_devices([
            node("Audio/Sink", "out"), node("Audio/Source", "in"),
            node("Audio/Source", "in2"), node("Video/Source", "cam"), {"info": None},
            {"props": {"metadata.name": "default"}, "metadata": [
                {"key": "default.audio.sink", "value": {"name": "out"}},
                {"key": "default.audio.source", "value": {"name": "in2"}},
                {"key": "default.configured.audio.source", "value": {"name": "in"}},
            ]},
        ])
        self.assertEqual([(d.name, d.kind, d.is_default) for d in found],
                         [("out", "system", True), ("in", "mic", False), ("in2", "mic", True)])


class Levels(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(level_db(b""), SILENCE_DB)
        self.assertEqual(level_db(bytes(200)), SILENCE_DB)
        self.assertAlmostEqual(level_db(array("h", [16384] * 100).tobytes()), -6.02, places=2)


class Streams(unittest.TestCase):
    def test_file_is_resampled_to_16k_mono(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a: tone.wav"
            with wave.open(str(path), "wb") as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(44100)
                tone = (int(8000 * math.sin(i / 20)) for i in range(44100 * 2))
                out.writeframes(array("h", (s for v in tone for s in (v, v))).tobytes())
            with Capture([file_stream(path)]) as capture:
                chunks = list(capture.chunks())
        self.assertAlmostEqual(sum(c.duration for c in chunks), 2.0, delta=0.01)
        self.assertEqual(chunks[0].start, 0)
        self.assertAlmostEqual(chunks[5].start, 0.5)
        self.assertEqual(RATE, 16000)

    def test_bad_file_reports_error(self):
        with tempfile.NamedTemporaryFile(suffix=".mp3") as bad:
            bad.write(b"not audio" * 50)
            bad.flush()
            with Capture([file_stream(bad.name)]) as capture:
                with self.assertRaises(CaptureError):
                    list(capture.chunks())

    def test_live_timeline_resyncs_after_a_dropout(self):
        half = "head -c 6400 /dev/zero"
        with Capture([Stream("Me", ["sh", "-c", f"{half}; sleep 1; {half}"])]) as capture:
            source = capture.chunks()
            chunks = [next(source) for _ in range(4)]
        self.assertAlmostEqual(chunks[1].start - chunks[0].start, 0.1, delta=0.01)
        self.assertGreater(chunks[2].start - chunks[1].start, 0.7)

    def test_live_stream_ending_is_an_error(self):
        with Capture([Stream("Me", ["true"])]) as capture:
            with self.assertRaises(CaptureError):
                list(capture.chunks())


if __name__ == "__main__":
    unittest.main()
