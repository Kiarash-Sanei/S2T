"""The live terminal screen: every engine's text for each utterance, compared."""

from __future__ import annotations

import bisect
import contextlib
import curses
import locale
import queue
import time
import unicodedata
from dataclasses import dataclass, field

from .live import LiveSession, Result
from .meter import meter

LABEL_WIDTH = 16  # of the engine names in the stacked layout
MIN_COLUMN = 24  # narrower columns are shown stacked instead
SEPARATOR = " │ "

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


def is_rtl(text: str) -> bool:
    """Whether the first letter is written right to left."""
    for char in text:
        if (direction := unicodedata.bidirectional(char)) in ("L", "R", "AL"):
            return direction != "L"
    return False


def fit(text: str, width: int, rtl: bool = False) -> str:
    """Pad to exactly `width` cells; Persian starts at the right edge."""
    padding = " " * max(0, width - width_of(text))
    return padding + text if rtl else text + padding


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60:02}:{int(seconds) % 60:02}"


@dataclass
class Row:
    id: int
    speaker: str
    start: float
    end: float
    results: dict[str, Result] = field(default_factory=dict)
    drawn: tuple | None = None  # (width, stacked, lines) of the last drawing

    def cell(self, label: str) -> tuple[str, str]:
        result = self.results.get(label)
        if result is None:
            return "…", "draft"
        if result.error:
            return f"failed: {result.error}", "error"
        if not result.final:
            return f"{result.text} …".strip(), "draft"
        return (result.text, "text") if result.text else ("(no speech found)", "draft")


class Board:
    """All utterances so far, in the order they were spoken."""

    def __init__(self, labels: list[str]):
        self.labels = labels
        self.rows: list[Row] = []
        self._by_id: dict[int, Row] = {}

    def add(self, result: Result) -> None:
        row = self._by_id.get(result.utterance)
        if row is None:
            row = Row(result.utterance, result.speaker, result.start, result.end)
            self._by_id[row.id] = row
            bisect.insort(self.rows, row, key=lambda r: (r.start, r.id))
        # A final time is exact; until then, show the longest draft.
        finals = any(r.final for r in row.results.values())
        if result.final or (not finals and result.end > row.end):
            row.end = result.end
        row.results[result.label] = result
        row.drawn = None

    def latency(self, label: str) -> float | None:
        """Average delay of the last ten final texts."""
        found = []
        for row in reversed(self.rows):
            result = row.results.get(label)
            if result and result.final and not result.error:
                found.append(result.latency)
                if len(found) == 10:
                    break
        return sum(found) / len(found) if found else None

    def heading(self, label: str) -> str:
        latency = self.latency(label)
        return label if latency is None else f"{label} {latency:.1f}s"

    def column_width(self, width: int) -> int:
        count = len(self.labels)
        return (width - len(SEPARATOR) * (count - 1)) // count

    def lines(self, width: int, stacked: bool) -> list[Line]:
        found = []
        for row in self.rows:
            if row.drawn is None or row.drawn[:2] != (width, stacked):
                draw = self._stacked if stacked else self._columns
                title = f"{clock(row.start)}-{clock(row.end)} {row.speaker}"
                row.drawn = (width, stacked,
                             [[(title, row.speaker)], *draw(row, width), []])
            found += row.drawn[2]
        return found

    def _stacked(self, row: Row, width: int) -> list[Line]:
        found: list[Line] = []
        space = max(1, width - LABEL_WIDTH)
        for label in self.labels:
            text, style = row.cell(label)
            rtl = is_rtl(text)
            for i, part in enumerate(wrap(text, space)):
                found.append([(fit("" if i else label, LABEL_WIDTH), "label"),
                              (fit(part, space, rtl), style)])
        return found

    def _columns(self, row: Row, width: int) -> list[Line]:
        size = self.column_width(width)
        cells = []
        for label in self.labels:
            text, style = row.cell(label)
            cells.append((wrap(text, size), style, is_rtl(text)))
        found = []
        for i in range(max(len(parts) for parts, _, _ in cells)):
            line: Line = []
            for parts, style, rtl in cells:
                if line:
                    line.append((SEPARATOR, "label"))
                line.append((fit(parts[i] if i < len(parts) else "", size, rtl), style))
            found.append(line)
        return found


class Screen:
    def __init__(self, window, session: LiveSession, stacked: bool, note: str):
        self._window = window
        self._session = session
        self._note = note
        self._stacked = stacked
        self._begin = time.monotonic()
        self._above = 0  # lines scrolled up from the newest; 0 follows the speech
        self._total = 0
        self.board = Board(session.labels)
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
                self.board.add(result)
            return True
        return False

    def _handle(self, key: int) -> None:
        page = max(1, self._window.getmaxyx()[0] - 4)
        steps = {curses.KEY_UP: 1, ord("k"): 1, curses.KEY_DOWN: -1, ord("j"): -1,
                 curses.KEY_PPAGE: page, curses.KEY_NPAGE: -page,
                 curses.KEY_HOME: self._total, curses.KEY_END: -self._total}
        if key in steps:
            self._above += steps[key]
        elif key == ord("v"):
            self._stacked = not self._stacked
            self._above = 0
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
        narrow = self.board.column_width(width) < MIN_COLUMN
        stacked = self._stacked or narrow
        body = max(1, height - 3)

        lines = self.board.lines(width, stacked)
        if self._above > 0:  # keep showing the same place while text is added
            self._above += len(lines) - self._total
        self._total = len(lines)
        self._above = max(0, min(self._above, len(lines) - body))

        state = "Finishing" if self.stopping else "Listening"
        levels = "  ".join(f"{name} {meter(db, 10)}"
                           for name, db in self._session.levels.items())
        elapsed = clock(time.monotonic() - self._begin)
        self._put(0, [(fit(f" {state} {elapsed}  {levels}  {self._note}", width), "bar")])
        if stacked:
            heading = "  ".join(self.board.heading(x) for x in self.board.labels)
        else:
            size = self.board.column_width(width)
            heading = SEPARATOR.join(fit(self.board.heading(x), size)
                                     for x in self.board.labels)
        self._put(1, [(heading, "label")])

        end = len(lines) - self._above
        for y, line in enumerate(lines[max(0, end - body):end], 2):
            self._put(y, line)
        if not lines:
            self._put(3, [("Waiting for speech...", "draft")])

        if self.stopping:
            help_text = " q quit now, without the last results"
        else:
            help_text = " q stop   ↑↓ PgUp PgDn scroll   End newest"
            if not narrow:
                help_text += f"   v {'columns' if self._stacked else 'one per line'}"
        if self._above:
            help_text += f"   ({self._above} lines below)"
        self._put(height - 1, [(fit(help_text, width), "bar")])
        self._window.refresh()


def show(session: LiveSession, stacked: bool, note: str = "") -> tuple[Board, bool]:
    """Run the screen; return everything heard and whether the session finished."""
    locale.setlocale(locale.LC_ALL, "")  # curses needs it to write Persian

    def main(window):
        screen = Screen(window, session, stacked, note)
        return screen.board, screen.run()

    return curses.wrapper(main)
