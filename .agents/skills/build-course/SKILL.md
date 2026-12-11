---
name: build-course
description: Build the practice app's content for one course from the student's materials in course/sources. Use when a student sets up a new course, or adds lectures, assignments, solutions, or past exams.
---

# Build the course

You turn the student's files into the content the engine serves. Everything you write goes under `course/`. Leave the engine alone unless a skill below says otherwise.

## 1. Take stock

1. Export every `.pptx` and `.docx` in `course/sources/` to PDF beside it, with the same name (`deck.pptx` -> `deck.pdf`). Text extraction loses drawings such as circled answers, plotted points and shaded regions, and old equation objects; `make extract` renders those pages from the export. With LibreOffice, run `soffice --headless --convert-to pdf --outdir course/sources <file>`. On macOS with Office, script PowerPoint (`save active presentation in POSIX file "<out>" as save as PDF`) or Word (`save as active document file name "<out>" file format format PDF`) through `osascript`, writing to `/tmp` first because Office is sandboxed, then copy the PDF in. Copy each deck's PDF into `course/slides/` too, so **Resources** shows it.
2. Run `make extract`, then read `data/extract/index.md`. Read each source through its `data/extract/<source>.md`, not the original file. Equations come through as LaTeX, and slides keep their chart data and speaker notes. Open a picture from the index only when the text around it does not carry the content. Start with the pictures on pages or slides that have little text, and always open a rendered page of an answer key: its drawings are often the answers. A scanned page has no text, so its rendered picture is the page.
3. List `course/sources/` and `course/slides/`. Ask the student for anything missing that changes the result: the syllabus or exam outline, past exams, and the instructor's posted solutions matter most.
4. Classify every file: course outline, lecture notes or slides, assignment, assignment solution, past exam, past exam solution, textbook excerpt, other. When `grounding.toml` names a project, also run `make ingest`. It writes each source's text with page numbers to `data/grounding/parsed/`, including OCR text for scanned pages.
5. Write `course/README.md`: the inventory, what each source feeds (`a3.pdf` -> `course/bank/assignment-3.typ`), and what is still to build. Keep it current. It is the next agent's starting point, and the engine never reads it.

## 2. Fill in `course/course.toml`

- `code`, `name`, `school`, `term`, `exam`, `exam_date`: from the outline.
- `grader`: whose marking the exam follows, such as "Professor Lee".
- `[[patterns]]`: the question types the exam tests, 10 to 25 of them. Name each one as a task the student performs ("Kernel and range of a matrix", "Prove a set is a subspace"), never as a chapter. Derive them from past exams and assignments first, then from the outline. Use short stable ids (`P01`, `P02`, ...) in teaching order, and set `lectures` to where each is taught. Every drill, quiz, and bank item cites these ids, so settle them before you build content.
- `rubric`: 4 to 8 faults this grader deducts marks for, one observable line each ("Example instead of arbitrary u, v, c"). Take them from the posted solutions, grading comments, and the outline. The tutor cites them by number.
- `[[recommended]]`: fill in last, after the drills exist (step 5).

## 3. Reading material

1. Copy lecture PDFs from `course/sources/` into `course/slides/` as `<n> - <title>.pdf`, such as `7 - Linear transformations.pdf`. Leave the originals in place.
2. Write the cheat sheet with the `cheat-sheet` skill.

## 4. Content, in this order

1. Bank: use the `problem-bank` skill. Start with past exams and assignments that have posted solutions, then the rest of the assignments, then your own practice problems for patterns the sources cover thinly.
2. Drills: use the `drill-generator` skill, one topic per computational pattern. A drill is worth building when the exam asks for a computation with an exact answer.
3. Quizzes: use the `quiz-generator` skill for definitions, theorems, and true/false facts, and add a quick pick for each drill.
4. Proof puzzles: use the `proof-puzzle` skill for proofs with posted solutions. Each puzzle supports arranging the proof's lines and picking the correct whole proof.

Commit after each step with a message that names what you added.

## 5. Recommend an order

Add `[[recommended]]` entries to `course/course.toml` for the drill topics to do first. Lead with what the exam weighs most and what no earlier exam has tested. Give each one a one-line reason.

## 6. Verify

1. Run `make test`. It checks every registered drill, quiz, and proof puzzle, plus any tests you put under `course/tests/`. Run `uv run --with sympy python -m mech.puzzles._check` after building the bank to check puzzle references and rendered math.
2. Run `make bank`. It rebuilds the bank, cheat sheet, and slides, and fails on a malformed record or an unknown pattern id.
3. Run `make run`, open http://127.0.0.1:8251/, and look at each mode: a drill from each topic, the quiz scopes, a bank question with its reveal, and the cheat sheet in Resources.
4. When `grounding.toml` names a project, run `make audit` and read `data/grounding/audit.md`. For each disagreement, open the files it cites and decide who is right. Fix the quiz when the sources contradict its key. Leave it when the answer misread the question or the course defines the term differently from the textbook.

## Rules

- `official` holds only what the instructor posted, transcribed faithfully. Correct the instructor's slips in place and note each correction in a comment above the record. Never write an `official` field yourself.
- Every number, matrix, and counterexample you write in a study answer must be checked by code. Put the checks in `course/tests/test_<bank file>.py` with SymPy, so `make test` reruns them.
- Use the notation of the course's lectures, not the textbook's or your own.
