"""Proof puzzle models and authoring helpers; course/puzzles/ owns the content."""

from __future__ import annotations

import functools
import importlib
import pkgutil
import re
from dataclasses import dataclass

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,59}")
MIN_LINES, MAX_LINES = 3, 10
MIN_HERRINGS = 3  # Pick needs three wrong proofs


@dataclass(frozen=True)
class Herring:
    text: str  # a line that looks like it belongs in the proof
    why: str  # what is wrong with it, shown after checking or on reveal


@dataclass(frozen=True)
class Line:
    text: str
    herrings: tuple[Herring, ...] = ()  # wrong lines that could pass for this one


@dataclass(frozen=True)
class AnyOrder:
    """Consecutive lines whose order does not matter (closure under + and under scalars)."""

    lines: tuple[Line, ...]


Step = Line | AnyOrder


@dataclass(frozen=True)
class Puzzle:
    id: str
    title: str  # short, e.g. "Intersection of subspaces is a subspace"
    pattern: str  # one of the bank item's plan patterns, e.g. "P01"
    statement: str  # what to prove, complete on its own (shared setup included)
    steps: tuple[Step, ...]
    note: str = ""  # optional remark shown on reveal
    source: str = ""  # course-defined reference, such as "Assignment-1 Q3"

    @property
    def lines(self) -> tuple[Line, ...]:
        return tuple(line for step in self.steps for line in (step.lines if isinstance(step, AnyOrder) else (step,)))

    @property
    def slots(self) -> tuple[frozenset[str], ...]:
        """For each slot of the proof, the line texts that may go there."""
        allowed: list[frozenset[str]] = []
        for step in self.steps:
            lines = step.lines if isinstance(step, AnyOrder) else (step,)
            texts = frozenset(line.text for line in lines)
            allowed += [texts] * len(lines)
        return tuple(allowed)

    @property
    def herrings(self) -> tuple[tuple[int, Herring], ...]:
        """Every red herring with the index of the line it imitates."""
        return tuple((index, herring) for index, line in enumerate(self.lines) for herring in line.herrings)

    def __post_init__(self) -> None:
        problems = []
        if not ID_RE.fullmatch(self.id):
            problems.append("id must be a URL-safe bank id, optionally followed by .a for a part")
        if not self.pattern.strip():
            problems.append("pattern is required")
        if not self.title.strip() or not self.statement.strip():
            problems.append("title and statement are required")
        lines = self.lines
        if not MIN_LINES <= len(lines) <= MAX_LINES:
            problems.append(f"needs {MIN_LINES}–{MAX_LINES} lines, has {len(lines)}")
        if len(self.herrings) < MIN_HERRINGS:
            problems.append(f"needs at least {MIN_HERRINGS} red herrings, has {len(self.herrings)}")
        for step in self.steps:
            if isinstance(step, AnyOrder) and len(step.lines) < 2:
                problems.append("any_order needs two or more lines")
        texts = [line.text for line in lines] + [herring.text for _, herring in self.herrings]
        if any(not text.strip() for text in texts):
            problems.append("empty line or herring")
        if any("\n\n" in text for text in texts):
            problems.append("a line or herring must be one paragraph (no blank line inside)")
        normal = [" ".join(text.split()) for text in texts]
        if len(set(normal)) != len(normal):
            problems.append("every line and herring must be distinct")
        if any(not herring.why.strip() for _, herring in self.herrings):
            problems.append("every herring needs a why")
        if problems:
            raise ValueError(f"puzzle {self.id}: " + "; ".join(problems))


# ---------------------------------------------------------------- authoring helpers


def herring(text: str, why: str) -> Herring:
    return Herring(text.strip(), why.strip())


def line(text: str, *herrings: Herring) -> Line:
    return Line(text.strip(), herrings)


def any_order(*lines: Line) -> AnyOrder:
    return AnyOrder(lines)


def puzzle(id: str, title: str, pattern: str, statement: str, *steps: Step, note: str = "", source: str = "") -> Puzzle:  # noqa: A002
    return Puzzle(id, title.strip(), pattern, statement.strip(), steps, note.strip(), source.strip())


@functools.cache
def all_puzzles() -> tuple[Puzzle, ...]:
    found: list[Puzzle] = []
    package = importlib.import_module("course.puzzles")

    for module in sorted(pkgutil.iter_modules(package.__path__), key=lambda m: m.name):
        if not module.name.startswith("_"):
            found += importlib.import_module(f"course.puzzles.{module.name}").PUZZLES
    ids = [p.id for p in found]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate puzzle ids: {duplicates}")
    return tuple(found)
