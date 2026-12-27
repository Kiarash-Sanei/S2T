"""Runs scripts/setup.sh with tiny fake models from a local server.

The commands that would install something are replaced by stand-ins
that only write down how they were called.
"""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from s2t.models import MODEL as MODEL_PARTS

SCRIPT = Path(__file__).parent.parent / "scripts/setup.sh"
MODEL = os.urandom(50_000)
VOICE = b"{}\r\n"

RECORD = 'echo "$(basename "$0") $*" >> "$CALLS"\n'
COMMANDS = {
    "sudo": "",
    "dpkg-query": '[[ " $MISSING " == *" ${@: -1} "* ]] || echo "install ok installed"',
    "python3": 'if [[ $2 == venv ]]; then mkdir -p "$3/bin"; '
               'for x in python s2t; do cp "$0" "$3/bin/$x"; done; fi',
}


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


class Setup(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.models = Path(folder.name) / "my models"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests = []
        self.server.files = {"/model": MODEL, "/voice": VOICE}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

        url = f"http://127.0.0.1:{self.server.server_port}"
        table = "\n".join(
            f"{path}|{len(data)}|{hashlib.sha256(data).hexdigest()}|{url}{name}"
            for path, data, name in (("asr/voice.gz", VOICE, "/voice"),
                                     ("asr/model.gz", MODEL, "/model")))
        text, count = re.subn(r'FILES="\n.*?\n"', f'FILES="\n{table}\n"',
                              SCRIPT.read_text(), flags=re.S)
        self.assertEqual(count, 1)
        root = Path(folder.name) / "my 100% R&D project"
        (root / "scripts").mkdir(parents=True)
        shutil.copytree(SCRIPT.parent.parent / "data", root / "data")
        self.root = root
        self.script = root / "scripts/setup.sh"
        self.script.write_text(text)
        self.log = Path(folder.name) / "log"
        self.log.touch()
        self.bin = Path(folder.name) / "bin"
        self.bin.mkdir()
        for name, body in COMMANDS.items():
            (self.bin / name).write_text(f"#!/bin/bash\n{RECORD}{body}\n")
            (self.bin / name).chmod(0o755)

    def run_script(self, *args, **extra):
        env = {**os.environ, "S2T_MODELS": str(self.models), "no_proxy": "127.0.0.1",
               "PATH": f"{self.bin}:{os.environ['PATH']}", "CALLS": str(self.log),
               "XDG_DATA_HOME": str(self.root.parent / "share"), "MISSING": "",
               **extra}
        return subprocess.run(["bash", str(self.script), *args], env=env, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=50)

    def test_downloads_everything_once(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.models / "asr/model.gz").read_bytes(), MODEL)
        self.assertEqual({p.name for p in (self.models / "asr").iterdir()},
                         {"model.gz", "voice.gz"})
        self.server.requests.clear()
        self.assertIn("nothing to download", self.run_script("--yes").stdout)
        self.assertEqual(self.server.requests, [])

    def test_continues_an_interrupted_download(self):
        (self.models / "asr").mkdir(parents=True)
        (self.models / "asr/model.gz.part").write_bytes(MODEL[:20_000])
        self.assertEqual(self.run_script("--yes").returncode, 0)
        self.assertIn(("/model", 20_000), self.server.requests)
        self.assertEqual((self.models / "asr/model.gz").read_bytes(), MODEL)

    def test_damaged_file_is_removed(self):
        self.server.files["/model"] = b"x" * len(MODEL)
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("damaged", result.stderr)
        self.assertEqual([p.name for p in (self.models / "asr").iterdir()], ["voice.gz"])

    def test_does_nothing_unasked(self):
        self.assertEqual(self.run_script(MISSING="ffmpeg").returncode, 1)
        self.assertEqual(self.run_script("nonsense").returncode, 1)
        self.assertEqual(self.server.requests, [])
        self.assertNotRegex(self.log.read_text(), "sudo|-m venv")

    def test_programs_without_models(self):
        result = self.run_script("--yes", "--no-models", MISSING="ffmpeg curl")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.requests, [])
        log = self.log.read_text()
        self.assertIn("apt-get -o APT::Status-Fd=1 install -y curl ffmpeg\n", log)
        self.assertIn(f"--editable {self.root}\n", log)
        self.log.write_text("")
        self.assertEqual(self.run_script("--yes", "--no-models").returncode, 0)
        self.assertNotRegex(self.log.read_text(), "sudo|-m venv")

    def test_leaves_the_app_menu_alone(self):
        self.assertEqual(self.run_script("--yes", "--no-models").returncode, 0)
        self.assertFalse((self.root.parent / "share").exists())

    def test_the_real_list_matches_what_the_app_looks_for(self):
        listed = re.findall(r"^(\S+?)\|\d+\|[0-9a-f]{64}\|", SCRIPT.read_text(), re.M)
        self.assertEqual(listed, [f"{MODEL_PARTS.folder}/{f}" for f in MODEL_PARTS.files])


if __name__ == "__main__":
    unittest.main()
