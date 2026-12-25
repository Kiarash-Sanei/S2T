"""Drives the real desktop app on an invisible display, with stand-in engines."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
except (ImportError, ValueError):
    gi = None

from s2t.capture import CaptureError, Stream
from s2t.engines import Engine, Segment, Transcript

SHOTS = os.environ.get("S2T_SCREENSHOTS")  # a folder, to look at the result
ENGLISH = "This is a longer test sentence that keeps growing while the person is talking."
PERSIAN = "می‌خواهم ببینم که این جملهٔ فارسی در برنامه درست نمایش داده می‌شود."
# One second of speech and one of silence, twice.
SPEECH = "for i in 1 2; do head -c 38400 /dev/zero | tr '\\0' ' '; head -c 32000 /dev/zero; done"
ENDLESS = "while :; do head -c 3200 /dev/zero | tr '\\0' ' '; sleep .1; done"


class Loudness:
    def __call__(self, window):
        return 0.9 if window[-1] else 0.0

    def reset(self):
        pass


class FakeEngine(Engine):
    draft_seconds = 0.3
    text = ENGLISH
    broken = False
    running = 0

    def problem(self, language=None):
        return "not installed" if self.broken else None

    def load(self, language):
        FakeEngine.running += 1
        self.loaded = True

    def live(self, key, pcm, language, final):
        text = self.text if final else self.text[: len(pcm) // 1500]
        return [Transcript(self.name, "en", [Segment(0, 1, text)])]

    def close(self):
        if getattr(self, "loaded", False):
            FakeEngine.running -= 1
            self.loaded = False


class First(FakeEngine):
    name = "first"


class Second(FakeEngine):
    name = "second"
    text = PERSIAN


class Broken(FakeEngine):
    name = "broken"
    broken = True


@unittest.skipUnless(gi and shutil.which("Xvfb"), "needs GTK and Xvfb")
class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        read, write = os.pipe()
        cls.display = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write), "-screen", "0", "1300x900x24"],
            pass_fds=[write], stderr=subprocess.DEVNULL)
        os.close(write)
        with os.fdopen(read) as pipe:
            number = pipe.readline().strip()
        # Set before GTK starts, so that nothing appears on the real desktop.
        os.environ.pop("WAYLAND_DISPLAY", None)
        os.environ.update(DISPLAY=f":{number}", GDK_BACKEND="x11", GSK_RENDERER="cairo",
                          GSETTINGS_BACKEND="memory", GTK_A11Y="none",
                          DBUS_SESSION_BUS_ADDRESS="disabled:", ADW_DISABLE_PORTAL="1")
        from gi.repository import Gio, GLib

        from s2t import app

        cls.module, cls.context = app, GLib.MainContext.default()
        cls.app = app.App()
        cls.app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register()

    @classmethod
    def tearDownClass(cls):
        cls.display.terminate()
        cls.display.wait()

    def setUp(self):
        warnings.filterwarnings("ignore", category=DeprecationWarning, module="gi")
        for target, name, value in (
            (self.module, "ENGINES", {e.name: e for e in (First, Second, Broken)}),
            (sys.modules["s2t.live"], "silero", Loudness),
            (sys.modules["s2t.live"], "detector_problem", lambda: None),
            (self.app, "quit", mock.Mock()),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, XDG_DATA_HOME=folder.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.window = self.module.Window(self.app)
        self.window.present()
        self.addCleanup(self.window.destroy)
        self.settle()

    def settle(self, seconds=0.2):
        self.wait(lambda: False, seconds, fail=False)

    def wait(self, condition, seconds=10, fail=True):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            # Not "while pending": an animation always has more to do.
            if not self.context.iteration(False):
                time.sleep(0.005)
            if condition():
                return
        if fail:
            self.fail("timed out")

    def shot(self, name):
        if SHOTS:
            self.settle(0.6)
            subprocess.run(["import", "-window", "root", f"{SHOTS}/{name}.png"], check=True)

    def begin(self, *scripts):
        streams = [Stream(speaker, ["bash", "-c", script], live=script == ENDLESS)
                   for speaker, script in zip(("Me", "Them"), scripts)]
        self.window.start(lambda: streams, "both")

    def finished_session(self, *scripts):
        self.begin(*scripts)
        self.wait(lambda: self.window.state == "idle" and self.window.document)

    def text(self):
        buffer = self.window.transcript.get_buffer()
        text = buffer.get_text(*buffer.get_bounds(), False)
        return text.replace("\u2068", "").replace("\u2069", "")

    def test_compare_pick_edit_and_save(self):
        self.shot("1-ready")
        self.finished_session(SPEECH, SPEECH)
        window = self.window
        self.assertEqual(len(window.views), 4)
        self.assertEqual(FakeEngine.running, 0)
        self.assertEqual(self.text().count(ENGLISH), 4)
        self.assertIn(f"Them: {ENGLISH}", self.text())
        self.shot("2-finished")

        view = window.views[window.document.rows[0].id]
        view.cells["second"].emit("clicked")
        self.assertEqual(self.text().count(PERSIAN), 1)
        self.assertTrue(view.cells["second"].has_css_class("chosen"))
        self.assertFalse(view.cells["first"].has_css_class("chosen"))

        view = window.views[window.document.rows[1].id]
        view.edit_button.emit("clicked")
        view.editor.get_buffer().set_text("Corrected by hand")
        self.assertIs(self.window.get_focus(), view.editor)
        self.shot("3-editing")
        view.close_editor(keep=True)
        self.assertIn("Corrected by hand", self.text())

        window._columns["second"][1].emit("clicked")
        self.assertEqual(self.text().count(PERSIAN), 3)
        self.assertIn("Corrected by hand", self.text())
        self.shot("4-use-for-all")

        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(window.document.unsaved)
            window.save(Path(folder) / "a.srt")
            window.save(Path(folder) / "a.txt")
            self.assertFalse(window.document.unsaved)
            self.assertIn("-->", (Path(folder) / "a.srt").read_text(encoding="utf-8"))
            self.assertEqual((Path(folder) / "a.txt").read_text(encoding="utf-8"), self.text())
            window.save(Path(folder) / "missing" / "a.txt")
        self.settle()

    def test_live_drafts_and_stop(self):
        self.begin(ENDLESS)
        self.wait(lambda: self.window.views)
        self.assertEqual(self.window.state, "listening")
        self.assertEqual(self.text(), "")
        self.assertGreater(self.window._levels["Me"].get_value(), 0.1)
        self.shot("5-live")
        self.window.main_button.emit("clicked")
        self.assertEqual(self.window.state, "finishing")
        self.wait(lambda: self.window.state == "idle")
        self.assertEqual(self.text(), f"{ENGLISH}\n")

    def test_history_brings_a_session_back(self):
        self.finished_session(SPEECH, SPEECH)
        window = self.window
        view = window.views[window.document.rows[0].id]
        view.cells["second"].emit("clicked")
        view.edit_button.emit("clicked")
        view.editor.get_buffer().set_text("A <b>corrected</b> & saved sentence")
        view.close_editor(keep=True)
        text, first = self.text(), window.recorder.id
        self.assertFalse(window._is_at_risk())

        self.finished_session(SPEECH)
        self.assertNotEqual(self.text(), text)
        window.show_history()
        self.shot("7-history")
        self.assertEqual(len(window.history_rows), 2)
        window.history_rows[first][0].emit("activated")
        self.assertEqual(self.text(), text)
        self.assertEqual(len(window.views), 4)

        # Changes to an old transcript are saved too.
        window._columns["second"][1].emit("clicked")
        self.assertEqual(window.history.load(first).default, "second")

        window._confirm = lambda title, text, action, then: then()
        window.show_history()
        window.history_rows[first][1].emit("clicked")
        self.assertIsNone(window.history.load(first))
        self.assertTrue(window._is_at_risk())
        self.settle()

    def test_start_over_asks_first_without_history(self):
        self.window.keep_history.set_active(False)
        self.finished_session(SPEECH)
        self.assertEqual(self.window.history.sessions(), [])
        self.window._confirm = mock.Mock()
        self.window.main_button.emit("clicked")
        self.window._confirm.assert_called_once()
        self.assertTrue(self.window.views)

    def test_problems_are_explained(self):
        self.window._alert = mock.Mock()

        def no_device():
            raise CaptureError("no mic audio device found")

        self.window.start(no_device, "mic")
        self.wait(lambda: self.window._alert.called)
        self.assertIn("no mic", self.window._alert.call_args[0][1])
        self.assertEqual(self.window.state, "idle")

        for name in ("first", "second"):
            self.window.engines[name].set_active(False)
        self.window._alert.reset_mock()
        self.begin(SPEECH)
        self.wait(lambda: self.window._alert.called)
        self.assertIn("not installed", self.window._alert.call_args[0][1])

    def test_settings_show_what_is_missing(self):
        self.window._refresh_settings()
        self.assertEqual(self.window._problems["broken"].get_text(), "not installed")
        self.assertFalse(self.window._problems["first"].get_visible())
        self.window.settings.popup()
        self.shot("6-settings")
        self.window.settings.popdown()

    def test_closing_while_listening_stops_the_engines(self):
        self.begin(ENDLESS)
        self.wait(lambda: self.window.state == "listening")
        self.assertEqual(FakeEngine.running, 2)
        self.window._confirm = mock.Mock()
        self.window.close()
        self.settle()
        self.window._confirm.assert_called_once()
        self.window.shut_down()
        self.wait(lambda: self.app.quit.called)
        self.assertEqual(FakeEngine.running, 0)

    def test_closing_while_loading_stops_the_engines(self):
        self.begin(ENDLESS)
        self.assertEqual(self.window.state, "loading")
        self.window.shut_down()
        self.wait(lambda: self.app.quit.called)
        self.assertEqual(FakeEngine.running, 0)


if __name__ == "__main__":
    unittest.main()
