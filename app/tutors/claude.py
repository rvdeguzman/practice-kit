"""Claude Code print-mode backend; native transcripts are keyed by each question's cwd."""

from __future__ import annotations

import base64
import json
import queue
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Iterator, Sequence

from . import base
from .base import TutorBusy, TutorError


# Claude Code has no model-list command. Aliases are stable; full IDs are also accepted.
_MODELS = (
    ("default", "Account default"),
    ("haiku", "Claude Haiku (latest)"),
    ("sonnet", "Claude Sonnet (latest)"),
    ("opus", "Claude Opus (latest)"),
    ("claude-haiku-5-5", "Claude Haiku 5.5"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
    ("claude-opus-5-5", "Claude Opus 5.5"),
    ("claude-haiku-4-5-20251001", "Claude Haiku 4.5"),
)


class ClaudeTutor:
    def __init__(
        self, command: Sequence[str], system_prompt: str, session_root: Path, log_path: Path, model: str | None
    ) -> None:
        self._command = [
            *command,
            "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--system-prompt", system_prompt,
            "--tools", "", "--strict-mcp-config", "--safe-mode", "--setting-sources", "",
            "--disable-slash-commands", "--no-chrome", "--permission-prompts", "none",
            "--settings", '{"disableAllHooks":true,"autoMemoryEnabled":false}',
        ]
        self._session_root = session_root
        self._log_path = log_path
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._closed = False
        self.model = {"provider": "anthropic", "modelId": model} if model else None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def warm(self) -> None:
        # Print-mode processes need a question-specific working directory and a prompt.
        pass

    def close(self) -> None:
        self._closed = True
        if self._proc is not None:
            self._end(self._proc)

    def stop_child(self) -> None:
        with self._lock:
            if self._proc is not None:
                self._end(self._proc)

    @staticmethod
    def _end(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def models(self, query: str = "") -> dict:
        query = query.strip()
        rows = [
            {"provider": "anthropic", "id": model_id, "name": name}
            for model_id, name in _MODELS
            if query.casefold() in f"anthropic/{model_id} {name}".casefold()
        ]
        if query and not rows:
            rows = [{"provider": "anthropic", "id": query, "name": query}]
        return {"current": self.model or {"provider": "anthropic", "modelId": "default"}, "total": len(rows), "models": rows}

    def select_model(self, provider: str, model_id: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise TutorBusy("Wait for the tutor's reply to finish before changing models.")
        try:
            if self._closed:
                raise TutorError("The tutor is shut down.")
            if provider != "anthropic" or not model_id.strip():
                raise TutorError("Choose an Anthropic model name or alias.")
            # --model accepts custom IDs; Claude validates availability on the next request.
            self.model = {"provider": provider, "modelId": model_id.strip()}
            return self.model
        finally:
            self._lock.release()

    @staticmethod
    def _read(proc: subprocess.Popen, events: queue.Queue, payload: bytes) -> None:
        try:
            with proc.stdin:
                proc.stdin.write(payload)
            for line in proc.stdout:
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue
                if isinstance(frame, dict):
                    events.put(frame)
        except OSError as error:
            events.put({"type": "transport_error", "error": str(error)})
        finally:
            events.put(None)

    def stream(
        self, qid: str, message: str, images: Sequence[tuple[str, bytes]] = ()
    ) -> Iterator[str | None]:
        with self._lock:
            if self._closed:
                raise TutorError("The tutor is shut down.")
            proc = None
            reader = None
            settled = False
            try:
                directory = (self._session_root / qid).resolve()
                directory.mkdir(parents=True, exist_ok=True)
                session_file = directory / "claude-session-id"
                session_id = session_file.read_text().strip() if session_file.exists() else None
                command = [
                    *self._command,
                    *(["--resume", session_id] if session_id else ["--session-id", str(uuid.uuid4())]),
                    *(["--model", self.model["modelId"]] if self.model else []),
                ]
                with self._log_path.open("ab") as log:
                    proc = subprocess.Popen(
                        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=directory
                    )
                self._proc = proc
                events: queue.Queue = queue.Queue()
                content = [{"type": "text", "text": message}]
                content.extend(
                    {"type": "image", "source": {"type": "base64", "media_type": mime,
                     "data": base64.b64encode(data).decode()}}
                    for mime, data in images
                )
                payload = {
                    "type": "user", "parent_tool_use_id": None, "client_composed": True,
                    "message": {"role": "user", "content": content},
                }
                reader = threading.Thread(
                    target=self._read, args=(proc, events, (json.dumps(payload) + "\n").encode()),
                    daemon=True, name="claude-reader",
                )
                reader.start()
                while True:
                    try:
                        frame = events.get(timeout=base.HEARTBEAT)
                    except queue.Empty:
                        yield None
                        continue
                    if frame is None:
                        raise TutorError(f"The tutor process exited; send again to restart it. See {self._log_path}.")
                    kind = frame.get("type")
                    if kind == "transport_error":
                        raise TutorError(f"The tutor process exited: {frame['error']}")
                    if (kind == "system" and frame.get("subtype") == "init") or kind == "result":
                        reported_id = frame.get("session_id")
                        if reported_id and reported_id != session_id:
                            # Atomic replacement leaves a usable pointer if a process is stopped.
                            temporary = session_file.with_suffix(".tmp")
                            temporary.write_text(reported_id + "\n")
                            temporary.replace(session_file)
                            session_id = reported_id
                    if kind == "system" and frame.get("subtype") == "init":
                        if self.model is None and frame.get("model"):
                            self.model = {"provider": "anthropic", "modelId": frame["model"]}
                    elif kind == "stream_event" and not frame.get("parent_tool_use_id"):
                        event = frame.get("event") or {}
                        delta = event.get("delta") or {}
                        if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                            if delta.get("text"):
                                yield delta["text"]
                    elif kind == "result":
                        if frame.get("is_error") or frame.get("subtype") != "success":
                            detail = frame.get("errors") or [frame.get("result") or "The model call failed."]
                            raise TutorError("\n".join(str(error) for error in detail))
                        settled = True
                        return
            except OSError as error:
                raise TutorError(f"Could not run the tutor ({self._command[0]}): {error}") from error
            finally:
                if proc is not None:
                    if settled:
                        try:
                            proc.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            self._end(proc)
                    else:
                        self._end(proc)
                    if reader is not None:
                        reader.join(timeout=2)
                    proc.stdout.close()
                self._proc = None
