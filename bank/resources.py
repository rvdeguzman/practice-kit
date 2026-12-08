"""Render course/cheatsheet.typ and course/slides/*.pdf for the app's Resources tabs.

Run `uv run python bank/resources.py`; --course-dir overrides <repo>/course.
Numbered `= N. Title #lec[...]` cheat-sheet sections become individual documents.
PDF names beginning with a number, optionally prefixed by "Lecture ", get numeric
ordering and ids slides/<n>. Other PDFs sort by name and get slug ids.

Outputs under bank/build/res/: index.json contains {"version", "folders"}; each
folder has {"name", "docs"}. A document has id, title, detail, pdf, first and pages;
each page has file, w and h. PDFs and page SVGs live under sheet/ and slides/.
Empty inputs produce empty folders without requiring their rendering tools.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path

BANK = Path(__file__).resolve().parent
COURSE = BANK.parent / "course"
OUT = BANK / "build" / "res"

SHEET_PAGES = "query(heading.where(level: 1)).map(h => h.location().page())"
_SHEET_HEADING = re.compile(r"^= (?:(\d+)\. )?(.*?)(?:\s*#lec\[(.*)\])?[ \t]*$", re.MULTILINE)
_NUMBER = re.compile(r"^(?:Lecture\s+)?(\d+)(.*)$", re.I)
_VIEWBOX = re.compile(rb'viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"')


def _require(tool: str) -> None:
    if shutil.which(tool) is None:
        raise SystemExit(f"{tool} is not on PATH" + (" (brew install mupdf)" if tool == "mutool" else ""))


def _run(*command: str) -> str:
    """Run a tool and return its stdout; any failure stops the build."""
    _require(command[0])
    run = subprocess.run(command, capture_output=True, text=True, check=False)
    if run.returncode != 0:
        raise SystemExit(f"{' '.join(command)} failed:\n{run.stderr}")
    return run.stdout


def _page(svg: Path, out: Path) -> dict:
    """A page fragment with its relative path and SVG viewBox dimensions."""
    width, height = map(float, _VIEWBOX.search(svg.read_bytes()[:2000]).groups())
    return {"file": svg.relative_to(out).as_posix(), "w": round(width, 2), "h": round(height, 2)}


def _numbered(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.svg"), key=lambda svg: int(re.search(r"\d+", svg.stem).group()))


def sheet_sections(source: str, pages: list[int]) -> list[tuple[int, str, str, int]]:
    """Numbered sections as (number, title, lecture annotation, first PDF page)."""
    headings = _SHEET_HEADING.findall(source)
    if len(headings) != len(pages):
        raise SystemExit(f"cheatsheet.typ: {len(headings)} `= ` headings in the source but {len(pages)} in the layout")
    return [(int(n), title, lectures, page) for (n, title, lectures), page in zip(headings, pages) if n]


def _render_sheet(out: Path, course_dir: Path) -> list[dict]:
    target = out / "sheet"
    target.mkdir()
    sheet = course_dir / "cheatsheet.typ"
    if not sheet.is_file() or not any(number for number, *_ in _SHEET_HEADING.findall(sheet.read_text(encoding="utf-8"))):
        return []
    _run("typst", "compile", "--root", str(course_dir), "--format", "svg", str(sheet), str(target / "{0p}.svg"))
    _run("typst", "compile", "--root", str(course_dir), str(sheet), str(target / "cheatsheet.pdf"))
    pages = [_page(svg, out) for svg in _numbered(target)]
    starts = json.loads(_run("typst", "eval", "--root", str(course_dir), "--in", str(sheet), SHEET_PAGES))
    sections = sheet_sections(sheet.read_text(encoding="utf-8"), starts)
    pdf = "sheet/cheatsheet.pdf"
    detail = f"§{sections[0][0]}–{sections[-1][0]}"
    docs = [{"id": "sheet", "title": "Cheat sheet", "detail": detail, "pdf": pdf, "first": 1, "pages": pages}]
    for index, (number, title, lectures, first) in enumerate(sections):
        end = sections[index + 1][3] - 1 if index + 1 < len(sections) else len(pages)
        docs.append({
            "id": f"sheet/{number}", "title": f"§{number} {title}", "detail": lectures,
            "pdf": pdf, "first": first, "pages": pages[first - 1 : end],
        })
    return docs


def readings(course_dir: Path = COURSE) -> list[tuple[str, str, Path]]:
    """Return (id suffix, display title, PDF path), numbered PDFs before named PDFs."""
    found = []
    seen: dict[str, str] = {}
    for path in (Path(course_dir) / "slides").glob("*"):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        if match := _NUMBER.match(path.stem):
            number = int(match.group(1))
            key = str(number)
            title = match.group(2).lstrip(" \t-–—.")
            title = f"{number} {title}" if title else str(number)
            order = (0, number, path.name.casefold(), path.name)
        else:
            normalized = unicodedata.normalize("NFKD", path.stem).encode("ascii", "ignore").decode()
            key = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-") or "reading"
            title = path.stem
            order = (1, 0, path.name.casefold(), path.name)
        if key in seen:
            raise SystemExit(f"slides/{path.name}: duplicate resource id slides/{key} (also {seen[key]})")
        seen[key] = path.name
        found.append((order, key, title, path))
    return [(key, title, path) for _, key, title, path in sorted(found)]


def _render_slides(out: Path, sources: list[tuple[str, str, Path]]) -> list[dict]:
    target = out / "slides"
    target.mkdir()
    docs = []
    for key, title, source in sources:
        pages = target / key
        pages.mkdir()
        shutil.copyfile(source, target / f"{key}.pdf")
        _run("mutool", "convert", "-F", "svg", "-o", str(pages / "page.svg"), str(source))
        docs.append({
            "id": f"slides/{key}", "title": title, "detail": "Reading",
            "pdf": f"slides/{key}.pdf", "first": 1, "pages": [_page(svg, out) for svg in _numbered(pages)],
        })
    return docs


def _version(*command: str) -> bytes:
    _require(command[0])
    run = subprocess.run(command, capture_output=True, check=False)
    return run.stdout + run.stderr


def _key(parts: list[bytes]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(hashlib.sha256(part).digest())
    return digest.hexdigest()


def build(force: bool = False, verbose: bool = True, course_dir: Path = COURSE) -> dict:
    """Build resources, reusing unchanged folders; return rendered folder names and doc count."""
    course_dir = Path(course_dir).resolve()
    sheet = course_dir / "cheatsheet.typ"
    has_sections = sheet.is_file() and any(number for number, *_ in _SHEET_HEADING.findall(sheet.read_text(encoding="utf-8")))
    sheet_inputs = [
        part for path in sorted(course_dir.glob("*.typ"))
        for part in (path.name.encode(), path.read_bytes())
    ] + [SHEET_PAGES.encode()]
    if has_sections:
        sheet_inputs.append(_version("typst", "--version"))
    sources = readings(course_dir)
    slide_inputs = [
        part for key, title, path in sources
        for part in (f"{key} {title} {path.name}".encode(), path.read_bytes())
    ]
    if sources:
        slide_inputs.append(_version("mutool", "-v"))
    folders_spec = (
        ("sheet", "Cheat sheet", lambda out: _render_sheet(out, course_dir), sheet_inputs),
        ("slides", "Readings", lambda out: _render_slides(out, sources), slide_inputs),
    )
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        cache = json.loads((OUT / "cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    keys, folders, rendered = {}, [], []
    for directory, name, render, inputs in folders_spec:
        keys[directory] = _key([Path(__file__).read_bytes(), *inputs])
        docs_path = OUT / directory / "docs.json"
        if force or cache.get(directory) != keys[directory] or not docs_path.is_file():
            with tempfile.TemporaryDirectory(prefix=f"{directory}-", dir=OUT) as tmp:
                docs = render(Path(tmp))
                (Path(tmp) / directory / "docs.json").write_text(json.dumps(docs, ensure_ascii=False, indent=1), encoding="utf-8")
                shutil.rmtree(OUT / directory, ignore_errors=True)
                shutil.move(Path(tmp) / directory, OUT / directory)
            rendered.append(directory)
        folders.append({"name": name, "docs": json.loads(docs_path.read_text(encoding="utf-8"))})
    for path in OUT.iterdir():
        if path.name not in {directory for directory, *_ in folders_spec} | {"index.json", "cache.json"}:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    index = {"version": _key([key.encode() for key in keys.values()])[:12], "folders": folders}
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (OUT / "cache.json").write_text(json.dumps(keys, indent=1), encoding="utf-8")
    count = sum(len(folder["docs"]) for folder in folders)
    if verbose:
        print(f"resources: {count} docs in {len(folders)} folders; re-rendered {', '.join(rendered) or 'nothing'} -> {OUT}")
    return {"rendered": rendered, "docs": count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--course-dir", type=Path, default=COURSE)
    args = parser.parse_args(argv)
    build(force=args.force, course_dir=args.course_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
