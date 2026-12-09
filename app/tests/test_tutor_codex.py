import base64
import json
import sys
from pathlib import Path

import pytest

from app.tutors import base
from app.tutors.base import TutorBusy, TutorError
from app.tutors.codex import CodexTutor


FAKE = Path(__file__).parent / "fakes" / "fake_codex.py"


@pytest.fixture
def tutor_factory(tmp_path, monkeypatch):
    log = tmp_path / "wire.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setattr(base, "HEARTBEAT", 0.01)
    tutors = []

    def create(model=None):
        tutor = CodexTutor((sys.executable, str(FAKE)), "Tutor prompt " * 2000,
                           tmp_path / "sessions", tmp_path / "stderr.log", model)
        tutors.append(tutor)
        return tutor

    yield create, log, tmp_path / "sessions"
    for tutor in tutors:
        tutor.close()


def frames(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


def reply(tutor, qid, message, images=()):
    return "".join(part for part in tutor.stream(qid, message, images) if part is not None)


def test_deltas_images_and_no_tools(tutor_factory):
    create, log, root = tutor_factory
    tutor = create()
    parts = list(tutor.stream("q1", "help", [("image/png", b"student photo")]))
    assert [part for part in parts if part is not None] == [
        "Look at ", "step 2.", " [previous=none; images=1; model=fake-1]",
    ]
    records = frames(log)
    command = records[0]
    assert command["argv"][:3] == ["app-server", "--listen", "stdio://"]
    settings = command["argv"][4::2]
    for setting in (
        "features.shell_tool=false", "features.apps=false", "features.hooks=false", "features.plugins=false",
        'sandbox_mode="read-only"', 'approval_policy="never"', 'web_search="disabled"',
        "project_doc_max_bytes=0", "mcp_servers={}", "skills.include_instructions=false",
        "skills.bundled.enabled=false", "features.skip_host_skill_discovery=true",
    ):
        assert setting in settings
    assert command["cwd"] == command["home"] == str(root / "q1")
    assert command["codex_home"] == str(root / "q1" / ".codex")
    opened = next(record for record in records if record.get("method") == "thread/start")
    assert opened["params"]["baseInstructions"] == "Tutor prompt " * 2000
    assert opened["params"]["sandbox"] == "read-only"
    turn = next(record for record in records if record.get("method") == "turn/start")
    assert turn["params"]["input"][1] == {
        "type": "image", "url": "data:image/png;base64," + base64.b64encode(b"student photo").decode(),
    }


def test_conversation_survives_pool_handoff_and_questions_stay_separate(tutor_factory):
    create, log, root = tutor_factory
    first = create()
    assert "previous=none" in reply(first, "q1", "first question")
    assert "previous=first question" in reply(first, "q1", "followup")
    first.stop_child()
    second = create()
    assert "previous=followup" in reply(second, "q1", "from fresh instance")
    assert "previous=none" in reply(second, "q2", "other question")
    assert "previous=from fresh instance" in reply(second, "q1", "back again")
    assert (root / "q1" / "thread-id").read_text() != (root / "q2" / "thread-id").read_text()
    methods = [record.get("method") for record in frames(log)]
    assert methods.count("thread/start") == 2
    assert methods.count("thread/resume") == 3


def test_heartbeat_while_silent(tutor_factory):
    create, _, _ = tutor_factory
    parts = list(create().stream("q1", "FAKE-PAUSE"))
    assert None in parts
    assert "Look at step 2." in "".join(part for part in parts if part is not None)


def test_closing_generator_interrupts_and_next_turn_has_no_tail(tutor_factory):
    create, log, _ = tutor_factory
    tutor = create()
    turn = tutor.stream("q1", "FAKE-SLOW")
    assert next(turn) == "first "
    with pytest.raises(TutorBusy):
        tutor.select_model("openai", "fake-2")
    turn.close()
    assert "discarded" not in reply(tutor, "q1", "next")
    assert any(frame.get("method") == "turn/interrupt" for frame in frames(log))


@pytest.mark.parametrize(("message", "match"), [
    ("FAKE-ERROR", "boom"), ("FAKE-DIE", "exited"), ("FAKE-REJECT", "rejected"),
])
def test_cli_errors_and_death_are_tutor_errors(tutor_factory, message, match):
    create, _, _ = tutor_factory
    tutor = create()
    with pytest.raises(TutorError, match=match):
        list(tutor.stream("q1", message))
    assert "Look at step 2." in reply(tutor, "q1", "try again")


def test_models_listing_filtering_selection_and_pool_copy(tutor_factory):
    create, _, _ = tutor_factory
    tutor = create()
    assert tutor.models() == {
        "current": {"provider": "openai", "modelId": "fake-1"}, "total": 2,
        "models": [{"provider": "openai", "id": "fake-1", "name": "Fake one"},
                   {"provider": "openai", "id": "fake-2", "name": "Fake two"}],
    }
    filtered = tutor.models("TWO")
    assert filtered["total"] == 1
    assert filtered["models"][0]["id"] == "fake-2"
    assert tutor.models("nothing")["models"] == []
    for provider, model in [("other", "fake-1"), ("openai", "missing")]:
        with pytest.raises(TutorError, match="Model not found"):
            tutor.select_model(provider, model)
    tutor.select_model("openai", "fake-2")
    assert "model=fake-2" in reply(tutor, "q1", "selected")
    other = create()
    other.model = tutor.model
    assert "model=fake-2" in reply(other, "q1", "handoff")
    initial = create("fake-2")
    assert "model=fake-2" in reply(initial, "q2", "initial model")


def test_models_paginate_and_limit_rows(tutor_factory, monkeypatch):
    create, _, _ = tutor_factory
    monkeypatch.setenv("FAKE_CODEX_MANY_MODELS", "1")
    tutor = create()
    result = tutor.models()
    assert result["total"] == 107
    assert len(result["models"]) == 100
    assert tutor.models("fake-107")["models"] == [{"provider": "openai", "id": "fake-107", "name": "Fake 107"}]
    tutor.select_model("openai", "fake-107")
    assert "model=fake-107" in reply(tutor, "q1", "last model")


def test_approval_requests_are_declined(tutor_factory):
    create, log, _ = tutor_factory
    assert "Look at step 2." in reply(create(), "q1", "FAKE-APPROVAL")
    denials = [frame["result"] for frame in frames(log) if str(frame.get("id", "")).startswith("approval-")]
    assert denials == [{"decision": "decline"}, {"decision": "decline"}, {"permissions": {}, "scope": "turn"}]


def test_stop_child_warm_and_closed_lifecycle(tutor_factory):
    create, _, _ = tutor_factory
    tutor = create()
    assert not tutor.running
    tutor.warm()
    assert tutor.running
    tutor.stop_child()
    assert not tutor.running
    assert "Look at step 2." in reply(tutor, "q1", "restarted")
    tutor.close()
    assert not tutor.running
    with pytest.raises(TutorError, match="shut down"):
        list(tutor.stream("q1", "closed"))
