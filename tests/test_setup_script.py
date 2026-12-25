"""Runs scripts/setup.sh with tiny fake models from a local server.

The commands that would install or build something are replaced by stand-ins
that only write down how they were called.
"""

import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts/setup.sh"
MODEL = os.urandom(50_000)
CONFIG = b"{}\r\n"


def fake_zip():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        out.writestr("voice/am/final.mdl", "x" * 1000)
    return data.getvalue()


RECORD = 'echo "$(basename "$0") $*" >> "$CALLS"\n'
COMMANDS = {
    "sudo": "",
    "dpkg-query": '[[ " $MISSING " == *" ${@: -1} "* ]] || echo "install ok installed"',
    "python3": 'if [[ $2 == venv ]]; then mkdir -p "$3/bin"; '
               'for x in python s2t; do cp "$0" "$3/bin/$x"; done; fi',
    "cmake": 'if [[ $1 == --build ]]; then mkdir -p "$2/bin"; '
             'cp "$0" "$2/bin/whisper-server"; fi',
    "git": """case "$1 $3" in
        hash-object*) exec /usr/bin/git "$@" ;;
        clone*) mkdir -p "${@: -1}" ;;
        *rev-parse) echo "$COMMIT" ;;
    esac""",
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
        root = Path(folder.name) / "my 100% R&D project"
        (root / "scripts").mkdir(parents=True)
        shutil.copytree(SCRIPT.parent.parent / "data", root / "data")
        self.root = root
        self.script = root / "scripts/setup.sh"
        self.script.write_text(text)
        self.commit = re.search(r"WHISPER_CPP_COMMIT=(\w{40})\n", text)[1]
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
               "XDG_DATA_HOME": str(self.root.parent / "share"), "MISSING": "", "COMMIT": self.commit, **extra}
        return subprocess.run(["bash", str(self.script), *args], env=env, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=50)

    def test_downloads_everything_once(self):
        result = self.run_script("--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.models / "fw/model.bin").read_bytes(), MODEL)
        self.assertTrue((self.models / "voice/am/final.mdl").is_file())
        self.assertEqual(sorted(p.name for p in self.models.iterdir()), ["fw", "voice"])
        self.server.requests.clear()
        self.assertIn("nothing to download", self.run_script("--yes").stdout)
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

    def test_does_nothing_unasked(self):
        self.assertEqual(self.run_script(MISSING="glslc").returncode, 1)
        self.assertEqual(self.run_script("nonsense").returncode, 1)
        self.assertEqual(self.server.requests, [])
        self.assertNotRegex(self.log.read_text(), "sudo|-m venv|clone|cmake -S")

    def test_programs_without_models(self):
        result = self.run_script("--yes", "--no-models", MISSING="glslc cmake")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.requests, [])
        log = self.log.read_text()
        self.assertIn("apt-get -o APT::Status-Fd=1 install -y cmake glslc\n", log)
        self.assertIn(f"--editable {self.root}[live,faster-whisper,vosk]\n", log)
        self.assertIn("-DGGML_VULKAN=ON", log)
        self.assertTrue((self.root / "vendor/whisper.cpp/build/bin/whisper-server").is_file())
        self.log.write_text("")
        self.assertEqual(self.run_script("--yes", "--no-models").returncode, 0)
        self.assertNotRegex(self.log.read_text(), "sudo|-m venv|clone|cmake -S")

    def test_app_menu_entry(self):
        self.assertEqual(self.run_script("--yes", "--no-models").returncode, 0)
        share = self.root.parent / "share"
        entry = share / "applications/local.s2t.App.desktop"
        self.assertTrue((share / "icons/hicolor/scalable/apps/local.s2t.App.svg").is_file())
        path = str(self.root).replace("%", "%%")
        self.assertIn(f'Exec="{path}/.venv/bin/s2t" app\n', entry.read_text())
        if shutil.which("desktop-file-validate"):
            check = subprocess.run(["desktop-file-validate", str(entry)],
                                   capture_output=True, text=True)
            self.assertEqual((check.returncode, check.stdout), (0, ""))

    def test_only_what_a_part_needs(self):
        self.assertEqual(self.run_script("--yes", "vosk-en", MISSING="glslc").returncode, 0)
        log = self.log.read_text()
        self.assertIn("[live,vosk]\n", log)
        self.assertNotRegex(log, "sudo|clone|cmake")

    def test_unexpected_source_is_refused(self):
        result = self.run_script("--yes", "--no-models", "whisper.cpp", COMMIT="0" * 40)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("cmake -S", self.log.read_text())


if __name__ == "__main__":
    unittest.main()
