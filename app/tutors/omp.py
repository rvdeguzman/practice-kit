"""omp backend: one long-lived `omp --mode rpc` child, one prompt at a time.

Each question is its own omp thread (`open_session` on `<session_root>/<question id>`).
"""

from __future__ import annotations

import base64
import itertools
import json
import queue
import subprocess
import threading
from pathlib import Path
from typing import Iterator, Sequence

from . import base
from .base import TutorBusy, TutorError


class _ChildGone(Exception):
    pass


class _Child:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.ready = threading.Event()
        self.dead = False
        self.write_lock = threading.Lock()
        self.waiters: dict[str, queue.Queue] = {}  # request id -> frames for it
        self.sink: queue.Queue | None = None  # the running prompt's queue; receives text deltas


class OmpTutor:
    """One supervised `omp --mode rpc` child; one prompt at a time."""

    CALL_TIMEOUT = 30.0
    READY_TIMEOUT = 60.0
    ABORT_TIMEOUT = 15.0

    def __init__(
        self, command: Sequence[str], system_prompt: str, session_root: Path, log_path: Path, model: str | None
    ):
        self._command = [
            *command,
            "--mode", "rpc",
            "--no-tools", "--no-skills", "--no-rules", "--no-extensions", "--no-lsp", "--no-context-files",
            "--session-dir", str(session_root),
            "--system-prompt", system_prompt,
            *(["--model", model] if model else []),
        ]  # fmt: skip
        self._session_root = session_root
        self._log_path = log_path
        self._lock = threading.Lock()  # serialises prompts and child (re)starts
        self._child: _Child | None = None
        self.model: dict | None = None  # {"provider", "modelId"}, retained across child restarts
        self._ids = itertools.count(1)
        self._closed = False

    # lifecycle ------------------------------------------------------------------------

    def warm(self) -> None:
        """Start the child ahead of the first prompt; failures surface on that prompt instead."""
        with self._lock:
            try:
                self._ensure()
            except TutorError:
                pass

    def close(self) -> None:
        self._closed = True
        if self._child is not None:
            self._end(self._child)

    def stop_child(self) -> None:
        """End the process to free its memory; the next call starts a fresh one."""
        with self._lock:
            child, self._child = self._child, None
            if child is not None:
                self._end(child)

    @property
    def running(self) -> bool:
        child = self._child
        return child is not None and not child.dead and child.proc.poll() is None

    @staticmethod
    def _end(child: _Child) -> None:
        try:
            child.proc.stdin.close()
        except OSError:
            pass
        try:
            child.proc.wait(5)
        except subprocess.TimeoutExpired:
            child.proc.kill()

    def _ensure(self) -> _Child:
        child = self._child
        if child is not None and not child.dead and child.proc.poll() is None:
            return child
        if self._closed:
            raise TutorError("The tutor is shut down.")
        self._session_root.mkdir(parents=True, exist_ok=True)
        try:
            with open(self._log_path, "ab") as log:
                proc = subprocess.Popen(
                    self._command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log,
                    cwd=self._session_root,
                )
        except OSError as error:
            raise TutorError(f"Could not start the tutor ({self._command[0]}): {error}") from error
        child = _Child(proc)
        threading.Thread(target=self._read, args=(child,), daemon=True, name="omp-reader").start()
        if not child.ready.wait(self.READY_TIMEOUT) or child.dead:
            proc.kill()
            raise TutorError(f"The tutor process did not start; see {self._log_path}.")
        try:
            # Deltas only: full snapshots repeat the whole message in every frame.
            self._call(child, "set_event_filter", events=["message_update"], messageUpdates="delta")
            model = (self._call(child, "get_state").get("data") or {}).get("model") or {}
        except _ChildGone as error:
            raise TutorError(f"The tutor process exited during startup; see {self._log_path}.") from error
        if self.model is not None:
            try:
                self._model_call(child, "set_model", **self.model)
            except TutorError:
                proc.kill()
                raise
        elif model.get("provider") and model.get("id"):
            self.model = {"provider": model["provider"], "modelId": model["id"]}
        self._child = child
        return child

    def _model_call(self, child: _Child, command: str, **fields) -> dict:
        try:
            result = self._call(child, command, **fields)
        except _ChildGone:
            raise TutorError("The tutor process exited; try again to restart it.") from None
        if not result.get("success"):
            raise TutorError(result.get("error") or "The model operation failed.")
        return result.get("data") or {}

    def models(self, query: str = "") -> dict:
        with self._lock:
            child = self._ensure()
            data = self._model_call(child, "get_model_picker", query=query, limit=100)
            return {
                "current": self.model,
                "total": data["total"],
                "models": [
                    {"provider": model["provider"], "id": model["id"], "name": model.get("name") or model["id"]}
                    for model in data["rows"]
                ],
            }

    def select_model(self, provider: str, model_id: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise TutorBusy("Wait for the tutor's reply to finish before changing models.")
        try:
            child = self._ensure()
            model = self._model_call(child, "set_model", provider=provider, modelId=model_id)
            self.model = {"provider": model["provider"], "modelId": model["id"]}
            return self.model
        finally:
            self._lock.release()

    # wire -----------------------------------------------------------------------------

    def _read(self, child: _Child) -> None:
        for line in child.proc.stdout:
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            kind = frame.get("type")
            if kind == "ready":
                child.ready.set()
            elif kind in ("response", "prompt_result"):
                waiter = child.waiters.get(frame.get("id"))
                if waiter is not None:
                    waiter.put(frame)
            elif kind == "message_update":
                event = frame.get("assistantMessageEvent") or {}
                sink = child.sink
                if sink is not None and event.get("type") == "text_delta" and event.get("delta"):
                    sink.put({"type": "delta", "text": event["delta"]})
        child.dead = True
        child.ready.set()
        for waiter in list(child.waiters.values()):
            waiter.put({"type": "dead"})

    def _send(self, child: _Child, frame: dict) -> None:
        data = (json.dumps(frame) + "\n").encode()
        try:
            with child.write_lock:
                child.proc.stdin.write(data)
                child.proc.stdin.flush()
        except (OSError, ValueError) as error:
            raise _ChildGone() from error

    def _register(self, child: _Child) -> tuple[str, queue.Queue]:
        request_id = f"r{next(self._ids)}"
        waiter: queue.Queue = queue.Queue()
        child.waiters[request_id] = waiter
        if child.dead:  # the reader may have drained the waiters just before this one was added
            waiter.put({"type": "dead"})
        return request_id, waiter

    def _call(self, child: _Child, command: str, **fields) -> dict:
        """Send a command and return its response frame (success or not)."""
        request_id, waiter = self._register(child)
        try:
            self._send(child, {"id": request_id, "type": command, **fields})
            try:
                frame = waiter.get(timeout=self.CALL_TIMEOUT)
            except queue.Empty:
                child.proc.kill()
                raise _ChildGone() from None
            if frame["type"] == "dead":
                raise _ChildGone()
            return frame
        finally:
            del child.waiters[request_id]

    def _open(self, qid: str) -> _Child:
        """A live child bound to the question's thread; restarts the child once if it has died."""
        for last_try in (False, True):
            child = self._ensure()
            try:
                opened = self._call(
                    child, "open_session", sessionDir=str(self._session_root / qid), **(self.model or {})
                )
            except _ChildGone:
                if last_try:
                    raise TutorError(f"The tutor process keeps exiting; see {self._log_path}.") from None
                continue
            if not opened.get("success") or (opened.get("data") or {}).get("cancelled"):
                raise TutorError(f"Could not open the tutor thread: {opened.get('error') or 'cancelled'}")
            return child
        raise AssertionError("unreachable")

    # prompts --------------------------------------------------------------------------

    def stream(
        self, qid: str, message: str, images: Sequence[tuple[str, bytes]] = ()
    ) -> Iterator[str | None]:
        """Yield the reply's text deltas, and None as a heartbeat while the model is silent.

        `images` are (mime type, raw bytes).  Raises TutorError on failure.  Closing the
        generator early (the student pressed Stop) aborts the turn.
        """
        with self._lock:
            child = self._open(qid)
            request_id, events = self._register(child)
            child.sink = events
            settled = False
            try:
                try:
                    self._send(
                        child,
                        {
                            "id": request_id,
                            "type": "prompt",
                            "message": message,
                            "images": [
                                {"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode()}
                                for mime, data in images
                            ],
                        },
                    )
                except _ChildGone:
                    settled = True
                    raise TutorError("The tutor process exited; send again to restart it.") from None
                while True:
                    try:
                        frame = events.get(timeout=base.HEARTBEAT)
                    except queue.Empty:
                        yield None
                        continue
                    kind = frame["type"]
                    if kind == "delta":
                        yield frame["text"]
                    elif kind == "response":
                        if not frame.get("success"):
                            settled = True
                            raise TutorError(frame.get("error") or "The tutor rejected the message.")
                        if (frame.get("data") or {}).get("agentInvoked") is False:
                            settled = True
                            return
                    elif kind == "prompt_result":
                        settled = True
                        status = frame.get("status")
                        if status == "completed":
                            return
                        if status == "aborted":
                            raise TutorError("The reply was stopped.")
                        raise TutorError((frame.get("error") or {}).get("message") or "The model call failed.")
                    else:  # dead
                        settled = True
                        raise TutorError("The tutor process exited; send again to restart it.")
            finally:
                if not settled:
                    self._abort(child, request_id, events)
                child.sink = None
                del child.waiters[request_id]

    def _abort(self, child: _Child, request_id: str, events: queue.Queue) -> None:
        """Stop the running turn and wait for it to settle, so its tail cannot leak into the next one."""
        try:
            self._send(child, {"type": "abort"})
            while True:
                frame = events.get(timeout=self.ABORT_TIMEOUT)
                if frame["type"] == "dead" or (frame["type"] == "prompt_result" and frame.get("id") == request_id):
                    return
        except (_ChildGone, queue.Empty):
            child.proc.kill()


