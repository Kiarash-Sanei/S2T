"""Runs scripts/install-app.sh on a copy of the project in a temporary folder."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
PYTHON = '#!/bin/bash\necho "$PYTHONPATH|$*" >> "$CALLS"\n'


class InstallApp(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "my 100% R&D project"
        self.share = Path(folder.name) / "share"
        self.calls = Path(folder.name) / "calls"
        shutil.copytree(ROOT / "data", self.root / "data")
        (self.root / "scripts").mkdir()
        for name in ("install-app.sh", "open-app.sh"):
            shutil.copy(ROOT / "scripts" / name, self.root / "scripts")
        self.bin = Path(folder.name) / "bin"
        self.program(self.bin / "python3", PYTHON)
        for name in ("sudo", "curl", "git", "pip"):  # must not be used
            self.program(self.bin / name, f'#!/bin/bash\necho "used {name}" >> "$CALLS"\n')

    def program(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def run_script(self, *args, name="install-app.sh"):
        env = {**os.environ, "XDG_DATA_HOME": str(self.share), "CALLS": str(self.calls),
               "PATH": f"{self.bin}:{os.environ['PATH']}", "PYTHONPATH": ""}
        return subprocess.run([str(self.root / "scripts" / name), *args], env=env,
                              text=True, capture_output=True, timeout=30)

    def installed(self):
        return sorted(p.name for p in self.share.rglob("local.s2t.App.*"))

    def test_installs_and_removes_without_setup(self):
        result = self.run_script("--no-open")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), ["local.s2t.App.desktop", "local.s2t.App.svg"])
        entry = (self.share / "applications/local.s2t.App.desktop").read_text()
        path = str(self.root).replace("%", "%%")
        self.assertIn(f'Exec="{path}/scripts/open-app.sh"\n', entry)
        self.assertEqual(self.calls.read_text(), f"{self.root}|-c import s2t.app\n")
        self.assertEqual(self.run_script("--remove").returncode, 0)
        self.assertEqual(self.installed(), [])

    def test_opens_with_the_python_of_the_setup_if_it_is_there(self):
        self.assertEqual(self.run_script(name="open-app.sh").returncode, 0)
        self.assertEqual(self.calls.read_text(), f"{self.root}|-m s2t app\n")
        self.program(self.root / ".venv/bin/python", '#!/bin/bash\necho venv > "$CALLS"\n')
        self.assertEqual(self.run_script(name="open-app.sh").returncode, 0)
        self.assertEqual(self.calls.read_text(), "venv\n")

    def test_a_broken_app_is_not_installed(self):
        self.program(self.bin / "python3", "#!/bin/bash\nexit 1\n")
        result = self.run_script("--no-open")
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot start", result.stderr)
        self.assertEqual(self.installed(), [])


if __name__ == "__main__":
    unittest.main()
