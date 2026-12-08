"""Small, unregistered generators used only by the engine tests."""

import random

from sympy import Matrix

from mech.core import AnswerField, Topic
from mech.drill import (
    Part, basis_part, bump, choice_part, grade_matrix, make_problem, matrix_part,
    multiset_part, scalar_part, typed_mat, typed_vec,
)
from mech.quiz import mcq, pick_family, scale, true_false


def drill(seed):
    n = seed + 2
    matrix = Matrix([[n, 1], [0, 1]])
    vector = Matrix([n, 1])
    parity = "Even" if n % 2 == 0 else "Odd"
    parts = [
        scalar_part("value", "$n+1$", n + 1),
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
