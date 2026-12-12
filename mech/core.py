"""Contract for generated (mechanical) problems.

A topic is a pure, deterministic function of (seed) -> Problem.  The server persists only
(topic key, seed) and regenerates the Problem on demand, so nothing here needs to be
serialisable beyond `Problem.public()`.

Exactness: every number is a SymPy Rational / algebraic / complex value.  Checking
decides correctness; the LLM never does.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Literal, Mapping

FieldKind = Literal["matrix", "vector", "vectors", "scalar", "scalars", "choice", "slot"]


@dataclass(frozen=True)
class AnswerField:
    name: str  # key in the answers dict
    label: str  # shown above the input; may contain $LaTeX$
    kind: FieldKind
    hint: str = ""  # input-syntax hint, e.g. "[[1,2],[3,4]]"
    choices: tuple[str, ...] = ()  # choice: options; slot: the shared tray of proof lines
    optional: bool = False  # e.g. S/D left blank when "not diagonalizable" is chosen
    ordered: bool = False  # choice only: keep this order on screen (True/False); else the client may reshuffle
    widget: Mapping | None = None  # public input specification; never include hidden answers


@dataclass(frozen=True)
class FieldResult:
    name: str
    ok: bool | None  # None = not graded (optional field skipped, or depends on a wrong choice)
    message: str  # never reveals the expected value
    marks: tuple[int, ...] = ()  # wrong cells (row-major) or handles, never their values


@dataclass(frozen=True)
class Verdict:
    correct: bool  # all graded fields ok
    fields: tuple[FieldResult, ...]
    parse_errors: tuple[str, ...] = ()  # syntax problems; correct is False when non-empty


@dataclass(frozen=True)
class Problem:
    id: str  # f"{topic}-{seed}"
    topic: str
    seed: int
    prompt: str  # Markdown with $...$ / $$...$$ LaTeX (KaTeX subset)
    fields: tuple[AnswerField, ...]
    figure: Mapping | None = field(default=None, kw_only=True)  # public drawing data, including a text alternative
    # Server-only below: never sent to the browser until reveal.
    answer: str  # Markdown+LaTeX: the expected answer, compact
    solution: str  # Markdown+LaTeX: worked steps in course notation
    check: Callable[[Mapping[str, str]], Verdict] = field(repr=False, compare=False)

    def text_prompt(self) -> str:
        return self.prompt if self.figure is None else f"{self.prompt}\n\nFigure: {self.figure['alt']}"

    def public(self) -> dict:
        data = {
            "id": self.id,
            "topic": self.topic,
            "prompt": self.prompt,
            "fields": [f.__dict__ | {"choices": list(f.choices)} for f in self.fields],
        }
        if self.figure is not None:
            data["figure"] = self.figure
        return data


@dataclass(frozen=True)
class Topic:
    key: str  # url-safe topic identifier
    title: str  # human-readable topic name
    pattern: str  # an id declared in course/course.toml
    lectures: str  # free-text source or lecture reference
    generate: Callable[[int], Problem]  # deterministic in seed
    kind: Literal["drill", "quiz", "puzzle"] = "drill"
    computed: bool = False  # quiz only: picks a drill's computed answer instead of judging a theory statement
    separate: bool = False  # quiz only: its own scope, excluded from shared theory scopes
    group: str = ""  # drill explorer heading or extra quiz scope


TOPICS: dict[str, Topic] = {}


def register(topic: Topic) -> Topic:
    if topic.key in TOPICS:
        raise ValueError(f"duplicate topic {topic.key}")
    TOPICS[topic.key] = topic
    return topic


def problem_from_id(problem_id: str) -> Problem:
    key, _, seed = problem_id.rpartition("-")
    return TOPICS[key].generate(int(seed))
