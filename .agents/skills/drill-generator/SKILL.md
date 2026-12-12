---
name: drill-generator
description: Write a Drill topic, a generator of fresh computational problems with an exact SymPy checker, in course/drills/. Use when a course pattern asks for a computation with an exact answer, or to add a quick pick for a drill.
---

# Write a drill generator

A drill topic is a pure function from a seed to a `Problem`. The server stores only the topic key and the seed, and regenerates the problem when it needs it. Code decides whether an answer is right. The tutor never does.

Read `mech/core.py` (the contract), the docstring of `mech/parse.py` (the answer syntax students type), and `mech/drill.py` (the helpers) before you write one.

## Example

```python
"""P03 Evaluate a polynomial."""

import random

from mech.core import Topic, register
from mech.drill import make_problem, scalar_part, tex, tex_poly, typed

KEY = "poly-value"


def generate(seed: int):
    rng = random.Random(seed)
    coefficients = [rng.randint(-5, 5) for _ in range(3)] + [rng.choice([-2, -1, 1, 2])]  # ascending
    x = rng.randint(-3, 3)
    value = sum(c * x**k for k, c in enumerate(coefficients))
    poly = tex_poly(coefficients, descending=True)
    return make_problem(
        KEY,
        seed,
        prompt=f"Let $p(x) = {poly}$. Compute $p({x})$.",
        parts=[scalar_part("value", f"$p({x})$", value)],
        answer=f"$p({x}) = {tex(value)}$",
        solution=f"Substitute $x = {x}$ into ${poly}$ term by term and add: $p({x}) = {tex(value)}$.",
        reference={"value": typed(value)},
        alternates=[{"value": f"2*({typed(value)})/2"}],  # an unsimplified form must pass
        wrong=[{"value": typed(value + 1)}, {"value": typed(value - 1)}],
    )


register(Topic(KEY, "Evaluate a polynomial", "P03", "L2", generate))
```

## Steps

1. Create `course/drills/<topic>.py`. Every module there that does not start with `_` loads at startup. Put helpers shared by several topics in a module whose name starts with `_`.
2. Register each topic with `register(Topic(key, title, pattern, lectures, generate))`. `pattern` is an id from `course/course.toml`, and `lectures` says where the method is taught.
3. Build the answer first, then the question. Use the random building blocks in `mech/drill.py` (`nonzero`, `unimodular`, `echelon`, `rank_factor`) so every answer comes out as small integers or simple fractions. Do not loop until a random problem happens to be nice. Generation must take under 50 ms per seed.
   Re-roll instances when a shortcut gives away the answer without practicing the intended method. For example, parallel generator columns make a span or independence question obvious. Keep about 10% of these shortcut instances deliberately, so students still learn to recognize them.
4. Make one `Part` per answer box with `scalar_part`, `matrix_part`, `basis_part`, `multiset_part`, `value_set_part`, or `choice_part`. When no helper fits, write `Part(AnswerField(...), grade)`, where `grade` returns `OK` or `(False, message)`. A message says what is wrong ("column 2 is wrong") and never shows the expected value.
5. To make a box depend on a choice (for example, a basis only when the answer to "Is it diagonalizable?" is Yes), set `gate=` to the choice field's name and `applies=` to whether the box is needed.
6. Write the `prompt` in Markdown with `$...$` and `$$...$$` math (KaTeX). Write the `solution` as the worked steps in the method and notation the lectures use. Keep `answer` to the final result.
7. Fill in the samples. The property tests replay them on every seed.
	- `reference`: the answer exactly as a student would type it. Format values with `typed`, `typed_vec`, `typed_vecs`, or `typed_mat`.
	- `alternates`: at least one other answer that must pass, such as a different valid basis, another order, or an unsimplified form.
	- `wrong`: at least one near miss that must fail. Use real student mistakes such as a sign slip, a transposed matrix, or a missing eigenvalue.
8. For a quick pick on the drill, call `register_quickpick(topic, headlines, reason)` from `mech.quickpick` after you register the drill. `headlines` names the answer fields to ask about, in fallback order. `reason` states the method in one or two sentences. Quick picks appear in **Quiz** as multiple choice, with distractors that the checker rejects.

## Optional learning aids

- Set `group=` on `Topic` to list related drills together. Write each step of `solution` as a separate Markdown paragraph or numbered list item. **Reveal answer** shows one step at a time.
- For a predictable mistake, pass `slips=[(wrong_value, message)]` to `scalar_part`. Explain the mistake without giving the answer. The checker ignores a slip that coincides with the right answer.
- For a numeric table, use `table_part("grid", "Complete the table", [[2, 4]], ["x", "x²"], given=[[True, False]])`. The student sees 2 and fills in the second cell. Use a matrix reference such as `"[[2,4]]"`. Set `slack` to one absolute tolerance per column. Table slips take `(row, column, wrong_value, message)` with zero-based indices.
- For draggable values, use `handles_part("points", "Place the endpoints", [2, 4], {"type": "numberline", "min": 0, "max": 6, "handles": [{"label": "Left"}, {"label": "Right"}]})`. Use a vector reference such as `"(2,4)"`. Set `step` so the student can reach each value. See `app/static/widgets.js` for `bars` and `plot`. Pass `scratch="points"` to `register_quickpick` to offer an ungraded sketch.
- For inline definitions, add one `[[terms]]` table per term to `course/glossary.toml`. Give it a unique `id`, a `name`, a TeX `symbol` without dollar signs or `""`, Markdown `meaning` and `how`, and a `source`. Set `words` and `tex` to arrays of literal phrases and TeX fragments to match. Use `[]` for unused lists.
- For an interactive resource, put trusted JavaScript in `course/static/` and call `practice.explorers.push({id, title, render})`. Use a unique URL-safe id. `render(container)` builds the example and can return a cleanup function for tab close. Never include answer keys or private material in browser code.

## A new kind of answer

The answer kinds are the `FieldKind` values in `mech/core.py`. To add one, such as an expression in `x`:

1. Add it to `FieldKind`.
2. Parse it in `mech/parse.py` with `parse_field`. Raise `ParseError` with a message the student can act on. Never call `eval` or `sympify` on student text.
3. Add parser tests to `mech/tests/test_parse.py`.
4. For a quick pick on the new kind, teach `_render` and `_perturb` in `mech/quickpick.py` to display and perturb it.

## Verify

1. Run `make test`. The tests in `mech/tests/test_topics.py` run every topic on 300 seeds. They check determinism, speed, that the reference and the alternates pass, that the wrong answers fail with a message, and that the prompt never leaks the answer.
2. Run `make run`. Open the topic in **Drill**, answer one problem right and one wrong, then check the rendered math in the prompt and on **Reveal**.
