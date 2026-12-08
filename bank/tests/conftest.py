"""Temporary builds from a small fixture course; the shipped course stays untouched."""

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

BANK = Path(__file__).resolve().parents[1]
FIXTURE_COURSE = Path(__file__).parent / "fixtures" / "course"


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def export(tmp_path_factory):
    module = _module("bank_export", BANK / "export.py")
    module.BUILD = tmp_path_factory.mktemp("bank-build")
    return module


@pytest.fixture(scope="session")
def resources(tmp_path_factory):
    module = _module("bank_resources", BANK / "resources.py")
    module.OUT = tmp_path_factory.mktemp("resources-build")
    return module


@pytest.fixture(scope="session")
def built_course(tmp_path_factory):
    return shutil.copytree(FIXTURE_COURSE, tmp_path_factory.mktemp("bank-input") / "course")


@pytest.fixture
def course_dir(tmp_path):
    return shutil.copytree(FIXTURE_COURSE, tmp_path / "course")


@pytest.fixture(scope="session")
def manifest(export, built_course):
    export.build(course_dir=built_course, verbose=False)
    return json.loads((export.BUILD / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def items(manifest):
    return {item["id"]: item for item in manifest["items"]}
