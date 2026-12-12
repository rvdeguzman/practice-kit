"""Every topic, 300 seeds: generation, determinism, checking, and no leaks before reveal."""

import json
import random
import statistics
import time
from typing import get_args

import pytest
import sympy

import course.drills  # noqa: F401  (registers the student's topics)
import course.puzzles  # noqa: F401
from mech.core import TOPICS, FieldKind, problem_from_id, register
from mech.drill import kernel_basis, rank_factor, reduce, unimodular
from mech.quickpick import register_quickpick
from ._fixtures import DRILL, QUIZ, WIDGETS

SEEDS = range(300)
KINDS = set(get_args(FieldKind))
GENERATED = {key: topic for key, topic in TOPICS.items() if topic.kind != "puzzle"}


@pytest.fixture(scope="module", autouse=True)
def fixture_topics():
    """Exercise the engine without leaving fixture topics in the application's registry."""
    register(DRILL)
    register(QUIZ)
    register(WIDGETS)
    quick = register_quickpick(
        DRILL, ("value", "matrix", "vector", "basis", "values", "choice"),
        "Evaluate each requested quantity from the given number.",
        shuffle_headlines=True,
    )
    yield
    for key in (DRILL.key, QUIZ.key, WIDGETS.key, quick.key):
        TOPICS.pop(key)


def test_registry_metadata():
    for key, topic in TOPICS.items():
        assert topic.key == key and topic.title
    assert not DRILL.separate
    assert QUIZ.separate
    assert TOPICS[f"quiz-{DRILL.key}"].computed


@pytest.fixture(scope="module", params=sorted((*GENERATED, DRILL.key, QUIZ.key, WIDGETS.key, f"quiz-{DRILL.key}")))
def generated(request):
    """(topic key, problems for all seeds, generation times in seconds)."""
    topic = TOPICS[request.param]
    problems, times = [], []
    for seed in SEEDS:
        start = time.perf_counter()
        problems.append(topic.generate(seed))
        times.append(time.perf_counter() - start)
    return request.param, problems, times


def test_generation_is_fast(generated):
    _, _, times = generated
    assert statistics.median(times) < 0.05
    assert max(times) < 1.0


def test_problem_shape(generated):
    key, problems, _ = generated
    for seed, problem in zip(SEEDS, problems):
        assert problem.id == f"{key}-{seed}" and problem.topic == key and problem.seed == seed
        assert problem.prompt and problem.answer and problem.solution
        assert problem.fields, problem.id
        names = [field.name for field in problem.fields]
        assert len(set(names)) == len(names)
        for field in problem.fields:
            assert field.kind in KINDS and field.label
            assert bool(field.choices) == (field.kind == "choice")
        for text in (problem.prompt, problem.answer, problem.solution):
            assert text.count("$") % 2 == 0, f"{problem.id}: unbalanced math delimiters"
            assert "None" not in text and "Matrix(" not in text, problem.id


def test_same_seed_same_problem(generated):
    key, problems, _ = generated
    for problem in problems[::7]:
        again = problem_from_id(problem.id)
        assert again == problem  # prompt, fields, answer, solution
        assert again.check.reference == problem.check.reference


def test_seeds_give_varied_problems(generated):
    key, problems, _ = generated
    floor = 0.6 if TOPICS[key].kind == "drill" else 0.1  # a quiz may rotate a fixed pool of statements
    assert len({problem.text_prompt() for problem in problems}) > floor * len(problems)


def test_quiz_problems_have_exactly_one_right_option(generated):
    key, problems, _ = generated
    if TOPICS[key].kind != "quiz":
        return
    for problem in problems:
        (field,) = problem.fields
        assert field.kind == "choice" and 2 <= len(field.choices) <= 4, problem.id
        assert len(set(field.choices)) == len(field.choices), problem.id
        right = [choice for choice in field.choices if problem.check({field.name: choice}).correct]
        assert len(right) == 1, f"{problem.id}: right options {right}"
        if field.choices == ("True", "False"):
            assert field.ordered, problem.id


def test_public_payload_hides_answer_and_solution(generated):
    _, problems, _ = generated
    for problem in problems:
        public = problem.public()
        assert set(public) == {"id", "topic", "prompt", "fields"} | ({"figure"} if problem.figure else set())
        if problem.figure:
            assert public["figure"]["type"] and public["figure"]["alt"].strip(), problem.id
        blob = json.dumps(public)
        assert problem.answer not in blob and problem.solution not in blob, problem.id
        assert json.loads(blob)["fields"][0]["name"] == problem.fields[0].name
        for field in public["fields"]:
            if field["widget"] is not None:
                widget = json.dumps(field["widget"])
                assert problem.answer not in widget and problem.solution not in widget, problem.id
                reference = problem.check.reference.get(field["name"])
                if reference:
                    assert reference not in widget, problem.id


def _describe(problem, answers, verdict):
    return f"{problem.id}: {dict(answers)} -> {verdict}"


def test_reference_answer_is_accepted(generated):
    _, problems, _ = generated
    for problem in problems:
        verdict = problem.check(problem.check.reference)
        assert verdict.correct and not verdict.parse_errors, _describe(
            problem, problem.check.reference, verdict
        )
        assert [result.name for result in verdict.fields] == [f.name for f in problem.fields]
        assert all(result.ok is not False for result in verdict.fields)


def test_alternative_valid_answers_are_accepted(generated):
    key, problems, _ = generated
    for problem in problems:
        if TOPICS[key].kind == "quiz":  # one right option, no alternatives
            return
        assert problem.check.alternates, problem.id
        for answers in problem.check.alternates:
            verdict = problem.check(answers)
            assert verdict.correct, _describe(problem, answers, verdict)


def test_perturbed_answers_are_rejected_with_a_reason(generated):
    _, problems, _ = generated
    for problem in problems:
        reference = problem.check.reference
        assert problem.check.wrong, problem.id
        for answers in problem.check.wrong:
            verdict = problem.check(answers)
            assert not verdict.correct, _describe(problem, answers, verdict)
            assert not verdict.parse_errors, _describe(problem, answers, verdict)
            failed = [result for result in verdict.fields if result.ok is False]
            assert failed and all(result.message for result in failed)
            for result in failed:
                expected = reference.get(result.name, "")
                if len(expected) >= 4:  # shorter strings like "2" occur by coincidence
                    assert expected not in result.message, _describe(problem, answers, verdict)


def test_each_slip_names_its_mistake(generated):
    _, problems, _ = generated
    for problem in problems:
        reference = problem.check.reference
        for part in problem.check.parts:
            if part.gate and not part.applies:
                continue
            name = part.field.name
            for slip in part.slips:
                answers = reference | {name: slip.sample}
                verdict = problem.check(answers)
                result = next(result for result in verdict.fields if result.name == name)
                assert result.ok is False and result.message == slip.message, _describe(problem, answers, verdict)
                if len(reference.get(name, "")) >= 4:
                    assert reference[name] not in slip.message, _describe(problem, answers, verdict)


def test_a_slip_the_part_accepts_is_never_kept():
    problem = DRILL.generate(0)
    value = next(part for part in problem.check.parts if part.field.name == "value")
    assert [slip.message for slip in value.slips] == ["you did not add one"]
    assert problem.check(problem.check.reference | {"value": "2"}).fields[0].message == "you did not add one"


def test_blank_and_garbage_submissions_do_not_crash(generated):
    key, problems, _ = generated
    for problem in problems[::5]:
        if TOPICS[key].kind == "quiz":  # its only "garbage" is an unknown choice, checked below
            assert problem.check({}).correct is False
            assert problem.check({problem.fields[0].name: "maybe"}).parse_errors
            continue
        blank = problem.check({})
        assert not blank.correct and not blank.parse_errors
        garbage = {
            field.name: (field.choices[0] if field.kind == "choice" else "1 + @")
            for field in problem.fields
        }
        verdict = problem.check(garbage)
        assert not verdict.correct
        assert len(verdict.parse_errors) == sum(f.kind != "choice" for f in problem.fields)
        assert all(result.ok is None for result in verdict.fields)
        unknown_choice = {
            field.name: "maybe" for field in problem.fields if field.kind == "choice"
        }
        if unknown_choice:
            assert problem.check(unknown_choice).parse_errors


def test_extra_keys_and_non_string_values_are_tolerated(generated):
    _, problems, _ = generated
    problem = problems[0]
    answers = dict(problem.check.reference) | {"not-a-field": "1", "another": None}
    assert problem.check(answers).correct


# ---------------------------------------------------------------- shared linear algebra


def test_reduce_matches_sympy_rref_and_records_every_step():
    rng = random.Random(251)
    for _ in range(200):
        rows, cols = rng.randint(2, 4), rng.randint(2, 5)
        matrix = sympy.Matrix(rows, cols, lambda i, j: rng.randint(-4, 4))
        reduction = reduce(matrix)
        expected, pivots = matrix.rref()
        assert reduction.rref == expected and reduction.pivots == pivots
        if reduction.steps:
            assert reduction.steps[-1][1] == expected
        for vector in kernel_basis(reduction, cols):
            assert matrix * vector == sympy.zeros(rows, 1)
        assert len(kernel_basis(reduction, cols)) == cols - len(pivots)


def test_reduce_handles_complex_entries():
    matrix = sympy.Matrix([[1 + sympy.I, 2], [sympy.I, 1 + sympy.I]])
    reduction = reduce(matrix)
    assert reduction.pivots == (0,)
    (vector,) = kernel_basis(reduction, 2)
    assert (matrix * vector).applyfunc(sympy.expand) == sympy.zeros(2, 1)


def test_random_building_blocks_keep_their_promises():
    rng = random.Random(7)
    for n in (1, 2, 3, 4):
        for _ in range(30):
            assert abs(unimodular(rng, n).det()) == 1
    for m, n, r in [(3, 4, 2), (2, 3, 1), (4, 3, 3), (1, 4, 1), (3, 3, 3)]:
        for _ in range(20):
            a, u = rank_factor(rng, m, n, r)
            assert a.shape == (m, n) and a.rank() == r
            assert all(entry.is_Integer for entry in a.rref()[0])
            if r < m:
                assert a.row_join(u[:, r]).rank() == r + 1
