---
name: cheat-sheet
description: Write course/cheatsheet.typ, the course reference the student opens beside each question and the tutor quotes. Use when building a course, or when a lecture, pattern, or rubric change needs a new or revised section.
---

# Write the cheat sheet

`course/cheatsheet.typ` does three jobs:

- **Resources** shows it whole, and shows each numbered section on its own as §N.
- A pattern tag such as `P07` under a question opens §7, so section N covers pattern N.
- The tutor receives the full source in its system prompt. It quotes sections, links §N, and answers **Definitions** from the sheet.

## Structure

- Write one top-level section per pattern in `course/course.toml`, in the same order: `= 7. Matrix of a map #lec[L9–10]`. The number is the pattern's position, and `#lec[...]` holds its `lectures` value.
- Keep the heading rule from the stub that starts each `= ` heading on a new page. Resources cuts sections at page starts.
- An unnumbered `= ` heading, such as `= Notation`, appears in the whole sheet only. It gets no §N.
- Put notation macros the bank also uses in `course/prep.typ`, and import them in both places.

## Each section

1. Definitions, stated as the lectures state them.
2. Theorems and facts the pattern uses, each with its hypotheses.
3. The method as numbered steps: what the student writes, in order.
4. One worked example in full, with numbers checked by code.
5. The rubric faults this pattern invites, each tied to the step where it happens.

Write from `course/slides/` and the lecture notes in `course/sources/`, in the course's notation. Leave out what the exam does not test.

## Verify

1. Run `make bank`. The build fails when the numbered headings in the source disagree with the rendered layout.
2. Run `make run`. Open **Resources** (`§`), then check that the whole sheet and every §N render on their own pages.
