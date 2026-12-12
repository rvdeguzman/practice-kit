"""Turn course/sources/ into Markdown an agent can read for a fraction of the tokens.

    uv run python tools/extract.py    (or `make extract`)

Writes `$PRACTICE_DATA/extract/` (default `data/extract/`), rebuilt from scratch on every run:

- `index.md`: one row per source with its size, then the pictures worth opening, text-light first.
- `<source path>.md`: the source as Markdown in `## Page N` or `## Slide N` sections. Word and
  PowerPoint equations come out as `$LaTeX$`; pictures stay where they appear, as image links.
- `img/<source path>/`: pictures embedded in docx and pptx files, PDF pages that are mostly picture, and
  pages of a docx or pptx that hold drawings or old equation objects, rendered from the file's PDF export
  (`deck.pdf` beside `deck.pptx`) when it has one.

Needs `mutool` (PDF) and `pandoc` (docx, pptx). Other file types are listed in the index unread.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "course" / "sources"
OUT = Path(os.environ.get("PRACTICE_DATA") or ROOT / "data") / "extract"

PICTURE_SHARE = 0.2  # a PDF page is rendered once its images cover this share of the page
TEXT_LIGHT = 200  # a page or slide with fewer characters than this leans on its pictures
RENDER_DPI = 96
PANDOC_FORMAT = "markdown-simple_tables-multiline_tables-link_attributes-fenced_divs-bracketed_spans-native_divs-native_spans-raw_html"


@dataclass(frozen=True)
class Picture:
    where: str  # "page 3", "slide 7", or "" for a Word document
    path: str  # relative to the output folder
    section_chars: int  # characters of text in the same page or slide


@dataclass(frozen=True)
class Extract:
    source: str  # path relative to the sources folder
    sections: int  # pages or slides; 0 for a Word document or an unread file
    markdown: str  # "" when the file type is not read
    pictures: tuple[Picture, ...]


def _run(*command: str, cwd: Path | None = None) -> str:
    if shutil.which(command[0]) is None:
        hint = {"mutool": "brew install mupdf", "pandoc": "brew install pandoc"}[command[0]]
        raise SystemExit(f"{command[0]} is not on PATH ({hint})")
    run = subprocess.run(command, capture_output=True, text=True, check=False, cwd=cwd)
    if run.returncode != 0:
        raise SystemExit(f"{' '.join(command)} failed:\n{run.stderr}")
    return run.stdout


def _area(bbox: str) -> float:
    x0, y0, x1, y1 = map(float, bbox.split())
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


CELL_CHARS = 20  # a line this short that shares its baseline with two others is a table cell


def page_text(page: ET.Element) -> str:
    """Block text in reading order, except that short lines on one baseline are joined into a `a | b | c` table row.

    mutool puts every table cell in its own block, so without this a table reads one number per line.
    """
    lines = []  # (block, baseline, x, text)
    for b, block in enumerate(page.iter("block")):
        for line in block.iter("line"):
            x0, _, _, y1 = map(float, line.get("bbox").split())
            if text := line.get("text", "").strip():
                lines.append((b, round(y1 / 3), x0, text))
    by_row: dict[int, list[tuple[int, int, float, str]]] = {}
    for line in lines:
        by_row.setdefault(line[1], []).append(line)
    rows = {y: sorted(cells, key=lambda c: c[2]) for y, cells in by_row.items() if len(cells) >= 3 and all(len(c[3]) <= CELL_CHARS for c in cells)}
    out: list[str] = []
    previous = None
    for b, y, _, text in lines:
        if y in rows:
            if rows[y] is not None:
                out.append("| " + " | ".join(c[3] for c in rows[y]) + " |")
                rows[y] = None
            continue
        out.append(("\n" if previous is not None and b != previous and out else "") + text)
        previous = b
    return "\n".join(out).strip()


def extract_pdf(pdf: Path, out: Path, rel: str) -> Extract:
    """One section per page; pages whose images cover PICTURE_SHARE of the page are rendered."""
    document = ET.fromstring(_run("mutool", "draw", "-q", "-F", "stext", "-O", "preserve-images", "-o", "-", str(pdf)))
    pages: list[tuple[str, float]] = []
    for page in document.iter("page"):
        size = float(page.get("width")) * float(page.get("height"))
        share = sum(_area(image.get("bbox")) for image in page.iter("image")) / size if size else 0.0
        pages.append((page_text(page), share))
    rendered = [n for n, (_, share) in enumerate(pages, 1) if share >= PICTURE_SHARE]
    if rendered:
        folder = out / "img" / rel
        folder.mkdir(parents=True, exist_ok=True)
        pattern = str(folder / "page-%d.png")
        _run("mutool", "draw", "-q", "-r", str(RENDER_DPI), "-o", pattern, str(pdf), ",".join(map(str, rendered)))
    sections, pictures = [], []
    for n, (text, _) in enumerate(pages, 1):
        section = f"## Page {n}\n\n{text}".rstrip()
        if n in rendered:
            path = f"img/{rel}/page-{n}.png"
            pictures.append(Picture(f"page {n}", path, len(text)))
            section += f"\n\n![page {n}]({path})"
        sections.append(section)
    return Extract(rel, len(pages), "\n\n".join(sections) + "\n", tuple(pictures))


_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?: \"[^\"]*\")?\)")
_NOISE = re.compile(r"^(?:<!-- -->|-|\\)$\n?", re.M)


def _squeeze(markdown: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", _NOISE.sub("", markdown)).strip() + "\n"


def _text_chars(body: str) -> int:
    return len(re.sub(r"\s+", " ", _IMAGE.sub("", body)).strip())


_DRAWING = re.compile(rb"<(?:wps:wsp|wpg:wgp|wpc:wpc|v:shape|w:object)\b")


def _render(export: Path, pages: dict[str, int], folder: Path) -> None:
    """Render PDF pages to `folder/<name>.png`, one mutool call for all of them."""
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        _run("mutool", "draw", "-q", "-r", str(RENDER_DPI), "-o", f"{scratch}/page-%d.png", str(export), ",".join(map(str, pages.values())))
        for name, page in pages.items():
            shutil.copy(f"{scratch}/page-{page}.png", folder / f"{name}.png")


def _page_count(pdf: Path) -> int:
    return int(re.search(r"Pages: (\d+)", _run("mutool", "info", str(pdf)))[1])


def extract_docx(path: Path, out: Path, rel: str) -> Extract:
    """Word through pandoc: equations become $LaTeX$, pictures are copied and linked where they appear.

    Pandoc drops drawn shapes (scatterplots, curves, arrows) and vector pictures. When the document has any and its
    PDF export sits beside it, every page of the export is rendered and linked at the end.
    """
    with tempfile.TemporaryDirectory() as scratch:
        raw = _run("pandoc", "-t", PANDOC_FORMAT, "--wrap=none", "--extract-media=media", str(path.resolve()), cwd=Path(scratch))
        if (Path(scratch) / "media").is_dir():
            shutil.copytree(Path(scratch) / "media", out / "img" / rel)

    def link(m: re.Match) -> str:
        name = m[2].removeprefix("media/")
        if posixpath.splitext(name)[1].lower() not in RASTER:
            return "[vector picture, not extracted]"
        return f"![{m[1]}](img/{rel}/{name})"

    markdown = _squeeze(_IMAGE.sub(link, raw))
    chars = _text_chars(markdown)
    pictures = [Picture("", link, chars) for link in dict.fromkeys(link for _, link in _IMAGE.findall(markdown))]
    export = path.with_suffix(".pdf")
    with zipfile.ZipFile(path) as z:
        drawn = bool(_DRAWING.search(z.read("word/document.xml")))
    if (drawn or "[vector picture, not extracted]" in markdown) and export.is_file():
        pages = {f"page-{n}": n for n in range(1, _page_count(export) + 1)}
        _render(export, pages, out / "img" / rel)
        renders = [f"img/{rel}/{name}.png" for name in pages]
        markdown += "\n## Rendered pages\n\nDrawings and vector pictures have no text above; these pages of the PDF export show them.\n\n"
        markdown += "\n\n".join(f"![page {n}]({link})" for n, link in enumerate(renders, 1)) + "\n"
        pictures += [Picture(f"page {n}", link, 0) for n, link in enumerate(renders, 1)]
    return Extract(rel, 0, markdown, tuple(pictures))


NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
RASTER = {".png", ".jpg", ".jpeg", ".gif", ".bmp"}


def _q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{NS[prefix]}}}{local}"


for _prefix, _uri in NS.items():
    ET.register_namespace(_prefix, _uri)  # pandoc finds OMML by the `m:` prefix the document root declares


def omml_to_latex(equations: list[bytes]) -> list[str]:
    """Office Math (OMML) to `$LaTeX$`, one per equation, through pandoc's docx reader in a single call."""
    if not equations:
        return []
    marker = "EQUATIONBREAK"
    body = f'<w:p><w:r><w:t>{marker}</w:t></w:r></w:p>'.join(f"<w:p>{eq.decode()}</w:p>" for eq in equations)
    document = f'<w:document xmlns:w="{W}" xmlns:m="{NS["m"]}" xmlns:a="{NS["a"]}"><w:body>{body}</w:body></w:document>'
    with tempfile.TemporaryDirectory() as scratch:
        docx = Path(scratch) / "math.docx"
        with zipfile.ZipFile(docx, "w") as z:
            z.writestr("[Content_Types].xml", DOCX_TYPES)
            z.writestr("_rels/.rels", DOCX_RELS)
            z.writestr("word/document.xml", document)
        text = _run("pandoc", "-f", "docx", "-t", "markdown", "--wrap=none", str(docx))
    parts = [re.sub(r"\s+", " ", part).strip() for part in text.split(marker)]
    if len(parts) != len(equations):
        raise SystemExit(f"pandoc returned {len(parts)} equations for {len(equations)}")
    return [re.sub(r"^\$\$(.*)\$\$$", r"$\1$", part) for part in parts]


DOCX_TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
)
DOCX_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Target="word/document.xml" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>'
)


class _Deck:
    """Reads one pptx: slide text in reading order, tables, chart data, notes, pictures, and equations."""

    def __init__(self, path: Path, out: Path, rel: str):
        self.zip = zipfile.ZipFile(path)
        self.out, self.rel = out, rel
        self.equations: list[bytes] = []

    def part(self, name: str) -> ET.Element:
        return ET.fromstring(self.zip.read(name))

    def rels(self, name: str) -> dict[str, tuple[str, str]]:
        """Relationship id -> (type suffix, zip path) for one part."""
        folder, base = posixpath.split(name)
        path = f"{folder}/_rels/{base}.rels"
        if path not in self.zip.namelist():
            return {}
        return {
            r.get("Id"): (r.get("Type").rsplit("/", 1)[-1], posixpath.normpath(posixpath.join(folder, r.get("Target"))))
            for r in self.part(path).iter(_q("rel:Relationship"))
        }

    def slides(self) -> list[str]:
        rels = self.rels("ppt/presentation.xml")
        return [rels[s.get(_q("r:id"))][1] for s in self.part("ppt/presentation.xml").iter(_q("p:sldId"))]

    def runs(self, element: ET.Element) -> list[str]:
        """Text of one paragraph in order; an equation becomes a placeholder filled in after conversion."""
        out = []
        for child in element:
            if child.tag in (_q("m:oMathPara"), _q("m:oMath")):
                out.append(f"\x00{len(self.equations)}\x00")
                self.equations.append(ET.tostring(child))
            elif child.tag == _q("a:t"):
                out.append(child.text or "")
            elif child.tag == _q("a:br"):
                out.append(" ")
            else:
                out += self.runs(child)
        return out

    def text(self, body: ET.Element) -> list[str]:
        lines = (re.sub(r"[ \t]+", " ", "".join(self.runs(p))).strip() for p in body.iter(_q("a:p")))
        return [line for line in lines if line]

    def table(self, tbl: ET.Element) -> str:
        rows = [[" ".join(self.text(tc)).replace("|", "\\|") for tc in tr.iter(_q("a:tc"))] for tr in tbl.iter(_q("a:tr"))]
        rows = [row for row in rows if any(row)]
        if not rows:
            return ""
        width = max(map(len, rows))
        rows = [row + [""] * (width - len(row)) for row in rows]
        keep = [i for i in range(width) if any(row[i] for row in rows)]
        lines = ["| " + " | ".join(row[i] for i in keep) + " |" for row in rows]
        return "\n".join([lines[0], "|" + "---|" * len(keep), *lines[1:]])

    def chart(self, name: str) -> str:
        """The data a chart was drawn from, as a table of its cached values."""
        chart = self.part(name)
        title = " ".join(t.text or "" for t in chart.iter(_q("a:t")) if t.text).strip()
        series = []
        for ser in chart.iter(_q("c:ser")):
            label = " ".join(v.text or "" for v in ser.findall(f"{_q('c:tx')}//{_q('c:v')}")) or "values"
            cats = [v.text or "" for v in ser.findall(f"{_q('c:cat')}//{_q('c:pt')}/{_q('c:v')}")]
            vals = [v.text or "" for v in ser.findall(f"{_q('c:val')}//{_q('c:pt')}/{_q('c:v')}")]
            vals += [v.text or "" for v in ser.findall(f"{_q('c:yVal')}//{_q('c:pt')}/{_q('c:v')}")]
            cats += [v.text or "" for v in ser.findall(f"{_q('c:xVal')}//{_q('c:pt')}/{_q('c:v')}")]
            series.append((label, cats, vals))
        if not series:
            return f"[chart: {title}]" if title else "[chart]"
        cats = max((s[1] for s in series), key=len) or [str(i + 1) for i in range(len(series[0][2]))]
        lines = [f"Chart{': ' + title if title else ''}", "", "| | " + " | ".join(s[0] for s in series) + " |", "|---|" + "---|" * len(series)]
        for i, cat in enumerate(cats):
            lines.append(f"| {cat} | " + " | ".join(s[2][i] if i < len(s[2]) else "" for s in series) + " |")
        return "\n".join(lines)

    def picture(self, embed: str | None, rels: dict[str, tuple[str, str]]) -> str:
        if embed not in rels:
            return ""
        media = rels[embed][1]
        if posixpath.splitext(media)[1].lower() not in RASTER:
            return ""
        target = self.out / "img" / self.rel / posixpath.basename(media)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.zip.read(media))
        return f"![](img/{self.rel}/{posixpath.basename(media)})"

    def shapes(self, tree: ET.Element, rels: dict[str, tuple[str, str]]) -> list[str]:
        """Markdown blocks for a shape tree in reading order; equation objects without OMML become a marker."""
        blocks: list[str] = []
        for shape in tree:
            tag = shape.tag
            if tag == _q("mc:AlternateContent"):
                choice = shape.find(_q("mc:Choice"))
                blocks += self.shapes(choice if choice is not None else shape, rels)
            elif tag == _q("p:grpSp"):
                blocks += self.shapes(shape, rels)
            elif tag == _q("p:sp"):
                body = shape.find(_q("p:txBody"))
                ph = shape.find(f".//{_q('p:ph')}")
                if body is None:
                    continue
                if ph is not None and ph.get("type") in ("title", "ctrTitle") and not self.title:
                    self.title = " ".join(self.text(body))
                else:
                    blocks.append("\n".join(self.text(body)))
            elif tag == _q("p:pic"):
                blip = shape.find(f".//{_q('a:blip')}")
                blocks.append(self.picture(blip.get(_q("r:embed")) if blip is not None else None, rels))
            elif tag == _q("p:graphicFrame"):
                ole = shape.find(f".//{_q('p:oleObj')}")
                tbl = shape.find(f".//{_q('a:tbl')}")
                chart = shape.find(f".//{_q('c:chart')}")
                if tbl is not None:
                    blocks.append(self.table(tbl))
                elif chart is not None and chart.get(_q("r:id")) in rels:
                    blocks.append(self.chart(rels[chart.get(_q("r:id"))][1]))
                elif ole is not None:
                    self.opaque = True
                    blocks.append(f"[{ole.get('progId', 'embedded object')} object, not extracted]")
        return [b for b in blocks if b]

    def notes(self, rels: dict[str, tuple[str, str]]) -> str:
        name = next((path for kind, path in rels.values() if kind == "notesSlide"), None)
        if name is None:
            return ""
        lines = []
        for sp in self.part(name).iter(_q("p:sp")):
            ph = sp.find(f".//{_q('p:ph')}")
            body = sp.find(_q("p:txBody"))
            if ph is not None and ph.get("type") == "body" and body is not None:
                lines += self.text(body)
        return " ".join(lines)

    def read(self) -> tuple[list[str], list[str], list[int], list[int]]:
        """Slide sections, their bodies, the numbers of visible slides, and of slides with objects that have no text."""
        sections, bodies, visible, opaque = [], [], [], []
        for n, name in enumerate(self.slides(), 1):
            rels = self.rels(name)
            slide = self.part(name)
            self.title, self.opaque = "", False
            blocks = self.shapes(slide.find(f"{_q('p:cSld')}/{_q('p:spTree')}"), rels)
            if notes := self.notes(rels):
                blocks.append(f"Notes: {notes}")
            body = "\n\n".join(blocks)
            sections.append(f"## Slide {n}{': ' + self.title if self.title else ''}\n\n{body}".rstrip())
            bodies.append(body)
            if slide.get("show") != "0":
                visible.append(n)
            if self.opaque:
                opaque.append(n)
        return sections, bodies, visible, opaque


def extract_pptx(path: Path, out: Path, rel: str) -> Extract:
    """PowerPoint read directly: pandoc drops slide equations, chart data, and speaker notes.

    Old equation and spreadsheet objects (OLE) carry no text. When the deck's PDF export sits beside it
    (`deck.pdf` next to `deck.pptx`), those slides are rendered from it and linked under the slide.
    """
    deck = _Deck(path, out, rel)
    sections, bodies, visible, opaque = deck.read()
    export = path.with_suffix(".pdf")
    rendered: dict[int, str] = {}
    if opaque and export.is_file():
        pages = _page_count(export)
        order = visible if pages == len(visible) else list(range(1, len(sections) + 1)) if pages == len(sections) else []
        page_of = {n: order.index(n) + 1 for n in opaque if n in order}
        if page_of:
            _render(export, {f"slide-{n}": page for n, page in page_of.items()}, out / "img" / rel)
            rendered = {n: f"img/{rel}/slide-{n}.png" for n in page_of}
    pictures = []
    for n, body in enumerate(bodies, 1):
        pictures += [Picture(f"slide {n}", link, _text_chars(body)) for _, link in _IMAGE.findall(body)]
        if n in rendered:
            sections[n - 1] += f"\n\n![slide {n}]({rendered[n]})"
            pictures.append(Picture(f"slide {n}", rendered[n], 0))  # its objects have no text, so always worth opening
    latex = omml_to_latex(deck.equations)
    markdown = re.sub("\x00(\\d+)\x00", lambda m: latex[int(m[1])], "\n\n".join(sections))
    seen: set[str] = set()
    unique = tuple(p for p in pictures if not (p.path in seen or seen.add(p.path)))
    return Extract(rel, len(sections), _squeeze(markdown), unique)


READERS = {".pdf": extract_pdf, ".docx": extract_docx, ".pptx": extract_pptx}
EXPORTED = (".pptx", ".docx")  # a PDF beside one of these, same stem, is its export


def extract(path: Path, sources: Path, out: Path) -> Extract:
    rel = path.relative_to(sources).as_posix()
    reader = READERS.get(path.suffix.lower())
    if reader is None:
        return Extract(rel, 0, "", ())
    found = reader(path, out, rel)
    target = out / f"{rel}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"# {rel}\n\n{found.markdown}", encoding="utf-8")
    return found


def index(extracts: list[Extract]) -> str:
    """The agent's entry point: what each source became, and the pictures that likely carry content."""
    lines = [
        "# Extracted sources",
        "",
        "Read `<source>.md` instead of the source file. Pictures are linked where they appear in it.",
        "A PDF beside a .pptx or .docx with the same name is that file's export: it is not read on its own, and its",
        "pages appear as pictures in the file's Markdown wherever the file has drawings or objects with no text.",
        "",
        "| Source | Pages or slides | Characters | Pictures (on text-light pages) |",
        "|---|---|---|---|",
    ]
    light: list[str] = []
    for e in extracts:
        name = f"[{e.source}]({e.source}.md)" if e.markdown else f"{e.source} (not read: open it directly)"
        bare = [f"{p.where} {p.path}".strip() for p in e.pictures if p.section_chars < TEXT_LIGHT]
        lines.append(f"| {name} | {e.sections or ''} | {len(e.markdown)} | {len(e.pictures)} ({len(bare)}) |")
        if bare:
            light.append(f"- {e.source}: " + ", ".join(bare))
    if light:
        lines += ["", "## Pictures on text-light pages", "", f"These pages or slides have under {TEXT_LIGHT} characters of text, so their pictures likely carry the content.", "", *light]
    return "\n".join(lines) + "\n"


STAMP = ".practice-extract"


def _digest(folder: Path) -> str:
    """Fingerprint generated paths and contents so a rebuild never discards a student's additions."""
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise SystemExit(f"refusing to replace unexpected entry: {path}")
        if path == folder / STAMP:
            continue
        digest.update(os.fsencode(path.relative_to(folder)) + b"\0")
        if path.is_file():
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def run(sources: Path, out: Path) -> list[Extract]:
    sources = sources.resolve()
    if not sources.is_dir():
        raise SystemExit(f"missing source directory: {sources}")
    target = out.resolve()
    if target.is_relative_to(sources) or sources.is_relative_to(target):
        raise SystemExit(f"source and output directories overlap: {sources}, {out}")
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise SystemExit(f"refusing to replace {out}: choose a separate output directory")
    out = target
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        fresh = Path(tmp) / "new"
        fresh.mkdir()
        extracts = _build(sources, fresh)
        (fresh / STAMP).write_text(_digest(fresh), encoding="ascii")
        if out.exists() and any(out.iterdir()):
            stamp = out / STAMP
            if (stamp.is_symlink() or not stamp.is_file()
                    or stamp.read_bytes() != _digest(out).encode("ascii")):
                raise SystemExit(f"refusing to replace unrecognized or modified files in {out}; choose an empty directory")
            out.rename(Path(tmp) / "previous")
        fresh.rename(out)
    return extracts


def _build(sources: Path, out: Path) -> list[Extract]:
    files = sorted(p for p in sources.rglob("*") if p.is_file() and not p.name.startswith("."))
    files = [p for p in files if not (p.suffix.lower() == ".pdf" and any(p.with_suffix(s).is_file() for s in EXPORTED))]
    with ThreadPoolExecutor() as pool:
        extracts = list(pool.map(lambda p: extract(p, sources, out), files))
    (out / "index.md").write_text(index(extracts), encoding="utf-8")
    return extracts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sources", type=Path, default=SOURCES)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    extracts = run(args.sources, args.out)
    chars = sum(len(e.markdown) for e in extracts)
    pictures = sum(len(e.pictures) for e in extracts)
    light = sum(p.section_chars < TEXT_LIGHT for e in extracts for p in e.pictures)
    print(f"{len(extracts)} sources -> {args.out}: {chars} characters, {pictures} pictures ({light} on text-light pages)")


if __name__ == "__main__":
    main()
