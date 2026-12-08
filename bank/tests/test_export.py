import json
import re
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

KEYS = {
    "id",
    "group",
    "label",
    "kind",
    "patterns",
    "minutes",
    "pair",
    "source",
    "source_hash",
    "prompt_svg",
    "prompt_typ",
    "form",
    "official_typ",
    "answer_typ",
    "method_typ",
}


# ------------------------------------------------------------------ scanner

TRICKY = r"""
// A comment with unbalanced ( and ] before the data.
#let problems = (
  (
    id: "X01",  // trailing comment ]
    topics: ("R1", "N4",),
    minutes: 12,
    stretch: false,
    note: "a string with ) and ] and \" inside",
    prompt: [
      Half-open $[0, 1)$ and $mat(delim: "[", 1, 2)$; a list:
      + nested [brackets] and an escaped \] bracket
        with a continuation line
      + raw `]` and #link("https://example.org/a]b")[a link] // comment ]
      /* block ] comment */ done
    ],
    answer: [One line $x in (0, 1]$.],
  ),
  (id: "X02", topics: (), minutes: 3, stretch: true, note: "", prompt: [p], answer: [a]),
)
#let after = [not part of the records]
"""


def test_scanner_finds_field_ends_through_brackets_strings_math_and_comments(export):
    first, second = export.parse_records(TRICKY, "problems")
    assert first["id"] == "X01"
    assert first["topics"] == ("R1", "N4")
    assert first["minutes"] == 12 and first["stretch"] is False
    assert first["note"] == 'a string with ) and ] and " inside'
    assert first["prompt"].text.startswith("Half-open $[0, 1)$")
    assert first["prompt"].text.endswith("/* block ] comment */ done")
    assert first["answer"].raw == "One line $x in (0, 1]$."
    assert second.fields == {
        "id": "X02",
        "topics": (),
        "minutes": 3,
        "stretch": True,
        "note": "",
        "prompt": export.Content("p"),
        "answer": export.Content("a"),
    }
    assert first.source.startswith("(\n    id:") and first.source.endswith("],\n  )")


def test_field_text_drops_record_indentation_but_keeps_list_structure(export):
    (first, _) = export.parse_records(TRICKY, "problems")
    lines = first["prompt"].text.splitlines()
    assert lines[1] == "+ nested [brackets] and an escaped \\] bracket"
    assert lines[2] == "  with a continuation line"


@pytest.mark.parametrize(
    "broken",
    [
        "#let problems = (\n  (id: \"X\", prompt: [never closed),\n)\n",
        "#let problems = (\n  (id: \"X\", prompt: [math $x never closed]),\n)\n",
        "#let problems = (\n  (id: \"X\" prompt: [missing comma]),\n)\n",
        "#let other = ()\n",
    ],
)
def test_scanner_rejects_malformed_sources(export, broken):
    with pytest.raises(export.ScanError):
        export.parse_records(broken, "problems")


def test_top_level_calls_skip_definitions_and_nested_blocks(export):
    src = (
        "#let question(body) = block(width: 100%, [*Question.* #body])\n"
        '#set document(title: "not // a comment [")\n'
        "#if true [ #question[nested, not top level] ]\n"
        "= Question 1\n"
        "#question[Is $[0, 1)$ open? \\\n(a) yes]\n"
        "#solution[No. #note[see $x]$]]\n"
    )
    calls = [(name, src[a:b]) for name, a, b in export.top_level_calls(src) if name in ("question", "solution")]
    assert calls == [("question", "Is $[0, 1)$ open? \\\n(a) yes"), ("solution", "No. #note[see $x]$]")]


def test_manifest_schema(export, manifest, built_course):
    assert set(manifest) == {"built", "items"}
    datetime.fromisoformat(manifest["built"])
    assert {item["id"] for item in manifest["items"]} == {"proof", "decisions", "original-O", "variant-V"}
    assert {item["kind"] for item in manifest["items"]} == set(export.KINDS)
    for item in manifest["items"]:
        assert set(item) == KEYS
        assert set(item["patterns"]) <= {"reasoning", "calculating"}
        assert type(item["minutes"]) is int and item["minutes"] > 0
        assert (built_course / item["source"]).is_file()
        assert re.fullmatch(r"[0-9a-f]{64}", item["source_hash"])
        assert item["label"].strip() and item["prompt_typ"].strip() and item["answer_typ"].strip()
        assert item["method_typ"] is None or item["method_typ"].strip()
        assert item["official_typ"] is None or item["official_typ"].strip()
    assert all(item["group"] == "Examples" for item in manifest["items"])


def test_original_and_variant_pair_is_explicit(items):
    assert items["original-O"]["pair"] == "variant-V"
    assert items["variant-V"]["pair"] == "original-O"
    assert items["proof"]["pair"] is None
    assert items["decisions"]["method_typ"] is None
    assert items["proof"]["official_typ"] is None
    assert items["original-O"]["official_typ"].startswith("OFFICIAL-ORIGINAL.")


def test_every_svg_shows_exactly_its_manifest_text(export, items, built_course):
    """Independent prompt renders must match: no answers may leak into public SVGs."""
    pages = []
    for item in items.values():
        pages += [(item["prompt_svg"], item["prompt_typ"]), (f"private/{item['id']}.answer.svg", export.answer_page(item))]
        stem, _ = export.split_parts(item["prompt_typ"])
        if item["form"]["stem_svg"]:
            pages.append((item["form"]["stem_svg"], stem))
        pages += [(part["svg"], part["prompt_typ"]) for part in item["form"]["parts"]]
        pages += [
            (f"private/{item['id']}.answer-{part['label']}.svg", part["answer_typ"])
            for part in item["form"]["parts"] if part["answer_typ"]
        ]
    with tempfile.TemporaryDirectory(dir=built_course) as tmp:
        out = Path(tmp)
        document = out / "check.typ"
        document.write_text(export.standalone("bank/examples.typ", [text for _, text in pages]), encoding="utf-8")
        rendered = export.compile_pages(document, out, course_dir=built_course)
        assert len(rendered) == len(pages)
        for (built, _), fresh in zip(pages, rendered):
            assert fresh.read_bytes() == (export.BUILD / built).read_bytes(), built
    public = {path.relative_to(export.BUILD).as_posix() for path in (export.BUILD / "svg").glob("*.svg")}
    assert public == {name for name, _ in pages if name.startswith("svg/")}
    assert not list(export.BUILD.glob("*.svg"))
    for item in items.values():
        for text in (item["answer_typ"], item["official_typ"], item["method_typ"]):
            assert text is None or text not in item["prompt_typ"]


def test_answer_forms_and_per_part_references(items):
    form = items["decisions"]["form"]
    assert form["choices"] == ["True", "False"] and form["justify"] is False
    assert form["stem_svg"] == "svg/decisions.stem.svg"
    assert [part["label"] for part in form["parts"]] == ["a", "b"]
    assert all(part["choices"] == ["True", "False"] for part in form["parts"])
    first, second = [part["answer_typ"] for part in form["parts"]]
    assert "OFFICIAL-FIRST." in first and "STUDY-FIRST." in first
    assert "SECOND" not in first
    assert "OFFICIAL-SECOND." in second and "STUDY-SECOND." in second
    assert "FIRST" not in second
    assert items["proof"]["form"] == {"stem_svg": None, "choices": None, "justify": True, "parts": []}


def test_split_parts_keeps_lead_in_and_closing_text(export):
    stem, parts = export.split_parts("Solve:\n+ first\n  continuation\n\n+ second\n_Show all your work._")
    assert stem == "Solve:\n_Show all your work._"
    assert parts == ["first\ncontinuation", "second"]
    assert export.split_parts("No parts here.\nJust text.") == ("No parts here.\nJust text.", [])


def test_split_answer_requires_matching_parts(export):
    assert export.split_answer("(a) First.\n\n(b) Second.", ["a", "b"]) == ["First.", "Second."]
    assert export.split_answer("(i) First.\n\n(ii) Second.", ["a", "b"]) is None
    assert export.split_answer("+ First.\n+ Second.", ["a", "b"]) == ["First.", "Second."]


@pytest.mark.parametrize(
    "prompt,choices,part_choices,justify",
    [
        ("True or False: a claim.", ["True", "False"], [], True),
        ("Which of the following?\\n+ one\\n+ two", ["Yes", "No"], [["Yes", "No"]] * 2, True),
        ("Decide.\\n+ one\\n+ True or False: two", None, [None, ["True", "False"]], True),
        ("No justification required.\\n+ one", None, [None], False),
    ],
)
def test_form_choices_follow_prompts(export, course_dir, prompt, choices, part_choices, justify):
    text = prompt.replace("\\n", "\n")
    (course_dir / "bank" / "examples.typ").write_text(
        '#let problems = ((id: "one", topics: ("reasoning",), kind: "justify", minutes: 1, '
        f'prompt: [{text}], answer: [Reference answer.]),)',
        encoding="utf-8",
    )
    (src,) = export.load_sources(course_dir)
    form = src.items[0]["form"]
    assert form["choices"] == choices and form["justify"] is justify
    assert [part["choices"] for part in form["parts"]] == part_choices
    assert src.items[0]["group"] == "examples"


@pytest.mark.parametrize(
    "before,after,expected",
    [
        ('topics: ("reasoning",)', 'topics: ("unknown",)', "topics not in course.toml"),
        ('kind: "proof"', 'kind: "other"', "kind"),
        ("minutes: 5", "minutes: true", "minutes"),
        ("minutes: 5", "minutes: 0", "minutes"),
        ('answer: [STUDY-PROOF. Zero is the additive identity.]', "answer: none", "answer"),
    ],
)
def test_invalid_records_name_the_source_and_id(export, course_dir, before, after, expected):
    path = course_dir / "bank" / "examples.typ"
    path.write_text(path.read_text(encoding="utf-8").replace(before, after, 1), encoding="utf-8")
    with pytest.raises(SystemExit) as failure:
        export.load_sources(course_dir)
    assert "bank/examples.typ" in str(failure.value) and "'proof'" in str(failure.value)
    assert expected in str(failure.value)


def test_duplicate_ids_across_files_name_both_sources(export, course_dir):
    (course_dir / "bank" / "other.typ").write_text(
        '#let problems = ((id: "proof", topics: (), kind: "proof", minutes: 1, prompt: [p], answer: [a]),)',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as failure:
        export.load_sources(course_dir)
    assert all(name in str(failure.value) for name in ("proof", "bank/examples.typ", "bank/other.typ"))


@pytest.mark.parametrize("field,value", [("prompt", "Different scanned text."), ("minutes", 99)])
def test_typst_rejects_scanner_disagreement(export, course_dir, tmp_path, monkeypatch, field, value):
    parse = export.parse_records

    def corrupted(source, var):
        records = parse(source, var)
        records[0].fields[field] = export.Content(value) if field == "prompt" else value
        return records

    monkeypatch.setattr(export, "parse_records", corrupted)
    monkeypatch.setattr(export, "BUILD", tmp_path / "build")
    with pytest.raises(SystemExit, match=f"scanned proof.{field} differently from Typst"):
        export.build(course_dir=course_dir, verbose=False)


def test_typst_rejects_part_count_disagreement(export, course_dir, tmp_path, monkeypatch):
    split = export.split_parts

    def corrupted(prompt):
        stem, parts = split(prompt)
        return (stem, parts + ["extra"]) if prompt.startswith("Show that") else (stem, parts)

    monkeypatch.setattr(export, "split_parts", corrupted)
    monkeypatch.setattr(export, "BUILD", tmp_path / "build")
    with pytest.raises(SystemExit, match="Typst sees 0"):
        export.build(course_dir=course_dir, verbose=False)


def test_rebuild_skips_unchanged_sources_and_restores_missing_svg(export, manifest, built_course):
    stray = [export.BUILD / "svg" / "old.prompt.svg", export.BUILD / "private" / "old.answer.svg"]
    for path in stray:
        path.write_text("<svg/>", encoding="utf-8")
    assert export.build(course_dir=built_course, verbose=False)["rendered"] == []
    assert not any(path.exists() for path in stray)
    assert json.loads((export.BUILD / "manifest.json").read_text(encoding="utf-8"))["items"] == manifest["items"]
    lost = export.BUILD / "svg" / "proof.prompt.svg"
    before = lost.read_bytes()
    lost.unlink()
    assert export.build(course_dir=built_course, verbose=False)["rendered"] == ["bank/examples.typ"]
    assert lost.read_bytes() == before


def test_rebuild_invalidates_changed_source_and_shared_macros(export, course_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "BUILD", tmp_path / "build")
    second = course_dir / "bank" / "other.typ"
    second.write_text(
        '#let problems = ((id: "other", topics: (), kind: "proof", minutes: 1, prompt: [Another prompt.], answer: [Another answer.]),)',
        encoding="utf-8",
    )
    export.build(course_dir=course_dir, verbose=False)
    second.write_text(second.read_text(encoding="utf-8").replace("Another prompt.", "A changed prompt."), encoding="utf-8")
    assert export.build(course_dir=course_dir, verbose=False)["rendered"] == ["bank/other.typ"]
    assert json.loads((export.BUILD / "manifest.json").read_text(encoding="utf-8"))["items"][-1]["prompt_typ"] == "A changed prompt."
    prep = course_dir / "prep.typ"
    prep.write_text(prep.read_text(encoding="utf-8") + "\n// shared edit\n", encoding="utf-8")
    assert export.build(course_dir=course_dir, verbose=False)["rendered"] == ["bank/examples.typ", "bank/other.typ"]


def test_empty_course_exports_empty_manifest(export, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "BUILD", tmp_path / "build")
    course = tmp_path / "course"
    (course / "bank").mkdir(parents=True)
    (course / "course.toml").write_text("", encoding="utf-8")
    summary = export.build(course_dir=course, verbose=False)
    assert summary["items"] == 0 and summary["rendered"] == [] and summary["svgs"] == 0
    assert json.loads((export.BUILD / "manifest.json").read_text(encoding="utf-8"))["items"] == []
