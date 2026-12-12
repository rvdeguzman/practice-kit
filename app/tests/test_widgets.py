"""The HTTP boundary preserves widget feedback and serves only public course scripts."""

from app.tests.test_app_api import fake_topics  # noqa: F401  shared synthetic course registry

from mech.core import TOPICS, Topic
from mech.drill import handles_part, make_problem, table_part


def test_widget_marks_cross_drill_check(client, monkeypatch):
    key = "zz-widget-marks"

    def generate(seed):
        return make_problem(key, seed, "Complete the inputs", [
            table_part("grid", "Grid", [[1, 2]], ["A", "B"]),
            handles_part("handles", "Handles", [3, 4],
                         {"type": "bars", "labels": ["Left", "Right"], "max": 10}),
        ], "Hidden", "Hidden steps", {"grid": "[[1,2]]", "handles": "(3,4)"}, [], [])

    monkeypatch.setitem(TOPICS, key, Topic(key, "Widget test", "arithmetic", "Fixture", generate))
    problem = client.post("/api/drill/new", {"topic": key, "seed": 0})
    assert problem["fields"][0]["widget"]["type"] == "table"
    result = client.post("/api/drill/check", {"id": problem["id"], "answers": {"grid": "[[1,9]]", "handles": "(9,4)"}})
    assert not result["correct"]
    assert [field["marks"] for field in result["fields"]] == [[1], [0]]
    accepted = client.post("/api/drill/check", {"id": problem["id"], "answers": {"grid": "[[1,2]]", "handles": "(3,4)"}})
    assert accepted["correct"] and all(field["marks"] == [] for field in accepted["fields"])


def test_course_plugins_list_and_serve_only_public_javascript(client, tmp_path, monkeypatch):
    static = tmp_path / "plugin-static"
    static.mkdir()
    (static / "b plugin.js").write_text("practice.explorers.push({id:'b'});", encoding="utf-8")
    (static / "a.js").write_text("practice.widgets.example = () => {};", encoding="utf-8")
    (static / "private.toml").write_text("secret", encoding="utf-8")
    outside = tmp_path / "outside.js"
    outside.write_text("private script", encoding="utf-8")
    (static / "linked.js").symlink_to(outside)
    monkeypatch.setattr(client.app, "course_static", static)
    assert client.get("/api/catalog")["plugins"] == ["/course/static/a.js", "/course/static/b%20plugin.js"]
    status, body = client.request("GET", "/course/static/a.js")
    assert status == 200 and body == b"practice.widgets.example = () => {};"
    assert client.request("GET", "/course/static/b%20plugin.js")[0] == 200
    for path in ("private.toml", "linked.js", "%00.js", "../outside.js", "%2e%2e/outside.js", "%2e%2e%2foutside.js", "..%5coutside.js"):
        assert client.request("GET", "/course/static/" + path)[0] == 404
    assert client.request("POST", "/course/static/a.js", {})[0] == 405


def test_no_plugins_is_an_empty_list(client, tmp_path, monkeypatch):
    monkeypatch.setattr(client.app, "course_static", tmp_path / "absent")
    assert client.get("/api/catalog")["plugins"] == []
