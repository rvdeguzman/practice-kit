"""Shared machinery for course drill modules.

- exact arithmetic helpers and Gauss–Jordan reduction that records its row operations,
  so worked solutions show the same steps a student writes;
- LaTeX formatting and typed formatting (what a student would type);
- random building blocks that give clean integer answers by construction;
- `Checker`, the callable stored in `Problem.check`.

`Checker` also carries sample answers (`reference`, `alternates`, `wrong`) as typed text.
They stay server-side with the checker; the tests replay them through the parsers.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping, Sequence

import sympy
from sympy import Integer, Matrix, zeros

from .core import AnswerField, FieldResult, Problem, Verdict
from .parse import ParseError, parse_field

MATRIX_HINT = "[[1,2],[3,4]]  or  [1,2;3,4]  or  1 2; 3 4"
VECTOR_HINT = "(1, 2, 3)"
VECTORS_HINT = "(1,0,2), (0,1,1)  or one per line; none for the empty set"
SCALAR_HINT = "exact value, e.g. -1/3 or 2^10"
COMPLEX_HINT = "a+bi, e.g. 3-4i or 1/2+3i/2"
SCALARS_HINT = "2, 2, -1  (repeat a value once per multiplicity)"

OP_SEP = r",\ "

Graded = tuple[bool, str] | tuple[bool, str, tuple[int, ...]]
OK: Graded = (True, "correct")


# ---------------------------------------------------------------- exact arithmetic


def norm(x):
    """Canonical form of an exact number (Gaussian rationals become a + b*I)."""
    return x if x.is_Rational else sympy.expand(x)


def is_zero(x) -> bool:
    if x.is_Rational:
        return bool(x.is_zero)
    x = sympy.expand(x)
    if x == 0:
        return True
    real, imag = x.as_real_imag()
    if real.is_Rational and imag.is_Rational:
        return False
    return sympy.simplify(x) == 0  # radicals typed by the student


def all_zero(matrix: Matrix) -> bool:
    return all(is_zero(entry) for entry in matrix)


def col(values: Iterable) -> Matrix:
    return Matrix(list(values))


def columns(matrix: Matrix) -> list[Matrix]:
    return [matrix[:, j] for j in range(matrix.cols)]


def hstack(vectors: Sequence[Matrix]) -> Matrix:
    return Matrix.hstack(*vectors)


@dataclass(frozen=True)
class Reduction:
    """Gauss–Jordan elimination with its row operations."""

    start: Matrix
    rref: Matrix
    pivots: tuple[int, ...]
    steps: tuple[tuple[tuple[str, ...], Matrix], ...]  # (LaTeX row operations, matrix after them)


def _coefficient(x) -> str:
    """LaTeX for a row-operation multiplier; empty for 1."""
    if x == 1:
        return ""
    return tex(x) if x.is_Rational else rf"({tex(x)})"


def reduce(matrix: Matrix, cols: int | None = None) -> Reduction:
    """Reduced echelon form, pivoting only in the first `cols` columns (augmented systems)."""
    rows = matrix.tolist()
    height = len(rows)
    width = matrix.cols if cols is None else cols
    pivots: list[int] = []
    steps: list[tuple[tuple[str, ...], Matrix]] = []
    r = 0
    for c in range(width):
        if r == height:
            break
        candidates = [i for i in range(r, height) if not is_zero(rows[i][c])]
        if not candidates:
            continue
        # Prefer a pivot of 1, then -1, to keep the arithmetic in integers.
        pick = candidates[0]
        for wanted in (1, -1):
            match = [i for i in candidates if rows[i][c] == wanted]
            if match:
                pick = match[0]
                break
        ops: list[str] = []
        if pick != r:
            rows[r], rows[pick] = rows[pick], rows[r]
            ops.append(rf"R_{r + 1} \leftrightarrow R_{pick + 1}")
        pivot = rows[r][c]
        if pivot != 1:
            rows[r] = [norm(entry / pivot) for entry in rows[r]]
            scale = norm(1 / pivot)
            ops.append(
                rf"R_{r + 1} \leftarrow -R_{r + 1}"
                if scale == -1
                else rf"R_{r + 1} \leftarrow {_coefficient(scale)} R_{r + 1}"
            )
        for i in range(height):
            factor = rows[i][c]
            if i == r or is_zero(factor):
                continue
            rows[i] = [norm(a - factor * b) for a, b in zip(rows[i], rows[r])]
            if factor.is_Rational:
                sign, size = ("-", factor) if factor > 0 else ("+", -factor)
            else:
                sign, size = "-", factor
            ops.append(rf"R_{i + 1} \leftarrow R_{i + 1} {sign} {_coefficient(size)}R_{r + 1}")
        if ops:
            steps.append((tuple(ops), Matrix(rows)))
        pivots.append(c)
        r += 1
    return Reduction(matrix, Matrix(rows), tuple(pivots), tuple(steps))


def rank(matrix: Matrix) -> int:
    if matrix.cols == 0 or matrix.rows == 0:
        return 0
    return len(reduce(matrix).pivots)


def kernel_basis(reduction: Reduction, n: int) -> list[Matrix]:
    """One kernel vector per free variable among the first n columns, read off the RREF."""
    basis = []
    for free in range(n):
        if free in reduction.pivots:
            continue
        vector = zeros(n, 1)
        vector[free] = 1
        for row, pivot in enumerate(reduction.pivots):
            vector[pivot] = -reduction.rref[row, free]
        basis.append(vector)
    return basis


def particular(reduction: Reduction, n: int) -> Matrix:
    """The solution of (A | b) with every free variable set to 0."""
    vector = zeros(n, 1)
    for row, pivot in enumerate(reduction.pivots):
        vector[pivot] = reduction.rref[row, n]
    return vector


def clear_denominators(vector: Matrix) -> Matrix:
    """Scale a rational vector to integer entries with no common factor."""
    if not all(entry.is_Rational for entry in vector):
        return vector
    scale = math.lcm(*(int(entry.q) for entry in vector))
    scaled = [int(entry * scale) for entry in vector]
    common = math.gcd(*scaled) or 1
    return Matrix([Integer(entry // common) for entry in scaled])


def in_span(basis: Matrix, vector: Matrix) -> bool:
    """`basis` has independent columns; is `vector` a combination of them?"""
    return rank(basis.row_join(vector)) == basis.cols


def poly_mul(p: Sequence[int], q: Sequence[int]) -> list[int]:
    """Product of two polynomials given as ascending coefficient lists."""
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        for j, b in enumerate(q):
            out[i + j] += a * b
    return out


# ---------------------------------------------------------------- LaTeX


def tex(x) -> str:
    if isinstance(x, int):
        return str(x)
    if x.is_Integer:
        return str(x)
    if x.is_Rational:
        sign = "-" if x < 0 else ""
        return rf"{sign}\frac{{{abs(x.p)}}}{{{x.q}}}"
    return sympy.latex(norm(x))


def tex_mat(matrix: Matrix) -> str:
    body = r" \\ ".join(
        " & ".join(tex(matrix[i, j]) for j in range(matrix.cols)) for i in range(matrix.rows)
    )
    return rf"\begin{{pmatrix}} {body} \end{{pmatrix}}"


def tex_aug(matrix: Matrix, split: int) -> str:
    """Augmented matrix with a bar after column `split`."""
    body = r" \\ ".join(
        " & ".join(tex(matrix[i, j]) for j in range(matrix.cols)) for i in range(matrix.rows)
    )
    spec = "c" * split + "|" + "c" * (matrix.cols - split)
    return rf"\left(\begin{{array}}{{{spec}}} {body} \end{{array}}\right)"


def tex_vec(vector: Matrix) -> str:
    return "(" + ", ".join(tex(entry) for entry in vector) + ")"


def tex_set(vectors: Sequence[Matrix]) -> str:
    if not vectors:
        return r"\varnothing"
    return r"\{" + ",\\ ".join(tex_vec(vector) for vector in vectors) + r"\}"


def tex_sum(terms: Iterable[tuple[object, str]]) -> str:
    """`2x - y + 3` from (coefficient, symbol) pairs; zero terms are dropped."""
    out: list[str] = []
    for coefficient, symbol in terms:
        coefficient = sympy.sympify(coefficient)
        if is_zero(coefficient):
            continue
        if coefficient.is_Rational:
            negative = coefficient < 0
            size = -coefficient if negative else coefficient
            body = symbol if (size == 1 and symbol) else tex(size) + symbol
        else:
            negative = False
            body = rf"({tex(coefficient)}){symbol}" if symbol else tex(coefficient)
        if out:
            out.append((" - " if negative else " + ") + body)
        else:
            out.append(("-" if negative else "") + body)
    return "".join(out) or "0"


def tex_poly(coefficients: Sequence, var: str = "x", descending: bool = False) -> str:
    """Polynomial from ascending coefficients; printed ascending unless `descending`."""
    terms = [
        (c, "" if k == 0 else var if k == 1 else f"{var}^{k}") for k, c in enumerate(coefficients)
    ]
    return tex_sum(reversed(terms) if descending else terms)


def tex_combo(coefficients: Iterable, name: str = "v") -> str:
    r"""`2\vec{v}_1 - \vec{v}_3` from coefficients."""
    return tex_sum((c, rf"\vec{{{name}}}_{k}") for k, c in enumerate(coefficients, 1))


def tex_steps(reduction: Reduction, split: int | None = None) -> str:
    """The reduction as Markdown: the start matrix, then one line per group of row operations."""

    def show(matrix: Matrix) -> str:
        return tex_aug(matrix, split) if split is not None else tex_mat(matrix)

    lines = [f"$${show(reduction.start)}$$"]
    for ops, matrix in reduction.steps:
        lines.append(f"${OP_SEP.join(ops)}$:")
        lines.append(rf"$$\longrightarrow\ {show(matrix)}$$")
    if not reduction.steps:
        lines.append("This is already in reduced echelon form.")
    return "\n\n".join(lines)


def pivot_list(pivots: Sequence[int]) -> str:
    return ", ".join(str(p + 1) for p in pivots)


def pivots_in(pivots: Sequence[int]) -> str:
    """`pivots are in columns 1, 3` / `pivot is in column 1`."""
    if len(pivots) == 1:
        return f"pivot is in column {pivots[0] + 1}"
    return f"pivots are in columns {pivot_list(pivots)}"


# ---------------------------------------------------------------- typed (student syntax)


def typed(x) -> str:
    x = norm(sympy.sympify(x))
    if x.is_Rational:
        return str(x)
    real, imag = x.as_real_imag()
    if real.is_Rational and imag.is_Rational:
        if abs(imag) == 1:
            part = "i" if imag > 0 else "-i"
        else:
            part = f"{imag.p}i" if imag.q == 1 else f"{imag.p}i/{imag.q}"
        if real == 0:
            return part
        return f"{real}{'+' if imag > 0 else ''}{part}"
    return sympy.sstr(x).replace("**", "^").replace("I", "i").replace(" ", "")


def typed_vec(vector: Matrix) -> str:
    return "(" + ",".join(typed(entry) for entry in vector) + ")"


def typed_vecs(vectors: Sequence[Matrix], lines: bool = False) -> str:
    if not vectors:
        return "none"
    if lines:
        return "\n".join(", ".join(typed(entry) for entry in vector) for vector in vectors)
    return ", ".join(typed_vec(vector) for vector in vectors)


def typed_mat(matrix: Matrix, rows: bool = False) -> str:
    """`[[1,2],[3,4]]`, or `1 2; 3 4` when `rows`."""
    table = [[typed(matrix[i, j]) for j in range(matrix.cols)] for i in range(matrix.rows)]
    if rows:
        return "; ".join(" ".join(row) for row in table)
    return "[" + ",".join("[" + ",".join(row) + "]" for row in table) + "]"


def typed_list(values: Iterable) -> str:
    return ", ".join(typed(value) for value in values)


# ---------------------------------------------------------------- random building blocks


def nonzero(rng: random.Random, low: int, high: int) -> int:
    value = 0
    while value == 0:
        value = rng.randint(low, high)
    return value


def unimodular(rng: random.Random, n: int, bound: int = 3, dense: bool = True) -> Matrix:
    """Integer matrix with determinant ±1 whose entries and inverse entries stay small."""
    if n == 1:
        return Matrix([[rng.choice((1, -1))]])
    while True:
        rows = [[int(i == j) for j in range(n)] for i in range(n)]
        for _ in range(rng.randint(n, 2 * n)):
            i, j = rng.sample(range(n), 2)
            c = rng.choice((1, 1, -1, -1, 2, -2))
            rows[i] = [a + c * b for a, b in zip(rows[i], rows[j])]
        if rng.random() < 0.3:
            k = rng.randrange(n)
            rows[k] = [-a for a in rows[k]]
        if max(abs(a) for row in rows for a in row) > bound:
            continue
        zero_count = sum(a == 0 for row in rows for a in row)
        if dense and zero_count > (n * n) // 3:
            continue
        matrix = Matrix(rows)
        if max(abs(a) for a in matrix.inv()) > bound + 2:
            continue
        return matrix


def echelon(rng: random.Random, r: int, n: int) -> Matrix:
    """Random r×n reduced echelon matrix of rank r with a pivot in column 1."""
    pivots = [0] + sorted(rng.sample(range(1, n), r - 1))
    matrix = zeros(r, n)
    for row, pivot in enumerate(pivots):
        matrix[row, pivot] = 1
    for free in range(n):
        if free in pivots:
            continue
        above = [row for row, pivot in enumerate(pivots) if pivot < free]
        for row in above:
            matrix[row, free] = rng.choice((-2, -1, -1, 0, 1, 1, 2, 3))
        filled = [row for row in above if matrix[row, free] != 0]
        if not filled:
            filled = [rng.choice(above)]
            matrix[filled[0], free] = rng.choice((-1, 1, 2))
        if len(filled) == 1 and len(above) > 1 and rng.random() < 0.8:
            # A lone 1 would repeat a pivot column; mix in a second pivot column instead.
            other = rng.choice([row for row in above if row != filled[0]])
            matrix[other, free] = rng.choice((-2, -1, 1, 2))
    return matrix


def rank_factor(rng: random.Random, m: int, n: int, r: int, bound: int = 9) -> tuple[Matrix, Matrix]:
    """An m×n integer matrix A of rank r whose reduced echelon form is integer.

    A = U[:, :r] · R with U unimodular and R a random reduced echelon matrix, so row
    reduction stays clean.  Returns (A, U); the columns U[:, r:] lie outside Ran A.
    """
    while True:
        u = unimodular(rng, m, dense=m > 1)
        a = u[:, :r] * echelon(rng, r, n)
        if (
            max(abs(entry) for entry in a) <= bound
            and all(any(a[i, j] != 0 for j in range(n)) for i in range(m))
            and sum(entry == 0 for entry in a) <= (m * n) // 3
        ):
            return a, u


# ---------------------------------------------------------------- checking


@dataclass(frozen=True)
class Slip:
    """A known mistake: a wrong answer that `match`es it is told `message` instead of a bare "incorrect".

    `sample` is the mistake as a student would type it; the tests check that it earns `message`.
    A message names the mistake and never shows the expected value.
    """

    sample: str
    message: str
    match: Callable[[object], bool]


def slips_for(
    pairs: Iterable[tuple[object, str]],
    expected,
    close: Callable[[object, object], bool],
    typed_as: Callable[[object], str],
) -> tuple[Slip, ...]:
    """Slips for (wrong value, message) pairs, matched with the part's own tolerance `close`.

    A slip whose typed sample the part would accept, or that an earlier slip already catches, could never
    be shown, so it is dropped: generators may list every mistake without checking for coincidences.
    """
    kept: list[tuple[object, str, str]] = []
    for value, message in pairs:
        value = sympy.sympify(value)
        sample = typed_as(value)
        typed_value = parse_field("scalar", sample)
        if close(typed_value, expected) or any(close(typed_value, earlier) for earlier, _, _ in kept):
            continue
        kept.append((value, message, sample))
    return tuple(Slip(sample, message, lambda given, value=value: close(given, value)) for value, message, sample in kept)


@dataclass(frozen=True)
class Part:
    """One answer field and how to grade it.

    `grade` receives the parsed value and returns (ok, message), optionally followed by marks.
    A part with `gate` set depends on a choice field: it is graded only when that choice was answered correctly,
    and only if `applies` (e.g. coefficients only make sense when the vector is in the span).
    With `context` set, `grade` is called as grade(value, values) and sees every parsed answer
    (S is checked against the student's own D); it may return ok=None for "cannot grade yet".
    When `grade` says wrong, the first of `slips` that matches the answer supplies the message.
    """

    field: AnswerField
    grade: Callable[..., Graded]
    gate: str | None = None
    applies: bool = True
    blank: Graded = (False, "no answer given")
    context: bool = False
    slips: tuple[Slip, ...] = ()


@dataclass(frozen=True)
class Checker:
    parts: tuple[Part, ...]
    reference: Mapping[str, str]  # the model answer, as a student would type it
    alternates: tuple[Mapping[str, str], ...]  # other answers that must be accepted
    wrong: tuple[Mapping[str, str], ...]  # near misses that must be rejected

    def __call__(self, answers: Mapping[str, str]) -> Verdict:
        values: dict[str, object] = {}
        failures: dict[str, str] = {}
        for part in self.parts:
            field = part.field
            raw = answers.get(field.name)
            raw = "" if raw is None else str(raw).strip()
            if not raw:
                continue
            if field.kind == "choice":
                if raw in field.choices:
                    values[field.name] = raw
                else:
                    failures[field.name] = f"'{raw}' is not one of the choices"
                continue
            try:
                values[field.name] = parse_field(field.kind, raw)
            except ParseError as error:
                failures[field.name] = str(error)
        if failures:
            return Verdict(
                correct=False,
                fields=tuple(
                    FieldResult(
                        part.field.name,
                        None,
                        failures.get(part.field.name, "not graded: fix the syntax error first"),
                    )
                    for part in self.parts
                ),
                parse_errors=tuple(
                    f"{part.field.name}: {failures[part.field.name]}"
                    for part in self.parts
                    if part.field.name in failures
                ),
            )
        results: dict[str, Graded | tuple[None, str]] = {}
        for part in self.parts:
            if part.gate is None:
                results[part.field.name] = self._grade(part, values)
        for part in self.parts:
            if part.gate is None:
                continue
            if results[part.gate][0] is not True:
                results[part.field.name] = (None, "not graded: it depends on the choice above")
            elif not part.applies:
                results[part.field.name] = (None, "not needed here")
            else:
                results[part.field.name] = self._grade(part, values)
        fields = tuple(FieldResult(part.field.name, *results[part.field.name]) for part in self.parts)
        return Verdict(correct=all(result.ok is not False for result in fields), fields=fields)

    @staticmethod
    def _grade(part: Part, values: Mapping[str, object]) -> Graded:
        if part.field.name not in values:
            return part.blank
        value = values[part.field.name]
        result = part.grade(value, values) if part.context else part.grade(value)
        if result[0] is False:
            slip = next((slip for slip in part.slips if slip.match(value)), None)
            if slip:
                return (False, slip.message, *result[2:])
        return result


def make_problem(
    topic: str,
    seed: int,
    prompt: str,
    parts: Sequence[Part],
    answer: str,
    solution: str,
    reference: Mapping[str, str],
    alternates: Sequence[Mapping[str, str]],
    wrong: Sequence[Mapping[str, str]],
    *,
    figure: Mapping | None = None,
) -> Problem:
    """Assemble a Problem.  `alternates` and `wrong` are overrides applied to `reference`."""
    reference = dict(reference)
    return Problem(
        id=f"{topic}-{seed}",
        topic=topic,
        seed=seed,
        prompt=prompt,
        fields=tuple(part.field for part in parts),
        figure=figure,
        answer=answer,
        solution=solution,
        check=Checker(
            parts=tuple(parts),
            reference=reference,
            alternates=tuple(reference | dict(change) for change in alternates),
            wrong=tuple(reference | dict(change) for change in wrong),
        ),
    )


def choice_part(
    name: str, label: str, choices: tuple[str, ...], expected: str, nudge: str = ""
) -> Part:
    def grade(given: object) -> Graded:
        if given == expected:
            return OK
        return False, "incorrect" + (f": {nudge}" if nudge else "")

    return Part(AnswerField(name, label, "choice", choices=choices), grade)


def scalar_part(
    name: str, label: str, expected, hint: str = SCALAR_HINT, complex_parts: bool = False,
    slips: Iterable[tuple[object, str]] = (), **kw,
) -> Part:
    """An exact value.  `slips` pairs a value a known mistake produces with the message naming that mistake."""
    expected = sympy.sympify(expected)

    def grade(given) -> Graded:
        difference = norm(given - expected)
        if is_zero(difference):
            return OK
        if complex_parts:
            real, imag = difference.as_real_imag()
            if is_zero(imag):
                return False, "the real part is wrong"
            if is_zero(real):
                return False, "the imaginary part is wrong"
            return False, "both the real and the imaginary part are wrong"
        return False, "incorrect value"

    caught = slips_for(slips, expected, lambda a, b: is_zero(norm(a - b)), typed)
    return Part(AnswerField(name, label, "scalar", hint=hint, optional="gate" in kw), grade, slips=caught, **kw)


def _typed_cell(value, slack) -> str:
    """A table cell as a student types it: a column with slack 10^-k takes k decimal places (half up)."""
    if not slack or value.is_integer or not value.is_real:
        return typed(value)
    places = next((k for k in range(1, 7) if slack == sympy.Rational(1, 10**k)), None)
    if places is None:
        return typed(value)
    scale = 10**places
    rounded = int(sympy.floor(abs(value) * scale + sympy.S.Half))
    whole, fraction = divmod(rounded, scale)
    sign = "-" if value < 0 else ""
    return f"{sign}{whole}.{fraction:0{places}d}"


def table_part(
    name: str, label: str, expected: Sequence[Sequence], columns: Sequence[str], *,
    given: Sequence[Sequence[bool]] | None = None, slack: Sequence | None = None,
    row_labels: Sequence[str] | None = None, add_rows: bool = False,
    slips: Iterable[tuple[int, int, object, str]] = (),
) -> Part:
    """A numeric table with (row, column, wrong value, message) slips matched using column slack."""
    expected = Matrix(expected)
    columns = list(columns)
    if len(columns) != expected.cols:
        raise ValueError("table columns must match the expected table")
    tolerances = [sympy.sympify(value) for value in slack] if slack is not None else [sympy.S.Zero] * expected.cols
    if len(tolerances) != expected.cols or any(value < 0 for value in tolerances):
        raise ValueError("provide one nonnegative slack per column")
    if given is not None and (len(given) != expected.rows or any(len(row) != expected.cols for row in given)):
        raise ValueError("given mask must match the expected table")
    if row_labels is not None and len(row_labels) != expected.rows:
        raise ValueError("row labels must match the expected table")
    widget = {
        "type": "table", "columns": columns, "rows": expected.rows,
        "given": [[_typed_cell(expected[i, j], tolerances[j]) if given is not None and given[i][j] else None
                   for j in range(expected.cols)] for i in range(expected.rows)],
        "add_rows": add_rows,
    }
    if row_labels is not None:
        widget["row_labels"] = list(row_labels)

    cell_slips = []
    caught = []
    for row, column, wrong, message in slips:
        if not (0 <= row < expected.rows and 0 <= column < expected.cols):
            raise ValueError("slip cell must be inside the expected table")
        typed_wrong = _typed_cell(sympy.sympify(wrong), tolerances[column])
        wrong = parse_field("scalar", typed_wrong)
        if _within_slack(wrong, expected[row, column], tolerances[column]):
            continue
        if any(r == row and c == column and _within_slack(wrong, w, tolerances[column])
               for r, c, w, _ in cell_slips):
            continue
        cell_slips.append((row, column, wrong, message))
        sample = expected.copy()
        sample[row, column] = wrong
        caught.append(Slip(
            "[" + ",".join("[" + ",".join(_typed_cell(sample[i, j], tolerances[j]) for j in range(expected.cols)) + "]"
                           for i in range(expected.rows)) + "]",
            message,
            lambda value, sample=sample: value.shape == sample.shape and all(
                _within_slack(value[i, j], sample[i, j], tolerances[j])
                for i in range(expected.rows) for j in range(expected.cols)),
        ))

    def grade(value: Matrix) -> Graded:
        if value.rows != expected.rows:
            return False, f"this table needs {expected.rows} rows"
        if value.cols != expected.cols:
            return False, f"this table needs {expected.cols} columns"
        marks = tuple(i * expected.cols + j for i in range(expected.rows) for j in range(expected.cols)
                      if not _within_slack(value[i, j], expected[i, j], tolerances[j]))
        if not marks:
            return OK
        messages = {}
        for index in marks:
            row, column = divmod(index, expected.cols)
            for r, c, wrong, message in cell_slips:
                if r == row and c == column and _within_slack(value[row, column], wrong, tolerances[column]):
                    messages[message] = None
                    break
        if messages:
            return False, "; ".join(messages), marks
        names = ", ".join(columns[j] for j in range(expected.cols) if any(k % expected.cols == j for k in marks))
        return False, f"{len(marks)} incorrect cell{'s' if len(marks) != 1 else ''}; check {names}", marks

    return Part(AnswerField(name, label, "matrix", hint=MATRIX_HINT, widget=widget), grade, slips=tuple(caught))


def _within_slack(value, expected, slack) -> bool:
    difference = norm(value - expected)
    return is_zero(difference) or (slack > 0 and difference.is_real is True and abs(difference) <= slack)


def handles_part(
    name: str, label: str, expected: Sequence, widget: Mapping, slack=0,
) -> Part:
    """Grade named coordinates without putting their expected positions in the widget."""
    expected = tuple(sympy.sympify(value) for value in expected)
    slack = sympy.sympify(slack)
    if slack < 0:
        raise ValueError("slack must be nonnegative")
    handles = widget.get("handles", widget.get("labels", ()))
    if len(handles) != len(expected):
        raise ValueError("provide one label or handle per expected value")
    labels = [str(handle.get("label", f"handle {i + 1}")) if isinstance(handle, Mapping) else str(handle)
              for i, handle in enumerate(handles)]

    def grade(value: Matrix) -> Graded:
        if value.rows != len(expected):
            return False, f"this answer needs {len(expected)} handles"
        marks = tuple(i for i, target in enumerate(expected) if not _within_slack(value[i], target, slack))
        if not marks:
            return OK
        return False, "check " + ", ".join(labels[i] for i in marks), marks

    return Part(AnswerField(name, label, "vector", hint=VECTOR_HINT, widget=widget), grade)


def grade_matrix(expected: Matrix, by_columns: bool = False) -> Callable[[Matrix], Graded]:
    def grade(given: Matrix) -> Graded:
        if given.shape != expected.shape:
            return False, f"wrong size: you gave a {given.rows}×{given.cols} matrix"
        bad = [
            (i + 1, j + 1)
            for i in range(expected.rows)
            for j in range(expected.cols)
            if not is_zero(given[i, j] - expected[i, j])
        ]
        if not bad:
            return OK
        if by_columns:
            cols = sorted({j for _, j in bad})
            noun = "column" if len(cols) == 1 else "columns"
            verb = "is" if len(cols) == 1 else "are"
            return False, f"{noun} {', '.join(map(str, cols))} {verb} wrong"
        if len(bad) <= 4:
            noun = "entry" if len(bad) == 1 else "entries"
            verb = "is" if len(bad) == 1 else "are"
            return False, f"{noun} {', '.join(f'({i},{j})' for i, j in bad)} {verb} wrong"
        return False, f"{len(bad)} of the {expected.rows * expected.cols} entries are wrong"

    return grade


def matrix_part(name: str, label: str, expected: Matrix, by_columns: bool = False, **kw) -> Part:
    return Part(
        AnswerField(name, label, "matrix", hint=MATRIX_HINT, optional="gate" in kw),
        grade_matrix(expected, by_columns),
        **kw,
    )


def basis_part(
    name: str,
    label: str,
    dim: int,
    n: int,
    member: Callable[[Matrix], bool],
    space: str,
    why: str,
    **kw,
) -> Part:
    """Any basis passes: right vectors (each in the space), independent, enough of them.

    `space` and `why` are plain text for messages, e.g. "ker A" and "A v ≠ 0".
    """

    def grade(given: list[Matrix]) -> Graded:
        for k, vector in enumerate(given, 1):
            if vector.rows != n:
                return False, f"vector {k} has {vector.rows} entries; vectors here have {n}"
        for k, vector in enumerate(given, 1):
            if not member(vector):
                return False, f"vector {k} is not in {space}: {why}"
        if not given:
            if dim == 0:
                return OK
            return False, f"{space} is not the zero space, so a basis has at least one vector"
        if rank(hstack(given)) < len(given):
            return False, "your vectors are linearly dependent, so they are not a basis"
        if len(given) < dim:
            return (
                False,
                f"your vectors lie in {space} and are independent, but they do not span it: "
                "a basis needs more vectors",
            )
        return OK

    return Part(
        AnswerField(name, label, "vectors", hint=VECTORS_HINT, optional="gate" in kw), grade, **kw
    )


def multiset_part(
    name: str,
    label: str,
    expected: Sequence,
    count_message: str,
    noun: str,
    why: str,
) -> Part:
    """A list of numbers where order is free and repeats count (roots, eigenvalues).

    `count_message` is formatted with k = how many values the student listed;
    `noun`/`why` build "3 is not a root: p(3) ≠ 0" with {z} replaced by the typed value.
    """
    expected = [norm(sympy.sympify(value)) for value in expected]
    distinct = list(dict.fromkeys(expected))

    def grade(given: list) -> Graded:
        given = [norm(value) for value in given]
        if len(given) != len(expected):
            return False, count_message.format(k=len(given))
        matched: dict[object, int] = dict.fromkeys(distinct, 0)
        for value in given:
            hit = next((e for e in distinct if is_zero(value - e)), None)
            if hit is None:
                z = typed(value)
                return False, f"{z} is not {noun}: {why.format(z=z)}"
            matched[hit] += 1
        for value in distinct:
            if matched[value] != expected.count(value):
                return False, f"the multiplicity of {typed(value)} is wrong"
        return OK

    return Part(AnswerField(name, label, "scalars", hint=SCALARS_HINT), grade)


VALUE_SET_HINT = "-2, 3  (order free; none if no value works)"


def value_set_part(name: str, label: str, expected: Sequence, noun: str, **kw) -> Part:
    """A set of numbers ("for which k ..."): order free, repeats ignored, `none` for the empty set.

    `noun` names what each value must be, e.g. "a value of k with no solution".
    """
    expected = list(dict.fromkeys(norm(sympy.sympify(value)) for value in expected))

    def grade(given: list) -> Graded:
        given = list(dict.fromkeys(norm(value) for value in given))
        for value in given:
            if not any(is_zero(value - e) for e in expected):
                return False, f"{typed(value)} is not {noun}"
        missing = sum(not any(is_zero(g - e) for g in given) for e in expected)
        if missing:
            return False, f"{missing} value{'s' if missing > 1 else ''} missing"
        return OK

    return Part(AnswerField(name, label, "scalars", hint=VALUE_SET_HINT, optional="gate" in kw), grade, **kw)


def outside(member: Callable[[Matrix], bool], vector: Matrix) -> Matrix:
    """A small perturbation of `vector` that fails `member` (for near-miss samples)."""
    for index in range(vector.rows):
        for delta in (1, -1, 2):
            candidate = vector.copy()
            candidate[index] += delta
            if not member(candidate):
                return candidate
    raise ValueError("every perturbation stays in the space")


def basis_samples(basis: list[Matrix], member: Callable[[Matrix], bool], dim_field: str = "dim") -> tuple[dict, list, list]:
    """Typed reference, alternates and near misses for a `dim` + `basis` answer."""
    reference = {dim_field: str(len(basis)), "basis": typed_vecs(basis)}
    changed = [-2 * basis[0]] + basis[1:]
    if len(basis) > 1:
        changed[1] = basis[0] + basis[1]
    alternates = [{"basis": typed_vecs(changed, lines=True)}, {"basis": typed_vecs(basis[::-1])}]
    wrong = [
        {dim_field: str(len(basis) + 1)},
        {"basis": typed_vecs(basis[:-1])},
        {"basis": typed_vecs(basis + [basis[0] * 3])},
    ]
    try:
        wrong.append({"basis": typed_vecs(basis[:-1] + [outside(member, basis[-1])])})
    except ValueError:
        pass  # the space is everything: no vector lies outside it
    return reference, alternates, wrong


def bump(matrix: Matrix, i: int = 0, j: int = 0) -> Matrix:
    """The matrix with one entry changed."""
    changed = matrix.copy()
    changed[i, j] += 1
    return changed


def weighted(rng: random.Random, options: Sequence[tuple[object, int]]):
    values, weights = zip(*options)
    return rng.choices(values, weights=weights)[0]
