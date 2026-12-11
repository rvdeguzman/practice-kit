# Agent guide

This repository is an exam practice app for one course. The engine is generic, and `course/` holds the student's course. The student asks you to set it up and to build their course into it.

A student's copy is standalone, so their course stays private. Never add a remote, pull, or push from it. Commit to the local repository.

## Layout rule

Everything under `course/` belongs to the student's course. Everything else is the engine.

- Put course content in `course/` only.
- Change the engine only when a skill tells you to, such as a new answer syntax in `mech/parse.py`. Add tests for the change in the same commit.
- Never commit `data/` (the student's progress and tutor chats), `bank/build/`, or `app/static/vendor/`. `.gitignore` already lists them.

| Path | What |
|---|---|
| `course/course.toml` | Course name, exam, grader, patterns, rubric, and recommended drills |
| `course/cheatsheet.typ`, `course/prep.typ` | Cheat sheet and shared Typst macros |
| `course/bank/*.typ` | Written questions for **Proofs**, one group per file |
| `course/drills/*.py` | Drill and quiz generators |
| `course/puzzles/*.py` | Proof puzzles cut from posted solutions |
| `course/slides/*.pdf` | Lecture notes and slides shown in **Resources** |
| `course/sources/` | The student's raw files; the app never reads them. `make extract` turns them into Markdown in `data/extract/`, and `make ingest` uploads them to GCP |
| `course/tests/` | Checks for course content; `make test` runs them |
| `mech/` | Problem contract, answer parsing, checkers, quiz helpers, and the proof puzzle engine |
| `bank/` | Builds `course/` Typst into `bank/build/` |
| `app/` | Server, tutor, store, and the page |
| `tools/extract.py` | `make extract`: the sources as Markdown for the agent that builds the course |
| `tools/grounding.py`, `grounding.toml` | Optional GCP Agent Search index of `course/sources/` and the quiz audit (`make ingest`, `make audit`) |

## Set up a new copy

1. Run `git status`. If it fails, run `git init`, then commit everything with the message `Start from practice-kit`. If `git remote -v` lists `origin` (the copy was cloned from GitHub), run `git remote remove origin`.
2. Install the tools that are missing:
	- `uv`, `typst`, `mutool` from mupdf, and `pandoc`. On macOS, run `brew install uv typst mupdf pandoc`. On Linux, use the package manager or each project's install page.
	- The tutor runs on the first of `omp`, `claude` (Claude Code), `codex`, or `pi` on `PATH`. Ask the student which one they use, and set `PRACTICE_TUTOR` in their shell profile if it is not the first one installed. Ask them to run that CLI once and log in. Skip this step if the student does not want the tutor. Every other mode works without it.
3. Run `make test`. The engine tests must pass on the empty course.
4. Before `make run`, check the port. `make run` first runs `make free`, which kills every process on port 8251. If `lsof -ti tcp:8251` prints a process that is not this app, set `PRACTICE_PORT` to a free port.
5. Run `make run` and open http://127.0.0.1:8251/. The first run downloads KaTeX and marked. An empty course shows empty lists.

## Build the course

Ask the student to put their files in `course/sources/`: the outline, lecture notes or slides, assignments, posted solutions, and past exams. Then follow the `build-course` skill.

## Skills

The skills live in `.agents/skills/`, and `.claude/skills` links to the same folder. If your agent does not load skills from either place, read the files directly.

| Skill | Use it to |
|---|---|
| `.agents/skills/build-course/SKILL.md` | Turn the student's files into a course, end to end |
| `.agents/skills/cheat-sheet/SKILL.md` | Write `course/cheatsheet.typ` |
| `.agents/skills/problem-bank/SKILL.md` | Write the written questions in `course/bank/` |
| `.agents/skills/drill-generator/SKILL.md` | Write a drill topic with an exact checker |
| `.agents/skills/quiz-generator/SKILL.md` | Write true/false and multiple-choice quiz topics |
| `.agents/skills/proof-puzzle/SKILL.md` | Turn posted proofs into Arrange and Pick puzzles |

## Checks

- `make test`: engine tests, property tests on every registered drill and quiz topic, and `course/tests/`.
- `make bank`: builds the bank, cheat sheet, and slides. It fails on a malformed record or an unknown pattern id.
- `make run`: open the page and try what you changed.

Run all three before you tell the student a change is done. When `grounding.toml` names a project, also run `make audit` after you add or change quiz statements, and check each disagreement it lists in `data/grounding/audit.md`.
