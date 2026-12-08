import pytest

from app import server


@pytest.mark.parametrize("built", [False, True])
def test_empty_course_starts_without_content(tmp_path, monkeypatch, built):
    monkeypatch.setattr(server, "TOPICS", {})
    course = tmp_path / "course"
    course.mkdir()
    (course / "course.toml").write_text('code = "EMPTY 100"\n', encoding="utf-8")
    (course / "cheatsheet.typ").write_text("// no sections yet\n", encoding="utf-8")
    build = tmp_path / "build"
    if built:
        build.mkdir()
        (build / "manifest.json").write_text('{"items": []}', encoding="utf-8")
    app = server.App(data_dir=tmp_path / "data", bank_build=build, course_dir=course)
    try:
        catalog = app.catalog()
        assert catalog["topics"] == [] and catalog["bank"] == []
        assert catalog["skills"] == {} and catalog["recommended"] == []
        assert catalog["resources"] is None
        assert app.stats()["patterns"] == []
    finally:
        app.close()


def test_unknown_recommended_topic_reports_manifest_and_key(tmp_path):
    course = tmp_path / "course"
    course.mkdir()
    (course / "course.toml").write_text('[[recommended]]\ntopic = "missing-drill"\nwhy = "Start here"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="course.toml.*missing-drill.*not registered"):
        server.App(data_dir=tmp_path / "data", course_dir=course)
    assert not (tmp_path / "data").exists()
