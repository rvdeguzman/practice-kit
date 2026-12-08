"""Stand-in for `omp --mode rpc`: speaks just enough of the protocol for the tests.

Every received command (and argv) is appended to $FAKE_OMP_LOG as JSON lines.  Markers in a
prompt steer it: FAKE-SLOW (one delta, then wait for abort), FAKE-PAUSE (one delta, a pause, then
the rest), FAKE-DIE (exit mid-turn), FAKE-ERROR (prompt_result status error).
"""

import json
import os
import sys
import time

LOG = os.environ.get("FAKE_OMP_LOG")


def record(entry):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")


def out(frame):
    sys.stdout.write(json.dumps(frame) + "\n")
    sys.stdout.flush()


def delta(text):
    out({"type": "message_update", "messageId": "m", "message": {"role": "assistant"},
         "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": text}})


def ack(command, data=None):
    out({"id": command.get("id"), "type": "response", "command": command["type"], "success": True, "data": data})


record({"argv": sys.argv[1:]})
out({"type": "ready", "protocolVersion": 1})
model = {"provider": "fake", "id": "fake-1", "name": "Fake one"}
models = [model, {"provider": "fake", "id": "fake-2", "name": "Fake two"}]
for line in sys.stdin:
    command = json.loads(line)
    record(command)
    kind = command["type"]
    if kind == "get_state":
        ack(command, {"model": model})
    elif kind == "get_model_picker":
        matches = [m for m in models if command["query"].lower() in f'{m["provider"]}/{m["id"]} {m["name"]}'.lower()]
        ack(command, {"rows": matches[:command["limit"]], "total": len(matches)})
    elif kind == "set_model":
        selected = next((m for m in models if m["provider"] == command["provider"] and m["id"] == command["modelId"]), None)
        if selected is None:
            out({"id": command["id"], "type": "response", "command": kind, "success": False, "error": "Model not found"})
        else:
            model = selected
            ack(command, model)
    elif kind == "open_session":
        ack(command, {"cancelled": False, "resumed": False})
    elif kind != "prompt":
        ack(command)
    else:
        ack(command)
        message = command["message"]
        if "FAKE-DIE" in message:
            delta("partial ")
            sys.exit(3)
        if "FAKE-ERROR" in message:
            out({"type": "prompt_result", "id": command["id"], "status": "error", "error": {"message": "boom"}})
            continue
        if "FAKE-SLOW" in message:
            delta("thinking ")
            follow_up = json.loads(sys.stdin.readline())
            record(follow_up)
            out({"type": "response", "command": "abort", "success": True})
            out({"type": "prompt_result", "id": command["id"], "status": "aborted"})
            continue
        if "FAKE-PAUSE" in message:
            delta("thinking ")
            time.sleep(0.5)
            delta("done.")
            out({"type": "prompt_result", "id": command["id"], "agentInvoked": True, "status": "completed"})
            continue
        # A thinking delta must not reach the student.
        out({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "hmm"}})
        reply = ["Look at ", "step 2: $x^2", " = 4$.", f" [images={len(command.get('images') or [])}]"]
        if "graded review" in message:
            reply.append("\n\nVerdict: FAIL — faults: 2, 6")
        for piece in reply:
            delta(piece)
        out({"type": "prompt_result", "id": command["id"], "agentInvoked": True, "status": "completed"})
