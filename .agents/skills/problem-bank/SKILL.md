---
name: problem-bank
description: Write the Proofs bank, the written questions the tutor reviews, as Typst records in course/bank/. Use when transcribing assignments, past exams, or posted solutions, or when adding practice problems for a pattern.
---

# Write the problem bank

Each file in `course/bank/` is one group in the **Proofs** explorer, such as an assignment, a past exam, or a topic. `make bank` renders every field to SVG and writes `bank/build/manifest.json`.

## Record format

```typst
#import "../prep.typ": *   // shared course macros, if the file uses any

#let group = "Assignment 3"  // optional; the file stem otherwise

#let problems = (
  (
    id: "A3-01",                 // unique across the whole bank; never renumber a published id
    topics: ("P04", "P02"),      // pattern ids from course/course.toml, main one first
    kind: "proof",               // proof | justify | counterexample | compute
    minutes: 12,                 // time a prepared student needs under exam conditions
    label: "Assignment 3 · Q1",  // optional; "<group> · <id>" otherwise
    pair: "A3-01-V",             // optional; the id of this question's variant twin
    prompt: [ ... ],
    official: [ ... ],           // optional; the instructor's posted solution
    answer: [ ... ],             // the study answer you write
    method: [ ... ],             // optional; the general method, shown on reveal
  ),
)
```

`make bank` fails on a record without `id`, `topics`, `kind`, `minutes`, `prompt`, or `answer`, on an unknown pattern id, and on an id used twice.

## Choose the kind

- `justify`: the question asks True or False, or yes or no, with a reason.
- `compute`: the answer is a value, a matrix, a basis, or a set, even when it says "show your work".
- `counterexample`: the answer is a specific object that breaks a claim.
- `proof`: everything else.

## Shape the prompt

The engine reads the prompt's layout to build the answer form.

- Each top-level `+ ` item at column 0 becomes a part (a), (b), and so on, with its own answer box. Indent continuation lines. Lines outside the items form the stem.
- "True or false" in the stem gives every part **True** and **False** buttons. A part that starts with "True or false" gets them on its own.
- "Which of the following" in the stem, with parts, gives **Yes** and **No** buttons.
- "No justification" in the stem drops the written reason.
- Lay out `official` and `answer` with the same `+ ` items as the prompt, or as paragraphs that open with `(a) `, `(b) `. Then each part gets its own reveal and its own **Check part** review. An answer that does not line up still works, as one reveal for the whole question.

## Fill each field

- `prompt`: transcribe the source exactly, including its notation and numbers. Fix only obvious typos, and note each fix in a comment.
- `official`: only text the instructor posted. Correct the instructor's slips in place and list each correction in a comment above the record. Leave the field out when there is no posted solution. The tutor grades against `official` when it exists, so an invented one teaches the wrong standard.
- `answer`: a complete solution at the level the grader expects. Use the course's notation and the facts from the cheat sheet. Avoid every fault in the course rubric.
- Variants: to make more practice from one question, copy it with new numbers or a changed hypothesis. Give the copy its own id, such as `A3-01-V`, point `pair` at each other, and leave `official` out of the variant.

## Verify

1. Check every number, matrix, and counterexample in `answer` with SymPy in `course/tests/test_<file stem>.py`. Write one assertion per claim, such as `assert Matrix(...).rank() == 2`.
2. Run `make bank` and fix every error it prints.
3. Run `make test`.
4. Run `make run`. Open each new question in **Proofs**, then check that the form matches the prompt and that **Reveal** shows the right text for each part.
