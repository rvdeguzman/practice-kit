"""Widget inputs retain the typed-answer contract and localized, non-revealing feedback."""

import json

import pytest
from sympy import I, Rational

from mech.core import AnswerField
from mech.drill import Checker, Part, Slip, handles_part, make_problem, table_part


def check(part, text):
    return Checker((part,), {}, (), ())({part.field.name: text}).fields[0]


def test_table_cells_marks_and_given_cells_are_graded():
    part = table_part("grid", "Complete", [[17, 23], [31, 47]], ["First", "Second"],
                      given=[[True, False], [False, False]], row_labels=["A", "B"], add_rows=True)
    assert check(part, "[[17,23],[31,47]]").ok
    result = check(part, "[[18,23],[31,48]]")
    assert result.ok is False and result.marks == (0, 3)
    assert result.message == "2 incorrect cells; check First, Second"
    assert "17" not in result.message and "47" not in result.message
    assert part.field.widget == {
        "type": "table", "columns": ["First", "Second"], "rows": 2,
        "given": [["17", None], [None, None]], "row_labels": ["A", "B"], "add_rows": True,
    }
    public = make_problem("table", 0, "Complete", [part], "PRIVATE ANSWER", "PRIVATE SOLUTION",
                          {"grid": "[[17,23],[31,47]]"}, [], []).public()
    widget = json.dumps(public["fields"][0]["widget"])
    for hidden in ("23", "31", "47", "PRIVATE ANSWER", "PRIVATE SOLUTION"):
        assert hidden not in widget


def test_table_row_and_column_count():
    part = table_part("grid", "Complete", [[1, 2], [3, 4]], ["A", "B"])
    result = check(part, "[[1,2]]")
    assert result.ok is False and result.message == "this table needs 2 rows" and result.marks == ()
    result = check(part, "[[1],[3]]")
    assert result.ok is False and result.message == "this table needs 2 columns"


def test_table_slack_is_per_column_and_inclusive():
    part = table_part("grid", "Complete", [[1, 2]], ["Exact", "Rounded"], slack=[0, Rational(1, 10)])
    assert check(part, "[[1,2.1]]").ok
    assert check(part, "[[1,1.9]]").ok
    assert check(part, "[[1.01,2.11]]").marks == (0, 1)
    assert check(part, "[[1,2+i]]").marks == (1,)


def test_rounded_givens_preserve_exact_half_steps_and_complex_entries():
    almost_half = Rational(1, 200) - Rational(1, 10**40)
    part = table_part("grid", "Complete", [[almost_half, -Rational(1, 200), 1 + I, 8]],
                      ["Below", "Tie", "Complex", "Answer"], slack=[Rational(1, 100)] * 4,
                      given=[[True, True, True, False]])
    assert part.field.widget["given"] == [["0.00", "-0.01", "1+i", None]]
    assert check(part, "[[0.00,-0.01,1+i,8]]").ok


def test_table_cell_slips_use_column_slack_and_keep_all_marks():
    part = table_part("grid", "Complete", [[2, Rational(1, 4)], [3, Rational(3, 4)]], ["Count", "Share"],
                      slack=[0, Rational(1, 100)], slips=[
                          (0, 1, Rational(26, 100), "accepted rounding"),
                          (0, 1, 25, "you entered a percentage instead of a proportion"),
                          (0, 1, Rational(2501, 100), "duplicate within slack"),
                          (1, 1, 75, "you entered a percentage instead of a proportion"),
                          (1, 0, 2, "you copied the preceding count"),
                      ])
    assert len(part.slips) == 3
    result = check(part, "[[2,25.01],[2,75]]")
    assert result.ok is False and result.marks == (1, 2, 3)
    assert result.message == ("you entered a percentage instead of a proportion; "
                              "you copied the preceding count")
    # A recognized mistake must not hide another, unrecognized wrong cell.
    result = check(part, "[[9,25],[3,0.75]]")
    assert result.marks == (0, 1)
    assert result.message == "you entered a percentage instead of a proportion"
    assert check(part, "[[2,0.26],[3,0.74]]").ok
    for slip in part.slips:
        result = check(part, slip.sample)
        assert result.ok is False and result.message == slip.message


def test_table_cell_slips_are_local_to_their_cell():
    part = table_part("grid", "Complete", [[1, 2]], ["A", "B"],
                      slips=[(0, 0, 3, "you used the other row")])
    assert check(part, "[[1,3]]").message == "1 incorrect cell; check B"
    with pytest.raises(ValueError, match="slip cell"):
        table_part("grid", "Complete", [[1]], ["A"], slips=[(1, 0, 2, "outside")])


def test_table_uses_the_first_matching_slip_per_wrong_cell():
    part = table_part("grid", "Complete", [[0], [10]], ["Value"], slack=[1], slips=[
        (0, 0, 3, "first mistake"),
        (0, 0, 5, "second mistake"),
        (1, 0, 14, "another cell's mistake"),
    ])
    result = check(part, "[[4],[14]]")
    assert result.marks == (0, 1)
    assert result.message == "first mistake; another cell's mistake"


def test_handles_labels_marks_slack_and_length():
    spec = {"type": "numberline", "min": 0, "max": 10, "step": 0.1,
            "handles": [{"label": "Start"}, {"label": "End"}]}
    part = handles_part("points", "Position", [3, 7], spec, slack=Rational(1, 10))
    assert check(part, "(3.1,6.9)").ok
    result = check(part, "(2,8)")
    assert result.ok is False and result.marks == (0, 1) and result.message == "check Start, End"
    assert check(part, "(3,8)").marks == (1,)
    assert check(part, "(3)").message == "this answer needs 2 handles"
    assert check(part, "(3,7,8)").ok is False
    assert handles_part("bars", "Bars", [2, 4], {"type": "bars", "labels": ["A", "B"]}).field.kind == "vector"


def test_slip_retains_grades_marks():
    part = Part(AnswerField("v", "Value", "vector"), lambda value: (False, "check the handles", (1,)),
                slips=(Slip("(1,2)", "you reversed the two positions", lambda value: True),))
    result = check(part, "(1,2)")
    assert result.message == "you reversed the two positions" and result.marks == (1,)


@pytest.mark.parametrize("kwargs", [{"columns": ["one"]}, {"slack": [0]}, {"slack": [-1, 0]},
                                    {"given": [[True]]}, {"row_labels": []}])
def test_table_rejects_inconsistent_author_spec(kwargs):
    with pytest.raises(ValueError):
        table_part("grid", "Grid", [[1, 2]], **({"columns": ["A", "B"]} | kwargs))
