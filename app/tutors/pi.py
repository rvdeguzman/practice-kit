"""Pi RPC tutor, with a persisted session file for each question."""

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


class _Child:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.dead = False
        self.waiters: dict[str, queue.Queue] = {}
        self.sink: queue.Queue | None = None


class PiTutor:
    """One long-lived pi child; serialized commands and question-local conversations."""

    CALL_TIMEOUT = 30.0
    ABORT_TIMEOUT = 15.0

    def __init__(
        self, command: Sequence[str], system_prompt: str, session_root: Path, log_path: Path, model: str | None
    ):
        self._session_root = session_root.resolve()
        self._log_path = log_path
        self._command = [
            *command,
            "--mode", "rpc",
            "--no-tools", "--no-mcp", "--no-extensions", "--no-skills",
            "--no-context-files", "--no-prompt-templates", "--no-themes", "--no-approve",
            "--session-dir", str(self._session_root),
            "--system-prompt", system_prompt,
            *(["--model", model] if model else []),
        ]
        self.model: dict | None = None
        self._child: _Child | None = None
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._closed = False

    @property
    def running(self) -> bool:
        child = self._child
        return child is not None and not child.dead and child.proc.poll() is None

    def warm(self) -> None:
        with self._lock:
            try:
                self._ensure()
            except TutorError:
                pass

    @staticmethod
    def _end(child: _Child) -> None:
        try:
            child.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            child.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.proc.kill()
            child.proc.wait()

    def close(self) -> None:
        self._closed = True
        if self._child is not None:
            self._end(self._child)

    def stop_child(self) -> None:
        with self._lock:
            child, self._child = self._child, None
            if child is not None:
                self._end(child)

    def _ensure(self) -> _Child:
        if self._closed:
            raise TutorError("The tutor is shut down.")
        if self.running:
            return self._child
        self._session_root.mkdir(parents=True, exist_ok=True)
        try:
            with self._log_path.open("ab") as log:
                proc = subprocess.Popen(
                    self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=log, cwd=self._session_root,
                )
        except OSError as error:
            raise TutorError(f"Could not start the tutor ({self._command[0]}): {error}") from error
        child = _Child(proc)
        threading.Thread(target=self._read, args=(child,), daemon=True, name="pi-reader").start()
        try:
            # Pi has no ready event: a correlated state response is the startup handshake.
            model = self._call(child, "get_state").get("model") or {}
            if self.model is None and model.get("provider") and model.get("id"):
                self.model = {"provider": model["provider"], "modelId": model["id"]}
        except TutorError:
            self._end(child)
            raise
        self._child = child
        return child

    @staticmethod
    def _read(child: _Child) -> None:
        try:
            for line in child.proc.stdout:
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue
                if frame.get("type") == "response":
                    waiter = child.waiters.get(frame.get("id"))
                    if waiter is not None:
                        waiter.put(frame)
                else:
                    sink = child.sink
                    if sink is not None and frame.get("type") in ("message_update", "message_end", "agent_settled", "auto_retry_end"):
                        sink.put(frame)
        finally:
            child.dead = True
            for waiter in list(child.waiters.values()):
                waiter.put({"type": "dead"})
            sink = child.sink
            if sink is not None:
                sink.put({"type": "dead"})

    @staticmethod
    def _send(child: _Child, frame: dict) -> None:
        try:
            child.proc.stdin.write((json.dumps(frame) + "\n").encode())
            child.proc.stdin.flush()
        except (OSError, ValueError) as error:
            raise TutorError("The tutor process exited; send again to restart it.") from error

    def _register(self, child: _Child) -> tuple[str, queue.Queue]:
        request_id = f"r{next(self._ids)}"
        events: queue.Queue = queue.Queue()
        child.waiters[request_id] = events
        if child.dead:
            events.put({"type": "dead"})
        return request_id, events

    def _call(self, child: _Child, command: str, *, timeout: float | None = None, **fields) -> dict:
        request_id, events = self._register(child)
        try:
            self._send(child, {"id": request_id, "type": command, **fields})
            try:
                frame = events.get(timeout=self.CALL_TIMEOUT if timeout is None else timeout)
            except queue.Empty:
                child.proc.kill()
                child.proc.wait()
                raise TutorError(f"The tutor process did not respond; see {self._log_path}.") from None
            if frame["type"] == "dead":
                raise TutorError("The tutor process exited; send again to restart it.")
            if not frame.get("success"):
                raise TutorError(frame.get("error") or "The tutor operation failed.")
            return frame.get("data") or {}
        finally:
            del child.waiters[request_id]

    def models(self, query: str = "") -> dict:
        with self._lock:
            rows = self._call(self._ensure(), "get_available_models")["models"]
            terms = query.casefold().split()
            matches = [
                {"provider": row["provider"], "id": row["id"], "name": row.get("name") or row["id"]}
                for row in rows
                if all(term in f'{row["provider"]}/{row["id"]} {row.get("name", "")}'.casefold() for term in terms)
            ]
            return {"current": self.model, "total": len(matches), "models": matches[:100]}

    def select_model(self, provider: str, model_id: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise TutorBusy("Wait for the tutor's reply to finish before changing models.")
        try:
            model = self._call(self._ensure(), "set_model", provider=provider, modelId=model_id)
            self.model = {"provider": model["provider"], "modelId": model["id"]}
            return self.model
        finally:
            self._lock.release()

    def stream(
        self, qid: str, message: str, images: Sequence[tuple[str, bytes]] = ()
    ) -> Iterator[str | None]:
        with self._lock:
            child = self._ensure()
            directory = self._session_root / qid
            directory.mkdir(parents=True, exist_ok=True)
            opened = self._call(child, "switch_session", sessionPath=str(directory / "session.jsonl"))
            if opened.get("cancelled"):
                raise TutorError("Could not open the tutor thread: cancelled")
            # Loading a question restores its saved model; the pool's selection takes precedence.
            if self.model is not None:
                self._call(child, "set_model", **self.model)
            request_id, events = self._register(child)
            child.sink = events
            settled = False
            error = None
            try:
                self._send(child, {
                    "id": request_id, "type": "prompt", "message": message,
                    "images": [
                        {"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode()}
                        for mime, data in images
                    ],
                })
                while True:
                    try:
                        frame = events.get(timeout=base.HEARTBEAT)
                    except queue.Empty:
                        yield None
                        continue
                    kind = frame["type"]
                    if kind == "message_update":
                        update = frame.get("assistantMessageEvent") or {}
                        if update.get("type") == "text_delta" and update.get("delta"):
                            yield update["delta"]
                    elif kind == "response":
                        if not frame.get("success"):
                            settled = True
                            raise TutorError(frame.get("error") or "The tutor rejected the message.")
                        if (frame.get("data") or {}).get("disposition") == "handled":
                            settled = True
                            return
                    elif kind == "message_end":
                        reply = frame.get("message") or {}
                        if reply.get("role") == "assistant":
                            error = (reply.get("errorMessage") or "The model call failed.") if reply.get("stopReason") in ("error", "aborted") else None
                    elif kind == "auto_retry_end" and not frame.get("success"):
                        error = frame.get("finalError") or "The model call failed."
                    elif kind == "agent_settled":
                        settled = True
                        if frame.get("aborted"):
                            raise TutorError("The reply was stopped.")
                        if error:
                            raise TutorError(error)
                        return
                    elif kind == "dead":
                        settled = True
                        raise TutorError("The tutor process exited; send again to restart it.")
            finally:
                if not settled:
                    try:
                        # Its response guarantees idle, even if agent_end preceded cancellation.
                        self._call(child, "abort", timeout=self.ABORT_TIMEOUT)
                    except TutorError:
                        if child.proc.poll() is None:
                            child.proc.kill()
                            child.proc.wait()
                child.sink = None
                del child.waiters[request_id]
