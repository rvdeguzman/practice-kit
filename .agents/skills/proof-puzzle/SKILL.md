---
name: proof-puzzle
description: Turn an instructor's posted proof into Arrange and Pick puzzles in course/puzzles/. Use when adding proof practice from assignments, solutions, or past exams.
---

# Write a proof puzzle

A puzzle uses the posted proof, not a new proof of the same result. Arrange grades each slot against the proof's order. Pick shows the correct proof and three proofs with one flawed line each.

Read `mech/puzzles/__init__.py` for the model and helpers. Read `mech/puzzles/topics.py` for grading and the reveal text.

## Steps

1. Find the written question in `course/bank/` and its posted solution in `course/sources/`. Add the bank question first if it is missing.
2. Create `course/puzzles/<source>.py`. Each module that does not start with `_` loads automatically and must define `PUZZLES`.
3. Use the bank item's id, with `.a` for part (a). Copy one of that item's pattern ids from `course/course.toml`. Set `source` to a short reference such as `Assignment-1 Q3`.
4. Write a statement that stands on its own. Include every definition and hypothesis needed to solve it.
5. Cut the posted solution into 3 to 10 lines with `line(text, *herrings)`. Keep one logical step per line and no blank lines inside a line. Use Markdown and KaTeX math. Preserve the course's notation and method.
6. Put consecutive independent lines inside `any_order(...)`. Use this for steps such as addition and scalar closure only when neither uses the other. Never allow a conclusion to precede its justification.
7. Add at least three distinct red herrings with `herring(text, why)`. Attach each to the correct line it imitates. Each herring must contain one real mathematical mistake, not awkward wording. Check its hypotheses and arithmetic. Write a `why` that identifies the mistake without depending on the other herrings.
8. Spread herrings across different lines when possible. Pick replaces exactly one line in each wrong proof. Arrange deals at most four herrings into the shared tray.
9. Add an optional `note` for a clarification shown on reveal. Do not put hints or the herrings' explanations in the statement.

Build each entry with this shape:

```python
from mech.puzzles import any_order, herring, line, puzzle

PUZZLES = [
    puzzle(
        bank_id, title, pattern_id, statement,
        line(setup, herring(wrong_setup, setup_mistake)),
        any_order(
            line(first_check, herring(wrong_first_check, first_mistake)),
            line(second_check, herring(wrong_second_check, second_mistake)),
        ),
        line(conclusion),
        source=source_reference,
    ),
]
```

## Verify

1. Run `make bank` to build the bank manifest.
2. Run `make vendor` if KaTeX is missing.
3. Run `uv run --with sympy python -m mech.puzzles._check`. To check selected files, append their module names, such as `assignment_1 midterm`. Fix every reported bank reference, pattern, delimiter, or KaTeX error.
4. Run `make test`. The puzzle tests check slot grading, allowed swaps, rejected duplicate pieces, and the four Pick options.
5. Run `make run`. Open the puzzle in both modes. Check the rendered math, drag and tap placement, reveal explanations, and each mode's done mark.
