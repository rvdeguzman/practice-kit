"""Builders for quiz topics: one multiple-choice or true/false field, exactly one right option.

A quiz problem is an ordinary `Problem` whose only field is a `choice`.  The server never sends
which option is right; `answer` and `solution` (the reason) leave it only through reveal.
"""

from __future__ import annotations

import random
import secrets
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar

from .core import AnswerField, Problem, Topic, register
from .drill import OK, Graded, Part, make_problem

FIELD = "choice"
LABEL = "Your answer"
TRUE_FALSE = ("True", "False")
MAX_OPTIONS = 4
SIBLING_TRIES = 500

# Collects the statement family each generator picks while `family_of` runs one.
_families: ContextVar[list[int] | None] = ContextVar("quiz_families", default=None)


def note_family(family: int) -> int:
    """Record which statement a generator chose; a sibling is the same statement with new numbers."""
    seen = _families.get()
    if seen is not None:
        seen.append(family)
    return family


def pick_family(rng: random.Random, count: int) -> int:
    return note_family(rng.randrange(count))


def family_of(generate: Callable[[int], Problem], seed: int) -> int | None:
    seen: list[int] = []
    token = _families.set(seen)
    try:
        generate(seed)
    finally:
        _families.reset(token)
    return seen[0] if seen else None


def sibling_seed(generate: Callable[[int], Problem], seed: int) -> int:
    """A fresh seed for the same statement as `seed`, with different numbers.

    Generators without families (the computation topics) vary only in numbers, so any seed is a sibling.
    """
    target = family_of(generate, seed)
    candidate = secrets.randbelow(2**31)
    if target is None:
        return candidate
    for _ in range(SIBLING_TRIES):
        if candidate != seed and family_of(generate, candidate) == target:
            return candidate
        candidate = secrets.randbelow(2**31)
    return seed


def _problem(key: str, seed: int, prompt: str, options: Sequence[str], correct: str, why: str,
             ordered: bool, figure: Mapping | None = None) -> Problem:
    if not why.strip():
        raise ValueError(f"{key}-{seed}: a quiz question needs a reason")
    if correct not in options or len(set(options)) != len(options) or not 2 <= len(options) <= MAX_OPTIONS:
        raise ValueError(f"{key}-{seed}: need 2–{MAX_OPTIONS} distinct options including the right one")

    def grade(given: object) -> Graded:
        return OK if given == correct else (False, "not this one")

    part = Part(AnswerField(FIELD, LABEL, "choice", choices=tuple(options), ordered=ordered), grade)
    return make_problem(
        key,
        seed,
        prompt,
        [part],
        f"**{correct}**",
        why,
        {FIELD: correct},
        [],
        [{FIELD: option} for option in options if option != correct],
        figure=figure,
    )


def mcq(
    key: str,
    seed: int,
    rng: random.Random,
    prompt: str,
    correct: str,
    distractors: Sequence[str],
    why: str,
    *,
    figure: Mapping | None = None,
) -> Problem:
    """Multiple choice: the right option plus up to 3 distinct distractors, shuffled by `rng`.

    Offer more than 3 distractors to vary which ones appear.
    """
    pool = [option for option in dict.fromkeys(distractors) if option != correct]
    options = [correct, *rng.sample(pool, min(MAX_OPTIONS - 1, len(pool)))]
    rng.shuffle(options)
    return _problem(key, seed, prompt, options, correct, why, False, figure)


def scale(key: str, seed: int, prompt: str, options: Sequence[str], correct: str, why: str,
          *, figure: Mapping | None = None) -> Problem:
    """Multiple choice whose 2–4 options keep the given order (0, 1, 2, 3 or Step 1 … Step 4)."""
    return _problem(key, seed, prompt, options, correct, why, True, figure)


def true_false(key: str, seed: int, statement: str, truth: bool, why: str,
               *, figure: Mapping | None = None) -> Problem:
    """True/false: options always in the order True, False (keys 1 and 2)."""
    return _problem(key, seed, statement, TRUE_FALSE, TRUE_FALSE[0] if truth else TRUE_FALSE[1], why, True, figure)


def quiz_topic(
    key: str, title: str, pattern: str, lectures: str, generate: Callable[[int], Problem],
    *, computed: bool = False, separate: bool = False, group: str = "",
) -> Topic:
    return register(Topic(
        key, title, pattern, lectures, generate, kind="quiz", computed=computed, separate=separate, group=group,
    ))
