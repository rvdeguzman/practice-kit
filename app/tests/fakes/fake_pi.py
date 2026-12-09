"""Deterministic stand-in for pi's documented JSONL RPC subset."""

import json
import os
from pathlib import Path
import sys
import time


def record(frame):
    with open(os.environ["FAKE_PI_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(frame) + "\n")


def out(frame):
    print(json.dumps(frame), flush=True)


def ack(command, data=None):
    out({"type": "response", "id": command.get("id"), "command": command["type"], "success": True, "data": data})


def delta(text, kind="text_delta"):
    out({"type": "message_update", "assistantMessageEvent": {"type": kind, "delta": text}})


def end(reason="stop", error=None):
    out({"type": "message_end", "message": {"role": "assistant", "stopReason": reason, "errorMessage": error}})


record({"argv": sys.argv[1:]})
models = [
    {"provider": "fake", "id": "fake-1", "name": "Fake one"},
    {"provider": "fake", "id": "fake-2", "name": "Fake two"},
    *[{"provider": "extra", "id": f"extra-{n}", "name": f"Extra {n}"} for n in range(105)],
]
model = models[0]
if "--model" in sys.argv:
    wanted = sys.argv[sys.argv.index("--model") + 1].split("/")[-1]
    model = next((row for row in models if row["id"] == wanted), model)
path = None
state = {"turns": []}
for line in sys.stdin:
    command = json.loads(line)
    record(command)
    kind = command["type"]
    if kind == "get_state":
        ack(command, {"model": model})
    elif kind == "get_available_models":
        ack(command, {"models": models})
    elif kind == "set_model":
        selected = next((row for row in models if row["provider"] == command["provider"] and row["id"] == command["modelId"]), None)
        if selected is None:
            out({"type": "response", "id": command["id"], "command": kind, "success": False, "error": "Model not found"})
        else:
            model = selected
            ack(command, model)
    elif kind == "switch_session":
        path = Path(command["sessionPath"])
        state = json.loads(path.read_text()) if path.exists() else {"turns": []}
        model = state.get("model") or models[0]
        ack(command, {"cancelled": False})
    elif kind == "prompt":
        message = command["message"]
        if "FAKE-REJECT" in message:
            out({"type": "response", "id": command["id"], "command": kind, "success": False, "error": "rejected"})
            continue
        ack(command, {"disposition": "started"})
        if "FAKE-DIE" in message:
            delta("partial ")
            sys.exit(3)
        if "FAKE-ERROR" in message:
            end("error", "provider boom")
            out({"type": "agent_end", "messages": [], "willRetry": False})
            out({"type": "agent_settled", "aborted": False})
            continue
        if "FAKE-SLOW" in message or "FAKE-IGNORE-ABORT" in message:
            delta("partial ")
            abort = json.loads(sys.stdin.readline())
            record(abort)
            if "FAKE-IGNORE-ABORT" in message:
                time.sleep(30)
            else:
                end("aborted")
                out({"type": "agent_settled", "aborted": True})
                ack(abort)
            continue
        if "FAKE-PAUSE" in message:
            time.sleep(0.08)
        if "FAKE-RETRY" in message:
            end("error", "temporary failure")
            out({"type": "agent_end", "messages": [], "willRetry": True})
            out({"type": "auto_retry_end", "success": True})
        delta("secret reasoning", "thinking_delta")
        delta("secret tool arguments", "toolcall_delta")
        out({"type": "tool_execution_update", "partialResult": {"content": [{"type": "text", "text": "secret tool output"}]}})
        previous = "|".join(state["turns"])
        delta("Reply: ")
        out({"type": "agent_end", "messages": [], "willRetry": False})
        delta(message)
        delta(f" [previous={previous};model={model['id']};images={len(command.get('images', []))}]")
        state["turns"].append(message)
        state["model"] = model
        path.write_text(json.dumps(state))
        end()
        out({"type": "agent_settled", "aborted": False})
    else:
        out({"type": "response", "id": command.get("id"), "command": kind, "success": False, "error": "Unsupported command"})
