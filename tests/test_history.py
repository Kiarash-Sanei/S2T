import contextlib
import io
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from s2t import cli
from s2t.board import Document
from s2t.history import History, Recorder, history_path, picks_text
from s2t.live import Result


def result(id, label, text, language="en", final=True, error=None):
    return Result(id, "Me", id * 2.0, id * 2.0 + 1, label, text, language, final, 0.25, error)


class Histories(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.dict(os.environ, XDG_DATA_HOME=folder.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.history = History()
        self.addCleanup(self.history.close)

    def record(self, *results, labels=("a", "b"), source="mic"):
        document = Document(list(labels))
        recorder = Recorder(self.history, document, source, "auto")
        for r in results:
            recorder.save([document.add(r)])
        return document, recorder

    def test_everything_comes_back(self):
        document, recorder = self.record(
            result(1, "a", "one a"), result(1, "b", "یک", "fa"), result(2, "a", "", error="lost"),
            result(2, "b", "two b"), result(3, "a", "three a"), result(3, "b", "three b"))
        one, _, three = document.rows
        document.edit(one, "corrected")
        document.use_for_all("b")
        document.pick(three, "a")
        recorder.save(document.rows)

        loaded = self.history.load(recorder.id)
        self.assertEqual(loaded.to_srt(), document.to_srt())
        self.assertEqual(loaded.to_txt(), "corrected\ntwo b\nthree a\n")
        self.assertEqual(loaded.labels, ["a", "b"])
        self.assertEqual(loaded.default, "b")
        self.assertEqual(loaded.rows[1].cell("a"), ("failed: lost", "error"))
        self.assertFalse(loaded.unsaved)
        loaded.pick(loaded.rows[0], "b")
        self.assertEqual(loaded.text(loaded.rows[0]), "یک")
        loaded.pick(loaded.rows[0], "a")
        loaded.edit(loaded.rows[0], None)
        Recorder(self.history, loaded, "", "", recorder.id).save(loaded.rows)
        self.assertEqual(self.history.load(recorder.id).text(loaded.rows[0]), "one a")

    def test_saved_as_it_grows_and_nothing_for_silence(self):
        _, recorder = self.record(result(1, "a", "dra", final=False))
        self.assertIsNone(recorder.id)
        self.assertEqual(self.history.sessions(), [])
        _, recorder = self.record(result(1, "a", "one"))
        other = History()  # as after a crash
        self.addCleanup(other.close)
        self.assertEqual(other.load(recorder.id).to_txt(), "one\n")

    def test_list_is_newest_first_with_the_chosen_text(self):
        self.record(result(1, "a", "old"))
        document, recorder = self.record(result(1, "a", "x"), result(1, "b", "y"), source="talk.mp3")
        document.pick(document.rows[0], "b")
        recorder.save(document.rows)
        newest, oldest = self.history.sessions()
        self.assertEqual((newest.preview, newest.source, newest.sentences), ("y", "talk.mp3", 1))
        self.assertEqual(oldest.preview, "old")
        self.assertLess(abs((datetime.now() - newest.started).total_seconds()), 5)

    def test_only_picks_by_hand_are_counted(self):
        document, recorder = self.record(*(result(i, label, "t", "fa") for i in range(1, 6)
                                           for label in ("a", "b")))
        for row, label in zip(document.rows, ("b", "b", "a", "b")):
            document.pick(row, label)
        recorder.save(document.rows)
        self.assertEqual(self.history.picks(), {"fa": {"b": 3, "a": 1}})
        self.assertEqual(picks_text(self.history.picks()),
                         ["Persian: b 75% (3 of 4), a 25% (1 of 4)"])

    def test_deleted_text_is_really_gone(self):
        _, recorder = self.record(result(1, "a", "very-private-words"))
        _, other = self.record(result(1, "a", "kept"))
        self.history.delete(recorder.id)
        self.assertIsNone(self.history.load(recorder.id))
        self.assertEqual(self.history.load(other.id).to_txt(), "kept\n")
        left = b"".join(p.read_bytes() for p in history_path().parent.iterdir())
        self.assertNotIn(b"very-private-words", left)

    def test_private_and_can_be_turned_off(self):
        self.assertEqual(stat.S_IMODE(history_path().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(history_path().parent.stat().st_mode), 0o700)
        self.assertTrue(self.history.enabled)
        self.history.enabled = False
        with contextlib.closing(History()) as again:
            self.assertFalse(again.enabled)
        self.assertIsNone(cli.open_history())

    def test_failure_stops_saving_but_not_the_session(self):
        document, recorder = self.record(result(1, "a", "one"))
        self.history.close()
        recorder.save(document.rows)
        self.assertFalse(recorder.is_keeping)
        self.assertTrue(recorder.problem)
        recorder.save(document.rows)

    def test_file_of_a_newer_version_is_left_alone(self):
        with contextlib.closing(sqlite3.connect(history_path())) as db:
            db.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(sqlite3.Error, "newer version"):
            History()

    def test_two_programs_can_create_it_at_once(self):
        code = ("import sys, time; from s2t.history import History\n"
                "time.sleep(max(0, float(sys.argv[1]) - time.time())); History()")
        for i in range(3):
            env = {**os.environ, "XDG_DATA_HOME": f"{os.environ['XDG_DATA_HOME']}/{i}"}
            begin = str(time.time() + 0.5)
            programs = [subprocess.Popen([sys.executable, "-c", code, begin], env=env)
                        for _ in range(6)]
            self.assertEqual([p.wait(timeout=20) for p in programs], [0] * 6)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["history", *args])
        return code, out.getvalue(), err.getvalue()

    def test_command(self):
        self.assertIn("empty", self.run_cli()[1])
        document, recorder = self.record(result(1, "a", "word " * 30))
        document.pick(document.rows[0], "a")
        recorder.save(document.rows)
        text = self.run_cli()[1]
        self.assertIn("mic, Auto, sentences: 1", text)
        self.assertIn("English: a 100% (1 of 1)", text)
        self.assertIn("-->", self.run_cli(str(recorder.id), "--srt")[1])
        self.assertEqual(self.run_cli("99")[0], 1)


if __name__ == "__main__":
    unittest.main()
