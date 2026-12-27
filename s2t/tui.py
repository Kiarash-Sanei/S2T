"""The live terminal screen: the text of each utterance as it is spoken."""

from __future__ import annotations

import contextlib
import curses
import locale
import queue
import time
import unicodedata

from .board import Document, clock, is_rtl
from .history import History, Recorder
from .live import LiveSession
from .meter import meter

INDENT = "  "

Line = list[tuple[str, str]]  # (text, style) pieces from left to right


def char_width(char: str) -> int:
    """Terminal cells of a character; 0 for marks and joiners, as in Persian."""
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def width_of(text: str) -> int:
    return sum(map(char_width, text))


def printable(text: str) -> str:
    """Replace control characters, which would disturb the screen."""
    return "".join(" " if unicodedata.category(c) == "Cc" else c for c in text)


def wrap(text: str, width: int) -> list[str]:
    lines, line, used = [], "", 0
    for word in printable(text).split():
        size = width_of(word)
        if line and used + 1 + size <= width:
            line, used = f"{line} {word}", used + 1 + size
            continue
        if line:
            lines.append(line)
        line, used = "", 0
        for char in word:  # a word can be longer than a whole line
            if used + char_width(char) > width:
                lines.append(line)
                line, used = "", 0
            line, used = line + char, used + char_width(char)
    return [*lines, line] if line else lines or [""]


def fit(text: str, width: int, rtl: bool = False) -> str:
    """Pad to exactly `width` cells; Persian starts at the right edge."""
    padding = " " * max(0, width - width_of(text))
    return padding + text if rtl else text + padding


class ScreenBoard(Document):
    """A board that can draw itself as lines of text."""

    def lines(self, width: int) -> list[Line]:
        found = []
        for row in self.rows:
            if row.drawn is None or row.drawn[0] != width:
                title = f"{clock(row.start)}-{clock(row.end)} {row.speaker}"
                text, style = row.cell(self.labels[0])
                rtl = is_rtl(text)
                space = max(1, width - len(INDENT))
                row.drawn = (width, [
                    [(title, row.speaker)],
                    *([(INDENT, "label"), (fit(part, space, rtl), style)]
                      for part in wrap(text, space)), []])
            found += row.drawn[1]
        return found


class Screen:
    def __init__(self, window, session: LiveSession,
                 history: History | None, source: str, language: str):
        self._window = window
        self._session = session
        self._language = language
        self._begin = time.monotonic()
        self._above = 0  # lines scrolled up from the newest; 0 follows the speech
        self._total = 0
        self.board = ScreenBoard(session.labels)
        self.recorder = Recorder(history, self.board, source, language)
        self.stopping = False
        self._styles = self._make_styles()

    @staticmethod
    def _make_styles() -> dict[str, int]:
        styles = {"text": 0, "label": curses.A_DIM, "draft": curses.A_DIM,
                  "error": curses.A_BOLD, "bar": curses.A_REVERSE,
                  "Me": curses.A_BOLD, "Them": curses.A_BOLD}
        if curses.has_colors():
            curses.use_default_colors()
            for number, (style, color) in enumerate((
                    ("Me", curses.COLOR_CYAN), ("Them", curses.COLOR_MAGENTA),
                    ("error", curses.COLOR_RED)), 1):
                curses.init_pair(number, color, -1)
                styles[style] |= curses.color_pair(number)
        return styles

    def run(self) -> bool:
        """Show the session until it ends. False if the user quit before that."""
        self._window.keypad(True)
        self._window.timeout(100)
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        while True:
            try:
                if self._read_results():
                    return True
                self._draw()
                key = self._window.getch()
            except KeyboardInterrupt:
                key = ord("q")
            if key == ord("q"):
                if self.stopping:
                    return False
                self.stopping = True
                self._session.stop()
            else:
                self._handle(key)

    def _read_results(self) -> bool:
        with contextlib.suppress(queue.Empty):
            while (result := self._session.get(timeout=0)) is not None:
                row = self.board.add(result)
                if result.final:
                    self.recorder.save([row])
            return True
        return False

    def _handle(self, key: int) -> None:
        page = max(1, self._window.getmaxyx()[0] - 4)
        steps = {curses.KEY_UP: 1, ord("k"): 1, curses.KEY_DOWN: -1, ord("j"): -1,
                 curses.KEY_PPAGE: page, curses.KEY_NPAGE: -page,
                 curses.KEY_HOME: self._total, curses.KEY_END: -self._total}
        if key in steps:
            self._above += steps[key]
        elif key == 12:  # Ctrl+L
            self._window.redrawwin()

    def _put(self, y: int, line: Line) -> None:
        height, width = self._window.getmaxyx()
        x = 0
        for text, style in line:
            # Leave the last cell of the screen free: curses cannot write there.
            space = width - x - (y == height - 1)
            while text and width_of(text) > space:
                text = text[:-1]
            with contextlib.suppress(curses.error):
                self._window.addstr(y, x, text, self._styles.get(style, 0))
            x += width_of(text)

    def _draw(self) -> None:
        height, width = self._window.getmaxyx()
        self._window.erase()
        body = max(1, height - 3)

        lines = self.board.lines(width)
        if self._above > 0:  # keep showing the same place while text is added
            self._above += len(lines) - self._total
        self._total = len(lines)
        self._above = max(0, min(self._above, len(lines) - body))

        state = "Finishing" if self.stopping else "Listening"
        levels = "  ".join(f"{name} {meter(db, 10)}"
                           for name, db in self._session.levels.items())
        elapsed = clock(time.monotonic() - self._begin)
        self._put(0, [(fit(f" {state} {elapsed}  {levels}  {self._language}", width), "bar")])
        self._put(1, [(self.board.heading(self.board.labels[0]), "label")])

        end = len(lines) - self._above
        for y, line in enumerate(lines[max(0, end - body):end], 2):
            self._put(y, line)
        if not lines:
            self._put(3, [("Waiting for speech...", "draft")])

        if self.stopping:
            help_text = " q quit now, without the last results"
        else:
            help_text = " q stop   ↑↓ PgUp PgDn scroll   End newest"
        if self._above:
            help_text += f"   ({self._above} lines below)"
        self._put(height - 1, [(fit(help_text, width), "bar")])
        self._window.refresh()


def show(session: LiveSession, history: History | None, source: str,
         language: str) -> tuple[Screen, bool]:
    """Run the screen; return it and whether the session finished."""
    locale.setlocale(locale.LC_ALL, "")  # curses needs it to write Persian

    def main(window):
        screen = Screen(window, session, history, source, language)
        return screen, screen.run()

    return curses.wrapper(main)
