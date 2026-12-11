"""Proof puzzles as topics: two per puzzle in `course/puzzles/`.

- arrange-<id>: one `slot` field per line of the proof, all sharing the same tray: the proof's
  lines plus up to TRAY_HERRINGS red herrings, shuffled by the seed.  Each slot is graded on its
  own; lines in an `any_order` group may swap.
- pick-<id>: a quiz question whose four options are complete proofs.  Three have one line
  swapped for a red herring, on different lines when the puzzle has enough herrings.
"""

from __future__ import annotations

import random
from collections.abc import Mapping
from functools import partial

from ..core import AnswerField, FieldResult, Problem, Topic, Verdict, register
from . import Herring, Puzzle, all_puzzles
from ..quiz import MAX_OPTIONS, _problem

TRAY_HERRINGS = 4
NOT_HERE = "this line is in the proof, but not here"
HERRING = "red herring: this line does not belong in the proof"


def _herring_notes(herrings: list[tuple[int, Herring]]) -> str:
    return "\n".join(f"- “{h.text}”  \n  {h.why}" for _, h in herrings)


def _answer(puzzle: Puzzle) -> str:
    """The proof as a numbered list, with the lines that may swap named."""
    lines = "\n".join(f"{number}. {line.text}" for number, line in enumerate(puzzle.lines, 1))
    swaps, start = [], 1
    for allowed in dict.fromkeys(puzzle.slots):
        if len(allowed) > 1:
            swaps.append(f"Lines {start}–{start + len(allowed) - 1} may go in any order.")
        start += len(allowed)
    return "\n\n".join([lines, *swaps])


def arrange(puzzle: Puzzle, seed: int) -> Problem:
    key = f"arrange-{puzzle.id}"
    rng = random.Random(seed)
    herrings = rng.sample(puzzle.herrings, min(TRAY_HERRINGS, len(puzzle.herrings)))
    tray = [line.text for line in puzzle.lines] + [h.text for _, h in herrings]
    rng.shuffle(tray)
    slots = puzzle.slots
    fields = tuple(AnswerField(f"s{n}", f"Line {n}", "slot", choices=tuple(tray)) for n in range(1, len(slots) + 1))
    in_proof = frozenset(line.text for line in puzzle.lines)

    def check(answers: Mapping[str, str]) -> Verdict:
        placed = [answers.get(field.name, "") for field in fields]
        errors = []
        empty = [str(n) for n, text in enumerate(placed, 1) if not text]
        if empty:
            errors.append(f"Fill every line first; empty: {', '.join(empty)}.")
        if any(text and text not in tray for text in placed):
            errors.append("A piece is not from this tray.")
        used = [text for text in placed if text]
        if len(set(used)) != len(used):
            errors.append("A piece is used twice.")
        if errors:
            return Verdict(False, (), tuple(errors))
        results = tuple(
            FieldResult(field.name, True, "correct")
            if text in allowed
            else FieldResult(field.name, False, NOT_HERE if text in in_proof else HERRING)
            for field, text, allowed in zip(fields, placed, slots)
        )
        return Verdict(all(result.ok for result in results), results)

    note = f"\n\n{puzzle.note}" if puzzle.note else ""
    return Problem(
        id=f"{key}-{seed}",
        topic=key,
        seed=seed,
        prompt=f"{puzzle.statement}\n\n*Build the proof: put {len(slots)} lines in order. Some pieces are red herrings.*",
        fields=fields,
        answer=_answer(puzzle),
        solution=f"**Red herrings in this tray**\n\n{_herring_notes(herrings)}{note}",
        check=check,
    )


def pick(puzzle: Puzzle, seed: int) -> Problem:
    key = f"pick-{puzzle.id}"
    rng = random.Random(seed)
    pool = list(puzzle.herrings)
    rng.shuffle(pool)
    wrong = MAX_OPTIONS - 1
    # Spread the swaps over different lines first, so no two wrong proofs share a flaw.
    chosen: list[tuple[int, Herring]] = []
    for index, herring in pool:
        if len(chosen) < wrong and index not in {i for i, _ in chosen}:
            chosen.append((index, herring))
    chosen += [entry for entry in pool if entry not in chosen][: wrong - len(chosen)]
    lines = [line.text for line in puzzle.lines]

    def proof(swap: tuple[int, Herring] | None) -> str:
        texts = list(lines)
        if swap:
            texts[swap[0]] = swap[1].text
        return "\n\n".join(texts)

    correct = proof(None)
    options = [correct, *(proof(swap) for swap in chosen)]
    rng.shuffle(options)
    why = "\n".join(
        f"- A wrong proof has, as line {index + 1}, “{herring.text}”  \n  {herring.why}" for index, herring in chosen
    )
    note = f"\n\n{puzzle.note}" if puzzle.note else ""
    return _problem(
        key,
        seed,
        f"{puzzle.statement}\n\n*Which of these is a correct proof? Each wrong one has a single flawed line.*",
        options,
        correct,
        f"Each wrong proof swaps one line for a red herring:\n\n{why}{note}",
        False,
    )


def register_puzzles(puzzles=None) -> None:
    """Register both modes for each course puzzle, or for an explicit fixture collection."""
    for _puzzle in all_puzzles() if puzzles is None else puzzles:
        for _mode, _generate in (("arrange", arrange), ("pick", pick)):
            register(
                Topic(f"{_mode}-{_puzzle.id}", _puzzle.title, _puzzle.pattern, _puzzle.source or _puzzle.id, partial(_generate, _puzzle), kind="puzzle")
            )
