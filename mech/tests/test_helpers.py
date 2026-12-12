"""Behavior at the drill, quiz, and quick-pick helper boundaries."""

import random
import re
from dataclasses import replace

import pytest

from mech.core import AnswerField, TOPICS, Topic
from mech.drill import Part, basis_part, choice_part, make_problem, scalar_part, table_part
from mech.quickpick import register_quickpick
from mech.quiz import family_of, mcq, quiz_topic, sibling_seed
from ._fixtures import DRILL, QUIZ, WIDGETS


@pytest.fixture
def register_pick():
    keys = []

    def create(drill, headlines, reason="Use the defining conditions.", **kwargs):
        topic = register_quickpick(drill, headlines, reason, **kwargs)
        keys.append(topic.key)
        return topic

    yield create
    for key in keys:
        TOPICS.pop(key)


def test_gated_answers_are_graded_only_when_applicable():
    problem = make_problem(
        "gated", 0, "Does a value exist?", [
            choice_part("exists", "Exists", ("Yes", "No"), "No"),
            scalar_part("value", "Value", 2, gate="exists", applies=False),
        ], "No value", "The condition has no solution.", {"exists": "No"}, [], [],
    )
    assert problem.check({"exists": "No"}).correct
    skipped = problem.check({"exists": "Yes", "value": "2"})
    assert not skipped.correct and skipped.fields[1].ok is None
    malformed = problem.check({"exists": "No", "value": "@"})
    assert malformed.parse_errors and not malformed.correct


def test_basis_checker_accepts_equivalent_bases_and_rejects_dependence():
    part = basis_part("basis", "Basis", 2, 2, lambda v: True, "the plane", "outside it")
    problem = make_problem("basis", 0, "Give a basis", [part], "Standard basis", "Two independent directions",
                           {"basis": "(1,0),(0,1)"}, [], [])
    assert problem.check({"basis": "(0,-3),(2,2)"}).correct
    assert not problem.check({"basis": "(1,1),(2,2)"}).correct
    assert not problem.check({"basis": "(1,0)"}).correct


def test_mcq_removes_duplicate_and_correct_distractors():
    problem = mcq("choices", 0, random.Random(0), "Pick two", "2", ["2", "3", "3", "4"], "Two is requested.")
    assert set(problem.fields[0].choices) == {"2", "3", "4"}
    assert problem.check({"choice": "2"}).correct
    assert not problem.check({"choice": "3"}).correct


def test_quiz_topic_preserves_separate_scope():
    key = "engine-fixture-separate"
    try:
        topic = quiz_topic(key, "Standalone", "arithmetic", "Any source", QUIZ.generate, separate=True)
        assert topic.separate and topic.kind == "quiz"
    finally:
        TOPICS.pop(key, None)


def test_sibling_keeps_statement_family(monkeypatch):
    seed = 12
    target = family_of(QUIZ.generate, seed)
    other = next(n for n in range(30) if n != seed and family_of(QUIZ.generate, n) == target)
    monkeypatch.setattr("mech.quiz.secrets.randbelow", lambda _: other)
    assert sibling_seed(QUIZ.generate, seed) == other


@pytest.mark.parametrize("field", ["value", "matrix", "vector", "basis", "values", "choice"])
def test_quickpick_supports_each_field_kind(register_pick, field):
    topic = register_pick(DRILL, ("unavailable", field), setup=lambda p: "Only the necessary givens.")
    problem = topic.generate(5)
    assert problem.prompt.startswith("Only the necessary givens.")
    assert problem.check(problem.check.reference).correct
    for wrong in problem.check.wrong:
        assert not problem.check(wrong).correct
    assert topic.computed and topic.kind == "quiz"


def test_quickpick_drawing_is_ungraded_and_starts_without_answers(register_pick):
    topic = register_pick(WIDGETS, ("table",), scratch="handles")
    problem = topic.generate(5)
    data = problem.public()
    assert data["figure"]["widget"]["handles"] == [{"label": "Left"}, {"label": "Right"}]
    assert problem.text_prompt() == problem.prompt + "\n\nFigure: Position the handles"
    assert [f["name"] for f in data["fields"]] == ["choice"]
    assert problem.check({"choice": problem.check.reference["choice"]}).correct
    assert not problem.check({"handles": "(7,8)"}).correct


def test_quickpick_unknown_scratch_field_is_an_author_error(register_pick):
    topic = register_pick(WIDGETS, ("table",), scratch="missing")
    with pytest.raises(ValueError, match="missing"):
        topic.generate(0)


@pytest.mark.parametrize("all_given", [False, True])
def test_quickpick_only_asks_about_missing_cells(register_pick, all_given):
    def generate(seed):
        part = table_part("grid", "Table", [[7, 8]], ["Input", "Output"], given=[[True, all_given]])
        return make_problem("grid", seed, "Add one.", [part], "Eight", "Add one to seven.",
                            {"grid": "[[7,8]]"}, [], [])

    topic = register_pick(Topic("grid", "Grid", "arithmetic", "", generate), ("grid",))
    if all_given:
        with pytest.raises(ValueError, match="grid"):
            topic.generate(0)
    else:
        problem = topic.generate(0)
        assert "Output in the row where Input is 7" in problem.prompt
        assert problem.check({"choice": "$8$"}).correct


def test_quickpick_nonunique_matrix_holds_other_entries_fixed(register_pick):
    def generate(seed):
        # The lower row is unconstrained; every wrong option must change the upper-left entry.
        return make_problem(
            "construction", seed, "Choose a matrix whose upper-left entry is 2.",
            [Part(AnswerField("matrix", "$A$", "matrix"),
                  lambda matrix: (matrix.shape == (2, 2) and matrix[0, 0] == 2, "check the upper-left entry"))],
            "A suitable matrix", "Its upper-left entry is two.",
            {"matrix": "[[2,0],[0,0]]"}, [], [],
        )

    topic = register_pick(Topic("construction", "Construction", "arithmetic", "", generate),
                          ("matrix",), matrix_template=True)
    problem = topic.generate(0)
    assert "Which value of $t$" in problem.prompt
    assert problem.check({"choice": "$2$"}).correct
    assert all(not problem.check(wrong).correct for wrong in problem.check.wrong)


def test_quickpick_empty_vector_set(register_pick):
    def generate(seed):
        return make_problem(
            "empty-basis", seed, "Give a basis of the zero space.",
            [basis_part("basis", "Basis", 0, 2, lambda v: v.is_zero_matrix, "the zero space", "nonzero vector")],
            "The empty set", "There are no independent directions.",
            {"basis": "none"}, [], [{"basis": "(0,0)"}, {"basis": "(1,0)"}],
        )

    topic = register_pick(Topic("empty-basis", "Empty basis", "arithmetic", "", generate), ("basis",))
    problem = topic.generate(0)
    assert problem.check({"choice": "$\\varnothing$"}).correct


def test_quickpick_shows_decimal_answers_as_typed(register_pick):
    def generate(seed):
        return make_problem(
            "critical", seed, "Read the critical value for df = 28.",
            [scalar_part("t", "$t$", "2.048")],
            "2.048", "Two-tailed column, alpha .05.", {"t": "2.048"}, [], [{"t": "1.701"}],
        )

    topic = register_pick(Topic("critical", "Critical value", "arithmetic", "", generate), ("t",))
    problem = topic.generate(0)
    choices = problem.fields[0].choices
    assert "$2.048$" in choices and all(re.fullmatch(r"\$-?\d+\.\d{3}\$", c) for c in choices)
    assert problem.check({"choice": "$2.048$"}).correct


@pytest.mark.parametrize(("raw", "expected", "label"), [
    ("1.0/3", "1/3", r"$\frac{1}{3}$"),
    ("1.2345678901234567890123456789", "1.2345678901234567890123456789", "$1.2345678901234567890123456789$"),
    ("-0.0050", "-0.005", "$-0.0050$"),
])
def test_decimal_quickpick_preserves_the_exact_answer(register_pick, raw, expected, label):
    def generate(seed):
        return make_problem("exact", seed, "Evaluate the expression.", [scalar_part("n", "Value", expected)],
                            expected, "Simplify.", {"n": raw}, [], [])

    topic = register_pick(Topic("exact", "Exact value", "arithmetic", "", generate), ("n",))
    problem = topic.generate(0)
    assert problem.check({"choice": label}).correct
    assert not problem.check({"choice": "$0.3$"}).correct


def test_quickpick_requires_a_rejected_alternative(register_pick):
    def generate(seed):
        problem = DRILL.generate(seed)
        return replace(problem, check=replace(problem.check, wrong=()))

    # A scalar can manufacture checker-rejected alternatives even without sample mistakes.
    topic = register_pick(replace(DRILL, generate=generate), ("value",))
    assert len(topic.generate(0).fields[0].choices) == 4
