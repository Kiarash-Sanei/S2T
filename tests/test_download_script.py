"""Runs scripts/download_models.sh against a local server with tiny fake models."""

import hashlib
import io
import os
import re
import subprocess
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts/download_models.sh"
MODEL = os.urandom(50_000)
CONFIG = b"{}\r\n"


def fake_zip():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        out.writestr("voice/am/final.mdl", "x" * 1000)
    return data.getvalue()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = self.server.files[self.path]
        begin = int(re.findall(r"\d+", self.headers.get("Range", "0"))[0])
        self.server.requests.append((self.path, begin))
        self.send_response(206 if begin else 200)
        if begin:
            self.send_header("Content-Range", f"bytes {begin}-{len(data) - 1}/{len(data)}")
        self.send_header("Content-Length", str(len(data) - begin))
        self.end_headers()
        self.wfile.write(data[begin:])

    def log_message(self, *args):
        pass


class Download(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.models = Path(folder.name) / "my models"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests = []
        archive = fake_zip()
        self.server.files = {"/model": MODEL, "/config": CONFIG, "/voice.zip": archive}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        url = f"http://127.0.0.1:{self.server.server_port}"
        blob = hashlib.sha1(b"blob %d\0" % len(CONFIG) + CONFIG).hexdigest()
        table = "\n".join((
            f"faster-whisper|fw/config.json|{len(CONFIG)}|git:{blob}|{url}/config",
            f"faster-whisper|fw/model.bin|{len(MODEL)}|"
            f"sha256:{hashlib.sha256(MODEL).hexdigest()}|{url}/model",
            f"vosk-en|voice.zip|{len(archive)}|md5:{hashlib.md5(archive).hexdigest()}|"
            f"{url}/voice.zip"))
        text, count = re.subn(r'FILES="\n.*?\n"', f'FILES="\n{table}\n"',
                              SCRIPT.read_text(), flags=re.S)
        self.assertEqual(count, 1)
        self.script = Path(folder.name) / "download.sh"
        self.script.write_text(text)

    def run_script(self, *args):
        env = {**os.environ, "S2T_MODELS": str(self.models), "no_proxy": "127.0.0.1"}
        return subprocess.run(["bash", str(self.script), *args], env=env, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=50)

    def test_downloads_everything_once(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.models / "fw/model.bin").read_bytes(), MODEL)
        self.assertTrue((self.models / "voice/am/final.mdl").is_file())
        self.assertEqual(sorted(p.name for p in self.models.iterdir()), ["fw", "voice"])
        self.server.requests.clear()
        self.assertIn("Nothing to download", self.run_script("--yes").stdout)
        self.assertEqual(self.server.requests, [])

    def test_continues_an_interrupted_download(self):
        (self.models / "fw").mkdir(parents=True)
        (self.models / "fw/model.bin.part").write_bytes(MODEL[:20_000])
        self.assertEqual(self.run_script("--yes", "faster-whisper").returncode, 0)
        self.assertIn(("/model", 20_000), self.server.requests)
        self.assertEqual((self.models / "fw/model.bin").read_bytes(), MODEL)
        self.assertFalse((self.models / "voice").exists())

    def test_damaged_file_is_removed(self):
        self.server.files["/model"] = b"x" * len(MODEL)
        result = self.run_script("--yes", "faster-whisper")
        self.assertEqual(result.returncode, 1)
        self.assertIn("damaged", result.stderr)
        self.assertEqual([p.name for p in (self.models / "fw").iterdir()], ["config.json"])

    def test_never_downloads_unasked(self):
        self.assertEqual(self.run_script().returncode, 1)
        self.assertEqual(self.run_script("nonsense").returncode, 1)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
