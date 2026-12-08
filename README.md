# Exam practice kit

A local practice app for one course's exam. It runs in your browser and works like an editor: an explorer on the left, problems and course notes open as tabs in side-by-side panes, and an AI tutor on the right.

The kit comes empty. You add your course files, and your coding agent builds the practice content from them: drill generators with exact answer checking, quizzes, a bank of written questions, and a cheat sheet. The kit suits courses with exact answers, such as math, statistics, or physics.

Your copy is yours. It has no upstream to pull from.

## Get started

1. Put your course files in `course/sources/`. Useful files include the course outline, lecture notes or slides, assignments, the instructor's posted solutions, and past exams.
2. Open your coding agent (Claude Code, Codex, omp, or another) in this folder.
3. Ask it: "Set up this repo, then build my course from `course/sources/`."

The agent follows `AGENTS.md` to install the tools and check the app. Then it follows the skills in `.agents/skills/` to build the content. Ask it to build again when you add new lectures or assignments.

## What you get

- **Drill** generates a fresh computational problem each time and checks your answer exactly with SymPy. **Recommended** lists the topics to do first, in order, each with its reason and your record (`cold/tries`). **All topics** lists every topic.
- **Quiz** is an endless stream of multiple-choice and true/false questions, with the right answer decided by code. Pick **Theory only (no computation)**, **Mixed**, one pattern, or a separate pool such as your assignments' true/false parts. Keys `1` to `4` answer, Space or Enter moves on, and `?` asks the tutor. A miss brings the same statement back with new numbers after 3 questions and again after 8.
- **Proofs** serves written questions. Write the argument, or photograph your paper, and the tutor reviews it at your grader's strictness. Where the instructor posted a solution, that solution is the standard. Questions with parts (a), (b) get one answer box per part, True/False or Yes/No buttons where the question asks for them, and per-part hints and checks.
- **Tutor chat** follows the question you last worked on. It gives one hint at a time and keeps the answer back until you reveal it. It also knows the whole cheat sheet, and every §N it writes links to that section.
- **Resources** (`§`) shows the cheat sheet, whole and one section at a time, and your lecture PDFs. A pattern tag under a question opens its cheat-sheet section beside the question.
- **Saved** keeps starred questions and lists of your own.

## Run

```sh
make run    # build what changed, then serve http://127.0.0.1:8251/
make open   # the same, and open the browser
make bank   # rebuild the bank, cheat sheet, and slides
make test
```

You need [uv](https://docs.astral.sh/uv/), [Typst](https://typst.app/), and `mutool` from [MuPDF](https://mupdf.com/) (on macOS: `brew install uv typst mupdf`). The first `make run` downloads KaTeX and marked into `app/static/vendor/`.

`make run` first frees its port. It kills every process on port 8251, so set `PRACTICE_PORT` when another program uses that port. When Tailscale is running, `make run` also serves the app to your tailnet over HTTPS at `https://<this machine>.ts.net:8251/`.

The tutor runs `omp --mode rpc` with your own omp login and default model. Install omp with `bun install -g @oh-my-pi/pi-coding-agent`, then run `omp` once and log in. Without omp, every mode except the tutor still works. **Model** in the tutor panel switches among omp's available models until the app restarts.

| Variable | Default | Meaning |
|---|---|---|
| `PRACTICE_PORT` | `8251` | Port on 127.0.0.1 |
| `PRACTICE_MODEL` | omp's default | Initial tutor model, passed to omp as `--model` |
| `PRACTICE_OMP_CMD` | `omp` | Command that replaces `omp` (the tests use a fake) |
| `PRACTICE_DATA` | `data/` | Where your progress is kept |
| `PRACTICE_PUBLIC_HOSTS` | none | Comma-separated `host:port` names that an HTTPS proxy forwards here (`make run` sets it to this machine's ts.net name) |

## How it keeps score

- Every attempt records the strongest help you used on that question earlier in the same sitting: none, hint, chat, or revealed. A sitting is the last 12 hours.
- **Drill**: a pass is *cold* when it is right on the first graded try with no help. A syntax error is not a graded try.
- **Proofs**: the review ends with a suggested verdict, and you confirm it with Pass or Fail. Statuses are `new`, `passed` (cold), `passed, helped`, `failed`, and `redo due`, which appears 3 days after a helped pass or a fail.
- **Progress by pattern** counts tries, passes, cold passes, and the last date for each pattern in `course/course.toml`.

## Layout

| Path | What |
|---|---|
| `course/` | Your course: settings, cheat sheet, bank, drills, slides, and source files |
| `mech/` | Drill engine: problem contract, answer parsing, checker and quiz helpers |
| `bank/` | Builds the Typst bank, cheat sheet, and slides into `bank/build/` |
| `app/` | HTTP server, tutor client, SQLite store, and the page |
| `data/` | Your progress, photos, and tutor threads |
| `.agents/skills/` | Instructions your agent follows to build the course |

`data/`, `bank/build/`, and `app/static/vendor/` are generated and ignored by git. Deleting `data/` resets all progress and conversations.

## Safety

- The server binds 127.0.0.1 only and refuses requests with a foreign `Host` or `Origin`. The only exception is this machine's ts.net name over HTTPS, which `make run` admits when Tailscale is up. There is no login, so anything on this machine or your tailnet can use the app.
- Answers and solutions leave the server only through **Reveal**. Tests check that question payloads, static files, and public SVGs do not contain them.
- The tutor runs with no tools.
