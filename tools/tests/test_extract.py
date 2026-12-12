import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.extract import run  # noqa: E402

DECK = """# Mean

The mean is $\\bar{X} = \\frac{\\sum X}{n}$

::: notes
Ask the class first.
:::

# Picture

![](dot.png)
"""


def _png(path: Path, width: int = 40, height: int = 30) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + b"\x80\x20\x20" * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _sources(tmp_path: Path) -> Path:
    """A deck, a Word file, and a PDF made the way instructors' files are: equations, notes, and a picture page."""
    src = tmp_path / "sources"
    (src / "week1").mkdir(parents=True)
    _png(tmp_path / "dot.png")
    (tmp_path / "deck.md").write_text(DECK)
    subprocess.run(["pandoc", "deck.md", "-o", str(src / "week1" / "deck.pptx")], cwd=tmp_path, check=True)
    (tmp_path / "answers.md").write_text("Standard error: $s_{\\bar{x}} = \\frac{s}{\\sqrt{n}}$\n")
    subprocess.run(["pandoc", "answers.md", "-o", str(src / "answers.docx")], cwd=tmp_path, check=True)
    (tmp_path / "notes.typ").write_text(
        '#set page(width: 400pt, height: 300pt)\nThe median is the middle score.\n#pagebreak()\n#image("dot.png", width: 100%)\n'
    )
    subprocess.run(["typst", "compile", "notes.typ", str(src / "notes.pdf")], cwd=tmp_path, check=True)
    (src / "grades.xlsx").write_bytes(b"not read")
    return src


OLE_EQUATION = (
    '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="99" name="Object"/><p:cNvGraphicFramePr/><p:nvPr/>'
    '</p:nvGraphicFramePr><p:xfrm/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/presentationml/2006/ole">'
    '<p:oleObj progId="Equation.3" r:id="rId99"/></a:graphicData></a:graphic></p:graphicFrame>'
)


def test_slide_with_an_old_equation_object_is_rendered_from_the_decks_pdf_export(tmp_path):
    src, out = _sources(tmp_path), tmp_path / "out"
    deck = src / "week1" / "deck.pptx"
    with zipfile.ZipFile(deck) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    slide = parts["ppt/slides/slide2.xml"].decode()
    parts["ppt/slides/slide2.xml"] = slide.replace("</p:spTree>", OLE_EQUATION + "</p:spTree>").encode()
    with zipfile.ZipFile(deck, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    (tmp_path / "export.typ").write_text('#set page(width: 400pt, height: 300pt)\nMean\n#pagebreak()\nPicture\n')
    subprocess.run(["typst", "compile", "export.typ", str(deck.with_suffix(".pdf"))], cwd=tmp_path, check=True)

    run(src, out)

    markdown = (out / "week1" / "deck.pptx.md").read_text()
    assert "[Equation.3 object, not extracted]" in markdown
    assert "![slide 2](img/week1/deck.pptx/slide-2.png)" in markdown and "slide-1.png" not in markdown
    assert (out / "img" / "week1" / "deck.pptx" / "slide-2.png").is_file()
    assert not (out / "week1" / "deck.pdf.md").exists()
    assert "slide 2 img/week1/deck.pptx/slide-2.png" in (out / "index.md").read_text()


def test_word_drawing_is_shown_from_the_documents_pdf_export(tmp_path):
    src, out = _sources(tmp_path), tmp_path / "out"
    doc = src / "answers.docx"
    with zipfile.ZipFile(doc) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    drawing = '<w:p><w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml" id="curve"/></w:pict></w:r></w:p>'
    parts["word/document.xml"] = parts["word/document.xml"].decode().replace("</w:body>", drawing + "</w:body>").encode()
    with zipfile.ZipFile(doc, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    (tmp_path / "export.typ").write_text('#set page(width: 400pt, height: 300pt)\nStandard error\n')
    subprocess.run(["typst", "compile", "export.typ", str(doc.with_suffix(".pdf"))], cwd=tmp_path, check=True)

    run(src, out)

    markdown = (out / "answers.docx.md").read_text()
    assert "\\frac{s}{\\sqrt{n}}" in markdown and "![page 1](img/answers.docx/page-1.png)" in markdown
    assert (out / "img" / "answers.docx" / "page-1.png").is_file() and not (out / "answers.pdf.md").exists()


def test_extracts_equations_notes_and_picture_pages(tmp_path):
    out = tmp_path / "out"
    run(_sources(tmp_path), out)

    deck = (out / "week1" / "deck.pptx.md").read_text()
    assert "## Slide 1: Mean" in deck and "## Slide 2: Picture" in deck
    assert "$\\bar{X} = \\frac{\\sum X}{n}$" in deck  # pandoc's own pptx reader drops slide equations
    assert "Notes: Ask the class first." in deck
    picture = next(line for line in deck.splitlines() if line.startswith("!["))
    assert (out / picture[picture.index("(") + 1 : -1]).is_file()

    assert "\\frac{s}{\\sqrt{n}}" in (out / "answers.docx.md").read_text()

    pdf = (out / "notes.pdf.md").read_text()
    assert "## Page 1\n\nThe median is the middle score." in pdf
    assert "![page 2](img/notes.pdf/page-2.png)" in pdf and "page-1.png" not in pdf
    assert (out / "img" / "notes.pdf" / "page-2.png").is_file()


def test_index_lists_every_source_and_pictures_on_text_light_pages(tmp_path):
    out = tmp_path / "out"
    run(_sources(tmp_path), out)
    index = (out / "index.md").read_text()

    assert "grades.xlsx (not read: open it directly)" in index
    for source in ("answers.docx", "notes.pdf", "week1/deck.pptx"):
        assert f"[{source}]({source}.md)" in index
    pictures = index.split("## Pictures on text-light pages", 1)[1]
    assert "- notes.pdf: page 2 img/notes.pdf/page-2.png" in pictures
    assert "- week1/deck.pptx: slide 2 img/week1/deck.pptx/" in pictures


@pytest.mark.parametrize("destination", ["sources", ".", "sources/out", "alias"])
def test_rejects_overlapping_directories(tmp_path, destination):
    src = tmp_path / "sources"
    src.mkdir()
    original = src / "original.txt"
    original.write_text("keep me")
    (tmp_path / "alias").symlink_to(src, target_is_directory=True)
    with pytest.raises(SystemExit, match="overlap"):
        run(src, tmp_path / destination)
    assert original.read_text() == "keep me"


@pytest.mark.parametrize("existing", ["unrelated", "added", "edited"])
def test_rebuild_preserves_unmanaged_files(tmp_path, existing):
    src, out = tmp_path / "sources", tmp_path / "out"
    src.mkdir()
    out.mkdir()
    if existing != "unrelated":
        run(src, out)
    notes = out / ("index.md" if existing == "edited" else "notes.txt")
    notes.write_text("my own notes")
    with pytest.raises(SystemExit, match="refusing"):
        run(src, out)
    assert notes.read_text() == "my own notes"


def test_rerun_replaces_output_of_removed_sources(tmp_path):
    src, out = _sources(tmp_path), tmp_path / "out"
    run(src, out)
    (src / "notes.pdf").unlink()
    run(src, out)
    assert not (out / "notes.pdf.md").exists() and not (out / "img" / "notes.pdf").exists()
