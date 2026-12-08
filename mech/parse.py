"""Answer-syntax parsing: student text in, exact SymPy objects out.

This is the boundary between the browser and the checkers.  Nothing here calls eval or
sympify; scalars go through a small recursive-descent parser, so a typo yields a
`ParseError` with a message the student can act on, never a traceback.

Accepted syntax
- scalar:  `7`, `-1/3`, `0.5`, `3+4i`, `2^10`, `sqrt(2)`, `(1+i)/2`, `2i`, `3(1-i)`
- scalars: `2, 2, -1` (a multiset; also one per line), `none` / `{}` for the empty list
- vector:  `(1,2,3)`, `1,2,3`, `[1,2,3]`, `1 2 3`
- vectors: `(1,1),(5,2)`, one per line, or `none` / `{}` for the empty set
- matrix:  `[[1,2],[3,4]]`, `1 2; 3 4`, or one row per line
"""

from __future__ import annotations

import re

import sympy
from sympy import I, Integer, Matrix, Rational

from .core import FieldKind


class ParseError(ValueError):
    """Malformed answer text.  `str(error)` is shown to the student."""


_MAX_LEN = 4000
_MAX_BITS = 20_000  # bound on the size of any intermediate value
_MAX_DEPTH = 40  # nested parentheses, stacked signs, towers of exponents
_TRANSLATE = str.maketrans(
    {
        "−": "-",
        "–": "-",
        "—": "-",
        "×": "*",
        "·": "*",
        "⋅": "*",
        "÷": "/",
        "{": "(",
        "}": ")",
        "\t": " ",
        "\r": "",
        "\u00a0": " ",
    }
)
_EMPTY_WORDS = {"none", "empty", "()", "[]", "∅", "ø", "nothing", "no vectors"}
_TOKEN = re.compile(r"\s*(?:(\d+\.\d+|\.\d+|\d+)|(sqrt|√)|(\*\*)|(.))", re.IGNORECASE)
_OPEN = {"(": ")", "[": "]"}
_CLOSE = {")", "]"}


def _clean(text: str) -> str:
    if not isinstance(text, str):
        raise ParseError("answer must be text")
    if len(text) > _MAX_LEN:
        raise ParseError("answer is too long")
    return text.translate(_TRANSLATE).strip()


class _Scalar:
    """Recursive descent over one scalar expression.

    expr  := term (('+' | '-') term)*
    term  := unary (('*' | '/') unary | atom-start power)*      implicit product: 2i, 3(1+i)
    unary := ('+' | '-') unary | power
    power := atom ('^' unary)?                                   -2^2 is -(2^2)
    atom  := number | 'i' | 'sqrt' '(' expr ')' | '(' expr ')'
    """

    def __init__(self, text: str):
        self.text = text
        self.tokens: list[tuple[str, str]] = []
        for number, root, power, other in _TOKEN.findall(text):
            if number:
                self.tokens.append(("num", number))
            elif root:
                self.tokens.append(("sqrt", "sqrt"))
            elif power:
                self.tokens.append(("op", "^"))
            elif other in "iI":
                self.tokens.append(("i", "i"))
            elif other in "+-*/^()":
                self.tokens.append(("op", other))
            elif other == "[":
                self.tokens.append(("op", "("))
            elif other == "]":
                self.tokens.append(("op", ")"))
            elif other.strip():
                raise ParseError(self._unknown(other))
        self.pos = 0
        self.depth = 0

    def _unknown(self, char: str) -> str:
        if char == ",":
            return f"unexpected ',' in the number '{self.text}': a single value is expected here"
        if char.isalpha():
            return (
                f"unexpected '{char}' in '{self.text}': only numbers, i, sqrt(...), "
                "+ - * / ^ and parentheses are allowed"
            )
        return f"unexpected character '{char}' in '{self.text}'"

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else ("end", "")

    def take(self) -> tuple[str, str]:
        token = self.peek()
        self.pos += 1
        return token

    def parse(self):
        if not self.tokens:
            raise ParseError("empty value")
        value, _ = self.expr()
        kind, text = self.peek()
        if kind != "end":
            if text == ")":
                raise ParseError(f"unbalanced ')' in '{self.text}'")
            raise ParseError(f"unexpected '{text}' in '{self.text}'")
        return sympy.expand(value)

    def _bounded(self, bits: int) -> int:
        if bits > _MAX_BITS:
            raise ParseError(f"'{self.text}' is too large to evaluate")
        return bits

    def expr(self):
        value, bits = self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            _, op = self.take()
            right, right_bits = self.term()
            value = value + right if op == "+" else value - right
            bits = self._bounded(bits + right_bits + 1)
        return value, bits

    def term(self):
        value, bits = self.unary()
        while True:
            kind, text = self.peek()
            if (kind, text) in (("op", "*"), ("op", "/")):
                self.take()
                right, right_bits = self.unary()
                if text == "/":
                    if sympy.expand(right) == 0:
                        raise ParseError(f"division by zero in '{self.text}'")
                    value = value / right
                else:
                    value = value * right
            elif kind in ("i", "sqrt") or (kind, text) == ("op", "("):
                right, right_bits = self.power()
                value = value * right
            elif kind == "num":
                raise ParseError(
                    f"two numbers in a row in '{self.text}': separate values with commas, "
                    "or write * for a product"
                )
            else:
                return value, bits
            bits = self._bounded(bits + right_bits)

    def unary(self):
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise ParseError(f"'{self.text}' is nested too deeply")
        try:
            if self.peek() == ("op", "-"):
                self.take()
                value, bits = self.unary()
                return -value, bits
            if self.peek() == ("op", "+"):
                self.take()
                return self.unary()
            return self.power()
        finally:
            self.depth -= 1

    def power(self):
        base, bits = self.atom()
        if self.peek() != ("op", "^"):
            return base, bits
        self.take()
        exponent, _ = self.unary()
        exponent = sympy.expand(exponent)
        if not exponent.is_Integer:
            raise ParseError(f"exponents must be integers in '{self.text}'")
        power = int(exponent)
        base = sympy.expand(base)
        if base == 0 and power < 0:
            raise ParseError(f"division by zero in '{self.text}'")
        bits = self._bounded(bits * max(abs(power), 1))
        return base**power, bits

    def atom(self):
        kind, text = self.take()
        if kind == "num":
            value = Rational(text) if "." in text else Integer(text)
            return value, value.p.bit_length() + value.q.bit_length()
        if kind == "i":
            return I, 2
        if kind == "sqrt":
            if self.peek() != ("op", "("):
                raise ParseError(f"write sqrt with parentheses, like sqrt(2), in '{self.text}'")
            self.take()
            inner, bits = self.expr()
            self._close()
            return sympy.sqrt(sympy.expand(inner)), bits
        if (kind, text) == ("op", "("):
            if self.peek() == ("op", ")"):
                raise ParseError(f"empty parentheses in '{self.text}'")
            inner, bits = self.expr()
            self._close()
            return inner, bits
        if kind == "end":
            raise ParseError(f"'{self.text}' is incomplete")
        raise ParseError(f"unexpected '{text}' in '{self.text}'")

    def _close(self) -> None:
        if self.take() != ("op", ")"):
            raise ParseError(f"missing ')' in '{self.text}'")


def parse_scalar(text: str):
    """One exact number: integer, fraction, complex a+bi, sqrt, integer powers."""
    text = _clean(text)
    if not text:
        raise ParseError("empty value")
    return _Scalar(text).parse()


def _split_top(text: str, separators: str) -> list[str]:
    """Split on separator characters that sit outside all brackets."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth -= 1
            if depth < 0:
                raise ParseError(f"unbalanced '{char}'")
        elif depth == 0 and char in separators:
            parts.append(text[start:index])
            start = index + 1
    if depth:
        raise ParseError("a bracket is never closed")
    parts.append(text[start:])
    return parts


def _wrapped(text: str) -> bool:
    """True when one bracket pair encloses the whole string, as in `(1, 2)`."""
    if len(text) < 2 or text[0] not in _OPEN or text[-1] not in _CLOSE:
        return False
    depth = 0
    for index, char in enumerate(text):
        if char in _OPEN:
            depth += 1
        elif char in _CLOSE:
            depth -= 1
            if depth == 0:
                return index == len(text) - 1
    return False


def _unwrap(text: str) -> str:
    text = text.strip()
    if text[:1] == "<" and text[-1:] == ">":
        return text[1:-1].strip()
    return text[1:-1].strip() if _wrapped(text) else text


def _entries(text: str) -> list:
    """The numbers of one vector or one matrix row: comma-separated, else space-separated."""
    text = text.strip()
    if not text:
        raise ParseError("an entry is missing")
    pieces = _split_top(text, ",")
    if len(pieces) == 1:
        pieces = _space_split(text)
    if any(not piece.strip() for piece in pieces):
        raise ParseError(f"an entry is missing in '{text}'")
    return [parse_scalar(piece) for piece in pieces]


def _space_split(text: str) -> list[str]:
    pieces = [piece for piece in _split_top(text, " ") if piece]
    if any(piece in "+-*/^" for piece in pieces):
        raise ParseError(
            f"cannot tell the entries apart in '{text}': separate them with commas"
        )
    return pieces


def parse_vector(text: str) -> Matrix:
    """A column vector from `(1,2,3)`, `1,2,3`, `[1,2,3]` or `1 2 3`."""
    text = _clean(text)
    if not text:
        raise ParseError("empty vector")
    if "\n" in text or ";" in text:
        raise ParseError("one vector is expected here, written like (1, 2, 3)")
    return Matrix(_entries(_unwrap(text)))


def _is_empty_set(text: str) -> bool:
    return text.lower() in _EMPTY_WORDS or text.replace(" ", "") in ("()", "[]")


def parse_vectors(text: str) -> list[Matrix]:
    """A list of vectors: `(1,1),(5,2)`, one per line, or `none` / `{}` for the empty set."""
    text = _clean(text)
    if not text:
        raise ParseError("empty answer: write none for the empty set")
    if _is_empty_set(text):
        return []
    # Outer set braces arrive as parentheses after cleaning: {(1,2),(3,4)} -> ((1,2),(3,4)).
    if _wrapped(text) and any(_wrapped(piece.strip()) for piece in _split_top(text[1:-1], ",;\n")):
        text = text[1:-1].strip()
    vectors: list[Matrix] = []
    for line in _split_top(text, ";\n"):
        line = line.strip().rstrip(",").strip()
        if not line:
            continue
        pieces = [piece for piece in _split_top(line, ", ") if piece]
        if all(_wrapped(piece) for piece in pieces):
            vectors.extend(Matrix(_entries(piece[1:-1])) for piece in pieces)
        else:
            vectors.append(Matrix(_entries(_unwrap(line))))
    if not vectors:
        raise ParseError("no vectors found: write them like (1,2,3), (0,1,1)")
    sizes = sorted({vector.rows for vector in vectors})
    if len(sizes) > 1:
        raise ParseError(
            "the vectors have different numbers of entries (" + ", ".join(map(str, sizes)) + ")"
        )
    return vectors


def parse_scalars(text: str) -> list:
    """A multiset of numbers: `2, 2, -1`, or one per line; `none` / `{}` for no values."""
    text = _clean(text)
    if not text:
        raise ParseError("empty answer")
    if _is_empty_set(text):
        return []
    if _wrapped(text) and len(_split_top(text[1:-1], ",;\n")) > 1:
        text = text[1:-1].strip()
    pieces = [piece.strip() for piece in _split_top(text, ",;\n")]
    pieces = [piece for index, piece in enumerate(pieces) if piece or index < len(pieces) - 1]
    if any(not piece for piece in pieces):
        raise ParseError("a value is missing between two commas")
    return [parse_scalar(piece) for piece in pieces]


def parse_matrix(text: str) -> Matrix:
    """A matrix from `[[1,2],[3,4]]`, `[1,2;3,4]`, `1 2; 3 4`, or one row per line."""
    text = _clean(text)
    if not text:
        raise ParseError("empty matrix")
    rows = [row.strip() for row in _split_top(text, ";\n") if row.strip()]
    if len(rows) == 1 and _wrapped(rows[0]):
        body = rows[0][1:-1]
        inner = [piece.strip() for piece in _split_top(body, ",")]
        inner_rows = [row.strip() for row in _split_top(body, ";\n") if row.strip()]
        if inner and all(_wrapped(piece) for piece in inner):
            rows = inner  # [[1,2],[3,4]]
        elif len(inner_rows) > 1:
            rows = inner_rows  # [1,2;3,4]
    elif len(rows) == 1:
        pieces = [piece.strip() for piece in _split_top(rows[0], ",")]
        if len(pieces) > 1 and all(_wrapped(piece) for piece in pieces):
            rows = pieces  # [1,2],[3,4]
    parsed = [_entries(_unwrap(row)) for row in rows]
    widths = sorted({len(row) for row in parsed})
    if len(widths) > 1:
        raise ParseError(
            "the rows have different lengths (" + ", ".join(map(str, widths)) + ")"
        )
    return Matrix(parsed)


def parse_field(kind: FieldKind, text: str):
    """Parse one answer by field kind.  Choice answers pass through unchanged."""
    if kind == "matrix":
        return parse_matrix(text)
    if kind == "vector":
        return parse_vector(text)
    if kind == "vectors":
        return parse_vectors(text)
    if kind == "scalar":
        return parse_scalar(text)
    if kind == "scalars":
        return parse_scalars(text)
    if kind == "choice":
        return text.strip()
    raise ValueError(f"unknown field kind {kind!r}")
