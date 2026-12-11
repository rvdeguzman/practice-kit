"""Check the proof puzzles against the bank and KaTeX.

    uv run --with sympy python -m mech.puzzles._check            # every puzzle module
    uv run --with sympy python -m mech.puzzles._check a1 mt      # some of them

Importing a module already validates each puzzle's shape (`Puzzle.__post_init__`).  This adds:
the id names a bank item (part included), the pattern is one of that item's patterns, math
delimiters balance, and every $...$ renders in KaTeX (needs node; app/static/vendor/katex from `make run`).
Prints one line per problem and exits 1 if there is any.
"""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "bank" / "build" / "manifest.json"
KATEX = ROOT / "app" / "static" / "vendor" / "katex" / "katex.min.js"
# Same math syntax as the page (app/static/app.js MATH).
MATH = re.compile(r"\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|\$(?!\s)((?:\\[\s\S]|[^$\\\n])+?)(?<!\s)\$")
RENDER = """
const katex = require(process.argv[1]);
const items = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const errors = [];
for (const [where, tex, display] of items) {
  try { katex.renderToString(tex, { displayMode: display, throwOnError: true, strict: 'ignore' }); }
  catch (error) { errors.push(`${where}: ${error.message}`); }
}
process.stdout.write(JSON.stringify(errors));
"""


def texts(puzzle) -> list[tuple[str, str]]:
    found = [(f"{puzzle.id} statement", puzzle.statement), (f"{puzzle.id} title", puzzle.title)]
    if puzzle.note:
        found.append((f"{puzzle.id} note", puzzle.note))
    for number, line in enumerate(puzzle.lines, 1):
        found.append((f"{puzzle.id} line {number}", line.text))
        for herring in line.herrings:
            found.append((f"{puzzle.id} line {number} herring", herring.text))
            found.append((f"{puzzle.id} line {number} herring why", herring.why))
    return found


def check(puzzles) -> list[str]:
    problems: list[str] = []
    puzzles = tuple(puzzles)
    if not puzzles:
        return problems
    if not MANIFEST.is_file():
        return [f"{MANIFEST} is missing: run `make bank`"]
    items = {item["id"]: item for item in json.loads(MANIFEST.read_text(encoding="utf-8"))["items"]}
    math: list[tuple[str, str, bool]] = []
    for puzzle in puzzles:
        base, part = puzzle.id, ""
        if base not in items and "." in base:
            base, _, part = base.rpartition(".")
        item = items.get(base)
        if item is None:
            problems.append(f"{puzzle.id}: no bank item {base}")
        else:
            if part and part not in {p["label"] for p in item["form"]["parts"]}:
                problems.append(f"{puzzle.id}: bank item {base} has no part ({part})")
            if puzzle.pattern not in item["patterns"]:
                problems.append(f"{puzzle.id}: pattern {puzzle.pattern} is not one of {item['patterns']}")
        for where, text in texts(puzzle):
            stripped = MATH.sub("", text)
            if "$" in stripped.replace(r"\$", ""):
                problems.append(f"{where}: unbalanced $ in {text!r}")
            for match in MATH.finditer(text):
                tex = next(group for group in match.groups() if group is not None)
                math.append((where, tex, match.group(0).startswith(("$$", r"\["))))
    if not KATEX.is_file():
        problems.append(f"{KATEX} is missing: run `make vendor`")
    else:
        result = subprocess.run(
            ["node", "-e", RENDER, str(KATEX)], input=json.dumps(math), capture_output=True, text=True, check=True
        )
        problems += json.loads(result.stdout)
    return problems


def main(names: list[str]) -> int:
    if names:
        chosen = [p for name in names for p in importlib.import_module(f"course.puzzles.{name}").PUZZLES]
    else:
        from mech.puzzles import all_puzzles

        chosen = list(all_puzzles())
    problems = check(chosen)
    for problem in problems:
        print(problem)
    lines = sum(len(p.lines) for p in chosen)
    herrings = sum(len(p.herrings) for p in chosen)
    print(f"{len(chosen)} puzzles, {lines} lines, {herrings} red herrings, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
