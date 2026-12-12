"""Short, checker-verified choices drawn from the mechanical generators."""

from __future__ import annotations

import random
import re
from collections.abc import Callable, Iterator, Sequence

import sympy
from sympy import Symbol

from .core import AnswerField, Problem, Topic
from .parse import ParseError, parse_field
from .drill import tex, tex_mat, tex_set, tex_vec, typed, typed_vec, typed_vecs
from .quiz import mcq, quiz_topic


def _decimal(raw: str, value) -> str | None:
    """A value typed with a decimal point, shown the same way (2.048, not 256/125), to as many places as typed."""
    places = max((len(digits) for digits in re.findall(r"\.(\d+)", raw)), default=0)
    if not places or not value.is_Rational:
        return None
    scale = 10**places
    scaled, remainder = divmod(abs(int(value.p)) * scale, int(value.q))
    if remainder:
        return None  # Rounding would show a different answer from the one the checker accepted.
    whole, fraction = divmod(scaled, scale)
    return f"{'-' if value < 0 else ''}{whole}.{fraction:0{places}d}"


def _render(kind: str, raw: str) -> str:
    value = parse_field(kind, raw)
    if kind == "choice":
        return value
    if kind == "scalar":
        return f"${_decimal(raw, value) or tex(value)}$"
    if kind == "vector":
        return f"${tex_vec(value)}$"
    if kind == "matrix":
        return f"${tex_mat(value)}$"
    if kind == "vectors":
        return f"${tex_set(value)}$"
    if kind == "scalars":
        return "$" + (r",\ ".join(tex(entry) for entry in value) if value else r"\varnothing") + "$"
    raise ValueError(f"unsupported quick-pick option kind: {kind}")


def _matrix_cells(raw: str) -> list[list[str]]:
    # Generator references use typed_mat's bracketed rows, with no nested lists in entries.
    return [row.split(",") for row in raw.strip()[2:-2].split("],[")]


def _matrix_raw(cells: list[list[str]]) -> str:
    return "[" + ",".join("[" + ",".join(row) + "]" for row in cells) + "]"


def _compact_scalar(raw: str) -> str:
    value = parse_field("scalar", raw)
    if any(abs(part) > 10**12 for part in value.as_real_imag()):
        # Internal generator syntax only: retain large powers rather than printing 1,000 digits.
        expression = sympy.sympify(raw.replace("^", "**").replace("i", "I"), evaluate=False)
        return f"${sympy.latex(expression)}$"
    return f"${_decimal(raw, value) or tex(value)}$"


def _perturb(kind: str, raw: str) -> Iterator[str]:
    value = parse_field(kind, raw)
    if kind == "scalar":
        for delta in (1, -1, 2, -2, 3):
            # Preserve unevaluated large-power source syntax.
            yield f"({raw})+({delta})"
        yield f"-({raw})" if "." in raw else typed(-value)
    elif kind == "scalars":
        yield "none"
        for delta in (1, -1, 2, -2):
            changed = list(value)
            if changed:
                changed[0] += delta
            else:
                changed.append(sympy.Integer(delta))
            yield ", ".join(typed(entry) for entry in changed)
    elif kind == "vector":
        yield typed_vec(sympy.zeros(value.rows, 1))
        for index in range(value.rows):
            for delta in (1, -1, 2):
                changed = value.copy()
                changed[index] += delta
                yield typed_vec(changed)


def _headline(
    problem: Problem, rng: random.Random, headlines: Sequence[str], shuffle: bool,
) -> AnswerField:
    available = {field.name: field for field in problem.fields}
    names = [name for name in headlines if name in available and problem.check.reference.get(name)]
    if not names:
        raise ValueError(f"{problem.id}: no answered headline field")
    return available[rng.choice(names) if shuffle else names[0]]


def _generate(
    topic: Topic, seed: int, headlines: Sequence[str], reason: str,
    setup_text: Callable[[Problem], str] | None, shuffle_headlines: bool, matrix_template: bool,
    scratch: str | None,
) -> Problem:
    rng = random.Random(seed)
    problem = topic.generate(seed)
    reference = problem.check.reference
    if not problem.check(reference).correct:
        raise ValueError(f"{problem.id}: drill reference is not accepted")
    field = _headline(problem, rng, headlines, shuffle_headlines)
    raw = reference[field.name]
    near = [sample[field.name] for sample in problem.check.wrong if sample.get(field.name) and sample[field.name] != raw]
    kind = field.kind
    rebuild: Callable[[str], str] = lambda option: option
    project: Callable[[str], str] = lambda option: option
    render: Callable[[str], str] = lambda option: _render(kind, option)
    setup = setup_text(problem) if setup_text is not None else problem.prompt
    question = f"Pick: {field.label}."

    if kind == "matrix":
        matrix = parse_field("matrix", raw)
        cells = _matrix_cells(raw)
        table = field.widget if field.widget and field.widget.get("type") == "table" else None
        positions = [(i, j) for i in range(matrix.rows) for j in range(matrix.cols)
                     if table is None or table["given"][i][j] is None]
        if not positions:
            raise ValueError(f"{problem.id}: {field.name} has no missing cells")
        rng.shuffle(positions)
        if matrix_template:
            # A construction is nonunique. Hold all other entries and any paired matrix fixed,
            # and select an entry whose perturbation really breaks the required property.
            for i, j in positions:
                changed = [row[:] for row in cells]
                changed[i][j] = f"({cells[i][j]})+1"
                if not problem.check(reference | {field.name: _matrix_raw(changed)}).correct:
                    break
            else:
                raise ValueError(f"{problem.id}: no constrained construction entry")
        else:
            i, j = positions[0]
        def replace_entry(option: str) -> str:
            changed = [row[:] for row in cells]
            changed[i][j] = option
            return _matrix_raw(changed)
        def take_entry(option: str) -> str:
            candidate = parse_field("matrix", option)
            if candidate.shape != matrix.shape:
                raise ParseError("different matrix size")
            return _matrix_cells(option)[i][j]
        rebuild, project = replace_entry, take_entry
        raw = cells[i][j]
        kind = "scalar"
        render = _compact_scalar
        question = f"What is the entry in row {i + 1}, column {j + 1} of {field.label}?"
        if table:
            first = table["given"][i][0]
            if table.get("row_labels"):
                row = f"row {table['row_labels'][i]}"
            elif first is not None:
                row = f"the row where {table['columns'][0]} is {first}"
            else:
                row = f"row {i + 1}"
            question = f"In {field.label}, what is {table['columns'][j]} in {row}?"
        if matrix_template:
            parameterized = matrix.copy()
            parameterized[i, j] = Symbol("t")
            fixed = " ".join(
                f"Fix {other.label} = {_render(other.kind, reference[other.name])}."
                for other in problem.fields if other.name != field.name and reference.get(other.name)
            )
            setup += f" {fixed} Take {field.label} = ${tex_mat(parameterized)}$."
            question = "Which value of $t$ satisfies these conditions?"
    elif kind == "vectors":
        completion = parse_field("vectors", raw)
        if completion:
            def replace_vector(option: str) -> str:
                return typed_vecs([parse_field("vector", option), *completion[1:]])
            def take_vector(option: str) -> str:
                candidate = parse_field("vectors", option)
                if not candidate:
                    return typed_vec(sympy.zeros(completion[0].rows, 1))
                return typed_vec(candidate[0])
            rebuild, project = replace_vector, take_vector
            raw = typed_vec(completion[0])
            kind = "vector"
            if completion[1:]:
                setup += " Also include $" + r",\ ".join(tex_vec(vector) for vector in completion[1:]) + "$ (in coordinates)."
            question = "Which coordinate vector completes this basis?"
    elif kind == "choice":
        near.extend(field.choices)

    correct = render(raw)
    distractors: list[str] = []
    seen = {correct}

    def offer(candidate: str) -> None:
        try:
            label = render(candidate)
            if label in seen:
                return
            verdict = problem.check(reference | {field.name: rebuild(candidate)})
            if verdict.correct or verdict.parse_errors:
                return
        except ParseError:
            return
        seen.add(label)
        distractors.append(label)

    for candidate in near:
        try:
            offer(project(candidate))
        except ParseError:
            continue
        if len(distractors) >= 3:
            break
    if len(distractors) < 3 and kind != "choice":
        for candidate in _perturb(kind, raw):
            offer(candidate)
            if len(distractors) >= 3:
                break
    if not distractors:
        raise ValueError(f"{problem.id}: no checker-rejected quick-pick alternative")
    prompt = re.sub(r"\s+", " ", setup).strip() + "\n" + question
    why = f"The right answer is {correct}.\n\n" + reason
    figure = problem.figure
    if scratch:
        source = next((f for f in problem.fields if f.name == scratch), None)
        if source is None or not source.widget:
            raise ValueError(f"{problem.id}: {scratch} has no drawing widget")
        figure = {"type": "widget", "widget": source.widget, "alt": source.label}
    return mcq(f"quiz-{topic.key}", seed, rng, prompt, correct, distractors, why, figure=figure)


def register_quickpick(
    drill: Topic,
    headlines: Sequence[str],
    reason: str,
    *,
    setup: Callable[[Problem], str] | None = None,
    shuffle_headlines: bool = False,
    matrix_template: bool = False,
    scratch: str | None = None,
) -> Topic:
    """Register a computed quiz named ``quiz-<drill.key>`` from a drill's checker samples.

    ``headlines`` lists answer-field names in fallback order; set ``shuffle_headlines``
    to alternate among answered fields instead. ``reason`` explains the course's method.
    ``setup`` may extract the givens from the drill prompt; by default the whole prompt stays.
    With ``matrix_template``, hold other answers and matrix entries fixed and ask for one
    constrained entry, so nonunique matrix constructions remain unambiguous.
    ``scratch`` names a drill widget to draw on without grading it.
    References use the typed formatters from ``mech.drill``.
    """
    if drill.kind != "drill" or not headlines or not reason.strip():
        raise ValueError("a quick pick needs a drill, headline fields, and a reason")
    headlines = tuple(headlines)

    def generate(seed: int) -> Problem:
        return _generate(drill, seed, headlines, reason, setup, shuffle_headlines, matrix_template, scratch)

    return quiz_topic(
        f"quiz-{drill.key}", f"Quick pick: {drill.title}", drill.pattern,
        drill.lectures, generate, computed=True,
    )
