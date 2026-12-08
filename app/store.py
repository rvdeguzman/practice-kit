"""SQLite persistence for the practice app (data/practice.sqlite).

Evidence model: an attempt records the strongest help the student used on that question
earlier in the same sitting (none < hint < chat < revealed).  A sitting is the trailing
SITTING window, so a redo days later is cold again without any manual reset.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

SITTING = timedelta(hours=12)
REDO_AFTER = timedelta(days=3)
HELP_RANK = {"none": 0, "hint": 1, "chat": 2, "revealed": 3}
STARRED = "Starred"  # the built-in list behind the ☆ button; it cannot be renamed or deleted

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions(
  id TEXT PRIMARY KEY,
  mode TEXT NOT NULL CHECK (mode IN ('drill', 'bank')),
  topic TEXT NOT NULL,            -- drill: topic key; bank: group
  seed INTEGER,                   -- drill only
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY,
  question_id TEXT NOT NULL REFERENCES questions(id),
  at TEXT NOT NULL,
  answers TEXT NOT NULL,          -- drill: JSON {field: text}; bank: the written argument
  part TEXT,                      -- bank: label of the one part submitted ('a', 'b', …); NULL = whole question
  image_path TEXT,
  verdict_json TEXT,              -- drill: checker verdict; bank: {review, suggested, faults}
  correct INTEGER,                -- drill: checker; bank: self-grade, else the review's verdict; NULL = ungraded
  help_before TEXT NOT NULL CHECK (help_before IN ('none', 'hint', 'chat', 'revealed')),
  self_grade TEXT CHECK (self_grade IN ('pass', 'fail'))
);
CREATE INDEX IF NOT EXISTS attempts_question ON attempts(question_id, id);
CREATE TABLE IF NOT EXISTS chat(
  id INTEGER PRIMARY KEY,
  question_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
  text TEXT NOT NULL,
  image_path TEXT,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_question ON chat(question_id, id);
CREATE TABLE IF NOT EXISTS help_events(
  question_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('hint', 'chat', 'revealed')),
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS help_question ON help_events(question_id, at);
CREATE TABLE IF NOT EXISTS playlists(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlist_items(  -- rowid order is the order questions were added
  playlist_id INTEGER NOT NULL REFERENCES playlists(id),
  question_id TEXT NOT NULL,
  added TEXT NOT NULL,
  PRIMARY KEY (playlist_id, question_id)
);
"""


class NameTaken(ValueError):
    """Another list already has this name (names compare case-insensitively)."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def bank_status(correct: bool, help_before: str, at: datetime, now: datetime) -> str:
    """Status of a bank item from its latest graded attempt."""
    if correct and help_before == "none":
        return "passed-independent"
    if now - at >= REDO_AFTER:
        return "due-redo"
    return "passed-helped" if correct else "failed"


class Store:
    def __init__(self, path: Path, clock: Callable[[], datetime] = utcnow):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._clock = clock
        self._db.executescript(SCHEMA)
        if "part" not in {row["name"] for row in self._db.execute("PRAGMA table_info(attempts)")}:
            self._db.execute("ALTER TABLE attempts ADD COLUMN part TEXT")  # databases made before part checks
        self._db.execute(
            "INSERT OR IGNORE INTO playlists(name, created) VALUES (?,?)", (STARRED, _iso(self._clock()))
        )

    def close(self) -> None:
        self._db.close()

    def _run(self, sql: str, args: Iterable = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, tuple(args))

    def _all(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def _sitting_start(self) -> str:
        return _iso(self._clock() - SITTING)

    # questions -----------------------------------------------------------------------

    def ensure_question(self, qid: str, mode: str, topic: str, seed: int | None = None) -> None:
        self._run(
            "INSERT OR IGNORE INTO questions(id, mode, topic, seed, created) VALUES (?,?,?,?,?)",
            (qid, mode, topic, seed, _iso(self._clock())),
        )

    # help ----------------------------------------------------------------------------

    def add_help(self, qid: str, kind: str) -> None:
        self._run(
            "INSERT INTO help_events(question_id, kind, at) VALUES (?,?,?)",
            (qid, kind, _iso(self._clock())),
        )

    def help_state(self, qid: str) -> str:
        """Strongest help used on this question in the current sitting."""
        rows = self._all(
            "SELECT DISTINCT kind FROM help_events WHERE question_id = ? AND at > ?",
            (qid, self._sitting_start()),
        )
        return max((row["kind"] for row in rows), key=HELP_RANK.__getitem__, default="none")

    # attempts ------------------------------------------------------------------------

    def add_attempt(
        self,
        qid: str,
        answers: str,
        *,
        part: str | None = None,
        image_path: str | None = None,
        verdict: dict | None = None,
        correct: bool | None = None,
    ) -> tuple[int, str]:
        """Insert an attempt; returns (attempt id, help_before)."""
        help_before = self.help_state(qid)
        cursor = self._run(
            "INSERT INTO attempts(question_id, at, answers, part, image_path, verdict_json, correct, help_before)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                qid,
                _iso(self._clock()),
                answers,
                part,
                image_path,
                None if verdict is None else json.dumps(verdict),
                None if correct is None else int(correct),
                help_before,
            ),
        )
        return cursor.lastrowid, help_before

    def set_review(self, attempt_id: int, verdict: dict, correct: bool | None) -> None:
        """Record the tutor's review; its verdict stands until the student self-grades."""
        self._run(
            "UPDATE attempts SET verdict_json = ?,"
            " correct = CASE WHEN self_grade IS NULL THEN COALESCE(?, correct) ELSE correct END WHERE id = ?",
            (json.dumps(verdict), None if correct is None else int(correct), attempt_id),
        )

    def set_self_grade(self, attempt_id: int, outcome: str) -> str | None:
        """Student's own pass/fail; returns the question id, or None for an unknown attempt."""
        row = self.attempt(attempt_id)
        if row is None:
            return None
        self._run(
            "UPDATE attempts SET self_grade = ?, correct = ? WHERE id = ?",
            (outcome, int(outcome == "pass"), attempt_id),
        )
        return row["question_id"]

    def attempt(self, attempt_id: int) -> dict | None:
        rows = self._all(
            "SELECT a.*, q.mode FROM attempts a JOIN questions q ON q.id = a.question_id WHERE a.id = ?",
            (attempt_id,),
        )
        return dict(rows[0]) if rows else None

    def latest_attempt(self, qid: str, *, whole: bool = False) -> dict | None:
        """The newest attempt at this question; with whole=True, the newest whole-question one."""
        only_whole = " AND part IS NULL" if whole else ""
        rows = self._all(f"SELECT * FROM attempts WHERE question_id = ?{only_whole} ORDER BY id DESC LIMIT 1", (qid,))
        return dict(rows[0]) if rows else None

    def latest_part_attempts(self, qid: str) -> dict[str, dict]:
        """Part label -> the newest attempt at just that part."""
        rows = self._all("SELECT * FROM attempts WHERE question_id = ? AND part IS NOT NULL ORDER BY id", (qid,))
        return {row["part"]: dict(row) for row in rows}  # ordered by id, so the latest wins

    # chat ----------------------------------------------------------------------------

    def add_chat(self, qid: str, role: str, text: str, image_path: str | None = None) -> None:
        self._run(
            "INSERT INTO chat(question_id, role, text, image_path, at) VALUES (?,?,?,?,?)",
            (qid, role, text, image_path, _iso(self._clock())),
        )

    def chat_history(self, qid: str, *, earlier: bool = False) -> tuple[list[dict], int]:
        """Messages of the current sitting (all of them with earlier=True), plus how many are older."""
        rows = self._all(
            "SELECT role, text, image_path, at FROM chat WHERE question_id = ? ORDER BY id", (qid,)
        )
        start = self._sitting_start()
        older = sum(row["at"] <= start for row in rows)
        shown = rows if earlier else rows[older:]
        return [dict(row) for row in shown], older

    # playlists -----------------------------------------------------------------------

    def playlists(self) -> list[dict]:
        """Every list, Starred first then by creation, with its question ids in the order added."""
        lists = {
            row["id"]: {"id": row["id"], "name": row["name"], "starred": row["name"] == STARRED, "items": []}
            for row in self._all("SELECT id, name FROM playlists ORDER BY name != ?, id", (STARRED,))
        }
        for row in self._all("SELECT playlist_id, question_id FROM playlist_items ORDER BY rowid"):
            lists[row["playlist_id"]]["items"].append(row["question_id"])
        return list(lists.values())

    def create_playlist(self, name: str) -> int:
        try:
            return self._run("INSERT INTO playlists(name, created) VALUES (?,?)", (name, _iso(self._clock()))).lastrowid
        except sqlite3.IntegrityError:
            raise NameTaken(name) from None

    def rename_playlist(self, playlist_id: int, name: str) -> None:
        try:
            self._run("UPDATE playlists SET name = ? WHERE id = ?", (name, playlist_id))
        except sqlite3.IntegrityError:
            raise NameTaken(name) from None

    def delete_playlist(self, playlist_id: int) -> None:
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
            self._db.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
            self._db.execute("COMMIT")

    def set_saved(self, playlist_id: int, qid: str, saved: bool) -> None:
        """Add the question to the end of the list, or take it out; repeating either is a no-op."""
        if saved:
            self._run(
                "INSERT OR IGNORE INTO playlist_items(playlist_id, question_id, added) VALUES (?,?,?)",
                (playlist_id, qid, _iso(self._clock())),
            )
        else:
            self._run("DELETE FROM playlist_items WHERE playlist_id = ? AND question_id = ?", (playlist_id, qid))

    # derived -------------------------------------------------------------------------
    # Part checks are practice on one part: only whole-question attempts set a status or
    # count in the pattern stats.

    def bank_statuses(self) -> dict[str, str]:
        """question id -> status for bank items with a graded attempt; absent means 'never'."""
        rows = self._all(
            "SELECT a.question_id, a.correct, a.help_before, a.at FROM attempts a"
            " JOIN questions q ON q.id = a.question_id"
            " WHERE q.mode = 'bank' AND a.correct IS NOT NULL AND a.part IS NULL ORDER BY a.id"
        )
        now = self._clock()
        return {
            row["question_id"]: bank_status(
                bool(row["correct"]), row["help_before"], datetime.fromisoformat(row["at"]), now
            )
            for row in rows  # ordered by id, so the latest attempt wins
        }

    def stats(self, patterns_of: Callable[[str, str, str], Iterable[str]]) -> dict[str, dict]:
        """Per pattern: attempts, passes, independent passes, last attempt time.

        `patterns_of(mode, topic, question_id)` maps a question to plan skill ids.  An
        independent pass is correct with no help and is the first try of its sitting, so
        fixing a drill answer after the checker flagged it does not count.
        """
        rows = self._all(
            "SELECT a.question_id, a.at, a.correct, a.help_before, q.mode, q.topic FROM attempts a"
            " JOIN questions q ON q.id = a.question_id WHERE a.correct IS NOT NULL AND a.part IS NULL ORDER BY a.id"
        )
        out: dict[str, dict] = {}
        previous: dict[str, datetime] = {}
        for row in rows:
            at = datetime.fromisoformat(row["at"])
            last = previous.get(row["question_id"])
            previous[row["question_id"]] = at
            first_try = last is None or at - last > SITTING
            independent = bool(row["correct"]) and row["help_before"] == "none" and first_try
            for pattern in patterns_of(row["mode"], row["topic"], row["question_id"]):
                entry = out.setdefault(pattern, {"attempts": 0, "passes": 0, "independent": 0, "last": None})
                entry["attempts"] += 1
                entry["passes"] += bool(row["correct"])
                entry["independent"] += independent
                entry["last"] = row["at"]
        return out
