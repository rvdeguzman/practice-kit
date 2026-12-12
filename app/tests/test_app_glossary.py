import copy
import json

import pytest

from app import server


TERM = {
    "id": "sample-term",
    "name": "Sample term",
    "words": ["sample term", "sample phrase"],
    "tex": [r"\theta"],
    "symbol": r"\theta",
    "meaning": "A **plain** definition.",
    "how": r"Use $\theta=x/y$.",
    "source": "Lecture 1",
}


def write_glossary(path, terms):
    path.write_text(
        "\n".join("[[terms]]\n" + "\n".join(f"{key} = {json.dumps(value)}" for key, value in term.items()) for term in terms),
        encoding="utf-8",
    )


@pytest.fixture
def glossary_course(tmp_path):
    course = tmp_path / "course"
    course.mkdir()
    (course / "course.toml").write_text('name = "Reference test"\n', encoding="utf-8")
    (course / "cheatsheet.typ").write_text("", encoding="utf-8")
    return course


def start_app(tmp_path, course):
    return server.App(course_dir=course, data_dir=tmp_path / "data", bank_build=tmp_path / "build")


def test_glossary_catalog_preserves_reference_content(tmp_path, glossary_course):
    word_only = TERM | {"id": "word-only", "words": [], "tex": [], "symbol": ""}
    write_glossary(glossary_course / "glossary.toml", [TERM, word_only])
    app = start_app(tmp_path, glossary_course)
    try:
        assert app.catalog()["glossary"] == [TERM, word_only]
        # The startup snapshot does not silently change during a practice session.
        (glossary_course / "glossary.toml").unlink()
        assert app.catalog()["glossary"] == [TERM, word_only]
    finally:
        app.close()


def test_glossary_preserves_example_and_requires_text_alternative(glossary_course):
    path = glossary_course / "glossary.toml"
    write_glossary(path, [TERM])
    text = path.read_text() + '\n[terms.figure]\ntype = "points"\nvalues = [1, 3]'
    path.write_text(text)
    with pytest.raises(ValueError, match="figure"):
        server.load_glossary(path)
    path.write_text(text + '\nalt = "Two points at 1 and 3"')
    assert server.load_glossary(path)[0]["figure"]["values"] == [1, 3]


def test_glossary_absent_is_empty(tmp_path, glossary_course):
    app = start_app(tmp_path, glossary_course)
    try:
        assert app.catalog()["glossary"] == []
    finally:
        app.close()


@pytest.mark.parametrize("field", TERM)
def test_glossary_missing_field_reports_location(tmp_path, glossary_course, field):
    term = copy.deepcopy(TERM)
    del term[field]
    write_glossary(glossary_course / "glossary.toml", [term])
    with pytest.raises(ValueError, match=rf"glossary.toml: terms\[1\]: missing field '{field}'"):
        start_app(tmp_path, glossary_course)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("field", ["id", "name", "symbol", "meaning", "how", "source"])
@pytest.mark.parametrize("value", [2, [], {}])
def test_glossary_rejects_non_string_fields(tmp_path, glossary_course, field, value):
    # Inline tables serialize as valid TOML; they are still the wrong field type.
    raw = "{}" if value == {} else json.dumps(value)
    text = "[[terms]]\n" + "\n".join(f"{key} = {raw if key == field else json.dumps(item)}" for key, item in TERM.items())
    (glossary_course / "glossary.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=rf"glossary.toml: terms\[1\]: '{field}' must be"):
        start_app(tmp_path, glossary_course)


@pytest.mark.parametrize("field", ["id", "name", "meaning", "how", "source"])
def test_glossary_rejects_blank_required_strings(tmp_path, glossary_course, field):
    write_glossary(glossary_course / "glossary.toml", [TERM | {field: "  "}])
    with pytest.raises(ValueError, match=rf"'{field}' must be a non-empty string"):
        start_app(tmp_path, glossary_course)


@pytest.mark.parametrize("field", ["words", "tex"])
@pytest.mark.parametrize("value", ["not a list", 4, [5], [""], [" "]])
def test_glossary_rejects_bad_pattern_lists(tmp_path, glossary_course, field, value):
    write_glossary(glossary_course / "glossary.toml", [TERM | {field: value}])
    with pytest.raises(ValueError, match=rf"'{field}' must be an array of non-empty strings"):
        start_app(tmp_path, glossary_course)


@pytest.mark.parametrize(
    "text, message",
    [
        ("unexpected = 1", "unknown key 'unexpected'"),
        ("", "'terms' must be an array of tables"),
        ('terms = "wrong"', "'terms' must be an array of tables"),
        ("[terms]", "'terms' must be an array of tables"),
        ('terms = ["wrong"]', r"terms\[1\]: must be a table"),
        ("[[terms]]\nunexpected = 1", r"terms\[1\]: unknown key 'unexpected'"),
        ("[[terms]", "glossary.toml"),
    ],
)
def test_glossary_rejects_bad_document_shapes(tmp_path, glossary_course, text, message):
    (glossary_course / "glossary.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        start_app(tmp_path, glossary_course)
    assert not (tmp_path / "data").exists()


def test_glossary_rejects_duplicate_ids(tmp_path, glossary_course):
    write_glossary(glossary_course / "glossary.toml", [TERM, TERM | {"name": "Another name"}])
    with pytest.raises(ValueError, match=r"glossary.toml: terms\[2\]: duplicate id 'sample-term'"):
        start_app(tmp_path, glossary_course)


def test_glossary_explicit_empty_list(tmp_path, glossary_course):
    (glossary_course / "glossary.toml").write_text("terms = []", encoding="utf-8")
    app = start_app(tmp_path, glossary_course)
    try:
        assert app.catalog()["glossary"] == []
    finally:
        app.close()
