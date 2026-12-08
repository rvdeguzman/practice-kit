"""Export course/bank/*.typ records to bank/build/manifest.json and prompt/answer SVGs.

Run `uv run python bank/export.py` (stdlib only; requires Typst).
The course directory defaults to <repo>/course and can be passed with --course-dir.
Each file defines `#let problems = (...)` and optionally `#let group = "..."`.
Records require id, topics (course.toml pattern ids), kind, minutes, prompt and answer;
official, method, label and pair are optional. Content fields are bracketed Typst.

Public SVGs contain only prompts, stems and parts. Answers and generated drivers live
under build/private/. The bracket-balanced scanner preserves source text for the tutor;
the render driver independently checks every field against Typst's evaluation.
Unchanged sources reuse their SVGs; an empty course produces an empty manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

BANK = Path(__file__).resolve().parent
COURSE = BANK.parent / "course"
BUILD = BANK / "build"

KINDS = ("proof", "justify", "counterexample", "compute")

_TRUE_FALSE = re.compile(r"\btrue or false\b", re.I)
_WHICH_OF = re.compile(r"\bwhich of the following\b", re.I)
_NO_JUSTIFICATION = re.compile(r"\bno justification\b", re.I)


# --------------------------------------------------------------------------- Typst scanner
#
# Just enough of Typst's lexical structure to find where a delimited group ends.  Three modes,
# as in Typst: code `( … )` / `{ … }`, markup `[ … ]`, math `$ … $`.  Brackets only nest in
# markup and code; in math they are ordinary symbols (`$[0, 1)$`), and inside strings, raw
# text and comments nothing counts.


class ScanError(ValueError):
    pass


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_STATEMENTS = frozenset({"let", "set", "show", "import", "include"})
_LINK_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!#$%&*+,-./:;=?@_~'")


def _where(s: str, i: int) -> str:
    return f"line {s.count(chr(10), 0, i) + 1}"


def _string(s: str, i: int) -> int:
    start, i = i, i + 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
        elif s[i] == '"':
            return i + 1
        else:
            i += 1
    raise ScanError(f"unterminated string opened at {_where(s, start)}")


def _line_comment(s: str, i: int) -> int:
    end = s.find("\n", i)
    return len(s) if end < 0 else end


def _block_comment(s: str, i: int) -> int:
    start, depth, i = i, 1, i + 2
    while i < len(s):
        if s.startswith("/*", i):
            depth, i = depth + 1, i + 2
        elif s.startswith("*/", i):
            depth, i = depth - 1, i + 2
            if depth == 0:
                return i
        else:
            i += 1
    raise ScanError(f"unterminated block comment opened at {_where(s, start)}")


def _raw(s: str, i: int) -> int:
    ticks = 0
    while i + ticks < len(s) and s[i + ticks] == "`":
        ticks += 1
    if ticks == 2:  # empty raw
        return i + 2
    end = s.find("`" * ticks, i + ticks)
    if end < 0:
        raise ScanError(f"unterminated raw text opened at {_where(s, i)}")
    return end + ticks


def _link(s: str, i: int) -> int:
    """Autolink in markup: `//` after the scheme is not a comment, brackets must balance."""
    stack: list[str] = []
    while i < len(s):
        c = s[i]
        if c in "[(":
            stack.append(c)
        elif c in "])":
            if not stack or stack.pop() != ("[" if c == "]" else "("):
                break
        elif c not in _LINK_CHARS:
            break
        i += 1
    return i


def _comment(s: str, i: int) -> int | None:
    if s.startswith("//", i):
        return _line_comment(s, i)
    if s.startswith("/*", i):
        return _block_comment(s, i)
    return None


def _code(s: str, i: int) -> int:
    """`i` is at `(` or `{`; returns the index after its matching closer."""
    start, close = i, ")" if s[i] == "(" else "}"
    i += 1
    while i < len(s):
        c = s[i]
        if c == close:
            return i + 1
        if (j := _comment(s, i)) is not None:
            i = j
        elif c in "({":
            i = _code(s, i)
        elif c == "[":
            i = _markup(s, i + 1)
        elif c in ")}]":
            raise ScanError(f"unexpected {c!r} at {_where(s, i)} inside group opened at {_where(s, start)}")
        elif c == '"':
            i = _string(s, i)
        elif c == "$":
            i = _math(s, i)
        elif c == "`":
            i = _raw(s, i)
        else:
            i += 1
    raise ScanError(f"unterminated {s[start]!r} opened at {_where(s, start)}")


def _statement(s: str, i: int) -> int:
    """Rest of a `#let` / `#set` / … statement: to the end of the line outside any group."""
    while i < len(s) and s[i] not in "\n;":
        c = s[i]
        if (j := _comment(s, i)) is not None:
            i = j
        elif c in "({":
            i = _code(s, i)
        elif c == "[":
            i = _markup(s, i + 1)
        elif c == '"':
            i = _string(s, i)
        elif c == "$":
            i = _math(s, i)
        elif c == "`":
            i = _raw(s, i)
        else:
            i += 1
    return i


def _hash(s: str, i: int) -> int:
    """`i` is at `#` in markup or math; returns the index after the embedded code prefix.

    Covers `#(…)`, `#{…}`, `#"…"`, statements, and `#name.field(args)` chains.  Trailing
    `[content]` arguments are left to the caller: they are balanced brackets either way.
    """
    j = i + 1
    if j >= len(s):
        return j
    if s[j] in "({":
        return _code(s, j)
    if s[j] == '"':
        return _string(s, j)
    m = _IDENT.match(s, j)
    if not m:
        return j
    j = m.end()
    if m.group() in _STATEMENTS:
        return _statement(s, j)
    while j < len(s):
        if s[j] == "(":
            j = _code(s, j)
        elif s[j] == "." and (m := _IDENT.match(s, j + 1)):
            j = m.end()
        else:
            break
    return j


def _math(s: str, i: int) -> int:
    """`i` is at the opening `$`; returns the index after the closing `$`."""
    start, i = i, i + 1
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
        elif c == "$":
            return i + 1
        elif c == '"':
            i = _string(s, i)
        elif (j := _comment(s, i)) is not None:
            i = j
        elif c == "#":
            i = _hash(s, i)
            while i < len(s) and s[i] == "[":
                i = _markup(s, i + 1)
        else:
            i += 1
    raise ScanError(f"unterminated math opened at {_where(s, start)}")


def _markup(s: str, i: int, calls: list[tuple[str, int, int]] | None = None) -> int:
    """Scan markup from `i`.

    Default: `i` is just inside a `[`; returns the index after its matching `]`.
    With `calls`: scan the whole file as top-level markup and record every top-level
    `#name[body]` as (name, body start, body end).
    """
    start, depth, top = i, 0, calls is not None
    while i < len(s):
        c = s[i]
        if c == "\\":
            i += 2
        elif (j := _comment(s, i)) is not None:
            i = j
        elif c == "`":
            i = _raw(s, i)
        elif c == "$":
            i = _math(s, i)
        elif c == "#":
            j = _hash(s, i)
            if top and depth == 0 and j < len(s) and s[j] == "[":
                end = _markup(s, j + 1)
                calls.append((s[i + 1 : j], j + 1, end - 1))
                i = end
            else:
                i = j
        elif c == "[":
            depth, i = depth + 1, i + 1
        elif c == "]":
            if depth == 0:
                if top:
                    raise ScanError(f"unmatched ']' at {_where(s, i)}")
                return i + 1
            depth, i = depth - 1, i + 1
        elif c == "h" and (s.startswith("http://", i) or s.startswith("https://", i)):
            i = _link(s, i)
        else:
            i += 1
    if top and depth == 0:
        return i
    raise ScanError(f"unterminated '[' opened at {_where(s, start)}")


def _skip_space(s: str, i: int) -> int:
    while i < len(s):
        if s[i].isspace():
            i += 1
        elif (j := _comment(s, i)) is not None:
            i = j
        else:
            break
    return i


@dataclass(frozen=True)
class Content:
    """A `[ … ]` field: `raw` is the exact text between the brackets."""

    raw: str

    @property
    def text(self) -> str:
        """`raw` without the record's indentation; relative indentation (lists) is kept."""
        head, newline, rest = self.raw.partition("\n")
        if head.strip():
            return (head + newline + textwrap.dedent(rest)).strip()
        return textwrap.dedent(rest).strip()


@dataclass(frozen=True)
class Record:
    source: str  # the record's full source text, parentheses included
    fields: dict[str, object] = field(hash=False)

    def __getitem__(self, key: str):
        return self.fields[key]


def _value(s: str, i: int) -> tuple[object, int]:
    c = s[i]
    if c == "[":
        end = _markup(s, i + 1)
        return Content(s[i + 1 : end - 1]), end
    if c == '"':
        end = _string(s, i)
        return json.loads(s[i:end]), end
    if c == "(":
        end = _code(s, i)
        items, j = [], _skip_space(s, i + 1)
        while j < end - 1:
            item, j = _value(s, j)
            items.append(item)
            j = _skip_space(s, j)
            if j < end - 1:
                if s[j] != ",":
                    raise ScanError(f"expected ',' in tuple at {_where(s, j)}")
                j = _skip_space(s, j + 1)
        return tuple(items), end
    m = re.compile(r"[^\s,()\[\]{}]+").match(s, i)
    if not m:
        raise ScanError(f"expected a value at {_where(s, i)}")
    token = m.group()
    if token in ("true", "false"):
        return token == "true", m.end()
    if re.fullmatch(r"-?\d+", token):
        return int(token), m.end()
    return token, m.end()


def _record(s: str, start: int) -> tuple[Record, int]:
    end = _code(s, start)
    fields: dict[str, object] = {}
    i = _skip_space(s, start + 1)
    while i < end - 1:
        m = _IDENT.match(s, i)
        if not m:
            raise ScanError(f"expected a field name at {_where(s, i)}")
        key = m.group()
        i = _skip_space(s, m.end())
        if s[i] != ":":
            raise ScanError(f"expected ':' after {key!r} at {_where(s, i)}")
        if key in fields:
            raise ScanError(f"duplicate field {key!r} at {_where(s, i)}")
        fields[key], i = _value(s, _skip_space(s, i + 1))
        i = _skip_space(s, i)
        if i < end - 1:
            if s[i] != ",":
                raise ScanError(f"expected ',' after field {key!r} at {_where(s, i)}")
            i = _skip_space(s, i + 1)
    return Record(s[start:end], fields), end


def parse_records(src: str, var: str) -> list[Record]:
    """Records of the top-level `#let <var> = ( (…), (…), … )` array."""
    m = re.search(rf"^#let {re.escape(var)} = \(", src, re.M)
    if not m:
        raise ScanError(f"no top-level `#let {var} = (`")
    end = _code(src, m.end() - 1)
    records, i = [], _skip_space(src, m.end())
    while i < end - 1:
        if src[i] != "(":
            raise ScanError(f"expected a record at {_where(src, i)}")
        record, i = _record(src, i)
        records.append(record)
        i = _skip_space(src, i)
        if i < end - 1:
            if src[i] != ",":
                raise ScanError(f"expected ',' between records at {_where(src, i)}")
            i = _skip_space(src, i + 1)
    return records


def top_level_calls(src: str) -> list[tuple[str, int, int]]:
    """Every top-level `#name[body]` of a markup file as (name, body start, body end)."""
    calls: list[tuple[str, int, int]] = []
    _markup(src, 0, calls)
    return calls


# --------------------------------------------------------------------------- items


@dataclass
class Page:
    """One rendered page: which driver expression produces it and where its SVG goes."""

    item: str
    part: str  # "prompt" | "answer" | "stem" | "part-<label>"
    fields: tuple[str, ...]  # record fields shown, in order (data modules only)
    text: str | None = None  # scanned Typst text shown instead of a field (stem and part pages)


@dataclass
class Source:
    path: str  # relative to the course directory
    values: dict[str, dict[str, object]] = field(default_factory=dict)
    raw: dict[str, dict[str, str]] = field(default_factory=dict)  # record id -> field -> exact text
    parts: dict[str, dict[str, int]] = field(default_factory=dict)  # record id -> prompt field -> top-level items
    pages: list[Page] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)

    @property
    def stem(self) -> str:
        return Path(self.path).stem


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _content(record: Record, key: str, where: str) -> Content:
    value = record.fields.get(key)
    if not isinstance(value, Content):
        raise SystemExit(f"{where}: field {key!r} is missing or not a content block")
    return value


def split_parts(prompt: str) -> tuple[str, list[str]]:
    """A prompt's top-level `+` items as (stem, parts).

    The stem is every unindented line that is not an item (the lead-in and any closing line
    such as "Show all your work").  A part drops its `+ ` and the item's indentation.  The
    driver asserts that Typst sees the same number of top-level items.
    """
    stem: list[str] = []
    parts: list[list[str]] = []
    open_item = False
    for line in prompt.split("\n"):
        if line.startswith("+ "):
            parts.append([line[2:]])
            open_item = True
        elif open_item and (not line.strip() or line.startswith(" ")):
            parts[-1].append(line)
        else:
            stem.append(line)
            open_item = False
    texts = [(head + "\n" + textwrap.dedent("\n".join(rest))).strip() for head, *rest in parts]
    return "\n".join(stem).strip(), texts


def _plain(typst: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_]", " ", typst))


_LETTERED = re.compile(r"^\(([a-z])\)[ \t]+", re.M)


def split_answer(text: str, labels: list[str]) -> list[str] | None:
    """A reference answer cut into one piece per prompt part, or None when it does not line up.

    Answers list parts as top-level `+` items or as paragraphs opening with "(a) ".
    Text before the first part is shared context and dropped.
    """
    _, parts = split_parts(text)
    if len(parts) == len(labels):
        return parts
    starts = list(_LETTERED.finditer(text))
    if [m.group(1) for m in starts] != labels:
        return None
    ends = [m.start() for m in starts[1:]] + [len(text)]
    return [text[m.end() : end].strip() for m, end in zip(starts, ends)]


def _add_part_answers(src: Source) -> None:
    """Per-part reveal pages: each part's slice of the posted solution and of the study answer."""
    for item in src.items:
        parts = item["form"]["parts"]
        labels = [p["label"] for p in parts]
        texts = [t for t in (item["official_typ"], item["answer_typ"]) if t]
        pieces = [split_answer(t, labels) for t in texts] if labels else [None]
        if any(piece is None for piece in pieces):
            continue
        heads = (["*Official solution.*"] if item["official_typ"] else []) + (["*Study notes.*"] if item["answer_typ"] else [])
        for n, part in enumerate(parts):
            body = "\n\n".join(f"{head}\n\n{piece[n]}" for head, piece in zip(heads, pieces))
            part["answer_typ"] = body
            src.pages.append(Page(item["id"], f"answer-{part['label']}", (), body))


def _answer_form(src: Source, item_id: str, record_id: str, field_name: str, prompt: str) -> dict:
    """How the student answers: one box, or one box per part, with True/False or Yes/No
    choices where the prompt asks for them.  Adds the stem and part pages to `src`."""
    stem, parts = split_parts(prompt)
    src.parts.setdefault(record_id, {})[field_name] = len(parts)
    lead = _plain(stem)
    if _TRUE_FALSE.search(lead):
        choices = ["True", "False"]
    elif parts and _WHICH_OF.search(lead):
        choices = ["Yes", "No"]
    else:
        choices = None
    form = {"stem_svg": None, "choices": choices, "justify": not _NO_JUSTIFICATION.search(lead), "parts": []}
    if not parts:
        return form
    if stem:
        form["stem_svg"] = f"svg/{item_id}.stem.svg"
        src.pages.append(Page(item_id, "stem", (), stem))
    for n, text in enumerate(parts):
        label = chr(ord("a") + n)
        own = ["True", "False"] if re.match(r"\s*true or false\b", _plain(text), re.I) else None
        form["parts"].append(
            {"label": label, "prompt_typ": text, "svg": f"svg/{item_id}.part-{label}.svg", "choices": own or choices,
             "answer_typ": None}  # set by _add_part_answers when the reference splits the same way
        )
        src.pages.append(Page(item_id, f"part-{label}", (), text))
    return form


def _item(*, id, group, label, kind, patterns, minutes, pair, source, record, prompt, form, official, answer, method) -> dict:
    return {
        "id": id,
        "group": group,
        "label": label,
        "kind": kind,
        "patterns": patterns,
        "minutes": minutes,
        "pair": pair,
        "source": source,
        "source_hash": _sha(record),
        "prompt_svg": f"svg/{id}.prompt.svg",
        "prompt_typ": prompt,
        "form": form,
        "official_typ": official,
        "answer_typ": answer,
        "method_typ": method,
    }


def load_sources(course_dir: Path = COURSE) -> list[Source]:
    """Read and validate the course's bank, retaining exact content for Typst checks."""
    course_dir = Path(course_dir)
    with (course_dir / "course.toml").open("rb") as handle:
        patterns = {pattern["id"] for pattern in tomllib.load(handle).get("patterns", [])}
    sources: list[Source] = []
    seen: dict[str, str] = {}
    for path in sorted((course_dir / "bank").glob("*.typ")):
        relative = path.relative_to(course_dir).as_posix()
        text = path.read_text(encoding="utf-8")
        group = path.stem
        if match := re.search(r"^#let group\s*=\s*", text, re.M):
            group, _ = _value(text, match.end())
            if not isinstance(group, str) or text[match.end()] != '"':
                raise SystemExit(f"{relative}: group must be a string literal")
        src = Source(relative)
        try:
            records = parse_records(text, "problems")
        except ScanError as error:
            raise SystemExit(f"{relative}: {error}") from error
        for record in records:
            rid = record.fields.get("id")
            where = f"{relative}: {rid!r}"
            if not isinstance(rid, str) or not rid.strip() or any(c in rid for c in "/\\"):
                raise SystemExit(f"{where}: id must be a nonempty filename-safe string")
            if rid in seen:
                raise SystemExit(f"{where}: duplicate id (also in {seen[rid]})")
            seen[rid] = relative
            topics = record.fields.get("topics")
            if not isinstance(topics, tuple) or not all(isinstance(topic, str) for topic in topics):
                raise SystemExit(f"{where}: topics must be a tuple of pattern ids")
            unknown = set(topics) - patterns
            if unknown:
                raise SystemExit(f"{where}: topics not in course.toml: {sorted(unknown)}")
            if len(set(topics)) != len(topics):
                raise SystemExit(f"{where}: duplicate topics")
            kind = record.fields.get("kind")
            if kind not in KINDS:
                raise SystemExit(f"{where}: kind must be one of {KINDS}")
            minutes = record.fields.get("minutes")
            if type(minutes) is not int or minutes <= 0:
                raise SystemExit(f"{where}: minutes must be a positive integer")
            for name in ("label", "pair"):
                if name in record.fields and not isinstance(record[name], str):
                    raise SystemExit(f"{where}: {name} must be a string")
            prompt, answer = _content(record, "prompt", where), _content(record, "answer", where)
            official = _content(record, "official", where) if "official" in record.fields else None
            method = _content(record, "method", where) if "method" in record.fields else None
            src.raw[rid] = {name: value.raw for name, value in record.fields.items() if isinstance(value, Content)}
            src.values[rid] = {name: value for name, value in record.fields.items() if not isinstance(value, Content)}
            src.items.append(
                _item(
                    id=rid, group=group, label=record.fields.get("label", f"{group} · {rid}"),
                    kind=kind, patterns=list(topics), minutes=minutes,
                    pair=record.fields.get("pair"), source=relative, record=record.source,
                    prompt=prompt.text, form=_answer_form(src, rid, rid, "prompt", prompt.text),
                    official=official.text if official is not None else None,
                    answer=answer.text, method=method.text if method is not None else None,
                )
            )
            fields = (("official",) if official is not None else ()) + (("method",) if method is not None else ()) + ("answer",)
            src.pages += [Page(rid, "prompt", ("prompt",)), Page(rid, "answer", fields)]
        _add_part_answers(src)
        sources.append(src)
    return sources


# --------------------------------------------------------------------------- rendering

_PAGE = (
    "#set page(width: 16cm, height: auto, margin: 0.5cm, fill: white)\n"
    '#set text(font: "New Computer Modern", size: 11pt, lang: "en")\n'
)
_SETUP = _PAGE + '#set par(leading: 0.55em, spacing: 0.8em)\n#set enum(numbering: "(a)", indent: 0.4em)\n'

_RECORDS_DRIVER = """// Generated by bank/export.py from {source}. Do not edit.
#import "/{source}" as src
#let job = json("{stem}.json")
{setup}#let scope = dictionary(src)
#let records = (:)
#for record in src.problems {{ records.insert(record.id, record) }}
// The scanner's text of every field must be the content Typst itself sees.
#for (id, fields) in job.raw {{
  for (name, text) in fields {{
    assert(
      eval("[" + text + "]", mode: "code", scope: scope) == records.at(id).at(name),
      message: "export.py scanned " + id + "." + name + " differently from Typst",
    )
  }}
}}
#for (id, fields) in job.values {{
  for (name, value) in fields {{
    assert(value == records.at(id).at(name), message: "export.py scanned " + id + "." + name + " differently from Typst")
  }}
}}
{parts_check}
#for p in job.pages {{
  let record = records.at(p.record)
  let fields = p.fields
  if "text" in p {{
    page(eval("[" + p.text + "]", mode: "code", scope: scope))
  }} else if fields.len() == 1 {{
    page(record.at(fields.first()))
  }} else if fields == ("official", "answer") {{
    page[*Official solution.* #parbreak() #record.official #parbreak() *Study notes.* #parbreak() #record.answer]
  }} else if fields.len() == 2 {{
    page[*Method hint.* #record.method #parbreak() #record.at(fields.last())]
  }} else {{
    page[*Official solution.* #parbreak() #record.official #parbreak() *Study notes.* #parbreak() *Method hint.* #record.method #parbreak() #record.at(fields.last())]
  }}
}}
"""


# split_parts reads lines; Typst parses markup.  Both must find the same top-level items.
_PARTS_CHECK = """#let top-items(c) = if c.has("children") {
  c.children.filter(x => x.func() == enum.item).len()
} else if c.func() == enum.item { 1 } else { 0 }
#for (id, fields) in job.parts {
  for (name, n) in fields {
    assert(
      top-items(records.at(id).at(name)) == n,
      message: "export.py split " + id + "." + name + " into " + str(n) + " parts; Typst sees " + str(top-items(records.at(id).at(name))),
    )
  }
}"""


def answer_page(item: dict) -> str:
    """Typst text of an item's answer render, in the order the driver lays it out."""
    if item["method_typ"] is None:
        if item["official_typ"] and item["answer_typ"]:
            return f"*Official solution.*\n\n{item['official_typ']}\n\n*Study notes.*\n\n{item['answer_typ']}"
        return item["official_typ"] or item["answer_typ"]
    study = f"*Method hint.* {item['method_typ']}\n\n{item['answer_typ']}"
    if item["official_typ"] is None:
        return study
    return f"*Official solution.*\n\n{item['official_typ']}\n\n*Study notes.*\n\n{study}"


def standalone(source: str, pages: list[str]) -> str:
    """A Typst document setting each text on its own page exactly as the build sets `source`.

    Renders manifest text without the source records, e.g. to check a built SVG against the
    text the manifest claims it shows.  Must be compiled from inside the Typst root.
    """
    return f'#import "/{source}": *\n' + _SETUP + "".join(f"#page[\n{text}\n]\n" for text in pages)


def compile_pages(document: Path, out: Path, course_dir: Path = COURSE) -> list[Path]:
    """Compile `document` to one SVG per page inside `out`; returns them in page order."""
    run = subprocess.run(
        ["typst", "compile", "--root", str(course_dir), "--format", "svg", str(document), str(out / "{0p}.svg")],
        capture_output=True,
        text=True,
    )
    if run.returncode != 0:
        raise SystemExit(f"typst failed on {document}:\n{run.stderr}")
    return sorted(out.glob("*.svg"), key=lambda p: int(p.stem))


def _driver(src: Source) -> tuple[str, str]:
    job = {
        "pages": [
            {"record": p.item, "fields": list(p.fields)} | ({"text": p.text} if p.text is not None else {})
            for p in src.pages
        ],
        "raw": src.raw,
        "values": src.values,
        "parts": src.parts,
    }
    driver = _RECORDS_DRIVER.format(source=src.path, stem=src.stem, setup=_SETUP, parts_check=_PARTS_CHECK)
    return driver, json.dumps(job, ensure_ascii=False, indent=1)


def _target(page: Page) -> Path:
    if page.part.startswith("answer"):
        return BUILD / "private" / f"{page.item}.{page.part}.svg"
    return BUILD / "svg" / f"{page.item}.{page.part}.svg"


def _render_key(src: Source, driver: str, job: str, typst_version: str, dependencies: bytes, course_dir: Path) -> str:
    """Hash the driver, records, shared course Typst dependencies and renderer version."""
    h = hashlib.sha256(dependencies)
    for part in (typst_version, driver, job):
        h.update(part.encode("utf-8") + b"\0")
    h.update((course_dir / src.path).read_bytes())
    return h.hexdigest()


def _render(src: Source, driver: str, job: str, course_dir: Path) -> None:
    drivers = BUILD / "private" / "drivers"
    (drivers / f"{src.stem}.typ").write_text(driver, encoding="utf-8")
    (drivers / f"{src.stem}.json").write_text(job, encoding="utf-8")
    if not src.pages:
        return
    with tempfile.TemporaryDirectory(prefix=".bank-render-", dir=course_dir) as tmp:
        work = Path(tmp)
        document = work / f"{src.stem}.typ"
        document.write_text(driver, encoding="utf-8")
        (work / f"{src.stem}.json").write_text(job, encoding="utf-8")
        pages = compile_pages(document, work, course_dir)
        if len(pages) != len(src.pages):
            raise SystemExit(f"{src.path}: Typst produced {len(pages)} pages for {len(src.pages)} item fields")
        for svg, page in zip(pages, src.pages):
            shutil.move(svg, _target(page))


def build(force: bool = False, verbose: bool = True, course_dir: Path = COURSE) -> dict:
    """Build `bank/build/`; returns a summary (counts, timings, what was re-rendered)."""
    started = time.perf_counter()
    course_dir = Path(course_dir).resolve()
    sources = load_sources(course_dir)
    typst_version = ""
    if sources:
        if shutil.which("typst") is None:
            raise SystemExit("typst is not on PATH")
        typst_version = subprocess.run(["typst", "--version"], capture_output=True, text=True, check=True).stdout.strip()
    scanned = time.perf_counter()
    shared = hashlib.sha256()
    for path in sorted(course_dir.rglob("*.typ")):
        if path.parent != course_dir / "bank":
            shared.update(path.relative_to(course_dir).as_posix().encode() + b"\0" + path.read_bytes())
    dependencies = shared.digest()

    for sub in ("svg", "private/drivers"):
        (BUILD / sub).mkdir(parents=True, exist_ok=True)
    (BUILD / ".gitignore").write_text("*\n", encoding="utf-8")
    cache_path = BUILD / "private" / "render-cache.json"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}

    jobs, keys = [], {}
    for src in sources:
        driver, job = _driver(src)
        keys[src.path] = _render_key(src, driver, job, typst_version, dependencies, course_dir)
        fresh = cache.get(src.path) == keys[src.path] and all(_target(p).is_file() for p in src.pages)
        if force or not fresh:
            jobs.append((src, driver, job))
    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [pool.submit(_render, *job, course_dir) for job in jobs]:
            future.result()
    rendered = time.perf_counter()

    # Leave nothing from an earlier bank: stale SVGs, drivers, or interrupted renders.
    wanted = {_target(p) for src in sources for p in src.pages}
    wanted |= {BUILD / "private" / "drivers" / f"{src.stem}{ext}" for src in sources for ext in (".typ", ".json")}
    wanted |= {cache_path}
    for path in sorted((BUILD / "svg").rglob("*"), reverse=True) + sorted((BUILD / "private").rglob("*"), reverse=True):
        if path.is_dir():
            if path != BUILD / "private" / "drivers":
                shutil.rmtree(path)
        elif path not in wanted:
            path.unlink()
    cache_path.write_text(json.dumps(keys, indent=1), encoding="utf-8")

    manifest = {
        "built": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "items": [item for src in sources for item in src.items],
    }
    tmp = BUILD / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(BUILD / "manifest.json")

    groups: dict[str, int] = {}
    for item in manifest["items"]:
        groups[item["group"]] = groups.get(item["group"], 0) + 1
    summary = {
        "items": len(manifest["items"]),
        "groups": groups,
        "svgs": sum(len(src.pages) for src in sources),
        "rendered": [src.path for src, _, _ in jobs],
        "scan_seconds": round(scanned - started, 2),
        "render_seconds": round(rendered - scanned, 2),
    }
    if verbose:
        print(f"bank: {summary['items']} items  " + "  ".join(f"{g} {n}" for g, n in groups.items()))
        print(
            f"bank: scanned in {summary['scan_seconds']}s; rendered {len(jobs)}/{len(sources)} sources "
            f"({summary['svgs']} SVGs total) in {summary['render_seconds']}s -> {BUILD / 'manifest.json'}"
        )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="re-render every source even when unchanged")
    parser.add_argument("--course-dir", type=Path, default=COURSE, help="course input directory")
    args = parser.parse_args(argv)
    build(force=args.force, course_dir=args.course_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
