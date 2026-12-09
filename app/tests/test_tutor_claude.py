from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import pytest

from app.tutors import base
from app.tutors.base import TutorBusy, TutorError
from app.tutors.claude import ClaudeTutor


@pytest.fixture
def tutor_factory(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "HEARTBEAT", 0.01)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "commands.jsonl"))
    tutors = []

    def create(model=None, command=None):
        tutor = ClaudeTutor(
            command or (sys.executable, str(Path(__file__).parent / "fakes" / "fake_claude.py")),
            "Tutor system prompt " + "cheat sheet " * 2000,
            tmp_path / "sessions", tmp_path / "claude.log", model,
        )
        tutors.append(tutor)
        return tutor

    yield create
    for tutor in tutors:
        tutor.close()


def commands(tmp_path):
    return [json.loads(line) for line in (tmp_path / "commands.jsonl").read_text().splitlines()]


def reply(tutor, qid="q1", message="Explain", images=()):
    return "".join(piece for piece in tutor.stream(qid, message, images) if piece is not None)


def test_stream_deltas_only_and_no_customizations(tutor_factory, tmp_path):
    tutor = tutor_factory()
    tutor.warm()
    assert not tutor.running
    assert [piece for piece in tutor.stream("q1", "Explain") if piece is not None] == [
        "Look at ", "step 2: $x^2", " = 4$."
    ]
    assert not tutor.running
    argv = commands(tmp_path)[0]["argv"]
    for name, value in (("--tools", ""), ("--setting-sources", ""), ("--input-format", "stream-json"),
                        ("--output-format", "stream-json"), ("--permission-prompts", "none")):
        assert argv[argv.index(name) + 1] == value
    assert {"--strict-mcp-config", "--safe-mode", "--disable-slash-commands", "--no-chrome",
            "--verbose", "--include-partial-messages"}.issubset(argv)
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["disableAllHooks"] and not settings["autoMemoryEnabled"]
    assert "--bare" not in argv
    assert len(argv[argv.index("--system-prompt") + 1]) > 20000


def test_heartbeat_during_silence(tutor_factory):
    chunks = list(tutor_factory().stream("q1", "FAKE-PAUSE"))
    assert None in chunks
    assert "".join(chunk for chunk in chunks if chunk is not None) == "thinking done."


def test_heartbeat_while_cli_is_not_yet_reading_photo(tutor_factory, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_READ_DELAY", "0.1")
    stream = tutor_factory().stream("q1", "Explain", [("image/png", b"x" * 1000000)])
    assert next(stream) is None
    assert "".join(chunk for chunk in stream if chunk is not None) == "Look at step 2: $x^2 = 4$."


def test_images_and_verbatim_user_text_reach_cli(tutor_factory, tmp_path):
    image = b"\x89PNG\r\n\x1a\nstudent photo"
    reply(tutor_factory(), message="@private.txt /not-a-command", images=[("image/png", image)])
    user = commands(tmp_path)[0]["user"]
    assert user["client_composed"] is True
    assert user["message"]["content"] == [
        {"type": "text", "text": "@private.txt /not-a-command"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.b64encode(image).decode()}},
    ]


def test_sessions_survive_instance_handoff_and_stay_separate(tutor_factory, tmp_path):
    first = tutor_factory()
    reply(first, "one", "FAKE-REMEMBER pineapple")
    reply(first, "two", "FAKE-REMEMBER mango")
    first.close()
    second = tutor_factory()
    assert reply(second, "one", "FAKE-RECALL") == "pineapple"
    # The fake changes session ID on resume: the next launch must use its new ID.
    assert reply(tutor_factory(), "one", "FAKE-RECALL") == "pineapple"
    assert reply(second, "two", "FAKE-RECALL") == "mango"
    entries = commands(tmp_path)
    assert entries[0]["cwd"] == str(tmp_path / "sessions" / "one")
    assert entries[1]["cwd"] == str(tmp_path / "sessions" / "two")
    assert "--session-id" in entries[0]["argv"]
    assert "--resume" in entries[2]["argv"]
    assert entries[2]["argv"] != entries[3]["argv"]


def test_generator_close_kills_turn_and_session_remains_usable(tutor_factory, tmp_path):
    tutor = tutor_factory()
    reply(tutor, message="FAKE-REMEMBER pineapple")
    stream = tutor.stream("q1", "FAKE-SLOW")
    assert next(chunk for chunk in stream if chunk is not None) == "thinking "
    assert tutor.running
    with pytest.raises(TutorBusy):
        tutor.select_model("anthropic", "sonnet")
    pid = commands(tmp_path)[-1]["pid"]
    stream.close()
    assert not tutor.running
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert reply(tutor_factory(), message="FAKE-RECALL") == "pineapple"


def test_aborting_first_turn_retains_a_resumable_session(tutor_factory):
    tutor = tutor_factory()
    stream = tutor.stream("q1", "FAKE-SLOW")
    assert next(chunk for chunk in stream if chunk is not None) == "thinking "
    stream.close()
    assert reply(tutor_factory(), message="FAKE-RECALL") == "nothing"


@pytest.mark.parametrize("message", ["FAKE-ERROR", "FAKE-DIE", "FAKE-SUCCESS-ERROR"])
def test_cli_failure_is_tutor_error_and_next_turn_works(tutor_factory, message):
    tutor = tutor_factory()
    with pytest.raises(TutorError):
        list(tutor.stream("q1", message))
    assert not tutor.running
    assert reply(tutor) == "Look at step 2: $x^2 = 4$."


def test_models_filter_custom_selection_and_pool_copy(tutor_factory, tmp_path):
    tutor = tutor_factory("haiku")
    catalog = tutor.models()
    assert catalog["current"] == {"provider": "anthropic", "modelId": "haiku"}
    assert {"haiku", "sonnet", "opus"}.issubset({row["id"] for row in catalog["models"]})
    assert catalog["total"] == len(catalog["models"]) <= 100
    filtered = tutor.models("SONNET")
    assert all("sonnet" in row["id"] for row in filtered["models"])
    assert tutor.models("my-custom-model")["models"] == [
        {"provider": "anthropic", "id": "my-custom-model", "name": "my-custom-model"}
    ]
    selected = tutor.select_model("anthropic", "sonnet")
    reply(tutor)
    other = tutor_factory("haiku")
    other.model = selected
    reply(other)
    for entry in commands(tmp_path):
        argv = entry["argv"]
        assert argv[argv.index("--model") + 1] == "sonnet"
    with pytest.raises(TutorError):
        tutor.select_model("other", "sonnet")
    with pytest.raises(TutorError):
        tutor.select_model("anthropic", " ")
    tutor.select_model("anthropic", "invalid-model")
    with pytest.raises(TutorError):
        reply(tutor)


def test_stop_child_allows_restart_close_does_not(tutor_factory):
    tutor = tutor_factory()
    reply(tutor)
    tutor.stop_child()
    assert reply(tutor) == "Look at step 2: $x^2 = 4$."
    tutor.close()
    with pytest.raises(TutorError):
        reply(tutor)


def test_missing_cli_is_tutor_error(tutor_factory):
    with pytest.raises(TutorError):
        reply(tutor_factory(command=("/definitely/missing/claude",)))
