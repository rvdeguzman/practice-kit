"""Small, unregistered generators used only by the engine tests."""

import random

from sympy import Matrix

from mech.core import AnswerField, Topic
from mech.drill import (
    Part, basis_part, bump, choice_part, grade_matrix, make_problem, matrix_part,
    handles_part, multiset_part, scalar_part, table_part, typed_mat, typed_vec,
)
from mech.quiz import mcq, pick_family, scale, true_false
from mech.puzzles import any_order, herring, line, puzzle


def drill(seed):
    n = seed + 2
    matrix = Matrix([[n, 1], [0, 1]])
    vector = Matrix([n, 1])
    parity = "Even" if n % 2 == 0 else "Odd"
    parts = [
        scalar_part("value", "$n+1$", n + 1, slips=[(n, "you did not add one"), (f"{n}+1", "never shown: correct")]),
        matrix_part("matrix", "$A$", matrix),
        Part(AnswerField("vector", "$(n,1)$", "vector"), grade_matrix(vector)),
        basis_part("basis", "A basis of the coordinate plane", 2, 2, lambda v: True,
                   "the coordinate plane", "wrong coordinates"),
        multiset_part("values", "The numbers $n,n+1$", [n, n + 1],
                      "expected two numbers, got {k}", "one of the requested numbers", "check the given number"),
        choice_part("choice", "Parity of $n$", ("Even", "Odd"), parity),
    ]
    reference = {
        "value": str(n + 1), "matrix": typed_mat(matrix), "vector": typed_vec(vector),
        "basis": "(1,0), (0,1)", "values": f"{n}, {n + 1}", "choice": parity,
    }
    return make_problem(
        DRILL.key, seed,
        f"Given $n={n}$, use $A=\\begin{{pmatrix}}n&1\\\\0&1\\end{{pmatrix}}$ and the coordinate plane.\n\n"
        "Evaluate the requested quantities.",
        parts, f"Results: ${n + 1}$, the stated matrix and vector, the standard basis, the two numbers and parity.",
        f"Substitute ${n}$ for $n$; $n+1={n + 1}$ and the two coordinate directions form a basis.",
        reference,
        [{"value": f"{n}+1", "basis": "(0,-2), (3,0)", "values": f"{n + 1}, {n}"}],
        [
            {"value": str(n + 2)}, {"matrix": typed_mat(bump(matrix))},
            {"vector": typed_vec(bump(vector))}, {"basis": "none"},
            {"values": f"{n}, {n + 2}"}, {"choice": "Odd" if parity == "Even" else "Even"},
        ],
    )


def widgets(seed):
    n = seed + 2
    return make_problem(
        WIDGETS.key, seed, f"Given $n={n}$, complete the table $[n,n+1;n+2,n+3]$ and place handles at $n,n+1$.",
        [
            table_part("table", "Complete the table", [[n, n + 1], [n + 2, n + 3]], ["Input", "Output"],
                       given=[[True, False], [False, False]], row_labels=["First", "Second"]),
            handles_part("handles", "Position the handles", [n, n + 1],
                         {"type": "numberline", "min": 0, "max": n + 5, "step": 1,
                          "handles": [{"label": "Left"}, {"label": "Right"}]}),
        ],
        f"Table: {n}, {n + 1}, {n + 2}, {n + 3}; handles: {n}, {n + 1}.",
        f"Substitute {n} for n in each cell and position.",
        {"table": f"[[{n},{n + 1}],[{n + 2},{n + 3}]]", "handles": f"({n},{n + 1})"},
        [{"table": f"[[{n},{n}+1],[{n}+2,{n}+3]]", "handles": f"({n},{n}+1)"}],
        [{"table": f"[[{n},{n + 1}],[{n + 2},{n + 4}]]"}, {"handles": f"({n},{n + 2})"}],
    )


def quiz(seed):
    rng = random.Random(seed)
    family = pick_family(rng, 3)
    n = seed + 2
    if family == 0:
        return true_false(QUIZ.key, seed, f"Is ${n}+1>{n}$?", True, "Adding one makes an integer larger.")
    if family == 1:
        return mcq(QUIZ.key, seed, rng, f"What is ${n}+1$?", str(n + 1),
                   [str(n), str(n + 2), str(n - 1)], "Add one to the given number.")
    return scale(QUIZ.key, seed, f"Which is the remainder of ${n}$ divided by 3?",
                 ("0", "1", "2"), str(n % 3), "The remainder is between zero and two.")


DRILL = Topic("engine-fixture-drill", "Engine fixture drill", "arithmetic", "Example source", drill)
QUIZ = Topic("engine-fixture-quiz", "Engine fixture quiz", "arithmetic", "Example source", quiz,
             kind="quiz", separate=True)
WIDGETS = Topic("engine-fixture-widgets", "Engine widget fixture", "arithmetic", "Example source", widgets)


PUZZLE = puzzle(
    "F01", "Even integers", "P01", "If $n$ is even, prove that $n+2$ and $-n$ are even.",
    line("Write $n=2k$ for an integer $k$.",
         herring("Write $n=2k+1$ for an integer $k$.", "This describes an odd integer, not an even one.")),
    any_order(
        line("Then $n+2=2(k+1)$.",
             herring("Then $n+2=2k+1$.", "Adding two to $2k$ gives $2k+2$, not $2k+1$.")),
        line("Also $-n=2(-k)$.",
             herring("Also $-n=2k$.", "Negating $2k$ changes its sign.")),
    ),
    line("Since $k+1$ and $-k$ are integers, both results are even."),
    source="Engine Q1",
)
