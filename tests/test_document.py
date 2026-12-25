import unittest

from s2t.board import Document
from s2t.live import Result


def result(id, label, text, final=True, speaker="Me", error=None):
    return Result(id, speaker, id * 2.0, id * 2.0 + 1, label, text, "en", final, 0.1, error)


class Documents(unittest.TestCase):
    def setUp(self):
        self.doc = Document(["a", "b"])
        self.one = self.doc.add(result(1, "a", "one a"))
        self.doc.add(result(1, "b", "one b"))
        self.two = self.doc.add(result(2, "a", "two a"))
        self.doc.add(result(2, "b", "two b"))

    def test_picks_and_use_for_all(self):
        self.assertEqual(self.doc.to_txt(), "one a\ntwo a\n")
        self.doc.pick(self.one, "b")
        self.assertEqual(self.doc.to_txt(), "one b\ntwo a\n")
        self.doc.use_for_all("b")
        self.assertEqual(self.doc.to_txt(), "one b\ntwo b\n")
        self.doc.use_for_all("a")
        self.assertEqual(self.doc.to_txt(), "one a\ntwo a\n")

    def test_edits_belong_to_a_version_and_survive(self):
        self.doc.edit(self.one, " fixed\n text ")
        self.doc.use_for_all("b")
        self.assertEqual(self.doc.to_txt(), "fixed text\ntwo b\n")
        self.doc.pick(self.one, "b")
        self.assertEqual(self.doc.text(self.one), "one b")
        self.doc.pick(self.one, "a")
        self.assertEqual(self.doc.text(self.one), "fixed text")
        self.doc.edit(self.one, None)
        self.assertEqual(self.doc.text(self.one), "one a")
        self.assertFalse(self.doc.is_edited(self.one, "a"))

    def test_empty_edit_leaves_the_sentence_out(self):
        self.doc.edit(self.one, "")
        self.assertEqual(self.doc.to_txt(), "two a\n")
        self.assertEqual(self.doc.chosen(self.one), "a")

    def test_waits_for_the_chosen_engine(self):
        row = self.doc.add(result(3, "b", "three b"))
        self.doc.add(result(3, "a", "thr", final=False))
        self.assertIsNone(self.doc.chosen(row))
        self.doc.edit(row, "x")
        self.assertEqual(self.doc.text(row), "")
        self.doc.finished = True
        self.assertEqual(self.doc.chosen(row), "b")

    def test_falls_back_when_an_engine_heard_nothing_or_failed(self):
        for id, broken in ((3, result(3, "a", "")), (4, result(4, "a", "", error="lost"))):
            self.doc.add(broken)
            row = self.doc.add(result(id, "b", "from b"))
            self.assertEqual(self.doc.text(row), "from b")

    def test_speakers_are_named_only_when_there_are_several(self):
        self.doc.add(result(3, "a", "hi", speaker="Them"))
        self.assertEqual(self.doc.to_txt(), "Me: one a\nMe: two a\nThem: hi\n")
        self.assertTrue(self.doc.to_srt().startswith(
            "1\n00:00:02,000 --> 00:00:03,000\nMe: one a\n\n2\n"))

    def test_unsaved(self):
        doc = Document(["a"])
        doc.add(result(1, "a", "x", final=False))
        self.assertFalse(doc.unsaved)
        doc.add(result(1, "a", "x"))
        self.assertTrue(doc.unsaved)


if __name__ == "__main__":
    unittest.main()
