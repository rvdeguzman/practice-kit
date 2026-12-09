"""What every tutor backend provides.  `app.tutor.TutorPool` runs several instances of one backend.

A backend wraps one agent CLI (omp, pi, Claude Code, Codex) and answers one prompt at a time.
Every question is its own conversation, kept under `<session_root>/<question id>/`, so a thread
survives app restarts and whichever instance answers it.  The CLI runs with no tools: the
tutor only writes text.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Protocol, Sequence

HEARTBEAT = 1.0  # seconds between None yields while the model is silent; tests shorten it

Model = dict  # {"provider": str, "modelId": str}


class TutorError(Exception):
    """The tutor could not answer; the message is safe to show the student."""


class TutorBusy(TutorError):
    """A model change cannot interrupt a reply."""


class Tutor(Protocol):
    model: Model | None  # the selected model; the pool copies a selection to every instance

    def __init__(
        self, command: Sequence[str], system_prompt: str, session_root: Path, log_path: Path, model: str | None
    ) -> None:
        """`command` is the CLI's executable (and leading arguments) without the backend's own flags.
        `model` is the initial model id from PRACTICE_MODEL; None keeps the CLI's default."""

    @property
    def running(self) -> bool:
        """A live process holds memory; backends that start a process per turn are never running between turns."""

    def warm(self) -> None:
        """Get ready for the first prompt; failures surface on that prompt instead."""

    def close(self) -> None: ...

    def stop_child(self) -> None:
        """Free an idle process; the next call starts a fresh one."""

    def stream(self, qid: str, message: str, images: Sequence[tuple[str, bytes]] = ()) -> Iterator[str | None]:
        """Yield the reply's text deltas, and None at least every HEARTBEAT seconds while the model is silent.

        `images` are (mime type, raw bytes).  Raises TutorError on failure.  Closing the generator
        early (the student pressed Stop) aborts the turn before it returns."""

    def models(self, query: str = "") -> dict:
        """{"current": Model | None, "total": int, "models": [{"provider", "id", "name"}]}, at most 100 rows."""

    def select_model(self, provider: str, model_id: str) -> Model:
        """Switch models for later prompts; TutorError when the CLI rejects the model."""
