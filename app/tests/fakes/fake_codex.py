"""Deterministic stand-in for the Codex app-server JSONL protocol."""

import json
import os
import sys
import time
from pathlib import Path


LOG = os.environ["FAKE_CODEX_LOG"]
HOME = Path(os.environ["CODEX_HOME"])
STORE = HOME / "fake-thread.json"


def record(frame):
    with open(LOG, "a") as log:
        log.write(json.dumps(frame) + "\n")


def out(frame):
    print(json.dumps(frame), flush=True)


def result(frame, value):
    out({"id": frame["id"], "result": value})


def event(method, **params):
    out({"method": method, "params": {"threadId": thread_id, **params}})


def delta(text):
    event("item/agentMessage/delta", turnId=turn_id, itemId="assistant", delta=text)


def complete(status="completed", error=None):
    event("turn/completed", turn={"id": turn_id, "status": status, "error": error})


record({"argv": sys.argv[1:], "cwd": os.getcwd(), "home": os.environ["HOME"], "codex_home": str(HOME)})
thread_id = "thread-" + HOME.parent.name
turn_id = ""
turn_count = 0
for line in sys.stdin:
    frame = json.loads(line)
    record(frame)
    method = frame.get("method")
    params = frame.get("params", {})
    if method == "initialize":
        result(frame, {"userAgent": "fake-codex"})
    elif method == "initialized":
        continue
    elif method == "model/list":
        models = [
            {"id": "picker-one", "model": "fake-1", "displayName": "Fake one", "isDefault": True},
            {"id": "picker-two", "model": "fake-2", "displayName": "Fake two", "isDefault": False},
        ]
        if os.environ.get("FAKE_CODEX_MANY_MODELS"):
            models += [{"model": f"fake-{i}", "displayName": f"Fake {i}"} for i in range(3, 108)]
        start = int(params.get("cursor") or 0)
        end = start + params["limit"]
        result(frame, {"data": models[start:end], "nextCursor": str(end) if end < len(models) else None})
    elif method in ("thread/start", "thread/resume"):
        if method == "thread/resume":
            saved = json.loads(STORE.read_text())
            assert saved["id"] == params["threadId"]
            thread_id = saved["id"]
        else:
            STORE.write_text(json.dumps({"id": thread_id, "messages": []}))
        result(frame, {"thread": {"id": thread_id}, "model": params.get("model", "fake-1")})
    elif method == "turn/start":
        turn_count += 1
        turn_id = f"turn-{turn_count}"
        message = params["input"][0]["text"]
        if "FAKE-REJECT" in message:
            out({"id": frame["id"], "error": {"code": -32600, "message": "rejected"}})
            continue
        result(frame, {"turn": {"id": turn_id, "status": "inProgress"}})
        history = json.loads(STORE.read_text())
        previous = history["messages"][-1] if history["messages"] else "none"
        history["messages"].append(message)
        STORE.write_text(json.dumps(history))
        if "FAKE-DIE" in message:
            delta("partial ")
            sys.exit(3)
        if "FAKE-ERROR" in message:
            complete("failed", {"message": "boom"})
            continue
        if "FAKE-APPROVAL" in message:
            for i, name in enumerate(("commandExecution", "fileChange", "permissions")):
                out({"id": f"approval-{i}", "method": f"item/{name}/requestApproval", "params": {}})
                response = json.loads(sys.stdin.readline())
                record(response)
                assert response["result"] == ({"permissions": {}, "scope": "turn"} if name == "permissions" else {"decision": "decline"})
        if "FAKE-SLOW" in message:
            delta("first ")
            command = json.loads(sys.stdin.readline())
            record(command)
            assert command["method"] == "turn/interrupt"
            result(command, {})
            delta("discarded tail")
            complete("interrupted")
            continue
        if "FAKE-PAUSE" in message:
            time.sleep(0.08)
        # Reasoning, tool output and a different thread's text are not answers.
        event("item/reasoning/textDelta", turnId=turn_id, delta="private reasoning")
        event("item/commandExecution/outputDelta", turnId=turn_id, delta="tool output")
        out({"method": "item/agentMessage/delta", "params": {"threadId": "other-thread", "turnId": turn_id, "delta": "wrong question"}})
        delta("Look at ")
        delta("step 2.")
        delta(f" [previous={previous}; images={len(params['input']) - 1}; model={params.get('model')}]")
        complete()
    else:
        raise AssertionError(method)
