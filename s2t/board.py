"""What was heard, and the transcript the user makes from it.

Transcripts from before TinyASR was the only engine have several versions of each
utterance, one for each engine; new ones have one.
"""

from __future__ import annotations

import bisect
import unicodedata
from dataclasses import dataclass, field

from .engine import Segment
from .live import Result
from .subtitles import to_srt


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60:02}:{int(seconds) % 60:02}"


def is_rtl(text: str) -> bool:
    """Whether the first letter is written right to left."""
    for char in text:
        if (direction := unicodedata.bidirectional(char)) in ("L", "R", "AL"):
            return direction != "L"
    return False


@dataclass
class Row:
    id: int
    speaker: str
    start: float
    end: float
    results: dict[str, Result] = field(default_factory=dict)
    drawn: tuple | None = None  # for the terminal screen: its last drawing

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

    def add(self, result: Result) -> Row:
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
        return row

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


class Document(Board):
    """A board where one version of each utterance is chosen, and can be edited."""

    def __init__(self, labels: list[str]):
        super().__init__(labels)
        self.default = labels[0]  # used where nothing else was picked
        self.finished = False  # no more results will come
        self.unsaved = False
        self._picks: dict[int, str] = {}
        # Per version, so an edit survives looking at another version.
        self._edits: dict[tuple[int, str], str] = {}

    def add(self, result: Result) -> Row:
        self.unsaved = self.unsaved or (result.final and bool(result.text))
        return super().add(result)

    def chosen(self, row: Row) -> str | None:
        """The version in use, or None while it is not known yet."""
        wanted = self._picks.get(row.id, self.default)
        if (row.id, wanted) in self._edits:
            return wanted
        result = row.results.get(wanted)
        if (result is None or not result.final) and not self.finished:
            return None
        # If that engine heard nothing or failed, use the first that did not.
        for label in (wanted, *self.labels):
            result = row.results.get(label)
            if result and result.final and result.text:
                return label
        return None

    def text(self, row: Row) -> str:
        label = self.chosen(row)
        if label is None:
            return ""
        return self._edits.get((row.id, label), row.results[label].text)

    def is_edited(self, row: Row, label: str) -> bool:
        return (row.id, label) in self._edits

    def edit_of(self, row: Row, label: str) -> str | None:
        return self._edits.get((row.id, label))

    def picked(self, row: Row) -> str | None:
        """The version the user picked by hand, if any."""
        return self._picks.get(row.id)

    def restore(self, row: Row, label: str, picked: bool, edit: str | None) -> None:
        """Bring back what the user did in an earlier session."""
        if picked:
            self._picks[row.id] = label
        if edit is not None:
            self._edits[row.id, label] = edit

    def pick(self, row: Row, label: str) -> None:
        self._picks[row.id] = label
        self.unsaved = True

    def use_for_all(self, label: str) -> None:
        """Choose one engine everywhere, except where the text was edited."""
        self.default = label
        self._picks = {id: x for id, x in self._picks.items() if (id, x) in self._edits}
        self.unsaved = bool(self.rows)

    def edit(self, row: Row, text: str | None) -> None:
        """Change the chosen version; None goes back to what the engine heard.

        An empty text leaves the utterance out of the transcript.
        """
        label = self.chosen(row)
        if label is None:
            return
        text = None if text is None else " ".join(text.split())
        if text is None or text == row.results[label].text:
            self._edits.pop((row.id, label), None)
        else:
            self._edits[row.id, label] = text
        self.pick(row, label)

    def segments(self, isolate: bool = False) -> list[Segment]:
        """The transcript; the speaker is named when there is more than one.

        `isolate` adds invisible marks that keep the punctuation of Persian text in
        place after an English name. They are for the screen, not for files.
        """
        before, after = ("\u2068", "\u2069") if isolate else ("", "")
        named = len({row.speaker for row in self.rows}) > 1
        return [Segment(row.start, row.end, f"{row.speaker}: {before}{text}{after}"
                        if named else text)
                for row in self.rows if (text := self.text(row))]

    def to_txt(self, isolate: bool = False) -> str:
        return "".join(f"{s.text}\n" for s in self.segments(isolate))

    def to_srt(self) -> str:
        return to_srt(self.segments())
