from datetime import datetime, timedelta, timezone

import pytest

from app.store import Store


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    store = Store(tmp_path / "practice.sqlite", clock)
    for qid in ("F01", "F02", "F03"):
        store.ensure_question(qid, "bank", "Foundations")
    yield store
    store.close()


def submit(store, qid, outcome):
    attempt_id, help_before = store.add_attempt(qid, "my proof")
    store.set_self_grade(attempt_id, outcome)
    return help_before


def test_bank_status_derivation(store, clock):
    assert store.bank_statuses() == {}  # every item is 'never'
    store.add_attempt("F01", "ungraded attempts do not count")
    assert store.bank_statuses() == {}

    submit(store, "F01", "pass")  # cold pass
    submit(store, "F02", "fail")
    store.add_help("F03", "hint")
    assert submit(store, "F03", "pass") == "hint"
    assert store.bank_statuses() == {"F01": "passed-independent", "F02": "failed", "F03": "passed-helped"}

    clock.advance(days=2, hours=23)
    assert store.bank_statuses() == {"F01": "passed-independent", "F02": "failed", "F03": "passed-helped"}
    clock.advance(hours=1)
    assert store.bank_statuses() == {"F01": "passed-independent", "F02": "due-redo", "F03": "due-redo"}

    # The redo is cold again (the hint was days ago), and the latest attempt decides.
    assert submit(store, "F03", "pass") == "none"
    assert submit(store, "F01", "fail") == "none"
    assert store.bank_statuses() == {"F01": "failed", "F02": "due-redo", "F03": "passed-independent"}


def test_review_verdict_stands_until_self_grade(store):
    attempt_id, _ = store.add_attempt("F01", "proof")
    store.set_review(attempt_id, {"review": "…", "suggested": "fail"}, False)
    assert store.bank_statuses() == {"F01": "failed"}
    store.set_self_grade(attempt_id, "pass")
    store.set_review(attempt_id, {"review": "late", "suggested": "fail"}, False)
    assert store.bank_statuses() == {"F01": "passed-independent"}
    assert store.set_self_grade(12345, "pass") is None


def test_help_is_the_strongest_of_the_sitting(store, clock):
    assert store.help_state("F01") == "none"
    store.add_help("F01", "revealed")
    store.add_help("F01", "hint")
    store.add_help("F02", "chat")
    assert store.help_state("F01") == "revealed" and store.help_state("F02") == "chat"
    assert store.add_attempt("F01", "x")[1] == "revealed"
    clock.advance(hours=13)
    assert store.help_state("F01") == "none"


def test_chat_history_hides_earlier_sittings(store, clock):
    store.add_chat("F01", "user", "old question")
    store.add_chat("F01", "assistant", "old review")
    clock.advance(days=1)
    store.add_chat("F01", "user", "new question", "abc.png")
    messages, older = store.chat_history("F01")
    assert [m["text"] for m in messages] == ["new question"] and older == 2
    assert messages[0]["image_path"] == "abc.png"
    messages, older = store.chat_history("F01", earlier=True)
    assert [m["text"] for m in messages] == ["old question", "old review", "new question"] and older == 2


def test_stats_count_first_try_unhelped_passes_as_independent(store, clock):
    store.ensure_question("eigen-1", "drill", "eigen", 1)
    store.ensure_question("eigen-2", "drill", "eigen", 2)
    store.add_attempt("eigen-1", "{}", correct=False)
    store.add_attempt("eigen-1", "{}", correct=True)  # fixed after the checker flagged it
    store.add_attempt("eigen-2", "{}", correct=True)  # first try
    clock.advance(days=1)
    store.add_attempt("eigen-1", "{}", correct=True)  # cold redo
    submit(store, "F01", "pass")
    last = clock.now.isoformat(timespec="seconds")

    def patterns(mode, topic, qid):
        return ["P18"] if mode == "drill" else ["P01", "P18"]

    assert store.stats(patterns) == {
        "P18": {"attempts": 5, "passes": 4, "independent": 3, "last": last},
        "P01": {"attempts": 1, "passes": 1, "independent": 1, "last": last},
    }


def test_a_database_from_before_part_checks_gains_the_part_column(tmp_path, clock):
    import sqlite3

    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE attempts(id INTEGER PRIMARY KEY, question_id TEXT NOT NULL, at TEXT NOT NULL,"
        " answers TEXT NOT NULL, image_path TEXT, verdict_json TEXT, correct INTEGER,"
        " help_before TEXT NOT NULL, self_grade TEXT);"
        "INSERT INTO attempts(question_id, at, answers, correct, help_before)"
        " VALUES ('F01', '2026-12-01T10:00:00+00:00', 'old proof', 1, 'none');"
    )
    old.close()
    store = Store(path, clock)
    store.ensure_question("F01", "bank", "Foundations")
    store.add_attempt("F01", "only (a)", part="a")
    assert store.latest_attempt("F01", whole=True)["answers"] == "old proof"
    assert store.latest_part_attempts("F01")["a"]["answers"] == "only (a)"
    assert store.bank_statuses() == {"F01": "passed-independent"}
    store.close()


def test_lists_keep_their_order_and_survive_a_restart(tmp_path, clock):
    from app.store import NameTaken

    path = tmp_path / "lists.sqlite"
    store = Store(path, clock)
    [starred] = store.playlists()
    assert starred["name"] == "Starred" and starred["starred"] and starred["items"] == []
    review = store.create_playlist("Before the final")
    for qid in ("F02", "eigen-7", "F01"):
        store.set_saved(review, qid, True)
    store.set_saved(review, "F02", True)  # already there: keeps its place
    store.set_saved(starred["id"], "F01", True)
    with pytest.raises(NameTaken):
        store.create_playlist("before the FINAL")
    store.close()

    store = Store(path, clock)  # reopening must not add a second Starred
    assert [(p["name"], p["items"]) for p in store.playlists()] == [
        ("Starred", ["F01"]),
        ("Before the final", ["F02", "eigen-7", "F01"]),
    ]
    store.set_saved(review, "F02", False)
    store.set_saved(review, "F02", True)  # back in at the end
    assert store.playlists()[1]["items"] == ["eigen-7", "F01", "F02"]
    store.delete_playlist(review)
    other = store.create_playlist("Before the final")  # the name and the items went with it
    assert store.playlists()[1] == {"id": other, "name": "Before the final", "starred": False, "items": []}
    store.close()
