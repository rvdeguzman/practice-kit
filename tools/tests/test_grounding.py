import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.grounding import parse_verdict, plan_sync  # noqa: E402

OBJ = {"md5Hash": "m1", "updated": "2026-12-09T10:00:00.000Z"}
DOC = {"name": "docs/a", "indexTime": "2026-12-09T10:05:00.123456789Z"}


def test_new_file_is_uploaded_and_indexed():
    plan = plan_sync({"a.pdf": "m1"}, {}, {})
    assert plan.upload == ("a.pdf",) and plan.index == ("a.pdf",)


def test_unchanged_indexed_file_costs_nothing():
    plan = plan_sync({"a.pdf": "m1"}, {"a.pdf": OBJ}, {"a.pdf": DOC})
    assert plan.upload == plan.index == plan.delete_objects == plan.delete_documents == ()


def test_changed_file_is_reuploaded_and_reindexed():
    plan = plan_sync({"a.pdf": "m2"}, {"a.pdf": OBJ}, {"a.pdf": DOC})
    assert plan.upload == ("a.pdf",) and plan.index == ("a.pdf",)


def test_upload_whose_import_never_finished_is_indexed_without_reupload():
    never = plan_sync({"a.pdf": "m1"}, {"a.pdf": OBJ}, {})
    stale = plan_sync({"a.pdf": "m1"}, {"a.pdf": OBJ | {"updated": "2026-12-09T11:00:00.000Z"}}, {"a.pdf": DOC})
    for plan in (never, stale):
        assert plan.upload == () and plan.index == ("a.pdf",)


def test_removed_file_drops_object_and_document():
    plan = plan_sync({}, {"a.pdf": OBJ}, {"a.pdf": DOC})
    assert plan.delete_objects == ("a.pdf",) and plan.delete_documents == ("docs/a",) and plan.index == ()


def test_verdict_reads_the_opening_word_in_any_markup():
    assert parse_verdict("TRUE. Every DFA is an NFA.", ["TRUE", "FALSE"]) == "TRUE"
    assert parse_verdict("**false**: the converse fails.", ["TRUE", "FALSE"]) == "FALSE"
    assert parse_verdict("B) because the pumped string leaves L.", ["A", "B", "C", "D"]) == "B"


def test_undecided_or_offlist_reply_is_no_verdict():
    for reply in ("UNKNOWN. The sources do not say.", "", "Option C is right.", "E.",
                  "A summary could not be generated for your search query."):
        assert parse_verdict(reply, ["A", "B", "C", "D"]) is None
