"""Answer-syntax parsers: every accepted form, and friendly errors for malformed input."""

import pytest
from sympy import I, Integer, Matrix, Rational, sqrt

from mech.parse import (
    ParseError,
    parse_field,
    parse_matrix,
    parse_scalar,
    parse_scalars,
    parse_vector,
    parse_vectors,
)

HALF = Rational(1, 2)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("7", Integer(7)),
        (" -1/3 ", Rational(-1, 3)),
        ("0.5", HALF),
        ("3+4i", 3 + 4 * I),
        ("3 - 4 i", 3 - 4 * I),
        ("i", I),
        ("-i", -I),
        ("2i", 2 * I),
        ("3i/2", 3 * I / 2),
        ("1/2+3i/2", HALF + 3 * I / 2),
        ("(1+3i)/2", HALF + 3 * I / 2),
        ("2^10", Integer(1024)),
        ("2**10", Integer(1024)),
        ("2^-1", HALF),
        ("-2^2", Integer(-4)),
        ("(-2)^2", Integer(4)),
        ("2^3^2", Integer(512)),
        ("i^3", -I),
        ("(1+i)^2", 2 * I),
        ("1/(1+i)", HALF - I / 2),
        ("3(1-i)", 3 - 3 * I),
        ("(1+i)(1-i)", Integer(2)),
        ("sqrt(2)", sqrt(2)),
        ("2sqrt(3)", 2 * sqrt(3)),
        ("sqrt(-4)", 2 * I),
        ("sqrt(9/4)", Rational(3, 2)),
        ("−3", Integer(-3)),  # typographic minus
        ("2·3", Integer(6)),
        ("6÷4", Rational(3, 2)),
        ("+5", Integer(5)),
        ("1 - -2", Integer(3)),
    ],
)
def test_scalar_forms(text, expected):
    assert parse_scalar(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "abc",
        "x+1",
        "1/0",
        "1/(1-1)",
        "0^-1",
        "2 3",
        "1+",
        "*2",
        "(1+2",
        "1+2)",
        "()",
        "1,2",
        "2^(1/2)",
        "2^i",
        "sqrt 2",
        "9^9^9^9",
        "1e5",
        "__import__('os')",
        "3 + 4j",
        "5!",
    ],
)
def test_scalar_rejects_malformed(text):
    with pytest.raises(ParseError) as error:
        parse_scalar(text)
    assert str(error.value)


def test_scalar_rejects_overlong_input():
    with pytest.raises(ParseError):
        parse_scalar("1+" * 3000 + "1")


@pytest.mark.parametrize("text", ["(" * 500 + "1" + ")" * 500, "-" * 900 + "1", "2" + "^2" * 900])
def test_scalar_rejects_deep_nesting_without_overflowing_the_stack(text):
    with pytest.raises(ParseError):
        parse_scalar(text)


def test_scalar_evaluates_large_but_bounded_powers_quickly():
    assert parse_scalar("(1+i)^3000") == Integer(-4) ** 750
    assert parse_scalar("(-1)^100") == 1


@pytest.mark.parametrize(
    "text, expected",
    [
        ("(1,2,3)", [1, 2, 3]),
        ("1,2,3", [1, 2, 3]),
        ("1, 2, 3", [1, 2, 3]),
        ("[1,2,3]", [1, 2, 3]),
        ("<1,2,3>", [1, 2, 3]),
        ("{1,2,3}", [1, 2, 3]),
        ("1 2 3", [1, 2, 3]),
        ("(1 -2 3)", [1, -2, 3]),
        ("(1/2, -i)", [HALF, -I]),
        ("((1+i)/2, 1)", [(1 + I) / 2, 1]),
        ("(1+i)/2, 1", [(1 + I) / 2, 1]),
        ("(1 + i, 2 - i)", [1 + I, 2 - I]),
        ("(5)", [5]),
        ("5", [5]),
    ],
)
def test_vector_forms(text, expected):
    assert parse_vector(text) == Matrix(expected)


@pytest.mark.parametrize(
    "text", ["", "(1,,2)", "(1,2", "1,2)", "1 - 2", "(1,2),(3,4)", "1;2", "(a,b)", "(1,2,)"]
)
def test_vector_rejects_malformed(text):
    with pytest.raises(ParseError) as error:
        parse_vector(text)
    assert str(error.value)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("(1,1),(5,2)", [[1, 1], [5, 2]]),
        ("(1,1), (5,2)", [[1, 1], [5, 2]]),
        ("(1, 1) (5, 2)", [[1, 1], [5, 2]]),
        ("(1,1)\n(5,2)", [[1, 1], [5, 2]]),
        ("1,1\n5,2", [[1, 1], [5, 2]]),
        ("1 1\n5 2\n", [[1, 1], [5, 2]]),
        ("(1,1);(5,2)", [[1, 1], [5, 2]]),
        ("{(1,1),(5,2)}", [[1, 1], [5, 2]]),
        ("[1,1],[5,2]", [[1, 1], [5, 2]]),
        ("(1,2,3)", [[1, 2, 3]]),
        ("1,2,3", [[1, 2, 3]]),
        ("(-2, 3+i), (-2, 3-i)", [[-2, 3 + I], [-2, 3 - I]]),
        ("((1+i)/2, 1)", [[(1 + I) / 2, 1]]),
        ("(1/2,0,1),\n(0,1,0)", [[HALF, 0, 1], [0, 1, 0]]),
    ],
)
def test_vectors_forms(text, expected):
    assert parse_vectors(text) == [Matrix(vector) for vector in expected]


@pytest.mark.parametrize("text", ["none", "None", " NONE ", "{}", "{ }", "∅", "empty", "[]"])
def test_vectors_empty_set(text):
    assert parse_vectors(text) == []


@pytest.mark.parametrize("text", ["", "(1,2),(3)", "(1,2),(a,b)", "(1,2),(3,4", "(1,2)), (3,4)", "(1,,2)"])
def test_vectors_rejects_malformed(text):
    with pytest.raises(ParseError) as error:
        parse_vectors(text)
    assert str(error.value)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2, 2, -1", [2, 2, -1]),
        ("2,2,-1", [2, 2, -1]),
        ("2\n2\n-1", [2, 2, -1]),
        ("2; 2; -1", [2, 2, -1]),
        ("{2, 2, -1}", [2, 2, -1]),
        ("1+i, 1-i", [1 + I, 1 - I]),
        ("-1/3", [Rational(-1, 3)]),
        ("(1+i)/2, 3", [(1 + I) / 2, 3]),
        ("2, 2,", [2, 2]),
        ("none", []),
        ("{}", []),
    ],
)
def test_scalars_forms(text, expected):
    assert parse_scalars(text) == expected


@pytest.mark.parametrize("text", ["", "2,,3", "2 2 -1", "2, x", ", 2"])
def test_scalars_rejects_malformed(text):
    with pytest.raises(ParseError) as error:
        parse_scalars(text)
    assert str(error.value)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("[[1,2],[3,4]]", [[1, 2], [3, 4]]),
        ("[[1, 2], [3, 4]]", [[1, 2], [3, 4]]),
        ("[[1,2],\n [3,4]]", [[1, 2], [3, 4]]),
        ("[1,2],[3,4]", [[1, 2], [3, 4]]),
        ("1 2; 3 4", [[1, 2], [3, 4]]),
        ("[3,0,2;2,1,2;1,0,1]", [[3, 0, 2], [2, 1, 2], [1, 0, 1]]),
        ("[1 2; 3 4]", [[1, 2], [3, 4]]),
        ("(1, 2;\n 3, 4)", [[1, 2], [3, 4]]),
        ("1,2;3,4", [[1, 2], [3, 4]]),
        ("1 2\n3 4", [[1, 2], [3, 4]]),
        ("1, 2\n3, 4\n", [[1, 2], [3, 4]]),
        ("(1,2)\n(3,4)", [[1, 2], [3, 4]]),
        ("-1 2; 3 -4", [[-1, 2], [3, -4]]),
        ("[[1/2, i],[0, 2^3]]", [[HALF, I], [0, 8]]),
        ("1/3 -1/2; 2/3 -1/2", [[Rational(1, 3), -HALF], [Rational(2, 3), -HALF]]),
        ("[[1,2,3]]", [[1, 2, 3]]),
        ("1 2 3", [[1, 2, 3]]),
        ("[[1],[2]]", [[1], [2]]),
        ("1; 2", [[1], [2]]),
        ("7", [[7]]),
    ],
)
def test_matrix_forms(text, expected):
    assert parse_matrix(text) == Matrix(expected)


@pytest.mark.parametrize(
    "text", ["", "[[1,2],[3]]", "1 2; 3", "[[1,2],[3,4]", "1 2; 3 x", "[[1,2],[3,4]]]", "1 - 2; 3 4", "[[1,,2],[3,4]]"]
)
def test_matrix_rejects_malformed(text):
    with pytest.raises(ParseError) as error:
        parse_matrix(text)
    assert str(error.value)


def test_parse_field_dispatches_by_kind():
    assert parse_field("scalar", "2^3") == 8
    assert parse_field("scalars", "1, 1") == [1, 1]
    assert parse_field("vector", "(1,2)") == Matrix([1, 2])
    assert parse_field("vectors", "(1,2)") == [Matrix([1, 2])]
    assert parse_field("matrix", "1 2; 3 4") == Matrix([[1, 2], [3, 4]])
    assert parse_field("choice", " not invertible ") == "not invertible"
