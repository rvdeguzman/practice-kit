"""Course practice server: stdlib HTTP + SSE on 127.0.0.1.

    uv run --with sympy python app/server.py [--open]

Environment: PRACTICE_PORT (8251), PRACTICE_TUTOR (omp, claude, codex or pi, or off for self-graded practice
with no tutor; default: the first on PATH),
PRACTICE_TUTOR_CMD (command that replaces the tutor CLI), PRACTICE_MODEL (initial tutor model; default is
the CLI's own default), PRACTICE_DATA (state directory),
PRACTICE_PUBLIC_HOSTS (comma-separated `host:port` names served over HTTPS by a reverse proxy).

Answers and solutions leave this process only through /api/reveal.  Requests must name this server
in `Host` (and in `Origin`, when sent); a public host is admitted only over HTTPS.

Tutor replies belong to the server, not to the request that asked for one: they run to the end
and are saved even if the browser leaves.  Only /api/chat/stop stops one.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import collections
import functools
import gzip
import hashlib
import json
import os
import queue
import re
import secrets
import shlex
import sys
import threading
import traceback
import tomllib
import uuid
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import parse_qs, quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mech  # noqa: E402,F401
import course.drills  # noqa: E402,F401  course modules register their topics
import course.puzzles  # noqa: E402,F401
from mech.core import TOPICS, Problem  # noqa: E402
from mech.quiz import sibling_seed  # noqa: E402

from app import tutor as tutoring  # noqa: E402
from app.tutors import backend as tutor_backend, detect as detect_tutor  # noqa: E402
from app.tutors import base as tutor_base  # noqa: E402
from app.tutors.base import TutorBusy, TutorError  # noqa: E402
from app.store import NameTaken, Store  # noqa: E402

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
IMAGE_URL_RE = re.compile(r"data:image/(png|jpeg);base64,")
IMAGE_NAME_RE = re.compile(r"[0-9a-f]{32}\.(png|jpeg)")
MAX_IMAGE_URL = 8 * 1024 * 1024
MAX_BODY = MAX_IMAGE_URL + 1024 * 1024
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".jpeg": "image/jpeg",
    ".pdf": "application/pdf",
}
GZIP_TYPES = (".html", ".js", ".css", ".svg")


@functools.lru_cache(maxsize=64)
def _gzipped(path: Path, mtime_ns: int) -> bytes:
    """The gzip of a file at one version; `mtime_ns` is part of the key so a rebuild misses the cache."""
    return gzip.compress(path.read_bytes(), compresslevel=6, mtime=0)


def _encoded(path: Path, mtime_ns: int, accepts_gzip: bool) -> tuple[bytes, bool]:
    """The bytes to send for `path`, and whether they are gzipped."""
    if accepts_gzip and path.suffix in GZIP_TYPES:
        return _gzipped(path, mtime_ns), True
    return path.read_bytes(), False


def _accepts_gzip(value: str) -> bool:
    for encoding in value.split(","):
        coding, *parameters = encoding.strip().lower().split(";")
        if coding.strip() != "gzip":
            continue
        quality = next((part.split("=", 1)[1].strip() for part in parameters if part.strip().startswith("q=")), "1")
        try:
            return 0 < float(quality) <= 1
        except ValueError:
            return False
    return False


CANNED_MESSAGE = {
    "hint": "Hint, please.",
    "review": "Where did I go wrong?",
    "define": "Cheat-sheet definitions for this question, please.",
}
MAX_LIST_NAME = 60
HELP_KIND = {
    "chat": "chat", "review": "chat", "define": "chat", "grade": "chat", "grade-part": "chat",
    "hint": "hint", "hint-part": "hint",
}  # fmt: skip
TUTOR_PROCESSES = 5  # replies that can run at once; a long-lived CLI process holds about 300 MB
TUTOR_OFF = "off"  # PRACTICE_TUTOR value that runs no tutor: written answers are self-graded


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Question:
    id: str
    mode: str  # "drill" | "bank"
    problem: Problem | None = None
    item: dict | None = None


@dataclass(frozen=True)
class Turn:
    """One tutor prompt, ready to run.  `finish(reply, complete)` persists it and returns the `done` payload."""

    question_id: str
    prompt: str
    images: tuple[tuple[str, bytes], ...]
    finish: Callable[[str, bool], dict]


class Reply:
    """A tutor reply in progress.  Any number of browsers follow it through `events`, from the start,
    as often as they reconnect; none of them keeps it alive."""

    def __init__(self, question_id: str):
        self.question_id = question_id
        self.stopping = threading.Event()
        self.started = False  # guarded by Replies._lock
        self._changed = threading.Condition()
        self._pieces: list[str] = []
        self._outcome: tuple[str, dict] | None = None

    def add(self, piece: str) -> None:
        with self._changed:
            self._pieces.append(piece)
            self._changed.notify_all()

    def settle(self, name: str, data: dict) -> None:
        with self._changed:
            self._outcome = (name, data)
            self._changed.notify_all()

    def text(self) -> str:
        with self._changed:
            return "".join(self._pieces)

    def events(self, heartbeat: float) -> Iterator[tuple[str, dict] | None]:
        """Every `delta` so far, then new ones as they come, then `done`, `error` or `stopped`.
        Yields None after each quiet heartbeat."""
        sent = 0
        while True:
            with self._changed:
                self._changed.wait_for(lambda: len(self._pieces) > sent or self._outcome is not None, heartbeat)
                fresh = self._pieces[sent:]
                outcome = self._outcome
            sent += len(fresh)
            for piece in fresh:
                yield "delta", {"text": piece}
            if outcome is not None:
                yield outcome
                return
            if not fresh:
                yield None


class Replies:
    """Queued tutor replies, run by one worker thread per tutor process, so a reply outlives the
    request that asked for it.  One reply per question at a time."""

    def __init__(self, tutor: tutoring.TutorPool, workers: int):
        self._tutor = tutor
        self._lock = threading.Lock()
        self._live: dict[str, Reply] = {}  # question id -> its queued or running reply
        self._queue: queue.SimpleQueue[tuple[Reply, Turn]] = queue.SimpleQueue()
        for _ in range(workers):
            threading.Thread(target=self._work, daemon=True, name="tutor-replies").start()

    def get(self, qid: str) -> Reply | None:
        with self._lock:
            return self._live.get(qid)

    def start(self, qid: str, make_turn: Callable[[], Turn]) -> Reply:
        """Queue a reply.  `make_turn` saves the student's side; it runs only once the question is free."""
        reply = Reply(qid)
        with self._lock:
            if qid in self._live:
                raise ApiError(409, "The tutor is still answering this question. Wait for it, or press Stop.")
            self._live[qid] = reply
        try:
            turn = make_turn()
        except BaseException:
            with self._lock:
                del self._live[qid]
            raise
        self._queue.put((reply, turn))
        return reply

    def stop(self, qid: str) -> bool:
        """Stop the question's reply; a queued one is dropped before it reaches the tutor."""
        with self._lock:
            reply = self._live.get(qid)
            if reply is None:
                return False
            reply.stopping.set()
            queued = not reply.started
            if queued:
                del self._live[qid]
        if queued:
            reply.settle("stopped", {})
        return True

    def _work(self) -> None:
        while True:
            reply, turn = self._queue.get()
            with self._lock:
                if reply.stopping.is_set():
                    continue  # stopped while queued; `stop` settled it
                reply.started = True
            try:
                outcome = self._run(reply, turn)
            except Exception:
                traceback.print_exc()
                outcome = ("error", {"message": "internal error; see the server terminal"})
            with self._lock:
                del self._live[reply.question_id]
            reply.settle(*outcome)

    def _run(self, reply: Reply, turn: Turn) -> tuple[str, dict]:
        complete = False
        failure: str | None = None
        pieces = self._tutor.stream(turn.question_id, turn.prompt, turn.images)
        try:
            for piece in pieces:
                if reply.stopping.is_set():
                    break
                if piece is not None:
                    reply.add(piece)
            else:
                complete = True
        except TutorError as error:
            failure = str(error)
        finally:
            pieces.close()  # aborts a turn left unfinished
        done = turn.finish(reply.text(), complete)
        if complete:
            return "done", done
        if failure is not None:
            return "error", {"message": failure}
        return "stopped", {}


@functools.lru_cache(maxsize=128)
def _generate(topic: str, seed: int) -> Problem:
    return TOPICS[topic].generate(seed)


def _text(body: dict, key: str, default: str | None = None) -> str:
    value = body.get(key, default)
    if not isinstance(value, str):
        raise ApiError(400, f"'{key}' must be a string")
    return value


def load_glossary(path: Path) -> list[dict]:
    """Read optional course reference content, rejecting malformed records before startup."""
    try:
        with path.open("rb") as file:
            config = tomllib.load(file)
    except FileNotFoundError:
        return []
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path}: {error}") from error
    unknown = config.keys() - {"terms"}
    if unknown:
        raise ValueError(f"{path}: unknown key {sorted(unknown)[0]!r}")
    if "terms" not in config or not isinstance(config["terms"], list):
        raise ValueError(f"{path}: 'terms' must be an array of tables")
    fields = {"id", "name", "words", "tex", "symbol", "meaning", "how", "source"}
    ids = set()
    for index, term in enumerate(config["terms"], 1):
        location = f"{path}: terms[{index}]"
        if not isinstance(term, dict):
            raise ValueError(f"{location}: must be a table")
        unknown = term.keys() - fields - {"figure"}
        if unknown:
            raise ValueError(f"{location}: unknown key {sorted(unknown)[0]!r}")
        missing = fields - term.keys()
        if missing:
            raise ValueError(f"{location}: missing field {sorted(missing)[0]!r}")
        for key in sorted(fields):
            value = term[key]
            if key in {"words", "tex"}:
                if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
                    raise ValueError(f"{location}: {key!r} must be an array of non-empty strings")
            elif not isinstance(value, str) or (key != "symbol" and not value.strip()):
                raise ValueError(f"{location}: {key!r} must be a {'string' if key == 'symbol' else 'non-empty string'}")
        if "figure" in term:
            figure = term["figure"]
            if not isinstance(figure, dict) or not all(
                isinstance(figure.get(k), str) and figure[k].strip() for k in ("type", "alt")
            ):
                raise ValueError(f"{location}: figure needs a type and alternative text (alt)")
        if term["id"] in ids:
            raise ValueError(f"{location}: duplicate id {term['id']!r}")
        ids.add(term["id"])
    return config["terms"]


class App:
    """Everything behind the HTTP layer: methods take parsed input and return JSON-ready data."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        bank_build: Path | None = None,
        course_dir: Path | None = None,
        tutor: str = "omp",
        tutor_cmd: tuple[str, ...] | None = None,
        model: str | None = None,
    ):
        course_dir = course_dir or ROOT / "course"
        with (course_dir / "course.toml").open("rb") as manifest:
            config = tomllib.load(manifest)
        self.course = {key: config.get(key, "") for key in ("code", "name", "school", "term", "exam", "exam_date")}
        self.glossary = load_glossary(course_dir / "glossary.toml")
        self.skills = {pattern["id"]: pattern["name"] for pattern in config.get("patterns", [])}
        self.sections = {pattern["id"]: number for number, pattern in enumerate(config.get("patterns", []), 1)}
        self.recommended = []
        for recommendation in config.get("recommended", []):
            key = recommendation["topic"]
            if key not in TOPICS:
                raise ValueError(f"{course_dir / 'course.toml'}: recommended topic {key!r} is not registered")
            self.recommended.append({"key": key, "why": recommendation["why"]})
        sheets = tutoring.load_cheatsheet((course_dir / "cheatsheet.typ").read_text(encoding="utf-8"))
        self.static_dir = Path(__file__).resolve().parent / "static"
        self.course_static = course_dir / "static"
        self.data_dir = data_dir or ROOT / "data"
        self.bank_build = bank_build or ROOT / "bank" / "build"
        self.image_dir = self.data_dir / "images"
        self.image_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.data_dir / "practice.sqlite")

        self.title = " ".join(value for value in (self.course["code"] or self.course["name"], self.course["exam"], "practice") if value)
        self.tutor_name = tutor
        self.tutor_enabled = tutor != TUTOR_OFF
        self.tutor: tutoring.TutorPool | None = None
        self.replies: Replies | None = None
        if self.tutor_enabled:
            make = tutor_backend(tutor)
            prompt = tutoring.system_prompt(config, sheets)
            session_root, log = self.data_dir / tutor, self.data_dir / f"{tutor}.log"
            self.tutor = tutoring.TutorPool(
                lambda: make(tutor_cmd or (tutor,), prompt, session_root, log, model), TUTOR_PROCESSES
            )
            self.replies = Replies(self.tutor, TUTOR_PROCESSES)
        self._bank: dict[str, dict] = {}
        self._bank_mtime: int | None = None
        self._sent_context: dict[str, str] = {}  # question id -> digest of the context its thread last got

    def close(self) -> None:
        if self.tutor is not None:
            self.tutor.close()
        self.store.close()

    def _require_tutor(self) -> tuple[tutoring.TutorPool, "Replies"]:
        if self.tutor is None or self.replies is None:
            raise ApiError(503, "The tutor is turned off on this server.")
        return self.tutor, self.replies

    # lookups --------------------------------------------------------------------------

    def bank(self) -> dict[str, dict]:
        """Manifest items by id; reloaded when `make bank` rewrites the manifest."""
        manifest = self.bank_build / "manifest.json"
        try:
            mtime = manifest.stat().st_mtime_ns
        except FileNotFoundError:
            return {}
        if mtime != self._bank_mtime:
            items = json.loads(manifest.read_text(encoding="utf-8"))["items"]
            self._bank = {item["id"]: item for item in items}
            self._bank_mtime = mtime
        return self._bank

    def question(self, qid: object) -> Question:
        if not isinstance(qid, str) or not ID_RE.fullmatch(qid):
            raise ApiError(400, "bad question id")
        item = self.bank().get(qid)
        if item is not None:
            self.store.ensure_question(qid, "bank", item["group"])
            return Question(qid, "bank", item=item)
        topic, _, seed = qid.rpartition("-")
        if topic in TOPICS and seed.isdigit() and len(seed) <= 10:
            problem = _generate(topic, int(seed))
            if problem.id == qid:
                self.store.ensure_question(qid, "drill", topic, int(seed))
                return Question(qid, "drill", problem=problem)
        raise ApiError(404, "unknown question")

    def _patterns(self, mode: str, topic: str, qid: str) -> tuple[str, ...]:
        if mode == "drill":
            return (TOPICS[topic].pattern,) if topic in TOPICS else ()
        return tuple(self.bank().get(qid, {}).get("patterns", ()))

    def _public_item(self, item: dict, status: str) -> dict:
        public = {key: item[key] for key in ("id", "group", "label", "kind", "patterns", "minutes", "pair")}
        return public | {"status": status}

    # read endpoints -------------------------------------------------------------------

    def catalog(self) -> dict:
        statuses = self.store.bank_statuses()
        topics = sorted(TOPICS.values(), key=lambda topic: (topic.pattern, topic.title))
        return {
            "course": self.course,
            "topics": [
                {"key": t.key, "title": t.title, "pattern": t.pattern, "lectures": t.lectures, "kind": t.kind,
                 "computed": t.computed, "separate": t.separate, "group": t.group}
                for t in topics
            ],
            "recommended": self.recommended,
            "glossary": self.glossary,
            "plugins": [f"/course/static/{quote(path.name)}" for path in sorted(self.course_static.glob("*.js"))
                        if not path.is_symlink() and path.is_file()],
            "bank": [self._public_item(item, statuses.get(item["id"], "never")) for item in self.bank().values()],
            "skills": self.skills,
            "sections": self.sections,
            "playlists": self.store.playlists(),
            "resources": self.resources(),
            "tutor_enabled": self.tutor_enabled,
        }

    def resources(self) -> dict | None:
        """The rendered reading material (bank/resources.py's index.json); None until it is built."""
        try:
            return json.loads((self.bank_build / "res" / "index.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def select_model(self, body: dict) -> dict:
        provider = _text(body, "provider").strip()
        model_id = _text(body, "modelId").strip()
        if not provider or not model_id:
            raise ApiError(400, "provider and modelId are required")
        return self._require_tutor()[0].select_model(provider, model_id)

    def tutor_models(self, query: str) -> dict:
        return {"tutor": self.tutor_name, **self._require_tutor()[0].models(query)}

    def bank_item(self, qid: str) -> dict:
        question = self.question(qid)
        if question.mode != "bank":
            raise ApiError(404, "not a bank item")
        item = question.item
        status = self.store.bank_statuses().get(qid, "never")

        def svg(path: str) -> str:
            return (self.bank_build / path).read_text(encoding="utf-8")

        form = item["form"]
        return self._public_item(item, status) | {
            "prompt_svg": svg(item["prompt_svg"]),
            "form": {
                "choices": form["choices"],
                "justify": form["justify"],
                "stem_svg": svg(form["stem_svg"]) if form["stem_svg"] else None,
                "parts": [
                    {"label": p["label"], "choices": p["choices"], "svg": svg(p["svg"]), "revealable": bool(p["answer_typ"])}
                    for p in form["parts"]
                ],
            },
            "help": self.store.help_state(qid),
            "review": self._ungraded_review(qid),
            "part_reviews": {
                label: review
                for label, attempt in self.store.latest_part_attempts(qid).items()
                if (review := self._review(attempt)) is not None
            },
        }

    @staticmethod
    def _review(attempt: dict) -> dict | None:
        """An attempt's review and the student's call on it, once the review has finished."""
        if attempt["verdict_json"] is None:
            return None
        verdict = json.loads(attempt["verdict_json"])
        return {
            "attempt_id": attempt["id"],
            "part": attempt["part"],
            "suggested": verdict["suggested"],
            "faults": verdict["faults"],
            "manual": verdict.get("manual", False),
            "help_before": attempt["help_before"],
            "self_grade": attempt["self_grade"],
        }

    def _ungraded_review(self, qid: str) -> dict | None:
        """The latest whole-question review still waiting for Pass or Fail, including one that finished while the student was away."""
        attempt = self.store.latest_attempt(qid, whole=True)
        if attempt is None or attempt["self_grade"] is not None:
            return None
        return self._review(attempt)

    def history(self, qid: str, earlier: bool) -> dict:
        question = self.question(qid)
        messages, older = self.store.chat_history(question.id, earlier=earlier)
        if earlier and older:
            self.store.add_help(question.id, "chat")  # rereading an old review is help
        return {
            "messages": [
                {"role": m["role"], "text": m["text"], "at": m["at"], "image": m["image_path"]} for m in messages
            ],
            "earlier": 0 if earlier else older,
            "replying": self.replies is not None and self.replies.get(question.id) is not None,
        }

    def live_reply(self, qid: str) -> Reply | None:
        question = self.question(qid)
        return None if self.replies is None else self.replies.get(question.id)

    def stop_reply(self, body: dict) -> dict:
        question = self.question(body.get("id"))
        return {"stopping": self.replies is not None and self.replies.stop(question.id)}

    def stats(self) -> dict:
        counted = self.store.stats(self._patterns)
        empty = {"attempts": 0, "passes": 0, "independent": 0, "last": None}
        return {
            "patterns": [
                {"pattern": pattern, "title": self.skills.get(pattern, ""), **counted.get(pattern, empty)}
                for pattern in sorted(set(self.skills) | set(counted))
            ],
            "topics": self.store.stats(lambda mode, topic, _qid: (topic,) if mode == "drill" else ()),
        }

    def image(self, name: str) -> tuple[str, bytes]:
        if not IMAGE_NAME_RE.fullmatch(name):
            raise ApiError(404, "no such image")
        try:
            return CONTENT_TYPES[Path(name).suffix], (self.image_dir / name).read_bytes()
        except FileNotFoundError:
            raise ApiError(404, "no such image") from None

    # write endpoints ------------------------------------------------------------------

    def drill_new(self, body: dict) -> dict:
        topic = _text(body, "topic")
        if topic not in TOPICS:
            raise ApiError(404, "unknown topic")
        seed = body.get("seed")
        sibling_of = body.get("sibling_of")
        for value in (seed, sibling_of):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 2**31):
                raise ApiError(400, "'seed' and 'sibling_of' must be 31-bit integers")
        if seed is not None and sibling_of is not None:
            raise ApiError(400, "give 'seed' or 'sibling_of', not both")
        if sibling_of is not None:
            seed = sibling_seed(TOPICS[topic].generate, sibling_of)
        elif seed is None:
            seed = secrets.randbelow(2**31)
        problem = _generate(topic, seed)
        self.store.ensure_question(problem.id, "drill", topic, seed)
        return problem.public()

    def drill_check(self, body: dict) -> dict:
        question = self.question(body.get("id"))
        answers = body.get("answers")
        if question.mode != "drill":
            raise ApiError(400, "not a drill problem")
        if not isinstance(answers, dict) or not all(isinstance(value, str) for value in answers.values()):
            raise ApiError(400, "'answers' must map field names to strings")
        verdict = question.problem.check(answers)
        result = {
            "correct": verdict.correct,
            "fields": [{"name": f.name, "ok": f.ok, "message": f.message, "marks": list(f.marks)} for f in verdict.fields],
            "parse_errors": list(verdict.parse_errors),
        }
        # A syntax slip is not a graded attempt: it must not cost the first-try record.
        attempt_id, help_before = self.store.add_attempt(
            question.id,
            json.dumps(answers),
            verdict=result,
            correct=None if verdict.parse_errors else verdict.correct,
        )
        return result | {"attempt_id": attempt_id, "help_before": help_before}

    def reveal(self, body: dict) -> dict:
        question = self.question(body.get("id"))
        if question.mode == "drill":
            revealed = {"answer": question.problem.answer, "solution": question.problem.solution}
        else:
            item = question.item
            part = self._part(question, body)
            if part:
                text = next(p for p in item["form"]["parts"] if p["label"] == part)["answer_typ"]
                if not text:
                    raise ApiError(400, "this reference does not split by part; reveal the whole of it")
            else:
                text = "\n\n".join(t for t in (item["official_typ"], item["answer_typ"]) if t)
            answer = self.bank_build / "private" / f"{question.id}.{f'answer-{part}' if part else 'answer'}.svg"
            if answer.is_file():
                revealed = {"answer_svg": answer.read_text(encoding="utf-8")}
            else:  # the render is missing; the Typst source still answers the question
                revealed = {"answer_svg": None, "answer_typ": text}
        self.store.add_help(question.id, "revealed")
        return revealed

    def self_grade(self, body: dict) -> dict:
        attempt_id, outcome = body.get("attempt_id"), body.get("outcome")
        if not isinstance(attempt_id, int) or outcome not in ("pass", "fail"):
            raise ApiError(400, "need an integer 'attempt_id' and 'outcome' of pass or fail")
        attempt = self.store.attempt(attempt_id)
        if attempt is None or attempt["mode"] != "bank":
            raise ApiError(404, "no such bank attempt")
        self.store.set_self_grade(attempt_id, outcome)
        qid = attempt["question_id"]
        return {"id": qid, "part": attempt["part"], "status": self.store.bank_statuses().get(qid, "never")}

    # playlists: Starred and the student's own lists; each call answers with every list ------

    def _playlists(self) -> dict:
        return {"playlists": self.store.playlists()}

    def _playlist(self, body: dict, *, editable: bool = False) -> dict:
        playlist_id = body.get("playlist")
        if not isinstance(playlist_id, int) or isinstance(playlist_id, bool):
            raise ApiError(400, "'playlist' must be a list id")
        playlist = next((p for p in self.store.playlists() if p["id"] == playlist_id), None)
        if playlist is None:
            raise ApiError(404, "no such list")
        if editable and playlist["starred"]:
            raise ApiError(400, "Starred cannot be renamed or deleted")
        return playlist

    @staticmethod
    def _list_name(body: dict) -> str:
        name = " ".join(_text(body, "name").split())
        if not name or len(name) > MAX_LIST_NAME:
            raise ApiError(400, f"a list name has 1 to {MAX_LIST_NAME} characters")
        return name

    def playlist_create(self, body: dict) -> dict:
        name = self._list_name(body)
        try:
            created = self.store.create_playlist(name)
        except NameTaken:
            raise ApiError(409, f"there is already a list named {name!r}") from None
        return self._playlists() | {"created": created}

    def playlist_rename(self, body: dict) -> dict:
        playlist = self._playlist(body, editable=True)
        name = self._list_name(body)
        try:
            self.store.rename_playlist(playlist["id"], name)
        except NameTaken:
            raise ApiError(409, f"there is already a list named {name!r}") from None
        return self._playlists()

    def playlist_delete(self, body: dict) -> dict:
        self.store.delete_playlist(self._playlist(body, editable=True)["id"])
        return self._playlists()

    def playlist_save(self, body: dict) -> dict:
        """Put a question in a list (`saved: true`) or take it out.  Taking out skips the lookup, so a
        question that has left the bank can still be removed."""
        playlist = self._playlist(body)
        saved = body.get("saved")
        if not isinstance(saved, bool):
            raise ApiError(400, "'saved' must be true or false")
        qid = body.get("id")
        if saved:
            qid = self.question(qid).id
        elif not isinstance(qid, str) or not ID_RE.fullmatch(qid):
            raise ApiError(400, "bad question id")
        self.store.set_saved(playlist["id"], qid, saved)
        return self._playlists()

    # tutor turns ----------------------------------------------------------------------

    def _save_image(self, data_url: object) -> tuple[str, str, bytes] | None:
        """Validate and store a data URL; returns (file name, mime type, bytes)."""
        if data_url is None or data_url == "":
            return None
        match = IMAGE_URL_RE.match(data_url) if isinstance(data_url, str) else None
        if not match:
            raise ApiError(400, "image must be a PNG or JPEG data URL")
        if len(data_url) > MAX_IMAGE_URL:
            raise ApiError(413, "image is larger than 8 MB")
        try:
            data = base64.b64decode(data_url[match.end() :], validate=True)
        except binascii.Error:
            raise ApiError(400, "image is not valid base64") from None
        kind = match.group(1)
        magic = b"\x89PNG\r\n\x1a\n" if kind == "png" else b"\xff\xd8\xff"
        if not data.startswith(magic):
            raise ApiError(400, f"image is not a {kind.upper()} file")
        name = f"{uuid.uuid4().hex}.{kind}"
        (self.image_dir / name).write_bytes(data)
        return name, f"image/{kind}", data

    def _attempt_text(self, question: Question) -> str | None:
        attempt = self.store.latest_attempt(question.id)
        if attempt is None:
            return None
        helped = f"Help used before this attempt: {attempt['help_before']}."
        if question.mode == "bank":
            scope = f"Part ({attempt['part']}) only; the other parts were not attempted. " if attempt["part"] else ""
            lines = [f"{scope}Submitted {attempt['at']}. {helped}", attempt["answers"].strip() or "(no typed text)"]
            if attempt["image_path"]:
                lines.append("(A photo of the paper work came with this attempt.)")
            return "\n".join(lines)
        answers = json.loads(attempt["answers"])
        verdict = json.loads(attempt["verdict_json"])
        labels = {field.name: field.label for field in question.problem.fields}
        if verdict["parse_errors"]:
            overall = "NOT GRADED (syntax error)"
        else:
            overall = "CORRECT" if verdict["correct"] else "INCORRECT"
        lines = [f"Checked by the app at {attempt['at']}: {overall}. {helped}"]
        for field in verdict["fields"]:
            mark = {True: "correct", False: "WRONG", None: "not graded"}[field["ok"]]
            entered = answers.get(field["name"], "").strip() or "(blank)"
            lines.append(
                f"- {field['name']} ({labels.get(field['name'], '')}): entered `{entered}` -> {mark}. {field['message']}"
            )
        lines += [f"- syntax error: {error}" for error in verdict["parse_errors"]]
        return "\n".join(lines)

    def _context(self, question: Question) -> str:
        state = {
            "question_id": question.id,
            "mode": question.mode,
            "revealed": self.store.help_state(question.id) == "revealed",
            "attempt": self._attempt_text(question),
        }
        if question.mode == "drill":
            problem = question.problem
            topic = TOPICS[problem.topic]
            fields = "\n".join(f"- {f.name} ({f.kind}): {f.label}" for f in problem.fields)
            for choices in dict.fromkeys(f.choices for f in problem.fields if f.choices):
                fields += "\n\nOptions, shown to the student in random order:\n\n" + "\n\n---\n\n".join(choices)
            context = tutoring.QuestionContext(
                title=topic.title,
                patterns=(topic.pattern,),
                prompt=f"{problem.text_prompt()}\n\nAnswer fields:\n{fields}",
                prompt_format="markdown",
                reference=f"Answer:\n{problem.answer}\n\nWorked solution:\n{problem.solution}",
                **state,
            )
        else:
            item = question.item
            sections = []
            if item["official_typ"]:
                sections.append(f"Official solution (the grading standard):\n{item['official_typ']}")
            else:
                sections.append("Official solution (the grading standard): none for this question.")
            if item["answer_typ"]:
                sections.append(f"Study answer (independently written, supplementary):\n{item['answer_typ']}")
            if item.get("method_typ"):
                sections.append(f"Method notes:\n{item['method_typ']}")
            reference = "\n\n".join(sections)
            context = tutoring.QuestionContext(
                title=f"{item['label']} ({item['kind']})",
                patterns=tuple(item["patterns"]),
                prompt=item["prompt_typ"],
                prompt_format="typst",
                reference=reference,
                **state,
            )
        return tutoring.render_context(context, self.skills)

    def _turn(
        self,
        question: Question,
        action: str,
        message: str,
        image: tuple[str, str, bytes] | None,
        shown: str,
        on_complete: Callable[[str], dict],
    ) -> Turn:
        """Persist the student's side now; `finish` persists the reply when it ends."""
        qid = question.id
        context = self._context(question)
        digest = hashlib.sha256(context.encode()).hexdigest()
        fresh = self._sent_context.get(qid) != digest
        prompt = tutoring.render_turn(context if fresh else None, datetime.now(), action, message)
        self.store.add_chat(qid, "user", shown, image[0] if image else None)

        def finish(reply: str, complete: bool) -> dict:
            if reply:
                self.store.add_chat(qid, "assistant", reply if complete else f"{reply}\n\n*(stopped)*")
                self.store.add_help(qid, HELP_KIND[action])
            if not complete:
                return {}
            self._sent_context[qid] = digest
            return on_complete(reply)

        return Turn(qid, prompt, ((image[1], image[2]),) if image else (), finish)

    @staticmethod
    def _part(question: Question, body: dict) -> str | None:
        """The optional part label of a bank request, checked against the question's parts."""
        part = body.get("part")
        if part is not None and (question.mode != "bank" or part not in {p["label"] for p in question.item["form"]["parts"]}):
            raise ApiError(400, f"this question has no part {part!r}")
        return part

    def chat_turn(self, body: dict) -> Reply:
        replies = self._require_tutor()[1]
        question = self.question(body.get("id"))
        action = body.get("action") or "chat"
        if action not in ("chat", "hint", "review", "define"):
            raise ApiError(400, "'action' must be chat, hint, review or define")
        part = self._part(question, body)
        image = self._save_image(body.get("image"))
        if part is not None:
            if action != "hint":
                raise ApiError(400, "only a hint can be asked for one part")
            # The tutor hints from the student's unsubmitted work on this part.
            work = _text(body, "text", "").strip() or "(nothing written yet)"
            action, message = "hint-part", f"Part ({part}).\n\nMy work on it so far:\n{work}"
            shown = f"Hint for part ({part}), please."
        else:
            message = _text(body, "message", "").strip()
            shown = message or CANNED_MESSAGE.get(action) or ("(photo)" if image else "")
        if not shown:
            raise ApiError(400, "empty message")
        return replies.start(
            question.id, lambda: self._turn(question, action, message, image, shown, lambda reply: {})
        )

    def bank_submit(self, body: dict) -> Reply:
        question = self.question(body.get("id"))
        if question.mode != "bank":
            raise ApiError(400, "not a bank item")
        text = _text(body, "text", "").strip()
        part = self._part(question, body)
        image = self._save_image(body.get("image"))
        if not text and not image:
            raise ApiError(400, "write your argument or attach a photo of it")
        qid = question.id
        if self.replies is None:
            return self._manual_submit(question, text, part, image)
        heading = f"Submitted part ({part}) for review" if part else "Submitted for review"
        shown = f"**{heading}**\n\n{text or '(photo only)'}"

        def turn() -> Turn:
            attempt_id, help_before = self.store.add_attempt(qid, text, part=part, image_path=image[0] if image else None)

            def reviewed(reply: str) -> dict:
                suggested, faults = tutoring.parse_verdict(reply)
                self.store.set_review(
                    attempt_id,
                    {"review": reply, "suggested": suggested, "faults": faults},
                    None if suggested is None else suggested == "pass",
                )
                return {
                    "attempt_id": attempt_id,
                    "part": part,
                    "suggested": suggested,
                    "faults": faults,
                    "help_before": help_before,
                    "self_grade": None,
                    "status": self.store.bank_statuses().get(qid, "never"),
                }

            return self._turn(question, "grade-part" if part else "grade", "", image, shown, reviewed)

        return self.replies.start(qid, turn)

    def _manual_submit(self, question: Question, text: str, part: str | None, image: tuple[str, str, bytes] | None) -> Reply:
        """Tutor off: record the attempt for the student's own Pass or Fail, as an already finished reply."""
        attempt_id, _ = self.store.add_attempt(question.id, text, part=part, image_path=image[0] if image else None)
        self.store.set_review(attempt_id, {"review": None, "suggested": None, "faults": [], "manual": True}, None)
        reply = Reply(question.id)
        review = self._review(self.store.attempt(attempt_id))
        reply.settle("done", review | {"status": self.store.bank_statuses().get(question.id, "never")})
        return reply


# --------------------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "course-practice"
    app: App
    hosts: frozenset[str]

    def log_message(self, format: str, *args) -> None:  # noqa: A002  quiet: errors are printed where they happen
        pass

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        url = urlsplit(self.path)
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}
        try:
            # Only this origin may talk to the server: blocks other sites and DNS rebinding.
            if self.headers.get("Host") not in self.hosts:
                raise ApiError(403, "bad Host")
            origin = self.headers.get("Origin")
            if origin is not None and origin not in self.origins:
                raise ApiError(403, "bad Origin")
            if url.path.startswith("/api/"):
                route = ROUTES.get((method, url.path))
                if route is None:
                    raise ApiError(404, "no such endpoint")
                route(self, query)
            elif method in {"GET", "HEAD"}:
                self._static(url.path, query)
            else:
                raise ApiError(405, "method not allowed")
        except ApiError as error:
            self._json({"error": error.message}, error.status)
        except TutorBusy as error:
            self._json({"error": str(error)}, 409)
        except TutorError as error:
            self._json({"error": str(error)}, 503)
        except ConnectionError:
            pass  # the browser went away
        except Exception:
            traceback.print_exc()
            self._json({"error": "internal error; see the server terminal"}, 500)

    # replies --------------------------------------------------------------------------

    def _send(self, status: int, content_type: str, data: bytes, cache: str = "no-store", headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, payload: object, status: int = 200) -> None:
        self._send(status, "application/json", json.dumps(payload).encode())

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ApiError(411, "Content-Length required") from None
        if length > MAX_BODY:
            raise ApiError(413, "request too large (images are limited to 8 MB)")
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            raise ApiError(400, "body must be JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    def _file(self, base: Path, relative: str, cache: str) -> None:
        """Serve a file under `base` with an ETag, so `no-cache` files are revalidated (304) instead
        of downloaded again, gzipped when the browser accepts it."""
        base = base.resolve()
        target = (base / relative).resolve()
        content_type = CONTENT_TYPES.get(target.suffix)
        if content_type is None or not target.is_relative_to(base) or not target.is_file():
            raise ApiError(404, "not found")
        stat = target.stat()
        accepts_gzip = _accepts_gzip(self.headers.get("Accept-Encoding", ""))
        gzipped = accepts_gzip and target.suffix in GZIP_TYPES
        variant = "-gzip" if gzipped else ""
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}{variant}"'
        matches = {value.strip().removeprefix("W/") for value in self.headers.get("If-None-Match", "").split(",")}
        if etag in matches or "*" in matches:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", cache)
            self.end_headers()
            return
        data, gzipped = _encoded(target, stat.st_mtime_ns, accepts_gzip)
        headers = {"ETag": etag, "Vary": "Accept-Encoding"}
        if gzipped:
            headers["Content-Encoding"] = "gzip"
        self._send(200, content_type, data, cache, headers)

    def _static(self, path: str, query: dict) -> None:
        app = self.app
        if path == "/":
            self._file(app.static_dir, "index.html", "no-cache")
        elif path.startswith("/static/vendor/"):
            self._file(app.static_dir, path.removeprefix("/static/"), "max-age=86400")
        elif path.startswith("/static/"):
            self._file(app.static_dir, path.removeprefix("/static/"), "no-cache")
        elif path.startswith("/course/static/"):
            relative = unquote(path.removeprefix("/course/static/"))
            if ("/" in relative or "\\" in relative or "\0" in relative or not relative.endswith(".js")
                    or (app.course_static / relative).is_symlink()):
                raise ApiError(404, "not found")
            self._file(app.course_static, relative, "no-cache")
        elif path.startswith("/bank/svg/"):
            self._file(app.bank_build / "svg", path.removeprefix("/bank/svg/"), "no-cache")
        elif path.startswith("/res/"):
            # The page asks for `?v=<index version>`, which changes whenever a resource is rebuilt.
            self._file(app.bank_build / "res", path.removeprefix("/res/"), "max-age=86400")
        else:
            raise ApiError(404, "not found")

    def _follow(self, reply: Reply | None) -> None:
        """Relay a reply as server-sent events: `delta`*, then `done`, `error` or `stopped`; just `idle`
        when nothing is running.  A browser that leaves only stops listening: the reply runs on."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if reply is None:
            self._event("idle", {})
            return
        for event in reply.events(tutor_base.HEARTBEAT):
            if event is None:
                self.wfile.write(b": keep-alive\n\n")  # also how a closed tab is noticed and its thread freed
            else:
                self._event(*event)

    def _event(self, name: str, data: dict) -> None:
        self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())

    # routes ---------------------------------------------------------------------------

    def _image(self, query: dict) -> None:
        content_type, data = self.app.image(query.get("name", ""))
        self._send(200, content_type, data)


ROUTES: dict[tuple[str, str], Callable[[Handler, dict], None]] = {
    ("GET", "/api/catalog"): lambda h, q: h._json(h.app.catalog()),
    ("GET", "/api/tutor/models"): lambda h, q: h._json(h.app.tutor_models(q.get("q", ""))),
    ("POST", "/api/tutor/model"): lambda h, q: h._json(h.app.select_model(h._body())),
    ("GET", "/api/bank/item"): lambda h, q: h._json(h.app.bank_item(q.get("id", ""))),
    ("GET", "/api/chat/history"): lambda h, q: h._json(h.app.history(q.get("id", ""), q.get("all") == "1")),
    ("GET", "/api/stats"): lambda h, q: h._json(h.app.stats()),
    ("GET", "/api/image"): Handler._image,
    ("POST", "/api/drill/new"): lambda h, q: h._json(h.app.drill_new(h._body())),
    ("POST", "/api/drill/check"): lambda h, q: h._json(h.app.drill_check(h._body())),
    ("POST", "/api/reveal"): lambda h, q: h._json(h.app.reveal(h._body())),
    ("POST", "/api/self-grade"): lambda h, q: h._json(h.app.self_grade(h._body())),
    ("POST", "/api/chat"): lambda h, q: h._follow(h.app.chat_turn(h._body())),
    ("POST", "/api/bank/submit"): lambda h, q: h._follow(h.app.bank_submit(h._body())),
    ("GET", "/api/chat/live"): lambda h, q: h._follow(h.app.live_reply(q.get("id", ""))),
    ("POST", "/api/chat/stop"): lambda h, q: h._json(h.app.stop_reply(h._body())),
    ("POST", "/api/playlists/create"): lambda h, q: h._json(h.app.playlist_create(h._body())),
    ("POST", "/api/playlists/rename"): lambda h, q: h._json(h.app.playlist_rename(h._body())),
    ("POST", "/api/playlists/delete"): lambda h, q: h._json(h.app.playlist_delete(h._body())),
    ("POST", "/api/playlists/save"): lambda h, q: h._json(h.app.playlist_save(h._body())),
}


def make_server(app: App, port: int, public_hosts: tuple[str, ...] = ()) -> ThreadingHTTPServer:
    """Bind 127.0.0.1:port (0 picks a free one) and pin the Host/Origin values the handler accepts.

    public_hosts are extra `host:port` names an HTTPS reverse proxy (tailscale serve) forwards here."""
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    bound = server.server_address[1]
    local = (f"127.0.0.1:{bound}", f"localhost:{bound}")
    handler.hosts = frozenset((*local, *public_hosts))
    handler.origins = frozenset((*(f"http://{h}" for h in local), *(f"https://{h}" for h in public_hosts)))
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--open", action="store_true", help="open the page in the default browser")
    args = parser.parse_args()
    port = int(os.environ.get("PRACTICE_PORT", "8251"))
    public_hosts = tuple(h for h in os.environ.get("PRACTICE_PUBLIC_HOSTS", "").split(",") if h)
    data_dir = os.environ.get("PRACTICE_DATA")
    command = os.environ.get("PRACTICE_TUTOR_CMD")
    tutor = os.environ.get("PRACTICE_TUTOR") or detect_tutor() or ("omp" if command else TUTOR_OFF)
    if tutor == TUTOR_OFF:
        print("Tutor off: written answers are self-graded.", flush=True)
    app = App(
        data_dir=Path(data_dir) if data_dir else None,
        tutor=tutor,
        tutor_cmd=tuple(shlex.split(command)) if command and tutor != TUTOR_OFF else None,
        model=os.environ.get("PRACTICE_MODEL") or None,
    )
    try:
        server = make_server(app, port, public_hosts)
    except OSError as error:
        sys.exit(f"Cannot listen on 127.0.0.1:{port}: {error}. Set PRACTICE_PORT to another port.")
    url = f"http://127.0.0.1:{port}/"
    kinds = collections.Counter(topic.kind for topic in TOPICS.values())
    print(
        f"{kinds['drill']} drill topics, {kinds['quiz']} quiz topics, {kinds['puzzle']} puzzle topics, "
        f"{len(app.bank())} bank items",
        flush=True,
    )
    if not app.bank():
        print("No bank items: add problems under course/bank/, then run `make bank`.", flush=True)
    print(f"Tutor: {app.tutor_name}", flush=True)
    print(f"{app.title}: {url}", flush=True)
    for host in public_hosts:
        print(f"{app.title}: https://{host}/", flush=True)
    if app.tutor is not None:
        threading.Thread(target=app.tutor.warm, daemon=True).start()
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
