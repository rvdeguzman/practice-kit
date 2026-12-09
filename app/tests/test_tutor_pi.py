import base64
import json
from pathlib import Path
import sys

import pytest

from app.tutors import base
from app.tutors.base import TutorBusy, TutorError
from app.tutors.pi import PiTutor


@pytest.fixture
def factory(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_LOG", str(tmp_path / "wire.jsonl"))
    monkeypatch.setattr(base, "HEARTBEAT", 0.01)
    tutors = []

    def make(model=None, command=None):
        tutor = PiTutor(
            command or (sys.executable, str(Path(__file__).parent / "fakes" / "fake_pi.py")),
            "You are a tutor. " * 1500,
            tmp_path / "sessions", tmp_path / "pi.log", model,
        )
        tutors.append(tutor)
        return tutor

    yield make
    for tutor in tutors:
        tutor.close()


def text(tutor, qid, message, images=()):
    return "".join(part for part in tutor.stream(qid, message, images) if part is not None)


def frames(tmp_path):
    return [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]


def test_streams_only_text_deltas_and_waits_for_settled(factory):
    parts = list(factory().stream("q1", "hello"))
    assert [part for part in parts if part is not None] == [
        "Reply: ", "hello", " [previous=;model=fake-1;images=0]",
    ]


def test_heartbeat_while_silent(factory):
    stream = factory().stream("q1", "FAKE-PAUSE")
    try:
        assert next(stream) is None
        assert "".join(part for part in stream if part is not None).startswith("Reply: FAKE-PAUSE")
    finally:
        stream.close()


def test_images_arrive_unchanged(factory, tmp_path):
    assert "images=2" in text(factory(), "q1", "photo", [("image/png", b"\x89PNG\x00"), ("image/jpeg", b"jpeg")])
    prompt = next(frame for frame in frames(tmp_path) if frame.get("type") == "prompt")
    assert prompt["images"] == [
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(b"\x89PNG\x00").decode()},
        {"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(b"jpeg").decode()},
    ]


def test_question_history_persists_across_pool_handoffs(factory, tmp_path):
    first = factory()
    assert "previous=;" in text(first, "q1", "pineapple")
    assert "previous=pineapple;" in text(first, "q1", "same instance")
    second = factory()
    assert "previous=pineapple|same instance;" in text(second, "q1", "fresh instance")
    assert "previous=;" in text(second, "q2", "different question")
    assert "previous=pineapple|same instance|fresh instance;" in text(first, "q1", "return")
    assert (tmp_path / "sessions" / "q1" / "session.jsonl").is_file()
    assert (tmp_path / "sessions" / "q2" / "session.jsonl").is_file()


@pytest.mark.parametrize("message", ["FAKE-SLOW", "FAKE-IGNORE-ABORT"])
def test_generator_close_aborts_or_kills_and_next_turn_works(factory, tmp_path, message):
    tutor = factory()
    tutor.ABORT_TIMEOUT = 0.05
    stream = tutor.stream("q1", message)
    while next(stream) is None:
        pass
    with pytest.raises(TutorBusy):
        tutor.select_model("fake", "fake-2")
    stream.close()
    assert any(frame.get("type") == "abort" for frame in frames(tmp_path))
    assert text(tutor, "q1", "next") == "Reply: next [previous=;model=fake-1;images=0]"


@pytest.mark.parametrize("message,error", [("FAKE-ERROR", "provider boom"), ("FAKE-REJECT", "rejected"), ("FAKE-DIE", "exited")])
def test_errors_and_cli_death_raise_and_allow_next_turn(factory, message, error):
    tutor = factory()
    with pytest.raises(TutorError, match=error):
        text(tutor, "q1", message)
    assert text(tutor, "q1", "retry").startswith("Reply: retry")


def test_successful_retry_does_not_surface_intermediate_error(factory):
    assert text(factory(), "q1", "FAKE-RETRY").startswith("Reply: FAKE-RETRY")


def test_models_filter_limit_select_and_pool_copy(factory):
    tutor = factory()
    all_models = tutor.models()
    assert all_models["total"] == 107
    assert len(all_models["models"]) == 100
    assert tutor.models("FAKE TWO")["models"] == [{"provider": "fake", "id": "fake-2", "name": "Fake two"}]
    assert tutor.models("missing")["total"] == 0
    chosen = tutor.select_model("fake", "fake-2")
    assert chosen == {"provider": "fake", "modelId": "fake-2"}
    assert tutor.models()["current"] == chosen
    assert "model=fake-2" in text(tutor, "q1", "first")
    other = factory()
    other.model = chosen
    assert "model=fake-2" in text(other, "q2", "pooled")
    other.stop_child()
    assert not other.running
    assert "model=fake-2" in text(other, "q1", "restarted")
    with pytest.raises(TutorError, match="Model not found"):
        tutor.select_model("fake", "missing")
    assert tutor.model == chosen


def test_initial_model_and_saved_session_cannot_override_selection(factory):
    tutor = factory("fake/fake-2")
    assert "model=fake-2" in text(tutor, "q1", "first")
    tutor.select_model("fake", "fake-1")
    assert "model=fake-1" in text(tutor, "q1", "changed")


def test_disables_tools_and_ambient_resources_and_passes_long_prompt(factory, tmp_path):
    tutor = factory()
    tutor.warm()
    assert tutor.running
    argv = frames(tmp_path)[0]["argv"]
    for flag in ("--no-tools", "--no-mcp", "--no-extensions", "--no-skills", "--no-context-files", "--no-prompt-templates", "--no-themes", "--no-approve"):
        assert flag in argv
    assert argv[argv.index("--system-prompt") + 1] == "You are a tutor. " * 1500
    tutor.close()
    assert not tutor.running
    with pytest.raises(TutorError, match="shut down"):
        text(tutor, "q1", "closed")


def test_warm_start_failure_is_reported_on_prompt(factory):
    tutor = factory(command=("/nonexistent-practice-pi",))
    tutor.warm()
    assert not tutor.running
    with pytest.raises(TutorError, match="Could not start"):
        text(tutor, "q1", "hello")
