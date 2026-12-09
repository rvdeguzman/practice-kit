"""Codex app-server tutor: JSONL RPC, streamed deltas, durable question threads.

Each question gets an isolated Codex home, reusing only the user's auth.json.
Shell, web, MCP, plugins, hooks and ambient instructions are disabled. Codex
still advertises native apply_patch on some models; read-only sandboxing blocks
writes, approvals are never granted, and all server approval requests are denied.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import queue
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Iterator, Sequence

from . import base
from .base import TutorBusy, TutorError


class _Child:
    def __init__(self, proc: subprocess.Popen, directory: Path):
        self.proc = proc
        self.directory = directory
        self.dead = False
        self.write_lock = threading.Lock()
        self.waiters: dict[int, queue.Queue] = {}
        self.thread_id: str | None = None
        self.sink: queue.Queue | None = None


class CodexTutor:
    CALL_TIMEOUT = 30.0
    ABORT_TIMEOUT = 10.0

    def __init__(
        self, command: Sequence[str], system_prompt: str, session_root: Path, log_path: Path, model: str | None
    ):
        disabled = (
            "shell_tool", "shell_snapshot", "unified_exec", "apps", "plugins", "hooks",
            "multi_agent", "multi_agent_v2", "code_mode", "code_mode_only", "code_mode_host",
            "view_image", "image_generation", "browser_use", "computer_use", "memories",
            "goals", "sleep_tool", "tool_suggest", "skill_search", "skill_mcp_dependency_install",
            "request_permissions_tool", "standalone_web_search",
        )
        settings = [
            'approval_policy="never"', 'sandbox_mode="read-only"', 'web_search="disabled"',
            'model_provider="openai"', "project_doc_max_bytes=0", "project_doc_fallback_filenames=[]",
            "mcp_servers={}", "skills.include_instructions=false", "skills.bundled.enabled=false",
            "tools.update_plan.enabled=false", "tools.experimental_request_user_input.enabled=false",
            "features.skip_host_skill_discovery=true",
            *(f"features.{name}=false" for name in disabled),
        ]
        self._command = [*command, "app-server", "--listen", "stdio://"]
        for setting in settings:
            self._command.extend(("-c", setting))
        self._system_prompt = system_prompt
        self._session_root = session_root.resolve()
        self._log_path = log_path
        self._auth_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).resolve()
        self._lock = threading.Lock()
        self._child: _Child | None = None
        self._ids = itertools.count(1)
        self._closed = False
        self.model = {"provider": "openai", "modelId": model} if model else None

    @property
    def running(self) -> bool:
        child = self._child
        return child is not None and not child.dead and child.proc.poll() is None

    def warm(self) -> None:
        with self._lock:
            try:
                self._ensure(self._session_root / ".models")
            except TutorError:
                pass

    def close(self) -> None:
        self._closed = True
        child = self._child
        if child is not None:
            self._end(child)

    def stop_child(self) -> None:
        with self._lock:
            child, self._child = self._child, None
            if child is not None:
                self._end(child)

    @staticmethod
    def _kill(child: _Child) -> None:
        try:
            os.killpg(child.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.proc.wait()

    def _end(self, child: _Child) -> None:
        try:
            child.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            child.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._kill(child)
        child.dead = True

    def _ensure(self, directory: Path) -> _Child:
        if self._closed:
            raise TutorError("The tutor is shut down.")
        child = self._child
        if child is not None:
            if not child.dead and child.proc.poll() is None and child.directory == directory:
                return child
            self._end(child)
            self._child = None
        try:
            home = directory / ".codex"
            home.mkdir(parents=True, exist_ok=True)
            # Do not copy user config, AGENTS.md, skills, plugins or hooks. Keep
            # login refreshes shared with the CLI rather than copying credentials.
            auth = self._auth_home / "auth.json"
            link = home / "auth.json"
            if auth.exists() and not link.is_symlink() and not link.exists():
                try:
                    link.symlink_to(auth)
                except FileExistsError:  # another pool instance initialized this question
                    pass
            env = {**os.environ, "CODEX_HOME": str(home), "HOME": str(directory),
                   "XDG_CONFIG_HOME": str(directory / ".config")}
            with open(self._log_path, "ab") as log:
                proc = subprocess.Popen(
                    self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                    cwd=directory, env=env, start_new_session=True,
                )
        except OSError as error:
            raise TutorError(f"Could not start the tutor ({self._command[0]}): {error}") from error
        child = _Child(proc, directory)
        self._child = child
        threading.Thread(target=self._read, args=(child,), daemon=True, name="codex-reader").start()
        try:
            self._call(child, "initialize", clientInfo={"name": "practice-kit", "version": "1"})
            self._send(child, {"method": "initialized", "params": {}})
        except TutorError:
            self._end(child)
            raise
        return child

    def _send(self, child: _Child, frame: dict) -> None:
        try:
            with child.write_lock:
                child.proc.stdin.write((json.dumps(frame) + "\n").encode())
                child.proc.stdin.flush()
        except (OSError, ValueError) as error:
            raise TutorError("The tutor process exited; send again to restart it.") from error

    def _read(self, child: _Child) -> None:
        try:
            for line in child.proc.stdout:
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue
                if "id" in frame and "method" in frame:
                    method = frame["method"]
                    if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                        reply = {"id": frame["id"], "result": {"decision": "decline"}}
                    elif method == "item/permissions/requestApproval":
                        reply = {"id": frame["id"], "result": {"permissions": {}, "scope": "turn"}}
                    else:
                        reply = {"id": frame["id"], "error": {"code": -32601, "message": "Tutor tools are disabled."}}
                    self._send(child, reply)
                elif "id" in frame:
                    waiter = child.waiters.get(frame["id"])
                    if waiter is not None:
                        waiter.put(frame)
                else:
                    params = frame.get("params") or {}
                    if child.sink is not None and params.get("threadId") == child.thread_id:
                        if frame.get("method") in ("item/agentMessage/delta", "turn/completed", "error"):
                            child.sink.put(frame)
        except (OSError, TutorError):
            pass
        finally:
            child.dead = True
            for waiter in list(child.waiters.values()):
                waiter.put({"dead": True})
            if child.sink is not None:
                child.sink.put({"dead": True})

    def _call(self, child: _Child, method: str, **params) -> dict:
        request_id = next(self._ids)
        events: queue.Queue = queue.Queue()
        child.waiters[request_id] = events
        try:
            if child.dead:
                raise TutorError("The tutor process exited; send again to restart it.")
            self._send(child, {"id": request_id, "method": method, "params": params})
            try:
                frame = events.get(timeout=self.CALL_TIMEOUT)
            except queue.Empty:
                self._kill(child)
                raise TutorError(f"The tutor did not respond; see {self._log_path}.") from None
            if frame.get("dead"):
                raise TutorError("The tutor process exited; send again to restart it.")
            if "error" in frame:
                raise TutorError(frame["error"].get("message") or "The tutor rejected the request.")
            return frame["result"]
        finally:
            del child.waiters[request_id]

    def _models(self, child: _Child) -> list[dict]:
        rows = []
        cursor = None
        while True:
            result = self._call(child, "model/list", limit=100, cursor=cursor, includeHidden=False)
            rows.extend(result["data"])
            cursor = result.get("nextCursor")
            if not cursor:
                break
        if self.model is None:
            default = next((row for row in rows if row.get("isDefault")), None)
            if default:
                self.model = {"provider": "openai", "modelId": default["model"]}
        return rows

    def models(self, query: str = "") -> dict:
        with self._lock:
            child = self._child if self.running else self._ensure(self._session_root / ".models")
            rows = [
                {"provider": "openai", "id": row["model"], "name": row.get("displayName") or row["model"]}
                for row in self._models(child)
            ]
            matches = [row for row in rows if query.casefold() in f"openai/{row['id']} {row['name']}".casefold()]
            return {"current": self.model, "total": len(matches), "models": matches[:100]}

    def select_model(self, provider: str, model_id: str) -> dict:
        if not self._lock.acquire(blocking=False):
            raise TutorBusy("Wait for the tutor's reply to finish before changing models.")
        try:
            child = self._child if self.running else self._ensure(self._session_root / ".models")
            if provider != "openai" or not any(row["model"] == model_id for row in self._models(child)):
                raise TutorError("Model not found in the Codex model list.")
            self.model = {"provider": "openai", "modelId": model_id}
            return self.model
        finally:
            self._lock.release()

    def stream(self, qid: str, message: str, images: Sequence[tuple[str, bytes]] = ()) -> Iterator[str | None]:
        with self._lock:
            directory = self._session_root / qid
            child = self._ensure(directory)
            path = directory / "thread-id"
            try:
                thread_id = path.read_text().strip() if path.exists() else None
            except OSError as error:
                raise TutorError(f"Could not read the tutor thread: {error}") from error
            params = dict(
                cwd=str(directory), baseInstructions=self._system_prompt, developerInstructions="",
                approvalPolicy="never", sandbox="read-only", modelProvider="openai",
                **({"model": self.model["modelId"]} if self.model else {}),
            )
            result = self._call(child, "thread/resume", threadId=thread_id, **params) if thread_id else self._call(
                child, "thread/start", **params
            )
            thread_id = result["thread"]["id"]
            try:
                path.write_text(thread_id)
            except OSError as error:
                raise TutorError(f"Could not save the tutor thread: {error}") from error
            if self.model is None and result.get("model"):
                self.model = {"provider": "openai", "modelId": result["model"]}
            events: queue.Queue = queue.Queue()
            child.thread_id, child.sink = thread_id, events
            turn_id = None
            settled = False
            try:
                result = self._call(
                    child, "turn/start", threadId=thread_id,
                    input=[{"type": "text", "text": message}, *[
                        {"type": "image", "url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}
                        for mime, data in images
                    ]],
                    **({"model": self.model["modelId"]} if self.model else {}),
                )
                turn_id = result["turn"]["id"]
                while True:
                    try:
                        frame = events.get(timeout=base.HEARTBEAT)
                    except queue.Empty:
                        yield None
                        continue
                    if frame.get("dead"):
                        settled = True
                        raise TutorError("The tutor process exited; send again to restart it.")
                    method, params = frame["method"], frame["params"]
                    if method == "turn/completed":
                        turn = params["turn"]
                        if turn["id"] != turn_id:
                            continue
                        settled = True
                        if turn["status"] != "completed":
                            raise TutorError((turn.get("error") or {}).get("message") or "The reply was stopped.")
                        return
                    if params.get("turnId") != turn_id:
                        continue
                    if method == "item/agentMessage/delta" and params.get("delta"):
                        yield params["delta"]
                    elif method == "error" and not params.get("willRetry"):
                        raise TutorError((params.get("error") or {}).get("message") or "The model call failed.")
            finally:
                if not settled:
                    if turn_id is None:
                        self._kill(child)
                    else:
                        self._abort(child, thread_id, turn_id, events)
                child.sink = None
                child.thread_id = None

    def _abort(self, child: _Child, thread_id: str, turn_id: str, events: queue.Queue) -> None:
        deadline = time.monotonic() + self.ABORT_TIMEOUT
        try:
            self._call(child, "turn/interrupt", threadId=thread_id, turnId=turn_id)
            while True:
                frame = events.get(timeout=max(0, deadline - time.monotonic()))
                if frame.get("dead") or (
                    frame.get("method") == "turn/completed" and frame["params"]["turn"]["id"] == turn_id
                ):
                    return
        except (TutorError, queue.Empty):
            self._kill(child)
