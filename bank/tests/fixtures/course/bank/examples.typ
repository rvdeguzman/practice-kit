#import "/prep.typ": *
#let group = "Examples"
#let problems = (
  (
    id: "proof",
    topics: ("reasoning",),
    kind: "proof",
    minutes: 5,
    label: "A short argument",
    prompt: [Show that $n + 0 = n$ for an integer $n$. #aside[Use the definition.]],
    answer: [STUDY-PROOF. Zero is the additive identity.],
    method: [METHOD-PROOF. Recall the identity axiom.],
  ),
  (
    id: "decisions",
    topics: ("reasoning", "calculating"),
    kind: "justify",
    minutes: 4,
    prompt: [
      True or False? No justification required.
      + $1 + 1 = 2$.
      + $2 + 2 = 5$.
    ],
    official: [
      (a) OFFICIAL-FIRST. True by addition.

      (b) OFFICIAL-SECOND. False by addition.
    ],
    answer: [
      + STUDY-FIRST. True: count two units.
      + STUDY-SECOND. False: the sum is four.
    ],
  ),
  (
    id: "original-O",
    topics: ("calculating",),
    kind: "compute",
    minutes: 2,
    pair: "variant-V",
    prompt: [Compute $2 + 3$.],
    official: [OFFICIAL-ORIGINAL. The result is five.],
    method: [METHOD-ORIGINAL. Add the units.],
    answer: [STUDY-ORIGINAL. $2 + 3 = 5$.],
  ),
  (
    id: "variant-V",
    topics: ("reasoning",),
    kind: "counterexample",
    minutes: 3,
    pair: "original-O",
    prompt: [Give a counterexample to: all integers are positive.],
    answer: [STUDY-VARIANT. Zero is not positive.],
  ),
)
