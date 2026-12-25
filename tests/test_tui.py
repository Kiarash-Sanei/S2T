import unittest

from s2t.live import Result
from s2t.board import is_rtl
from s2t.tui import ScreenBoard as Board
from s2t.tui import fit, width_of, wrap

PERSIAN = "می‌خواهم این جمله را ببینم"


def result(id=1, label="a", text="hi", final=True, start=0.0, end=1.0, **extra):
    return Result(id, "Me", start, end, label, text, "en", final, 0.5, **extra)


def plain(lines):
    return ["".join(text for text, _ in line) for line in lines]


class Text(unittest.TestCase):
    def test_width_ignores_joiners_and_marks(self):
        self.assertEqual(width_of("می‌شود"), 5)
        self.assertEqual(width_of("مُ"), 1)
        self.assertEqual(width_of("日本"), 4)

    def test_wrap(self):
        self.assertEqual(wrap("one two three", 7), ["one two", "three"])
        self.assertEqual(wrap("abcdefgh ij", 3), ["abc", "def", "gh", "ij"])
        self.assertEqual(wrap("abcdefgh ij", 6), ["abcdef", "gh ij"])
        self.assertEqual(wrap("", 5), [""])
        self.assertEqual(wrap("a\x1b[2Jb\nc", 20), ["a [2Jb c"])
        self.assertEqual(" ".join(wrap(PERSIAN, 10)), PERSIAN)

    def test_persian_starts_at_the_right(self):
        self.assertTrue(is_rtl("«سلام»"))
        self.assertFalse(is_rtl("12 hello سلام"))
        self.assertEqual(fit("سلام", 6, rtl=True), "  سلام")


class Boards(unittest.TestCase):
    def test_final_replaces_draft(self):
        board = Board(["a", "b"])
        board.add(result(text="hel", final=False, end=0.5))
        self.assertEqual(board.rows[0].cell("a"), ("hel …", "draft"))
        self.assertEqual(board.rows[0].cell("b"), ("…", "draft"))
        board.add(result(text="hello", end=1.2))
        board.add(result(label="b", text="", final=False, end=2.0))
        self.assertEqual(board.rows[0].cell("a"), ("hello", "text"))
        self.assertEqual(board.rows[0].end, 1.2)
        self.assertEqual(len(board.rows), 1)

    def test_rows_are_in_spoken_order(self):
        board = Board(["a"])
        for id, start in ((1, 0.0), (3, 9.0), (2, 4.0)):
            board.add(result(id, start=start))
        self.assertEqual([r.id for r in board.rows], [1, 2, 3])

    def test_columns_line_up(self):
        board = Board(["a", "b", "c"])
        board.add(result(text="one two three four five six seven"))
        board.add(result(label="b", text=PERSIAN))
        board.add(result(label="c", text="", error="lost"))
        lines = plain(board.lines(60, stacked=False))[1:-1]
        self.assertGreater(len(lines), 1)
        size = board.column_width(60)
        for line in lines:
            self.assertEqual(width_of(line), size * 3 + 6)
            self.assertEqual(line.count("│"), 2)
        self.assertIn("failed: lost", lines[0])

    def test_stacked_names_each_engine_once(self):
        board = Board(["a", "b"])
        board.add(result(text="word " * 30))
        board.add(result(label="b", text=PERSIAN))
        lines = plain(board.lines(50, stacked=True))
        self.assertEqual(sum(x.startswith("a ") for x in lines), 1)
        self.assertTrue(lines[-2].endswith("ببینم"))
        self.assertTrue(all(width_of(x) <= 50 for x in lines))

    def test_redraws_after_a_change(self):
        board = Board(["a"])
        board.add(result(text="old", final=False))
        board.lines(40, True)
        board.add(result(text="new"))
        self.assertIn("new", plain(board.lines(40, True))[1])

    def test_latency_is_an_average_of_finals(self):
        board = Board(["a"])
        self.assertEqual(board.heading("a"), "a")
        board.add(result())
        board.add(result(2, final=False, start=2))
        self.assertEqual(board.heading("a"), "a 0.5s")


if __name__ == "__main__":
    unittest.main()
