---
name: quiz-generator
description: Write Quiz topics, endless true/false and multiple-choice questions whose right answer code decides, in course/drills/. Use for definitions, theorems, facts to know by heart, and true/false parts of assignments and past exams.
---

# Write a quiz generator

A quiz topic is a drill topic with one choice field and exactly one right option. It lives in `course/drills/` like a drill, and the same property tests check it. Read `mech/quiz.py` before you write one.

## Example

```python
"""P05 Linearity facts."""

import random

from mech.quiz import mcq, pick_family, quiz_topic, true_false

KEY = "quiz-linearity"

STATEMENTS = (  # (statement, true?, the one-line reason shown on reveal)
    ("Every linear map sends $0$ to $0$.", True, "$T(0) = T(0 \\cdot 0) = 0 \\cdot T(0) = 0$."),
    ("A map with $T(0) = 0$ is linear.", False, "$T(x) = x^2$ on $\\mathbb{R}$ fixes $0$ and is not additive."),
    # ... more statements
)


def generate(seed: int):
    rng = random.Random(seed)
    family = pick_family(rng, len(STATEMENTS) + 1)
    if family < len(STATEMENTS):
        statement, truth, why = STATEMENTS[family]
        return true_false(KEY, seed, statement, truth, why)
    a, b = rng.randint(2, 9), rng.randint(2, 9)
    return mcq(
        KEY, seed, rng,
        f"$T(x) = {a}x$. What is $T({b})$?",
        f"${a * b}$",
        [f"${a + b}$", f"${a}$", f"${b}$", f"${a * b + a}$"],
        f"$T({b}) = {a} \\cdot {b} = {a * b}$.",
    )


quiz_topic(KEY, "Linearity", "P05", "L7", generate)
```

## Steps

1. Use `true_false(key, seed, statement, truth, why)` for a statement to judge. True and False always show in that order, on keys `1` and `2`.
2. Use `mcq(key, seed, rng, prompt, correct, distractors, why)` for multiple choice. It shows the right option and up to three distractors, shuffled. Pass more than three distractors to vary which ones appear. Use `scale(...)` when the options have a natural order, such as `0, 1, 2, 3`.
3. Choose each statement template with `pick_family(rng, count)`. After a miss, the quiz brings back the same family with new numbers. If you choose the template another way, record it with `note_family(index)`.
4. Let code decide every truth value and every right option that involves numbers. Compute it with SymPy from the same values that appear in the prompt. Do not hard-code it.
5. Make each distractor a real mistake, such as a misremembered hypothesis, a converse, or an off-by-one count. Do not use filler.
6. Write `why` as one or two sentences: the fact, or a counterexample. **Reveal** shows it.
7. Register with `quiz_topic(key, title, pattern, lectures, generate)`. Pass `separate=True` for a pool whose statements repeat ones in other topics, such as the true/false parts of the assignments. A separate topic is its own scope in **Quiz**, and the **Theory**, **Mixed**, and pattern scopes leave it out.

## Groups and figures

Set `group=` on `quiz_topic` to offer a named pool across patterns. A `separate=True` topic stays out of group pools.

For a diagram, pass `figure={"type": "diagram", "alt": "...", ...}` to `mcq`, `scale`, or `true_false`. Include only public data. Describe the givens in `alt` without stating the conclusion. The tutor and source audit read that text. In a trusted `course/static/*.js` file, set `practice.figures.diagram` to a function that takes the figure and returns an SVG element. Without a renderer, students see the text instead. Drills and glossary entries can use the same figure format.

## Coverage

- Give every pattern in `course/course.toml` some quiz questions: its definitions, the hypotheses of its theorems, and the true/false traps the past exams use.
- Write every true/false part of the assignments and past exams into one `separate=True` topic, with the posted reason as `why`.
- A quiz needs more than 30 different prompts over seeds 0 to 299, or the property tests fail. Write at least 31 fixed statements, or mix them with families that vary numbers.
- For quick picks on computations, see step 8 of the `drill-generator` skill.

## Verify

1. Run `make test`. It checks every quiz on 300 seeds: exactly one right option, 2 to 4 distinct options, a reason, determinism, and no leaks.
2. Run `make run`. Open **Quiz**, choose the topic's scope, and answer a few questions with keys `1` to `4`.
