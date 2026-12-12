"""API-level tests against a live server with a fake omp child (fake_omp.py)."""

import base64
import http.client
import json
import random
import time
from pathlib import Path

import pytest

from mech.core import TOPICS, AnswerField, FieldResult, Problem, Topic, Verdict
from mech.quiz import family_of, pick_family, true_false

STATIC = Path(__file__).resolve().parents[1] / "static"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 32).decode()


def _sum_problem(seed: int) -> Problem:
    a, b = seed % 7 + 1, seed % 5 + 2

    def check(answers):
        raw = answers.get("total", "").strip()
        if not raw.isdigit():
            return Verdict(False, (FieldResult("total", False, "could not read it"),), ("total: expected an integer",))
        ok = int(raw) == a + b
        return Verdict(ok, (FieldResult("total", ok, "ok" if ok else "wrong sum"),))

    return Problem(
        id=f"zz-test-sum-{seed}",
        topic="zz-test-sum",
        seed=seed,
        prompt=f"Compute ${a} + {b}$.",
        fields=(AnswerField("total", "$a + b$", "scalar", hint="7"),),
        answer=f"DRILL-ANSWER-SENTINEL ${a + b}$",
        solution="DRILL-SOLUTION-SENTINEL add the two numbers",
        check=check,
    )


def _quiz_problem(seed: int, key: str = "zz-test-quiz") -> Problem:
    family = pick_family(random.Random(seed), 3)
    value = seed % 10
    return true_false(
        key, seed, f"Case {family}: ${value}$ is even.", value % 2 == 0,
        "An integer is even exactly when it is divisible by 2.",
    )


@pytest.fixture(autouse=True)
def fake_topics(monkeypatch):
    """Register synthetic topics without loading any real course content."""
    monkeypatch.setitem(TOPICS, "zz-test-sum", Topic("zz-test-sum", "Test sums", "P99", "L0", _sum_problem))
    monkeypatch.setitem(TOPICS, "zz-test-quiz", Topic("zz-test-quiz", "Test theory", "theory", "L0", _quiz_problem, kind="quiz"))
    monkeypatch.setitem(TOPICS, "zz-test-separate", Topic(
        "zz-test-separate", "Repeated statements", "theory", "L0",
        lambda seed: _quiz_problem(seed, "zz-test-separate"), kind="quiz", separate=True,
    ))


# seed 3 -> 4 + 5
DRILL = {"topic": "zz-test-sum", "seed": 3}


def test_host_and_origin_are_required(client):
    assert client.request("GET", "/api/catalog", headers={"Origin": "http://evil.example"})[0] == 403
    assert client.request("GET", "/api/catalog", headers={"Host": "evil.example"})[0] == 403
    assert client.request("GET", "/", headers={"Host": "evil.example"})[0] == 403
    own = {"Origin": f"http://127.0.0.1:{client.port}"}
    assert client.request("POST", "/api/drill/new", DRILL, headers=own)[0] == 200
    status, page = client.request("GET", "/")
    assert status == 200 and b"<title>Course practice</title>" in page


def test_public_host_accepts_only_its_https_origin(client):
    public = {"Host": "box.example.ts.net:8251"}
    assert client.request("GET", "/api/catalog", headers=public)[0] == 200
    assert client.request("GET", "/api/catalog", headers={**public, "Origin": "https://box.example.ts.net:8251"})[0] == 200
    assert client.request("GET", "/api/catalog", headers={**public, "Origin": "http://box.example.ts.net:8251"})[0] == 403
    assert client.request("GET", "/api/catalog", headers={"Origin": f"https://127.0.0.1:{client.port}"})[0] == 403


def test_catalog_lists_topics_and_bank_with_status(client):
    catalog = client.get("/api/catalog")
    assert catalog["tutor_enabled"] is True
    assert catalog["course"] == {
        "code": "TEST 101", "name": "Practice methods", "school": "Example College",
        "term": "Spring 2030", "exam": "assessment", "exam_date": "2030-05-14",
    }
    assert catalog["recommended"] == [{"key": "zz-test-sum", "why": "Practice checking a small calculation first."}]
    assert catalog["skills"]["theory"] == "Parity"
    assert {"key": "zz-test-sum", "title": "Test sums", "pattern": "P99", "lectures": "L0", "kind": "drill", "computed": False, "separate": False, "group": ""} in catalog["topics"]
    assert {"key": "zz-test-quiz", "title": "Test theory", "pattern": "theory", "lectures": "L0", "kind": "quiz", "computed": False, "separate": False, "group": ""} in catalog["topics"]
    assert {"key": "zz-test-separate", "title": "Repeated statements", "pattern": "theory", "lectures": "L0", "kind": "quiz", "computed": False, "separate": True, "group": ""} in catalog["topics"]
    assert catalog["bank"][1] == {
        "id": "A3-01-O",
        "group": "A3",
        "label": "Assignment 3 · Q1 (original)",
        "kind": "justify",
        "patterns": ["P03", "P04"],
        "minutes": None,
        "pair": "A3-01-V",
        "status": "never",
    }


def test_drill_new_check_reveal(client):
    problem = client.post("/api/drill/new", DRILL)
    assert set(problem) == {"id", "topic", "prompt", "fields"}
    assert problem["id"] == "zz-test-sum-3" and problem["fields"][0]["name"] == "total"
    fresh = client.post("/api/drill/new", {"topic": "zz-test-sum"})
    assert fresh["id"].startswith("zz-test-sum-")

    wrong = client.post("/api/drill/check", {"id": problem["id"], "answers": {"total": "8"}})
    assert wrong["correct"] is False and wrong["help_before"] == "none"
    assert wrong["fields"] == [{"name": "total", "ok": False, "message": "wrong sum", "marks": []}]
    garbled = client.post("/api/drill/check", {"id": problem["id"], "answers": {"total": "x"}})
    assert garbled["parse_errors"] == ["total: expected an integer"]

    revealed = client.post("/api/reveal", {"id": problem["id"]})
    assert "DRILL-ANSWER-SENTINEL $9$" in revealed["answer"] and "DRILL-SOLUTION-SENTINEL" in revealed["solution"]

    right = client.post("/api/drill/check", {"id": problem["id"], "answers": {"total": "9"}})
    assert right["correct"] is True and right["help_before"] == "revealed"

    other = client.post("/api/drill/new", {"topic": "zz-test-sum", "seed": 4})  # 5 + 6
    assert client.post("/api/drill/check", {"id": other["id"], "answers": {"total": "11"}})["correct"] is True
    everything = client.get("/api/stats")
    stats = {row["pattern"]: row for row in everything["patterns"]}
    # The syntax slip is not counted; the pass after the reveal is not independent.
    assert (stats["P99"]["attempts"], stats["P99"]["passes"], stats["P99"]["independent"]) == (3, 2, 1)
    record = everything["topics"]["zz-test-sum"]
    assert (record["attempts"], record["passes"], record["independent"]) == (3, 2, 1)
    assert stats["P01"]["attempts"] == 0 and stats["P01"]["title"] == "Reasoning"

    assert client.request("POST", "/api/drill/check", {"id": "zz-test-sum-x", "answers": {}})[0] == 404
    assert client.request("POST", "/api/drill/new", {"topic": "nope"})[0] == 404


def test_quiz_choice_check_and_reveal(client):
    problem = client.post("/api/drill/new", {"topic": "zz-test-quiz", "seed": 4})
    assert problem["fields"] == [{
        "name": "choice", "label": "Your answer", "kind": "choice", "hint": "",
        "choices": ["True", "False"], "optional": False, "ordered": True, "widget": None,
    }]
    assert "answer" not in problem and "solution" not in problem
    wrong = client.post("/api/drill/check", {"id": problem["id"], "answers": {"choice": "False"}})
    assert wrong["correct"] is False and wrong["help_before"] == "none"
    right = client.post("/api/drill/check", {"id": problem["id"], "answers": {"choice": "True"}})
    assert right["correct"] is True and right["help_before"] == "none"
    revealed = client.post("/api/reveal", {"id": problem["id"]})
    assert revealed == {"answer": "**True**", "solution": "An integer is even exactly when it is divisible by 2."}


def test_arrange_puzzle_checks_each_slot_and_gives_the_tutor_the_tray(client, monkeypatch):
    from functools import partial
    from mech.tests._fixtures import PUZZLE as puzzle
    from mech.puzzles.topics import arrange, pick

    for mode, generate in (("arrange", arrange), ("pick", pick)):
        key = f"{mode}-{puzzle.id}"
        monkeypatch.setitem(TOPICS, key, Topic(key, puzzle.title, puzzle.pattern, puzzle.source, partial(generate, puzzle), kind="puzzle"))
    catalog = client.get("/api/catalog")
    assert {"arrange-F01", "pick-F01"} <= {topic["key"] for topic in catalog["topics"] if topic["kind"] == "puzzle"}
    problem = client.post("/api/drill/new", {"topic": "arrange-F01", "seed": 3})
    names = [field["name"] for field in problem["fields"]]
    tray = problem["fields"][0]["choices"]
    assert {field["kind"] for field in problem["fields"]} == {"slot"} and "answer" not in problem
    lines = [line.text for line in puzzle.lines]
    herring = next(text for text in tray if text not in lines)

    wrong = client.post("/api/drill/check", {"id": problem["id"], "answers": dict(zip(names, [herring, *lines[1:]]))})
    assert wrong["correct"] is False and [field["ok"] for field in wrong["fields"]] == [False, True, True, True]
    context = client.app._context(client.app.question(problem["id"]))
    assert all(text in context for text in tray) and "WRONG" in context

    right = client.post("/api/drill/check", {"id": problem["id"], "answers": dict(zip(names, lines))})
    assert right["correct"] is True and right["help_before"] == "none"
    revealed = client.post("/api/reveal", {"id": problem["id"]})
    assert revealed["answer"].startswith(f"1. {lines[0]}") and "Red herrings" in revealed["solution"]
    assert client.get("/api/stats")["topics"]["arrange-F01"]["attempts"] == 2


def test_pick_puzzle_check_and_reveal(client, monkeypatch):
    from functools import partial
    from mech.tests._fixtures import PUZZLE
    from mech.puzzles.topics import pick

    monkeypatch.setitem(TOPICS, "pick-F01", Topic("pick-F01", PUZZLE.title, PUZZLE.pattern, PUZZLE.source, partial(pick, PUZZLE), kind="puzzle"))
    problem = client.post("/api/drill/new", {"topic": "pick-F01", "seed": 3})
    field = problem["fields"][0]
    correct = "\n\n".join(line.text for line in PUZZLE.lines)
    wrong = next(option for option in field["choices"] if option != correct)
    assert not client.post("/api/drill/check", {"id": problem["id"], "answers": {field["name"]: wrong}})["correct"]
    assert client.post("/api/drill/check", {"id": problem["id"], "answers": {field["name"]: correct}})["correct"]
    assert "single flawed line" in problem["prompt"]
    assert "red herring" in client.post("/api/reveal", {"id": problem["id"]})["solution"]


def test_quiz_sibling_keeps_the_statement_and_changes_the_numbers(client):
    for topic in ("zz-test-quiz", "zz-test-separate"):
        generate = TOPICS[topic].generate
        for seed in (5, 77):
            sibling = client.post("/api/drill/new", {"topic": topic, "sibling_of": seed})
            new_seed = int(sibling["id"].rpartition("-")[2])
            assert new_seed != seed
            assert family_of(generate, new_seed) == family_of(generate, seed)
    assert client.request("POST", "/api/drill/new", {"topic": "zz-test-quiz", "seed": 1, "sibling_of": 2})[0] == 400


def test_nothing_public_leaks_answers(client):
    public = [
        client.request("POST", "/api/drill/new", DRILL)[1],
        client.request("POST", "/api/drill/check", {"id": "zz-test-sum-3", "answers": {"total": "1"}})[1],
        client.request("GET", "/api/catalog")[1],
        client.request("GET", "/api/bank/item?id=F01")[1],
        client.request("GET", "/api/bank/item?id=A3-01-O")[1],
        client.request("GET", "/api/chat/history?id=F01")[1],
        client.request("GET", "/api/stats")[1],
        client.request("GET", "/")[1],
    ]
    status, prompt_svg = client.request("GET", "/bank/svg/F01.prompt.svg")
    assert status == 200 and b"prompt F01" in prompt_svg
    public.append(prompt_svg)
    for path in STATIC.rglob("*"):
        if path.is_file() and path.suffix in {".html", ".js", ".css"}:
            status, data = client.request("GET", f"/static/{path.relative_to(STATIC).as_posix()}")
            assert status == 200, path
            public.append(data)
    assert len(public) >= 10
    for payload in public:
        assert b"SENTINEL" not in payload

    for path in [
        "/bank/private/F01.answer.svg",
        "/bank/svg/../private/F01.answer.svg",
        "/bank/svg/%2e%2e/private/F01.answer.svg",
        "/bank/manifest.json",
        "/bank/svg/../manifest.json",
        "/static/../tests/fixtures/build/manifest.json",
        "/static/../server.py",
        "/private/F01.answer.svg",
    ]:
        assert client.request("GET", path)[0] == 404, path

    item = client.get("/api/bank/item?id=F01")
    assert "prompt F01" in item["prompt_svg"] and item["status"] == "never"
    assert "BANK-ANSWER-SVG-SENTINEL" in client.post("/api/reveal", {"id": "F01"})["answer_svg"]
    # No render for this one: reveal falls back to the Typst source, posted solution first.
    fallback = client.post("/api/reveal", {"id": "A3-01-O"})["answer_typ"]
    assert fallback.index("BANK-OFFICIAL-SENTINEL") < fallback.index("BANK-ANSWER-SENTINEL")


def test_bank_item_serves_each_part_with_its_choices(client):
    form = client.get("/api/bank/item?id=A3-01-O")["form"]
    assert "stem A3-01-O" in form["stem_svg"]
    assert [(p["label"], p["choices"]) for p in form["parts"]] == [("a", ["True", "False"]), ("b", ["True", "False"])]
    assert "part-b A3-01-O" in form["parts"][1]["svg"]
    single = client.get("/api/bank/item?id=F01")["form"]
    assert single == {"choices": None, "justify": True, "stem_svg": None, "parts": []}


def test_part_reveal_returns_only_that_part_and_counts_as_revealed(client):
    parts = client.get("/api/bank/item?id=A3-01-O")["form"]["parts"]
    assert [p["revealable"] for p in parts] == [True, False]
    assert client.get("/api/bank/item?id=A3-01-O")["help"] == "none"
    revealed = client.post("/api/reveal", {"id": "A3-01-O", "part": "a"})  # no render: falls back to the text
    assert revealed == {"answer_svg": None, "answer_typ": "PART-A-ANSWER-SENTINEL"}
    assert client.get("/api/bank/item?id=A3-01-O")["help"] == "revealed"
    assert client.request("POST", "/api/reveal", {"id": "A3-01-O", "part": "b"})[0] == 400
    assert client.request("POST", "/api/reveal", {"id": "A3-01-O", "part": "z"})[0] == 400


def test_chat_streams_deltas_and_persists_history(client):
    qid = client.post("/api/drill/new", DRILL)["id"]
    events = client.sse("/api/chat", {"id": qid, "message": "why is my sum off? FOO"})
    deltas = [data["text"] for name, data in events if name == "delta"]
    assert len(deltas) >= 3 and events[-1][0] == "done"
    reply = "".join(deltas)
    assert reply == "Look at step 2: $x^2 = 4$. [images=0]" and "hmm" not in reply

    history = client.get(f"/api/chat/history?id={qid}")
    assert [(m["role"], m["text"]) for m in history["messages"]] == [
        ("user", "why is my sum off? FOO"),
        ("assistant", reply),
    ]
    assert history["earlier"] == 0

    # The child was started as a tool-less tutor and the thread is the question's own.
    argv = client.omp_frames()[0]["argv"]
    assert "--no-tools" in argv and "1. No goal" in argv[argv.index("--system-prompt") + 1]
    # The whole cheat sheet rides in the system prompt, so the tutor can quote any section.
    assert '<cheatsheet format="typst">\n= 1. Reasoning' in argv[argv.index("--system-prompt") + 1]
    assert "= 2. Checking" in argv[argv.index("--system-prompt") + 1]
    opened = client.omp_frames("open_session")[0]
    assert opened["sessionDir"].endswith(f"/omp/{qid}") and opened["provider"] == "fake"

    first = client.omp_frames("prompt")[0]["message"]
    assert "<context>" in first and 'status="SECRET' in first and "DRILL-ANSWER-SENTINEL" in first
    assert "<student_message>\nwhy is my sum off? FOO\n</student_message>" in first
    assert "Latest attempt: none yet." in first

    # Unchanged state: no second context.  A new attempt or a reveal resends it.
    client.sse("/api/chat", {"id": qid, "message": "", "action": "hint"})
    second = client.omp_frames("prompt")[1]["message"]
    assert "<context>" not in second and "asked for a hint" in second
    client.post("/api/drill/check", {"id": qid, "answers": {"total": "8"}})
    client.post("/api/reveal", {"id": qid})
    client.sse("/api/chat", {"id": qid, "message": "", "action": "review"})
    third = client.omp_frames("prompt")[2]["message"]
    assert 'status="REVEALED' in third and "entered `8` -> WRONG. wrong sum" in third
    assert "INCORRECT. Help used before this attempt: chat." in third
    client.sse("/api/chat", {"id": qid, "message": "", "action": "define"})
    assert "cheat-sheet material this question uses" in client.omp_frames("prompt")[3]["message"]
    assert [m["text"] for m in client.get(f"/api/chat/history?id={qid}")["messages"]][2::2] == [
        "Hint, please.",
        "Where did I go wrong?",
        "Cheat-sheet definitions for this question, please.",
    ]

    # Help taken before an attempt is recorded on it.
    other = client.post("/api/drill/new", {"topic": "zz-test-sum", "seed": 4})["id"]
    client.sse("/api/chat", {"id": other, "message": "", "action": "hint"})
    assert client.post("/api/drill/check", {"id": other, "answers": {"total": "11"}})["help_before"] == "hint"
    assert client.request("POST", "/api/chat", {"id": other, "message": "  "})[0] == 400


def test_chat_image_is_stored_and_forwarded(client):
    qid = client.post("/api/drill/new", DRILL)["id"]
    events = client.sse("/api/chat", {"id": qid, "message": "my work", "image": f"data:image/png;base64,{PNG}"})
    assert "".join(d["text"] for n, d in events if n == "delta").endswith("[images=1]")
    sent = client.omp_frames("prompt")[0]["images"]
    assert sent == [{"type": "image", "mimeType": "image/png", "data": PNG}]
    name = client.get(f"/api/chat/history?id={qid}")["messages"][0]["image"]
    status, data = client.request("GET", f"/api/image?name={name}")
    assert status == 200 and data == base64.b64decode(PNG)

    for bad in ["data:image/svg+xml;base64,AAAA", "data:image/png;base64,!!!", f"data:image/jpeg;base64,{PNG}"]:
        assert client.request("POST", "/api/chat", {"id": qid, "message": "x", "image": bad})[0] == 400, bad
    huge = "data:image/png;base64," + "A" * (8 * 1024 * 1024)
    assert client.request("POST", "/api/chat", {"id": qid, "message": "x", "image": huge})[0] == 413


def test_resources_are_listed_and_served(client):
    resources = client.get("/api/catalog")["resources"]
    docs = {doc["id"]: doc for folder in resources["folders"] for doc in folder["docs"]}
    assert set(docs) == {"sheet", "sheet/1"}
    for name in [page["file"] for page in docs["sheet"]["pages"]] + [docs["sheet"]["pdf"]]:
        status, data = client.request("GET", f"/res/{name}?v={resources['version']}")
        assert status == 200 and data.startswith((b"<svg", b"%PDF")), name
    for path in ["/res/index.json", "/res/../private/F01.answer.svg", "/res/%2e%2e/manifest.json", "/bank/sheet/cheatsheet.pdf"]:
        assert client.request("GET", path)[0] == 404, path


def test_bank_submit_streams_review_and_records_attempt(client):
    events = client.sse("/api/bank/submit", {"id": "F01", "text": "Take $u, v$ in $W$..."})
    review = "".join(d["text"] for n, d in events if n == "delta")
    assert review.endswith("Verdict: FAIL — faults: 2, 6")
    name, done = events[-1]
    assert name == "done" and done["suggested"] == "fail" and done["faults"] == [2, 6]
    assert done["help_before"] == "none" and done["status"] == "failed"
    # Reopening the question before grading asks for the call again.
    assert client.get("/api/bank/item?id=F01")["review"] == {
        "attempt_id": done["attempt_id"], "part": None, "suggested": "fail", "faults": [2, 6],
        "manual": False, "help_before": "none", "self_grade": None,
    }

    prompt = client.omp_frames("prompt")[0]["message"]
    assert "Take $u, v$ in $W$..." in prompt and "BANK-ANSWER-SENTINEL" in prompt and "BANK-METHOD-SENTINEL" in prompt
    assert "graded review" in prompt

    history = client.get("/api/chat/history?id=F01")["messages"]
    assert history[0]["text"] == "**Submitted for review**\n\nTake $u, v$ in $W$..." and history[1]["text"] == review
    attempt = client.app.store.attempt(done["attempt_id"])
    assert attempt["answers"] == "Take $u, v$ in $W$..." and attempt["correct"] == 0
    assert json.loads(attempt["verdict_json"])["review"] == review

    # The student overrules the suggestion; the review itself was help for any resubmission.
    graded = client.post("/api/self-grade", {"attempt_id": done["attempt_id"], "outcome": "pass"})
    assert graded == {"id": "F01", "part": None, "status": "passed-independent"}
    assert client.get("/api/bank/item?id=F01")["review"] is None
    again = client.sse("/api/bank/submit", {"id": "F01", "text": "second go"})[-1][1]
    assert again["help_before"] == "chat" and again["status"] == "failed"
    statuses = {item["id"]: item["status"] for item in client.get("/api/catalog")["bank"]}
    assert statuses == {"F01": "failed", "A3-01-O": "never", "A3-01-V": "never"}
    stats = {row["pattern"]: row for row in client.get("/api/stats")["patterns"]}
    assert (stats["P01"]["attempts"], stats["P01"]["passes"], stats["P01"]["independent"]) == (2, 1, 1)

    assert client.request("POST", "/api/bank/submit", {"id": "F01", "text": " "})[0] == 400
    assert client.request("POST", "/api/self-grade", {"attempt_id": 999, "outcome": "pass"})[0] == 404


def test_part_check_reviews_one_part_without_touching_the_status(client):
    events = client.sse("/api/bank/submit", {"id": "A3-01-O", "part": "a", "text": "**True.** because"})
    name, done = events[-1]
    assert name == "done" and done["part"] == "a" and done["suggested"] == "fail"
    assert done["status"] == "never"  # only whole-question submissions set the status
    prompt = client.omp_frames("prompt")[0]["message"]
    assert "Part (a) only; the other parts were not attempted." in prompt and "ONE part of the question" in prompt
    history = client.get("/api/chat/history?id=A3-01-O")["messages"]
    assert history[0]["text"] == "**Submitted part (a) for review**\n\n**True.** because"

    item = client.get("/api/bank/item?id=A3-01-O")
    assert item["review"] is None and set(item["part_reviews"]) == {"a"}
    assert item["part_reviews"]["a"]["attempt_id"] == done["attempt_id"]
    graded = client.post("/api/self-grade", {"attempt_id": done["attempt_id"], "outcome": "pass"})
    assert graded == {"id": "A3-01-O", "part": "a", "status": "never"}
    assert client.get("/api/bank/item?id=A3-01-O")["part_reviews"]["a"]["self_grade"] == "pass"
    assert all(row["attempts"] == 0 for row in client.get("/api/stats")["patterns"])

    assert client.request("POST", "/api/bank/submit", {"id": "A3-01-O", "part": "z", "text": "x"})[0] == 400
    assert client.request("POST", "/api/bank/submit", {"id": "F01", "part": "a", "text": "x"})[0] == 400


def test_part_hint_sends_only_that_part_and_its_draft(client):
    events = client.sse("/api/chat", {"id": "A3-01-O", "action": "hint", "part": "b", "text": "**False.** not sure why"})
    assert events[-1][0] == "done"
    prompt = client.omp_frames("prompt")[0]["message"]
    assert "hint on ONE part of the question" in prompt
    assert "<student_message>\nPart (b).\n\nMy work on it so far:\n**False.** not sure why\n</student_message>" in prompt
    assert client.get("/api/chat/history?id=A3-01-O")["messages"][0]["text"] == "Hint for part (b), please."
    assert client.get("/api/bank/item?id=A3-01-O")["help"] == "hint"

    blank = client.sse("/api/chat", {"id": "A3-01-O", "action": "hint", "part": "a"})
    assert blank[-1][0] == "done" and "(nothing written yet)" in client.omp_frames("prompt")[-1]["message"]
    assert client.request("POST", "/api/chat", {"id": "A3-01-O", "action": "hint", "part": "z"})[0] == 400
    assert client.request("POST", "/api/chat", {"id": "A3-01-O", "action": "chat", "part": "a", "message": "x"})[0] == 400
    assert client.request("POST", "/api/chat", {"id": "F01", "action": "hint", "part": "a"})[0] == 400


def test_tutor_failures_reach_the_student_and_the_child_restarts(client):
    qid = client.post("/api/drill/new", DRILL)["id"]
    assert client.sse("/api/chat", {"id": qid, "message": "FAKE-ERROR"})[-1] == ("error", {"message": "boom"})

    died = client.sse("/api/chat", {"id": qid, "message": "FAKE-DIE"})
    assert died[0] == ("delta", {"text": "partial "}) and died[-1][0] == "error"
    assert client.get(f"/api/chat/history?id={qid}")["messages"][-1]["text"] == "partial \n\n*(stopped)*"

    assert client.sse("/api/chat", {"id": qid, "message": "still there?"})[-1][0] == "done"
    assert sum("argv" in frame for frame in client.omp_frames()) == 2
    # The failed turns never confirmed the context, so the restarted thread gets it again.
    assert "<context>" in client.omp_frames("prompt")[-1]["message"]


def _open(client, method, path, body=None):
    """A request whose streamed response is read by the test, like a browser tab."""
    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=20)
    connection.request(method, path, None if body is None else json.dumps(body))
    return connection, connection.getresponse()


def _until(predicate):
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_leaving_mid_reply_still_saves_the_whole_reply(client):
    qid = client.post("/api/drill/new", DRILL)["id"]
    connection, response = _open(client, "POST", "/api/chat", {"id": qid, "message": "FAKE-PAUSE"})
    while b"thinking" not in response.readline():
        pass
    connection.close()  # the tab goes away mid-reply

    history = f"/api/chat/history?id={qid}"
    _until(lambda: not client.get(history)["replying"])
    assert [m["text"] for m in client.get(history)["messages"]] == ["FAKE-PAUSE", "thinking done."]
    assert not client.omp_frames("abort")
    assert client.events(client.request("GET", f"/api/chat/live?id={qid}")[1]) == [("idle", {})]


def _start_slow(client, qid):
    """Start a reply that runs until stopped, then leave it, like a closed tab."""
    connection, response = _open(client, "POST", "/api/chat", {"id": qid, "message": "FAKE-SLOW"})
    while b"thinking" not in response.readline():
        pass
    connection.close()


def test_a_returning_tab_replays_the_reply_and_stop_ends_it(client):
    qid = client.post("/api/drill/new", DRILL)["id"]
    other = client.post("/api/drill/new", {"topic": "zz-test-sum", "seed": 4})["id"]
    _start_slow(client, qid)
    assert client.get(f"/api/chat/history?id={qid}")["replying"]
    assert client.request("POST", "/api/chat", {"id": qid, "message": "again"})[0] == 409

    # With every process busy, another question waits; stopping it drops it before any tutor sees it.
    busy = [client.post("/api/drill/new", {"topic": "zz-test-sum", "seed": seed})["id"] for seed in range(10, 14)]
    for slow in busy:
        _start_slow(client, slow)
    waiting, queued = _open(client, "POST", "/api/chat", {"id": other, "message": "queued"})
    assert client.post("/api/chat/stop", {"id": other}) == {"stopping": True}
    assert client.events(queued.read()) == [("stopped", {})]
    waiting.close()
    for slow in busy:
        client.post("/api/chat/stop", {"id": slow})

    following, live = _open(client, "GET", f"/api/chat/live?id={qid}")
    assert live.readline() == b"event: delta\n" and b"thinking" in live.readline()
    assert client.post("/api/chat/stop", {"id": qid}) == {"stopping": True}
    assert client.events(live.read())[-1] == ("stopped", {})
    following.close()

    assert [m["text"] for m in client.get(f"/api/chat/history?id={qid}")["messages"]] == [
        "FAKE-SLOW",
        "thinking \n\n*(stopped)*",
    ]
    assert [m["text"] for m in client.get(f"/api/chat/history?id={other}")["messages"]] == ["queued"]
    assert not any("queued" in frame["message"] for frame in client.omp_frames("prompt"))
    assert client.omp_frames("abort")
    assert client.post("/api/chat/stop", {"id": qid}) == {"stopping": False}
    assert client.sse("/api/chat", {"id": other, "message": "next"})[-1][0] == "done"


def test_questions_reply_in_parallel_on_separate_processes(client):
    slow = client.post("/api/drill/new", DRILL)["id"]
    connection, response = _open(client, "POST", "/api/chat", {"id": slow, "message": "FAKE-SLOW"})
    try:
        while b"thinking" not in response.readline():
            pass
        # Another question is answered while the first reply is still running, by a second process.
        assert client.sse("/api/chat", {"id": "F01", "message": "hello"})[-1][0] == "done"
        assert sum("argv" in frame for frame in client.omp_frames()) == 2
        assert [frame["sessionDir"].rsplit("/", 1)[1] for frame in client.omp_frames("open_session")] == [slow, "F01"]
        status, _ = client.request("POST", "/api/tutor/model", {"provider": "fake", "modelId": "fake-2"})
        assert status == 409
    finally:
        client.post("/api/chat/stop", {"id": slow})
        response.close()
        connection.close()

    # Idle again: a model switch reaches both live processes, and sequential use starts no third.
    _until(lambda: not client.get(f"/api/chat/history?id={slow}")["replying"])
    assert client.post("/api/tutor/model", {"provider": "fake", "modelId": "fake-2"})["modelId"] == "fake-2"
    assert len(client.omp_frames("set_model")) == 2
    assert client.sse("/api/chat", {"id": "A3-01-O", "message": "hi"})[-1][0] == "done"
    assert sum("argv" in frame for frame in client.omp_frames()) == 2


def test_model_switch_survives_questions_and_child_restart(client):
    assert client.get("/api/tutor/models")["current"] == {"provider": "fake", "modelId": "fake-1"}
    selected = {"provider": "fake", "modelId": "fake-2"}
    assert client.post("/api/tutor/model", selected) == selected
    for qid in ("F01", "A3-01-O", "F01"):
        assert client.sse("/api/chat", {"id": qid, "message": "hello"})[-1][0] == "done"
    before = client.get("/api/chat/history?id=F01")["messages"]
    assert len(before) == 4
    assert client.sse("/api/chat", {"id": "F01", "message": "FAKE-DIE"})[-1][0] == "error"
    assert client.sse("/api/chat", {"id": "F01", "message": "back?"})[-1][0] == "done"
    assert client.get("/api/tutor/models")["current"] == selected
    assert client.get("/api/chat/history?id=F01")["messages"][:4] == before
    assert all(frame["modelId"] == "fake-2" for frame in client.omp_frames("open_session"))


def test_model_errors_preserve_selection(client):
    selected = client.get("/api/tutor/models")["current"]
    for bad in ({}, {"provider": "", "modelId": "fake-2"}, {"provider": "fake", "modelId": 2}):
        assert client.request("POST", "/api/tutor/model", bad)[0] == 400
    status, body = client.request("POST", "/api/tutor/model", {"provider": "fake", "modelId": "missing"})
    assert status == 503 and json.loads(body)["error"] == "Model not found"
    matches = client.get("/api/tutor/models?q=fake-2")
    assert matches["models"] == [{"provider": "fake", "id": "fake-2", "name": "Fake two"}]
    assert matches["total"] == 1 and matches["current"] == selected
    assert client.get("/api/tutor/models?q=no-match")["models"] == []
    assert client.get("/api/tutor/models")["current"] == selected


def test_model_switch_does_not_interrupt_stream(client):
    connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=20)
    connection.request("POST", "/api/chat", json.dumps({"id": "F01", "message": "FAKE-SLOW"}))
    response = connection.getresponse()
    try:
        while b"thinking" not in response.readline():
            pass
        status, body = client.request("POST", "/api/tutor/model", {"provider": "fake", "modelId": "fake-2"})
        assert status == 409 and "finish" in json.loads(body)["error"]
        assert not client.omp_frames("set_model")
    finally:
        response.close()
        connection.close()
        client.post("/api/chat/stop", {"id": "F01"})


def test_star_and_lists_hold_bank_and_drill_questions(client):
    [starred] = client.get("/api/catalog")["playlists"]
    assert starred["name"] == "Starred" and starred["items"] == []
    drill = client.post("/api/drill/new", DRILL)["id"]

    client.post("/api/playlists/save", {"playlist": starred["id"], "id": "A3-01-O", "saved": True})
    made = client.post("/api/playlists/create", {"name": "  Weak   spots "})
    weak = made["created"]
    for qid in (drill, "F01"):
        client.post("/api/playlists/save", {"playlist": weak, "id": qid, "saved": True})
    lists = client.get("/api/catalog")["playlists"]
    assert [(p["name"], p["starred"], p["items"]) for p in lists] == [
        ("Starred", True, ["A3-01-O"]),
        ("Weak spots", False, ["zz-test-sum-3", "F01"]),
    ]

    renamed = client.post("/api/playlists/rename", {"playlist": weak, "name": "Redo"})["playlists"]
    assert renamed[1]["name"] == "Redo"
    left = client.post("/api/playlists/save", {"playlist": weak, "id": drill, "saved": False})["playlists"]
    assert left[1]["items"] == ["F01"]
    # An id no longer in the bank can still be taken out, but nothing unknown can be put in.
    assert client.request("POST", "/api/playlists/save", {"playlist": weak, "id": "GONE-01", "saved": False})[0] == 200
    assert client.request("POST", "/api/playlists/save", {"playlist": weak, "id": "GONE-01", "saved": True})[0] == 404

    rejected = [
        ("/api/playlists/create", {"name": "starred"}, 409),
        ("/api/playlists/create", {"name": "   "}, 400),
        ("/api/playlists/create", {"name": "x" * 61}, 400),
        ("/api/playlists/rename", {"playlist": starred["id"], "name": "Mine"}, 400),
        ("/api/playlists/delete", {"playlist": starred["id"]}, 400),
        ("/api/playlists/delete", {"playlist": 999}, 404),
        ("/api/playlists/save", {"playlist": True, "id": "F01", "saved": True}, 400),
        ("/api/playlists/save", {"playlist": weak, "id": "F01", "saved": "yes"}, 400),
    ]
    for path, body, status in rejected:
        assert client.request("POST", path, body)[0] == status, (path, body)

    after = client.post("/api/playlists/delete", {"playlist": weak})["playlists"]
    assert [p["name"] for p in after] == ["Starred"] and after[0]["items"] == ["A3-01-O"]


def test_static_gzip_etag_and_head(client):
    import gzip

    def request(method="GET", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
        connection.request(method, "/static/app.js", headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    status, plain_headers, plain = request()
    assert status == 200 and plain == (STATIC / "app.js").read_bytes()
    assert "Content-Encoding" not in plain_headers
    status, headers, compressed = request(headers={"Accept-Encoding": "br, gzip;q=0.8"})
    assert status == 200 and headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(compressed) == plain
    assert headers["Vary"] == "Accept-Encoding"
    assert headers["ETag"] != plain_headers["ETag"]
    status, cached, body = request(headers={"Accept-Encoding": "gzip", "If-None-Match": headers["ETag"]})
    assert status == 304 and body == b"" and cached["ETag"] == headers["ETag"]
    assert cached["Vary"] == "Accept-Encoding"
    status, identity, body = request(headers={"Accept-Encoding": "gzip;q=0"})
    assert status == 200 and body == plain and "Content-Encoding" not in identity
    status, head, body = request("HEAD", {"Accept-Encoding": "gzip"})
    assert status == 200 and body == b""
    assert head["Content-Encoding"] == "gzip" and int(head["Content-Length"]) == len(compressed)


def test_static_etag_changes_after_rebuild(client, tmp_path, monkeypatch):
    static = tmp_path / "static"
    static.mkdir()
    asset = static / "index.html"
    asset.write_text("first version")
    monkeypatch.setattr(client.app, "static_dir", static)

    def fetch(etag=None):
        connection = http.client.HTTPConnection("127.0.0.1", client.port, timeout=5)
        headers = {"Accept-Encoding": "gzip"}
        if etag:
            headers["If-None-Match"] = etag
        connection.request("GET", "/", headers=headers)
        response = connection.getresponse()
        result = response.status, response.getheader("ETag"), response.read()
        connection.close()
        return result

    _, before, _ = fetch()
    asset.write_text("second, rebuilt version")
    status, after, body = fetch(before)
    import gzip

    assert status == 200 and after != before
    assert gzip.decompress(body) == b"second, rebuilt version"


def test_tutor_off_keeps_drills_and_self_graded_bank_practice(off_client):
    client = off_client
    assert client.get("/api/catalog")["tutor_enabled"] is False

    problem = client.post("/api/drill/new", {"topic": "zz-test-sum", "seed": 3})  # 4 + 5
    assert client.post("/api/drill/check", {"id": problem["id"], "answers": {"total": "8"}})["correct"] is False
    assert client.post("/api/drill/check", {"id": problem["id"], "answers": {"total": "9"}})["correct"] is True

    events = client.sse("/api/bank/submit", {"id": "F01", "text": "my proof"})
    assert [name for name, _ in events] == ["done"]
    done = events[0][1]
    assert done["manual"] is True and done["suggested"] is None and done["faults"] == []
    assert done["help_before"] == "none" and done["self_grade"] is None
    assert client.get("/api/bank/item?id=F01")["review"]["attempt_id"] == done["attempt_id"]
    assert client.get("/api/chat/history?id=F01") == {"messages": [], "earlier": 0, "replying": False}
    assert client.post("/api/reveal", {"id": "F01"})
    graded = client.post("/api/self-grade", {"attempt_id": done["attempt_id"], "outcome": "pass"})
    assert graded == {"id": "F01", "part": None, "status": "passed-independent"}
    part = client.sse("/api/bank/submit", {"id": "A3-01-O", "part": "a", "text": "**True.**"})[-1][1]
    assert part["manual"] is True and part["part"] == "a" and part["status"] == "never"
    stats = {row["pattern"]: row for row in client.get("/api/stats")["patterns"]}
    assert (stats["P01"]["attempts"], stats["P01"]["passes"]) == (1, 1)


def test_tutor_off_answers_tutor_routes_as_unavailable(off_client):
    client = off_client
    for method, path, body in [
        ("POST", "/api/chat", {"id": "F01", "message": "help"}),
        ("GET", "/api/tutor/models", None),
        ("POST", "/api/tutor/model", {"provider": "p", "modelId": "m"}),
    ]:
        status, data = client.request(method, path, body)
        assert status == 503 and "turned off" in json.loads(data)["error"], path
    assert client.events(client.request("GET", "/api/chat/live?id=F01")[1]) == [("idle", {})]
    assert client.post("/api/chat/stop", {"id": "F01"}) == {"stopping": False}
