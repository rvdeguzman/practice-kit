"""Resource builds use fixture references and tiny PDFs generated only for slide tests."""

import json
import shutil
import subprocess

import pytest


@pytest.fixture
def resource_build(resources, course_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "OUT", tmp_path / "res")
    resources.build(course_dir=course_dir, verbose=False)
    return json.loads((resources.OUT / "index.json").read_text(encoding="utf-8"))


def test_cheat_sheet_sections_keep_their_own_pages(resources, resource_build):
    assert set(resource_build) == {"version", "folders"}
    docs = {doc["id"]: doc for folder in resource_build["folders"] for doc in folder["docs"]}
    assert set(docs) == {"sheet", "sheet/1", "sheet/2"}
    whole, first, second = (docs[key] for key in ("sheet", "sheet/1", "sheet/2"))
    assert first["title"] == "§1 Arguments" and first["detail"] == "L3–4" and first["first"] == 2
    assert second["title"] == "§2 Calculations" and second["first"] == 3
    assert first["pages"] + second["pages"] == whole["pages"][1:]
    assert (resources.OUT / whole["pdf"]).read_bytes().startswith(b"%PDF")
    for doc in docs.values():
        assert set(doc) == {"id", "title", "detail", "pdf", "first", "pages"}
        for page in doc["pages"]:
            assert set(page) == {"file", "w", "h"}
            assert page["w"] > 0 and page["h"] > 0
            assert (resources.OUT / page["file"]).read_bytes().startswith(b"<svg")


def test_rebuild_skips_unchanged_folders_and_clears_strays(resources, resource_build, course_dir):
    stray = resources.OUT / "old-folder"
    stray.mkdir()
    assert resources.build(course_dir=course_dir, verbose=False)["rendered"] == []
    assert not stray.exists()
    prep = course_dir / "prep.typ"
    prep.write_text(prep.read_text(encoding="utf-8") + "\n// shared edit\n", encoding="utf-8")
    assert resources.build(course_dir=course_dir, verbose=False)["rendered"] == ["sheet"]


@pytest.fixture
def slide_course(course_dir):
    if shutil.which("mutool") is None:
        pytest.skip("mutool is not installed")
    slides = course_dir / "slides"
    slides.mkdir()
    source = course_dir / "tiny.typ"
    source.write_text('#set page(width: 5cm, height: 3cm, margin: 3mm)\nA tiny reading.\n', encoding="utf-8")
    subprocess.run(
        ["typst", "compile", "--root", str(course_dir), str(source), str(slides / "7 - Title.pdf")],
        capture_output=True, text=True, check=True,
    )
    source.unlink()
    for name in ("Lecture 2 - Earlier.pdf", "Zeta notes.pdf", "Alpha & beta.PDF"):
        shutil.copyfile(slides / "7 - Title.pdf", slides / name)
    return course_dir


def test_any_pdf_is_a_reading_with_numeric_then_named_order(resources, slide_course, tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "OUT", tmp_path / "res")
    resources.build(course_dir=slide_course, verbose=False)
    index = json.loads((resources.OUT / "index.json").read_text(encoding="utf-8"))
    docs = [doc for folder in index["folders"] for doc in folder["docs"] if doc["id"].startswith("slides/")]
    assert [doc["id"] for doc in docs] == ["slides/2", "slides/7", "slides/alpha-beta", "slides/zeta-notes"]
    assert [doc["title"] for doc in docs] == ["2 Earlier", "7 Title", "Alpha & beta", "Zeta notes"]
    for doc in docs:
        assert doc["first"] == 1 and len(doc["pages"]) == 1
        assert (resources.OUT / doc["pdf"]).read_bytes().startswith(b"%PDF")
        page = doc["pages"][0]
        assert page["w"] > 0 and page["h"] > 0
        assert b"<svg" in (resources.OUT / page["file"]).read_bytes()[:300]
    assert resources.build(course_dir=slide_course, verbose=False)["rendered"] == []
    (slide_course / "slides" / "Zeta notes.pdf").unlink()
    assert resources.build(course_dir=slide_course, verbose=False)["rendered"] == ["slides"]
    assert not (resources.OUT / "slides" / "zeta-notes.pdf").exists()


@pytest.mark.parametrize("name", ["Lecture 7 - Duplicate.pdf", "Alpha-beta.pdf"])
def test_duplicate_reading_ids_name_the_conflicting_file(resources, slide_course, name):
    shutil.copyfile(slide_course / "slides" / "7 - Title.pdf", slide_course / "slides" / name)
    with pytest.raises(SystemExit, match="duplicate resource id"):
        resources.readings(slide_course)


def test_empty_course_exports_empty_resources(resources, tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "OUT", tmp_path / "res")
    course = tmp_path / "course"
    (course / "slides").mkdir(parents=True)
    (course / "cheatsheet.typ").write_text("// no sections yet\n", encoding="utf-8")
    assert resources.build(course_dir=course, verbose=False)["docs"] == 0
    index = json.loads((resources.OUT / "index.json").read_text(encoding="utf-8"))
    assert set(index) == {"version", "folders"}
    assert all(folder["docs"] == [] for folder in index["folders"])


def test_missing_reading_directories_need_no_tools(resources, tmp_path, monkeypatch):
    monkeypatch.setattr(resources, "OUT", tmp_path / "res")
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    course = tmp_path / "empty-course"
    course.mkdir()
    assert resources.build(course_dir=course, verbose=False)["docs"] == 0
