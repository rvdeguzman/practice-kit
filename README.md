# Exam practice kit

A local practice app for one course's exam. It runs in your browser and works like an editor: an explorer on the left, problems and course notes open as tabs in side-by-side panes, and an AI tutor on the right.

The kit comes empty. You add your course files, and your coding agent builds the practice content from them: drill generators with exact answer checking, quizzes, a bank of written questions, and a cheat sheet. The kit suits courses with exact answers, such as math, statistics, or physics.

Your copy is yours. It does not pull updates or push anything back, so your course stays private.

## Get started

1. Clone the kit into a folder for your course: `git clone https://github.com/rvdeguzman/practice-kit.git math-101-practice`.
2. Put your course files in `course/sources/`. Useful files include the course outline, lecture notes or slides, assignments, the instructor's posted solutions, and past exams.
3. Open your coding agent (Claude Code, Codex, omp, pi, or another) in this folder.
4. Ask it: "Set up this repo, then build my course from `course/sources/`."

The agent follows `AGENTS.md` to install the tools and check the app. Then it follows the skills in `.agents/skills/` to build the content. Ask it to build again when you add new lectures or assignments.

## What you get

- **Drill** generates a fresh computational problem each time and checks your answer exactly with SymPy. **Recommended** lists the topics to do first, in order, each with its reason and your record (`cold/tries`). **All topics** lists every topic.
- **Quiz** is an endless stream of multiple-choice and true/false questions, with the right answer decided by code. Pick **Theory only (no computation)**, **Mixed**, one pattern, or a separate pool such as your assignments' true/false parts. Keys `1` to `4` answer, Space or Enter moves on, and `?` asks the tutor. A miss brings the same statement back with new numbers after 3 questions and again after 8.
- **Proof puzzles** (`⇅`) turns posted solutions into two games. **Arrange** puts shuffled proof lines into numbered slots, leaving red herrings in the tray. Drag a line, or tap it and a slot. Check marks each line as right, misplaced, or a red herring; independent steps may swap. **Pick** offers four whole proofs, three with one flawed line. Reveal explains each mistake. Open one proof or a random stream, and track cold and helped passes separately for each proof.
- **Proofs** serves written questions. Write the argument, or photograph your paper, and the tutor reviews it at your grader's strictness. Where the instructor posted a solution, that solution is the standard. Questions with parts (a), (b) get one answer box per part, True/False or Yes/No buttons where the question asks for them, and per-part hints and checks.
- **Tutor chat** follows the question you last worked on. It gives one hint at a time and keeps the answer back until you reveal it. It also knows the whole cheat sheet, and every §N it writes links to that section.
- **Resources** (`§`) shows the cheat sheet, whole and one section at a time, and your lecture PDFs. A pattern tag under a question opens its cheat-sheet section beside the question. Use **− 100% +**, Cmd or Ctrl with **+**, **−**, or **0**, a trackpad pinch, or Cmd or Ctrl with scroll to zoom pages inside the tab from 50% to 400%. **100%** fits the pane again.
- **Saved** keeps starred questions and lists of your own.

In **Drill**, **Reveal answer** shows the result and the first step. Choose **Next step** to work through the solution or **Show all** to read it at once. Some questions let you fill in a table or move points on a graph. You can also type the coordinates. **Check** marks the cells or points to revisit.

If your course has a glossary, hover over a dotted underline, tap it, or focus it with Tab to see a definition and an example. Press Escape to close it. Courses can also group related drills and quizzes and add interactive examples under **Resources** > **Explore**.

## Run

```sh
make run    # build what changed, then serve http://127.0.0.1:8251/
make open   # the same, and open the browser
make bank   # rebuild the bank, cheat sheet, and slides
make test
make extract  # course/sources/ as Markdown in data/extract/, for the agent that builds the course
```

You need [uv](https://docs.astral.sh/uv/), [Typst](https://typst.app/), `mutool` from [MuPDF](https://mupdf.com/), and [pandoc](https://pandoc.org/) (on macOS: `brew install uv typst mupdf pandoc`). The first `make run` downloads KaTeX and marked into `app/static/vendor/`.

`make extract` lets the agent read your sources as text instead of opening each file. It writes one Markdown file per source to `data/extract/`, with a section per page or slide. Equations from Word and PowerPoint come out as LaTeX, and PowerPoint chart data and speaker notes are kept. PDF pages that are mostly pictures, scans included, are rendered to PNG. Put a PDF export beside a .pptx or .docx (same name) and the pages whose drawings or old equation objects have no text are rendered from it too. `data/extract/index.md` lists every source and the pictures worth opening. It runs locally in a few seconds and costs nothing; `make ingest` below adds OCR text for scans through GCP.

Keep the output directory separate from your sources. If it contains unrecognized files or you edited the last extraction, the command stops. Move that directory aside before you rerun it.

`make run` first frees its port. It kills every process on port 8251, so set `PRACTICE_PORT` when another program uses that port. When Tailscale is running, `make run` also serves the app to your tailnet over HTTPS at `https://<this machine>.ts.net:8251/`.

Run `PRACTICE_TUTOR=off make run` to practice without a tutor. The app also uses this mode if it finds no supported CLI and you haven't configured one. For written questions, submit your answer or record one part, reveal the reference, then choose **Pass** or **Fail**. Drills, quizzes, and proof puzzles still check your answers automatically.

The tutor runs on the agent CLI you already use: omp, Claude Code (`claude`), Codex (`codex`), or pi (`pi`). The app uses the first one it finds on your `PATH`, in that order. Set `PRACTICE_TUTOR` to choose another. The tutor uses your own login and default model, with its tools turned off. Codex must keep its login in `~/.codex/auth.json`, its default. **Model** in the tutor panel switches models until the app restarts.

| Variable | Default | Meaning |
|---|---|---|
| `PRACTICE_PORT` | `8251` | Port on 127.0.0.1 |
| `PRACTICE_TUTOR` | first on `PATH`, otherwise `off` | Tutor CLI: `omp`, `claude`, `codex`, or `pi`. Use `off` for self-grading. |
| `PRACTICE_MODEL` | the CLI's default | Initial tutor model |
| `PRACTICE_TUTOR_CMD` | the CLI's name | Command that replaces the tutor CLI (the tests use fakes) |
| `PRACTICE_DATA` | `data/` | Where your progress is kept |
| `PRACTICE_PUBLIC_HOSTS` | none | Comma-separated `host:port` names that an HTTPS proxy forwards here (`make run` sets it to this machine's ts.net name) |

## Check quiz answers against your sources (optional, GCP)

`make ingest` indexes `course/sources/` in Google Cloud Agent Search. `make audit` then asks Agent Search to answer every theory quiz question from your sources alone, without seeing the key, and lists each question where its answer differs from the key. The tests prove that each quiz has exactly one right option by code. The audit catches a different mistake: a key that your lectures contradict.

- `make ingest` uploads new and changed files to the bucket `<project>-sources`, indexes them with the layout parser, and writes their parsed text with page numbers to `data/grounding/parsed/`. Unchanged files are not uploaded or parsed again.
- `make audit` writes `data/grounding/audit.md`: the disagreements, each with the sources' answer, its one-sentence reason, and the files it drew on, then the questions the sources did not decide. A disagreement is a lead to check by hand, not a verdict. Results are cached until a question or a source changes.
- A new project may generate 10 answers a minute, so the audit paces itself at that rate: about 7 minutes per 60 questions on the first run.

These calls bill Agent Search: the layout parser per page, then one Enterprise search query with a generated answer per question. A "Trial credit for GenAI App Builder" covers them. The answers come from Gemini inside Agent Search, so nothing calls the Gemini API itself. Set up once, with your own project id and billing account:

```sh
gcloud projects create <project>
gcloud billing projects link <project> --billing-account=<account>
gcloud services enable discoveryengine.googleapis.com storage.googleapis.com --project <project>
```

Then set `project` in `grounding.toml`. The tools use your `gcloud` login. A new project can refuse calls with `USER_PROJECT_DENIED` for a few minutes while permissions propagate.

## How it keeps score

- Every attempt records the strongest help you used on that question earlier in the same sitting: none, hint, chat, or revealed. A sitting is the last 12 hours.
- **Drill**: a pass is *cold* when it is right on the first graded try with no help. A syntax error is not a graded try.
- **Proofs**: the review ends with a suggested verdict, and you confirm it with Pass or Fail. Statuses are `new`, `passed` (cold), `passed, helped`, `failed`, and `redo due`, which appears 3 days after a helped pass or a fail.
- **Progress by pattern** counts tries, passes, cold passes, and the last date for each pattern in `course/course.toml`.

## Layout

| Path | What |
|---|---|
| `course/` | Your course: settings, cheat sheet, bank, drills, proof puzzles, slides, and source files |
| `mech/` | Problem contract, answer parsing, checkers, quiz helpers, and proof puzzle engine |
| `bank/` | Builds the Typst bank, cheat sheet, and slides into `bank/build/` |
| `app/` | HTTP server, tutor client, SQLite store, and the page |
| `data/` | Your progress, photos, and tutor threads |
| `.agents/skills/` | Instructions your agent follows to build the course |

`data/`, `bank/build/`, and `app/static/vendor/` are generated and ignored by git. Deleting `data/` resets all progress and conversations.

## Safety

- The server binds 127.0.0.1 only and refuses requests with a foreign `Host` or `Origin`. The only exception is this machine's ts.net name over HTTPS, which `make run` admits when Tailscale is up. There is no login, so anything on this machine or your tailnet can use the app.
- Answers and solutions leave the server only through **Reveal**. Tests check that question payloads, static files, and public SVGs do not contain them.
- The tutor runs with its tools turned off. Codex still offers its file-edit tool to some models, so the Codex tutor runs in a read-only sandbox in an empty folder, and every approval request is refused.
- The app runs JavaScript files directly under `course/static/` in your browser. Only put trusted code there. Those scripts, glossary entries, and figure data are public. Keep solutions and private source files out of them.
