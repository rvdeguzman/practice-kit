"""Proof puzzles: every puzzle matches the bank and renders, Arrange grades each slot, Pick has one right proof."""

import json

import pytest

from dataclasses import replace

import course.puzzles  # noqa: F401
from mech.core import TOPICS
from mech.puzzles import all_puzzles
from mech.puzzles._check import KATEX, check
from mech.puzzles.topics import HERRING, NOT_HERE, arrange, pick
from ._fixtures import PUZZLE

PUZZLES = (PUZZLE, *all_puzzles())
SEEDS = range(12)


def test_every_puzzle_names_a_bank_item_and_renders_in_katex():
    if not KATEX.is_file():
        pytest.skip("KaTeX is not downloaded: run `make vendor`")
    assert check(all_puzzles()) == []


def test_every_puzzle_has_an_arrange_and_a_pick_topic():
    for puzzle in all_puzzles():
        for mode in ("arrange", "pick"):
            topic = TOPICS[f"{mode}-{puzzle.id}"]
            assert topic.kind == "puzzle" and topic.pattern == puzzle.pattern and topic.lectures == (puzzle.source or puzzle.id)


@pytest.mark.parametrize("puzzle", PUZZLES, ids=lambda puzzle: puzzle.id)
def test_arrange_grades_each_slot(puzzle):
    lines = [line.text for line in puzzle.lines]
    slots = puzzle.slots
    for seed in SEEDS:
        problem = arrange(puzzle, seed)
        assert problem == arrange(puzzle, seed)
        names = [field.name for field in problem.fields]
        assert len(names) == len(lines)
        tray = problem.fields[0].choices
        assert all(field.kind == "slot" and field.choices == tray for field in problem.fields)
        herrings = [text for text in tray if text not in lines]
        assert set(lines) <= set(tray) and 1 <= len(herrings) <= 4

        right = dict(zip(names, lines))
        assert problem.check(right).correct

        # Lines of an any_order group may trade places.
        for first, allowed in enumerate(slots):
            if len(allowed) > 1:
                swapped = right | {names[first]: lines[first + 1], names[first + 1]: lines[first]}
                assert problem.check(swapped).correct
                break

        # A red herring is marked in its own slot only.
        verdict = problem.check(right | {names[0]: herrings[0]})
        assert not verdict.correct and not verdict.parse_errors
        assert [result.ok for result in verdict.fields] == [False] + [True] * (len(names) - 1)
        assert verdict.fields[0].message == HERRING

        # Two lines that must keep their order are both misplaced when swapped.
        last = len(lines) - 1
        if slots[0] != slots[last]:
            verdict = problem.check(right | {names[0]: lines[last], names[last]: lines[0]})
            marks = [(result.ok, result.message) for result in verdict.fields]
            assert marks[0] == marks[last] == (False, NOT_HERE) and not verdict.correct

        # Empty, repeated or foreign pieces are not a graded try.
        for broken in ({names[-1]: ""}, {names[-1]: lines[0]}, {names[-1]: "not in the tray"}):
            verdict = problem.check(right | broken)
            assert verdict.parse_errors and not verdict.fields and not verdict.correct

        public = json.dumps(problem.public())
        assert all(herring.why not in public for _, herring in puzzle.herrings)


@pytest.mark.parametrize("puzzle", PUZZLES, ids=lambda puzzle: puzzle.id)
def test_pick_has_one_right_proof_and_three_with_one_flawed_line(puzzle):
    lines = [line.text for line in puzzle.lines]
    for seed in SEEDS:
        problem = pick(puzzle, seed)
        (field,) = problem.fields
        assert field.kind == "choice" and len(set(field.choices)) == 4
        right = [option for option in field.choices if problem.check({field.name: option}).correct]
        assert right == ["\n\n".join(lines)]
        for option in field.choices:
            if option != right[0]:
                shown = option.split("\n\n")
                assert len(shown) == len(lines)
                assert sum(a != b for a, b in zip(shown, lines)) == 1
        assert all(herring.why not in json.dumps(problem.public()) for _, herring in puzzle.herrings)


def test_fixture_registers_both_modes(monkeypatch):
    import mech.puzzles.topics as topics

    monkeypatch.setattr(topics, "register", lambda topic: monkeypatch.setitem(TOPICS, topic.key, topic))
    topics.register_puzzles((PUZZLE,))
    for mode in ("arrange", "pick"):
        assert TOPICS[f"{mode}-{PUZZLE.id}"].kind == "puzzle"


def test_empty_course_needs_no_bank_or_renderer():
    assert check(()) == []


@pytest.mark.parametrize("change", [
    {"id": "not a safe id"}, {"pattern": ""}, {"title": ""}, {"steps": ()},
    {"steps": (PUZZLE.lines[0],) * 4},
])
def test_malformed_puzzles_fail_at_construction(change):
    with pytest.raises(ValueError):
        replace(PUZZLE, **change)


def test_checker_validates_fixture_bank_link_and_math(monkeypatch):
    from pathlib import Path
    import mech.puzzles._check as validator

    monkeypatch.setattr(validator, "MANIFEST", Path(__file__).resolve().parents[2] / "app/tests/fixtures/build/manifest.json")
    errors = validator.check((replace(PUZZLE, pattern="unknown", statement="Broken $math"),))
    assert any("pattern unknown" in error for error in errors)
    assert any("unbalanced $" in error for error in errors)
    errors = validator.check((replace(PUZZLE, id="missing"),))
    assert any("no bank item missing" in error for error in errors)
    if validator.KATEX.is_file():
        assert validator.check((PUZZLE,)) == []
