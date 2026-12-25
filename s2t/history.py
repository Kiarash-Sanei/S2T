"""Past transcripts, kept in one SQLite file on this computer. Audio is never kept."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .board import Document, Row
from .live import Result

VERSION = 1
SCHEMA = """
CREATE TABLE session (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL,
    source TEXT NOT NULL,
    language TEXT NOT NULL,       -- as chosen: auto, en or fa
    labels TEXT NOT NULL,         -- JSON list, in the order shown
    standard TEXT NOT NULL        -- the version used where none was picked
);
CREATE TABLE utterance (
    session INTEGER NOT NULL REFERENCES session ON DELETE CASCADE,
    id INTEGER NOT NULL,
    speaker TEXT NOT NULL,
    start REAL NOT NULL,
    end REAL NOT NULL,
    pick TEXT,                    -- the version the user picked, if any
    PRIMARY KEY (session, id)
);
CREATE TABLE version (
    session INTEGER NOT NULL,
    utterance INTEGER NOT NULL,
    label TEXT NOT NULL,
    text TEXT NOT NULL,
    language TEXT NOT NULL,
    latency REAL NOT NULL,
    error TEXT,
    edit TEXT,                    -- the user's correction, if any
    PRIMARY KEY (session, utterance, label),
    FOREIGN KEY (session, utterance) REFERENCES utterance ON DELETE CASCADE
);
CREATE TABLE setting (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def history_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "s2t" / "history.sqlite"


@dataclass(frozen=True)
class Summary:
    id: int
    started: datetime
    source: str
    language: str
    sentences: int
    preview: str


class History:
    """Raises sqlite3.Error or OSError when the file cannot be used."""

    def __init__(self, path: Path | None = None):
        path = path or history_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Conversations are private, so nobody else may read the file.
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(path, timeout=5)
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute("PRAGMA secure_delete = ON")
            with contextlib.suppress(sqlite3.OperationalError):
                # Only for speed; fails if another S2T is opening the file right now.
                self._db.execute("PRAGMA journal_mode = WAL")
            self._create()
        except BaseException:
            self._db.close()
            raise

    def _create(self) -> None:
        with self._db:
            # Look only after locking, as another S2T may be creating it as well.
            self._db.execute("BEGIN IMMEDIATE")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in SCHEMA.split(";\n"):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {VERSION}")
            elif version != VERSION:
                raise sqlite3.DatabaseError("the history is from a newer version of S2T")

    def close(self) -> None:
        self._db.close()

    @property
    def enabled(self) -> bool:
        found = self._db.execute("SELECT value FROM setting WHERE name = 'keep'").fetchone()
        return found is None or found[0] == "yes"

    @enabled.setter
    def enabled(self, value: bool) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO setting VALUES ('keep', ?)",
                             ("yes" if value else "no",))

    def save(self, id: int | None, started: datetime, source: str, language: str,
             document: Document, rows: list[Row]) -> int:
        """Store the given rows, in a new session if there is no `id` yet."""
        with self._db:
            if id is None:
                id = self._db.execute(
                    "INSERT INTO session (started, source, language, labels, standard) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (started.isoformat(timespec="seconds"), source, language,
                     json.dumps(document.labels), document.default)).lastrowid
            else:
                self._db.execute("UPDATE session SET standard = ? WHERE id = ?",
                                 (document.default, id))
            for row in rows:
                self._db.execute(
                    "INSERT INTO utterance VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE "
                    "SET start = excluded.start, end = excluded.end, pick = excluded.pick",
                    (id, row.id, row.speaker, row.start, row.end, document.picked(row)))
                self._db.executemany(
                    "INSERT OR REPLACE INTO version VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(id, row.id, r.label, r.text, r.language, r.latency, r.error,
                      document.edit_of(row, r.label))
                     for r in row.results.values() if r.final])
        return id

    def load(self, id: int) -> Document | None:
        found = self._db.execute(
            "SELECT labels, standard FROM session WHERE id = ?", (id,)).fetchone()
        if found is None:
            return None
        document = Document(json.loads(found[0]))
        document.default = found[1]
        for (utterance, speaker, start, end, pick, label, text, language, latency, error,
             edit) in self._db.execute(
                "SELECT u.id, speaker, start, end, pick, label, text, language, latency, "
                "error, edit FROM utterance u JOIN version v "
                "ON v.session = u.session AND v.utterance = u.id "
                "WHERE u.session = ? ORDER BY start, u.id", (id,)):
            row = document.add(Result(utterance, speaker, start, end, label, text,
                                      language, True, latency, error))
            document.restore(row, label, picked=label == pick, edit=edit)
        document.finished = True
        document.unsaved = False
        return document

    def sessions(self) -> list[Summary]:
        """All sessions, the newest first."""
        return [
            Summary(id, datetime.fromisoformat(started), source, language, count, preview or "")
            for id, started, source, language, count, preview in self._db.execute("""
                SELECT id, started, source, language,
                    (SELECT count(*) FROM utterance WHERE session = s.id),
                    (SELECT coalesce(v.edit, v.text) FROM utterance u
                        JOIN session own ON own.id = u.session
                        JOIN version v ON v.session = u.session AND v.utterance = u.id
                        WHERE u.session = s.id AND v.text != ''
                        ORDER BY u.start, u.id,
                            v.label = coalesce(u.pick, own.standard) DESC LIMIT 1)
                FROM session s ORDER BY started DESC, id DESC""")
        ]

    def delete(self, id: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM session WHERE id = ?", (id,))
        # The text would otherwise stay in the write-ahead file for a while.
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def picks(self) -> dict[str, dict[str, int]]:
        """How often each version was picked by hand: {language: {label: count}}."""
        found: dict[str, dict[str, int]] = {}
        for language, label, count in self._db.execute("""
                SELECT v.language, v.label, count(*) FROM utterance u JOIN version v
                ON v.session = u.session AND v.utterance = u.id AND v.label = u.pick
                GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2"""):
            found.setdefault(language, {})[label] = count
        return found


class Recorder:
    """Saves one session as it grows. After a failure it stops and says so."""

    def __init__(self, history: History | None, document: Document, source: str,
                 language: str, id: int | None = None):
        self._history = history
        self._document = document
        self._about = (datetime.now(), source, language)
        self.id = id  # stays None until something was said
        self.problem: str | None = None

    @property
    def is_keeping(self) -> bool:
        return self._history is not None

    def save(self, rows: list[Row]) -> None:
        rows = [row for row in rows if any(r.final for r in row.results.values())]
        if self._history is None or not rows:
            return
        try:
            self.id = self._history.save(self.id, *self._about, self._document, rows)
        except sqlite3.Error as exc:
            self.problem = str(exc)
            self.stop()

    def stop(self) -> None:
        self._history = None


LANGUAGE_NAMES = {"en": "English", "fa": "Persian", "auto": "Auto"}


def picks_text(picks: dict[str, dict[str, int]]) -> list[str]:
    """One line for each language, such as "Persian: vosk-fa 75% (3 of 4)"."""
    lines = []
    for language, counts in picks.items():
        total = sum(counts.values())
        shares = ", ".join(f"{label} {count / total:.0%} ({count} of {total})"
                           for label, count in counts.items())
        lines.append(f"{LANGUAGE_NAMES.get(language, language)}: {shares}")
    return lines
