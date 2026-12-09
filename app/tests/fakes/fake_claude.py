"""Stand-in for Claude Code print mode, including cwd-keyed persistent sessions."""

import json
import os
import sys
import time
import uuid
from pathlib import Path


def out(frame):
    print(json.dumps(frame), flush=True)


def delta(text, kind="text_delta"):
    out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": kind, "text": text}}})


args = sys.argv[1:]


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


time.sleep(float(os.environ.get("FAKE_CLAUDE_READ_DELAY", "0")))
frame = json.loads(sys.stdin.readline())
message = "".join(block["text"] for block in frame["message"]["content"] if block["type"] == "text")
if os.environ.get("FAKE_CLAUDE_LOG"):
    with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
        log.write(json.dumps({"argv": args, "cwd": os.getcwd(), "user": frame, "pid": os.getpid()}) + "\n")

session_id = option("--resume", option("--session-id"))
session_file = Path(f"fake-session-{session_id}.json")
if "--resume" in args:
    if not session_file.exists():
        out({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": ["No session found"]})
        sys.exit(1)
    state = json.loads(session_file.read_text())
    # A resumed CLI may assign a new ID; callers must use the reported one next time.
    session_id = str(uuid.uuid4())
    session_file = Path(f"fake-session-{session_id}.json")
else:
    state = {"remembered": "nothing"}
if message.startswith("FAKE-REMEMBER "):
    state["remembered"] = message.removeprefix("FAKE-REMEMBER ")
session_file.write_text(json.dumps(state))
model = option("--model", "claude-haiku-5-5")
out({"type": "system", "subtype": "init", "session_id": session_id, "model": model,
     "tools": [], "mcp_servers": [], "plugins": [], "skills": []})

if "FAKE-DIE" in message:
    delta("partial ")
    sys.exit(3)
if "FAKE-ERROR" in message or model == "invalid-model":
    out({"type": "result", "subtype": "error_during_execution", "is_error": True,
         "session_id": session_id, "errors": ["boom"]})
    sys.exit(1)
if "FAKE-SUCCESS-ERROR" in message:
    out({"type": "result", "subtype": "success", "is_error": True, "session_id": session_id,
         "result": "authentication failed"})
    sys.exit(1)
if "FAKE-SLOW" in message:
    delta("thinking ")
    time.sleep(60)
elif "FAKE-PAUSE" in message:
    time.sleep(0.08)
    delta("thinking ")
    time.sleep(0.08)
    delta("done.")
else:
    delta("private reasoning", "thinking_delta")
    delta('{"command":"secret"}', "input_json_delta")
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": "snapshot duplicate"}]}})
    out({"type": "stream_event", "parent_tool_use_id": "tool1", "event": {
        "type": "content_block_delta", "delta": {"type": "text_delta", "text": "subagent text"}}})
    if "FAKE-RECALL" in message:
        delta(state["remembered"])
    else:
        for text in ("Look at ", "step 2: $x^2", " = 4$."):
            delta(text)
out({"type": "result", "subtype": "success", "is_error": False, "session_id": session_id,
     "result": "snapshot duplicate"})
