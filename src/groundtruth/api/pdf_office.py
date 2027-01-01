"""PDF loves me slice 8d (issue #114): Office conversions + HTML.

Server-side, in-memory only (reuses the 8c hardened upload path in
app.py). Engines: python-docx / openpyxl / python-pptx (MIT) read
and write Office files; ReportLab (BSD) lays out basic-fidelity
PDFs. LibreOffice is deliberately not used — it is far too large
for the free tier — so conversions preserve text and structure
(headings, paragraphs, lists, tables, slide text, images), not the
exact layout or design. The UI, result notes, and limitations say
so plainly.

Office files are ZIP+XML, so every upload is preflighted before any
parser sees it: entry count, uncompressed size, compression ratio,
per-part caps, traversal/symlink names, encrypted entries, macro
parts and macroEnabled content types, DOCTYPE/ENTITY in XML parts,
embedded OLE objects, altChunk, and external workbook links are
refused in plain words. External relationships are never fetched.
Document text is escaped before ReportLab Paragraph markup, and
spreadsheet cells written from PDF text are forced to string type
so a planted "=cmd..." line cannot become a live formula.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from groundtruth.api.pdf_tools_server import ToolError, ToolResult, _TextExtractor

MAX_OFFICE_BYTES = 25 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_UNCOMPRESSED = 64 * 1024 * 1024
MAX_XML_PART = 16 * 1024 * 1024
MAX_MEDIA_PART = 25 * 1024 * 1024
MAX_RATIO = 200
MAX_CHARS = 1_000_000
MAX_IMAGES = 50
MAX_IMAGE_PIXELS = 25_000_000
MAX_TOTAL_IMAGE_PIXELS = 60_000_000
MAX_PDF_PAGES = 300
MAX_SHEETS = 20
MAX_ROWS_PER_SHEET = 1000
MAX_COLS_PER_SHEET = 30
MAX_CELLS = 100_000
MAX_RECTANGLE_CELLS = 120_000
MAX_SHAPES = 5_000
MAX_HTML_BLOCKS = 5_000
MAX_TABLE_COLS = 20
MAX_SLIDES = 200
MAX_PARAGRAPHS = 20_000
MAX_TABLE_CELLS = 20_000
MAX_OUTPUT_PAGES = 1000

_MAIN_PARTS = {
    "docx": "word/document.xml",
    "xlsx": "xl/workbook.xml",
    "pptx": "ppt/presentation.xml",
}
_KIND_LABEL = {"docx": "Word", "xlsx": "Excel", "pptx": "PowerPoint"}

_STATIC = Path(__file__).parent / "static"
_FONTS_READY = False


def _register_fonts() -> None:
    global _FONTS_READY
    if _FONTS_READY:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    fonts_dir = _STATIC / "vendor" / "standard_fonts"
    pdfmetrics.registerFont(TTFont("GT-Sans", str(fonts_dir / "LiberationSans-Regular.ttf")))
    pdfmetrics.registerFont(TTFont("GT-Sans-Bold", str(fonts_dir / "LiberationSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont("GT-Sans-Italic", str(fonts_dir / "LiberationSans-Italic.ttf")))
    pdfmetrics.registerFont(
        TTFont("GT-Sans-BoldItalic", str(fonts_dir / "LiberationSans-BoldItalic.ttf"))
    )
    pdfmetrics.registerFontFamily(
        "GT-Sans", normal="GT-Sans", bold="GT-Sans-Bold",
        italic="GT-Sans-Italic", boldItalic="GT-Sans-BoldItalic",
    )
    deva = _STATIC / "vendor" / "fonts"
    if (deva / "NotoSansDevanagari-Regular.ttf").exists():
        pdfmetrics.registerFont(
            TTFont("GT-Deva", str(deva / "NotoSansDevanagari-Regular.ttf"))
        )
        pdfmetrics.registerFont(
            TTFont("GT-Deva-Bold", str(deva / "NotoSansDevanagari-Bold.ttf"))
        )
        pdfmetrics.registerFontFamily(
            "GT-Deva", normal="GT-Deva", bold="GT-Deva-Bold",
            italic="GT-Deva", boldItalic="GT-Deva-Bold",
        )
    _FONTS_READY = True


_DEVA_RE = re.compile(r"[\u0900-\u097F]")


def _rich_text(text: str) -> str:
    """Escape document text for ReportLab Paragraph markup and switch
    Devanagari runs to the vendored Noto font (Liberation has no
    Devanagari glyphs). Nothing from the document becomes markup."""
    if not _DEVA_RE.search(text):
        return xml_escape(text)
    parts = []
    buf = ""
    in_deva = False
    for ch in text:
        is_deva = bool(_DEVA_RE.match(ch)) or (in_deva and ch in " \u200d\u200c")
        if is_deva != in_deva and buf:
            seg = xml_escape(buf)
            parts.append(f'<font name="GT-Deva">{seg}</font>' if in_deva else seg)
            buf = ""
        in_deva = is_deva
        buf += ch
    if buf:
        seg = xml_escape(buf)
        parts.append(f'<font name="GT-Deva">{seg}</font>' if in_deva else seg)
    return "".join(parts)


def _styles():
    from reportlab.lib.styles import ParagraphStyle

    _register_fonts()
    base = dict(fontName="GT-Sans", textColor="#1a1a22", leading=15, fontSize=11,
                spaceAfter=6)
    return {
        "body": ParagraphStyle("gt-body", **base),
        "h1": ParagraphStyle("gt-h1", **{**base, "fontName": "GT-Sans-Bold",
                                         "fontSize": 20, "leading": 24, "spaceBefore": 14}),
        "h2": ParagraphStyle("gt-h2", **{**base, "fontName": "GT-Sans-Bold",
                                         "fontSize": 16, "leading": 20, "spaceBefore": 12}),
        "h3": ParagraphStyle("gt-h3", **{**base, "fontName": "GT-Sans-Bold",
                                         "fontSize": 13, "leading": 17, "spaceBefore": 10}),
        "small": ParagraphStyle("gt-small", **{**base, "fontSize": 9, "leading": 12}),
        "cell": ParagraphStyle("gt-cell", **{**base, "fontSize": 9, "leading": 12,
                                             "spaceAfter": 0}),
        "cellbold": ParagraphStyle("gt-cellbold", **{**base, "fontName": "GT-Sans-Bold",
                                                     "fontSize": 9, "leading": 12,
                                                     "spaceAfter": 0}),
    }


@dataclass
class _RenderState:
    chars: int = 0
    images: int = 0
    image_pixels: int = 0
    notes: list[str] = None
    image_cache: dict = None  # per-request only; never retained

    def __post_init__(self):
        if self.notes is None:
            self.notes = []
        if self.image_cache is None:
            self.image_cache = {}

    def add_text(self, text: str) -> None:
        self.chars += len(text)
        if self.chars > MAX_CHARS:
            raise ToolError(
                "This document contains more text than the converter handles "
                "at once. Split it into smaller files first.", 413)


def _image_flowable(data: bytes, state: _RenderState, max_w: float, max_h: float):
    """Pillow-validated image sized to fit, or None (skipped, noted)."""
    from PIL import Image
    from reportlab.platypus import Image as RLImage

    if state.images >= MAX_IMAGES:
        if "images over the limit were skipped" not in state.notes:
            state.notes.append("images over the limit were skipped")
        return None
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            fmt = img.format
            if width * height > MAX_IMAGE_PIXELS:
                state.notes.append("an oversized image was skipped")
                return None
            state.image_pixels += width * height
            if state.image_pixels > MAX_TOTAL_IMAGE_PIXELS:
                raise ToolError(
                    "This file contains an unusually large amount of image "
                    "data, so the tool refused it for safety.", 413)
            img.load()
            import hashlib as _hashlib
            cache_key = _hashlib.sha256(data).digest()
            if cache_key in state.image_cache:
                data = state.image_cache[cache_key]
            elif fmt not in ("JPEG", "PNG") or max(width, height) > 1600:
                # Downscale/re-encode large images to display size so
                # output PDFs do not balloon (review P2).
                rgb = img.convert("RGB")
                rgb.thumbnail((1600, 1600))
                buf = io.BytesIO()
                rgb.save(buf, "JPEG", quality=85)
                data = buf.getvalue()
                if len(state.image_cache) > 64:
                    state.image_cache.clear()
                state.image_cache[cache_key] = data
    except ToolError:
        raise
    except Exception:
        state.notes.append("an unreadable image was skipped")
        return None
    state.images += 1
    scale = min(max_w / width, max_h / height, 1.0)
    return RLImage(io.BytesIO(data), width=width * scale, height=height * scale)


def _build_pdf(story, *, title: str, landscape: bool = False,
               page_size=None) -> tuple[bytes, int]:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.pagesizes import landscape as ls
    from reportlab.platypus import SimpleDocTemplate

    _register_fonts()
    size = page_size or (ls(A4) if landscape else A4)
    out = io.BytesIO()
    doc = SimpleDocTemplate(
        out, pagesize=size, leftMargin=48, rightMargin=48,
        topMargin=48, bottomMargin=48, title=title[:200],
        author="GroundTruth PDF loves me",
    )
    pages = [0]

    def on_page(_canvas, _doc):
        pages[0] += 1
        if pages[0] > MAX_OUTPUT_PAGES:
            raise ToolError(
                "This conversion would make too many pages. Split the "
                "file into smaller parts first.", 413)

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return out.getvalue(), max(pages[0], 1)


# ------------------------------------------------------------------
# Office preflight
# ------------------------------------------------------------------


def sniff_office_kind(data: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
    except Exception:
        return None
    for kind, main in _MAIN_PARTS.items():
        if main in names:
            return kind
    return None


def preflight_office(data: bytes, expected: str | None) -> str:
    """Validate the ZIP container; return the detected kind."""
    if len(data) > MAX_OFFICE_BYTES:
        raise ToolError("This file is larger than the 25 MB server-tool limit.", 413)
    if data[:2] != b"PK":
        raise ToolError(
            "This does not look like a modern Office file (.docx, .xlsx, "
            "or .pptx). Older .doc/.xls/.ppt files are not supported.", 400)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except Exception:
        raise ToolError(
            "This Office file could not be opened. It may be damaged or "
            "password-protected.", 422) from None
    with zf:
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ToolError(
                "This file contains an unusually large number of internal "
                "parts, so the tool refused it for safety.", 413)
        names = [i.filename for i in infos]
        if len(set(names)) != len(names):
            raise ToolError("This Office file is damaged (duplicate parts).", 422)
        total_uncompressed = 0
        for info in infos:
            name = info.filename
            if (name.startswith(("/", "\\")) or ".." in name.split("/")
                    or "\\" in name or "\x00" in name
                    or re.match(r"^[a-zA-Z]:", name)):
                raise ToolError(
                    "This Office file contains unsafe internal paths, so "
                    "the tool refused it.", 422)
            if info.flag_bits & 0x1:
                raise ToolError(
                    "This Office file is password-protected. Remove the "
                    "password in Office first, then convert it.", 400)
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ToolError(
                    "This Office file uses an unsupported compression "
                    "method, so the tool refused it.", 422)
            # Unix symlink entries have no place in an Office file.
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ToolError(
                    "This Office file contains unsafe internal links, so "
                    "the tool refused it.", 422)
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_UNCOMPRESSED:
                raise ToolError(
                    "This file expands to too much data to convert safely.", 413)
            if info.file_size > 5 * 1024 * 1024 and info.compress_size > 0:
                if info.file_size / info.compress_size > MAX_RATIO:
                    raise ToolError(
                        "This file expands to too much data to convert safely.", 413)
            lower = name.lower()
            if lower.endswith((".xml", ".rels")) and info.file_size > MAX_XML_PART:
                raise ToolError(
                    "This file contains an unusually large internal part, "
                    "so the tool refused it for safety.", 413)
            if ("/media/" in lower or lower.startswith("word/media")
                    ) and info.file_size > MAX_MEDIA_PART:
                raise ToolError(
                    "An image in this file is too large to convert safely.", 413)
            if ("vbaproject" in lower or "/macrosheets/" in lower
                    or lower.endswith((".bin", ".ole")) and "embeddings" in lower
                    or "activex" in lower):
                if "vbaproject" in lower or "/macrosheets/" in lower:
                    raise ToolError(
                        "Macro-enabled Office files are not supported. Save "
                        "a macro-free copy (.docx/.xlsx/.pptx) and convert "
                        "that instead.", 400)
                raise ToolError(
                    "This file contains embedded objects, which are not "
                    "supported. Remove them and try again.", 400)
            if "afchunk" in lower or "altchunk" in lower:
                raise ToolError(
                    "This file contains embedded alternative content, "
                    "which is not supported.", 400)
            if "externallinks" in lower or lower.endswith("connections.xml"):
                raise ToolError(
                    "This file links to outside data, which cannot be "
                    "converted safely. Paste values instead of links.", 400)
        kind = None
        name_set = set(names)
        for candidate, main in _MAIN_PARTS.items():
            if main in name_set:
                kind = candidate
                break
        if kind is None:
            raise ToolError(
                "This does not look like a Word, Excel, or PowerPoint "
                "file (.docx, .xlsx, or .pptx).", 400)
        if expected and kind != expected:
            raise ToolError(
                f"This is a {_KIND_LABEL[kind]} file, not a "
                f"{_KIND_LABEL[expected]} file. Use the "
                f"{_KIND_LABEL[kind]} to PDF tool, or Office to PDF.", 400)
        # Actual-byte verification (review P1): central-directory
        # sizes are attacker-controlled, so stream every entry with
        # a hard budget and require actual == declared before any
        # parser re-reads the archive. Every part that looks like
        # XML (whatever its name) is scanned for DOCTYPE/ENTITY —
        # parsers follow content types/relationships, not filenames.
        import xml.etree.ElementTree as ET

        actual_total = 0
        content_types: dict[str, str] = {}
        for info in infos:
            chunks = []
            actual = 0
            try:
                with zf.open(info) as stream:
                    while True:
                        chunk = stream.read(262144)
                        if not chunk:
                            break
                        actual += len(chunk)
                        actual_total += len(chunk)
                        if actual > MAX_UNCOMPRESSED or actual_total > MAX_UNCOMPRESSED:
                            raise ToolError(
                                "This file expands to too much data to "
                                "convert safely.", 413)
                        chunks.append(chunk)
            except ToolError:
                raise
            except Exception:
                raise ToolError(
                    "This Office file is damaged.", 422) from None
            if actual != info.file_size:
                raise ToolError(
                    "This Office file is damaged (internal sizes do not "
                    "match), so the tool refused it.", 422)
            raw = b"".join(chunks)
            stripped = raw.lstrip()[:64].lower()
            looks_xml = stripped.startswith((b"<?xml", b"<"))
            if looks_xml:
                if actual > MAX_XML_PART:
                    raise ToolError(
                        "This file contains an unusually large internal "
                        "part, so the tool refused it for safety.", 413)
                lowered = raw.lower()
                if b"<!doctype" in lowered or b"<!entity" in lowered:
                    raise ToolError(
                        "This file contains unsafe XML and cannot be "
                        "converted.", 422)
            if info.filename == "[Content_Types].xml":
                try:
                    root = ET.fromstring(raw)
                except Exception:
                    raise ToolError(
                        "This Office file is damaged.", 422) from None
                for element in root.iter():
                    part_name = (element.get("PartName") or "").lstrip("/")
                    content_type = element.get("ContentType") or ""
                    if part_name:
                        content_types[part_name] = content_type
                    if "macroenabled" in content_type.lower():
                        raise ToolError(
                            "Macro-enabled Office files are not supported. "
                            "Save a macro-free copy (.docx/.xlsx/.pptx) "
                            "and convert that instead.", 400)
            if info.filename.lower().endswith(".rels"):
                try:
                    root = ET.fromstring(raw)
                except Exception:
                    raise ToolError(
                        "This Office file is damaged.", 422) from None
                for element in root.iter():
                    rel_type = (element.get("Type") or "").lower()
                    target_mode = (element.get("TargetMode") or "").lower()
                    if any(bad in rel_type for bad in (
                            "vbaproject", "oleobject", "altchunk",
                            "activex", "externallink", "connections")):
                        raise ToolError(
                            "This file contains embedded or externally "
                            "linked objects, which are not supported.",
                            400)
                    if target_mode == "external" and "hyperlink" not in rel_type:
                        raise ToolError(
                            "This file links to outside content, which "
                            "cannot be converted safely.", 400)
        # The main part's declared content type must match the kind
        # (a renamed main part cannot smuggle another format past).
        main_part = _MAIN_PARTS[kind]
        main_type = content_types.get(main_part, "").lower()
        expected_fragments = {
            "docx": "wordprocessingml.document",
            "xlsx": "spreadsheetml.sheet",
            "pptx": "presentationml.presentation",
        }
        if main_type and expected_fragments[kind] not in main_type:
            raise ToolError(
                "This Office file's internal types do not match its "
                "contents, so the tool refused it.", 422)
        for part_name, content_type in content_types.items():
            lowered_type = content_type.lower()
            if any(bad in lowered_type for bad in (
                    "vba", "activex", "oleobject", "altchunk")):
                raise ToolError(
                    "This file contains embedded or macro content, "
                    "which is not supported.", 400)
    return kind


# ------------------------------------------------------------------
# Office -> PDF
# ------------------------------------------------------------------


def _docx_paragraph_markup(paragraph) -> str:
    """Runs -> escaped markup with bold/italic/underline. Hyperlink
    runs are included as text (links are not fetched or preserved)."""
    from docx.oxml.ns import qn

    chunks: list[str] = []

    def run_markup(run_el) -> str:
        text = "".join(
            node.text or "" for node in run_el.iter()
            if node.tag in (qn("w:t"), qn("w:tab"), qn("w:br"))
        )
        # iter() loses tab/br text (they have none); rebuild in order.
        pieces = []
        for node in run_el.iter():
            if node.tag == qn("w:t"):
                pieces.append(node.text or "")
            elif node.tag == qn("w:tab"):
                pieces.append("    ")
            elif node.tag == qn("w:br"):
                pieces.append("\n")
        text = "".join(pieces)
        if not text:
            return ""
        rpr = run_el.find(qn("w:rPr"))
        if rpr is not None and rpr.find(qn("w:vanish")) is not None:
            return ""  # hidden text is not converted (review P2)
        bold = italic = underline = False
        if rpr is not None:
            bold = rpr.find(qn("w:b")) is not None
            italic = rpr.find(qn("w:i")) is not None
            underline = rpr.find(qn("w:u")) is not None
        markup = _rich_text(text).replace("\n", "<br/>")
        if underline:
            markup = f"<u>{markup}</u>"
        if italic:
            markup = f"<i>{markup}</i>"
        if bold:
            markup = f"<b>{markup}</b>"
        return markup

    run_count = len(paragraph._p.findall(f".//{qn('w:r')}"))
    if run_count > 5000:
        raise ToolError(
            "This document contains a paragraph with too many pieces "
            "to convert safely. Split the file first.", 413)
    for child in paragraph._p:
        if child.tag == qn("w:r"):
            chunks.append(run_markup(child))
        elif child.tag == qn("w:hyperlink"):
            for run_el in child.findall(qn("w:r")):
                chunks.append(run_markup(run_el))
    return "".join(chunks)


def docx_to_pdf(data: bytes) -> ToolResult:
    preflight_office(data, "docx")
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import Spacer, TableStyle
    from reportlab.platypus import Table as RLTable

    try:
        document = Document(io.BytesIO(data))
    except Exception:
        raise ToolError(
            "This Word file could not be read. It may be damaged or "
            "password-protected.", 422) from None
    styles = _styles()
    state = _RenderState()
    story = []
    usable_w = 595 - 96
    paragraphs = 0
    table_cells = 0

    def add_table(table: Table) -> None:
        nonlocal table_cells
        # gridSpan expansion happens inside python-docx row.cells;
        # bound it from the raw XML first (review P1).
        span_total = 0
        for tc in table._tbl.iter(qn("w:tc")):
            span_el = tc.find(f"./{qn('w:tcPr')}/{qn('w:gridSpan')}")
            span = 1
            if span_el is not None:
                try:
                    span = int(span_el.get(qn("w:val")) or 1)
                except ValueError:
                    span = 1
            span_total += max(span, 1)
            if span_total > MAX_TABLE_CELLS:
                raise ToolError(
                    "This document's tables are too large to convert "
                    "safely. Split the file first.", 413)
        rows = []
        for row in table.rows:
            cells = []
            for cell in row.cells:
                table_cells += 1
                if table_cells > MAX_TABLE_CELLS:
                    raise ToolError(
                        "This document's tables are too large to convert "
                        "safely. Split the file first.", 413)
                text = "\n".join(p.text for p in cell.paragraphs if p.text.strip())
                state.add_text(text)
                style = styles["cellbold"] if not rows else styles["cell"]
                cells.append(RLParagraph(_rich_text(text).replace("\n", "<br/>") or " ", style))
            rows.append(cells)
        if not rows:
            return
        cols = max(len(r) for r in rows)
        for r in rows:
            while len(r) < cols:
                r.append(RLParagraph(" ", styles["cell"]))
        tbl = RLTable(rows, colWidths=[usable_w / cols] * cols, repeatRows=1)
        tbl.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#b9bec9")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef0f4")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(tbl)
        story.append(Spacer(1, 8))

    image_parts = {}
    for rel in document.part.rels.values():
        if "image" in rel.reltype and not rel.is_external:
            image_parts[rel.rId] = rel.target_part.blob

    for child in document.element.body:
        if child.tag == qn("w:p"):
            paragraphs += 1
            if paragraphs > MAX_PARAGRAPHS:
                raise ToolError(
                    "This document has too many paragraphs to convert "
                    "safely. Split it into smaller files.", 413)
            paragraph = Paragraph(child, document)
            # Images anchored in this paragraph.
            for blip in child.iter(qn("a:blip")):
                rid = blip.get(qn("r:embed"))
                if rid and rid in image_parts:
                    flow = _image_flowable(image_parts[rid], state, usable_w, 500)
                    if flow is not None:
                        story.append(flow)
                        story.append(Spacer(1, 6))
            markup = _docx_paragraph_markup(paragraph)
            plain = paragraph.text
            state.add_text(plain)
            if not markup.strip():
                continue
            style_name = (paragraph.style.name or "") if paragraph.style else ""
            if style_name.startswith("Heading 1") or style_name == "Title":
                story.append(RLParagraph(markup, styles["h1"]))
            elif style_name.startswith("Heading 2"):
                story.append(RLParagraph(markup, styles["h2"]))
            elif style_name.startswith("Heading"):
                story.append(RLParagraph(markup, styles["h3"]))
            elif "List" in style_name or child.find(
                    f".//{qn('w:numPr')}") is not None:
                bullet = "-" if "Bullet" in style_name else "–"
                story.append(RLParagraph(markup, styles["body"], bulletText=bullet))
            else:
                story.append(RLParagraph(markup, styles["body"]))
        elif child.tag == qn("w:tbl"):
            add_table(Table(child, document))
    if not story:
        raise ToolError(
            "This Word file has no readable text, tables, or images to "
            "convert.", 422)
    pdf, pages = _build_pdf(story, title="Word document")
    note = ("Converted with basic fidelity: headings, paragraphs, lists, "
            "tables, and images are kept; exact layout, fonts, headers/"
            "footers, text boxes, comments, and design are not. Hidden "
            "text is left out.")
    if state.notes:
        note += " Note: " + "; ".join(sorted(set(state.notes))) + "."
    return ToolResult(pdf, pages, note)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dtime):
        return value.strftime("%H:%M:%S")
    if isinstance(value, float):
        return str(int(value)) if value == int(value) and abs(value) < 1e15 else repr(value)
    return str(value)


def xlsx_to_pdf(data: bytes) -> ToolResult:
    preflight_office(data, "xlsx")
    from openpyxl import load_workbook
    from reportlab.lib import colors
    from reportlab.platypus import PageBreak, Spacer, TableStyle
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import Table as RLTable

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ToolError(
            "This Excel file could not be read. It may be damaged or "
            "password-protected.", 422) from None
    styles = _styles()
    state = _RenderState()
    story = []
    usable_w = 842 - 96  # landscape A4
    truncated: list[str] = []
    total_cells = 0
    try:
        visible = [n for n in workbook.sheetnames
                   if workbook[n].sheet_state == "visible"]
        if len(visible) < len(workbook.sheetnames):
            truncated.append("hidden sheets are left out")
        sheet_names = visible[:MAX_SHEETS]
        if len(visible) > MAX_SHEETS:
            truncated.append(f"only the first {MAX_SHEETS} sheets are included")
        rectangle_cells = 0
        for sheet_index, name in enumerate(sheet_names):
            sheet = workbook[name]
            # Stream actual rows with explicit bounds: the sheet
            # <dimension> element can lie (review P2), so max_row /
            # max_column are never trusted.
            rows: list[list[str]] = []
            widths: list[int] = [4] * MAX_COLS_PER_SHEET
            saw_extra_row = False
            saw_extra_col = False
            for row in sheet.iter_rows(
                    min_row=1, max_row=MAX_ROWS_PER_SHEET + 1,
                    max_col=MAX_COLS_PER_SHEET + 1, values_only=True):
                texts_all = [_cell_text(v) for v in row]
                if len(rows) >= MAX_ROWS_PER_SHEET:
                    if any(texts_all):
                        saw_extra_row = True
                    break
                if len(texts_all) > MAX_COLS_PER_SHEET and any(
                        texts_all[MAX_COLS_PER_SHEET:]):
                    saw_extra_col = True
                row = tuple(row[:MAX_COLS_PER_SHEET])
                texts = [_cell_text(v) for v in row]
                total_cells += sum(1 for t in texts if t)
                if total_cells > MAX_CELLS:
                    raise ToolError(
                        "This spreadsheet has too many filled cells to "
                        "convert safely. Split it into smaller files.", 413)
                for i, text in enumerate(texts):
                    state.add_text(text)
                    widths[i] = max(widths[i], min(len(text), 40))
                rows.append(texts)
            if saw_extra_row:
                truncated.append(
                    f"sheet stops at row {MAX_ROWS_PER_SHEET}")
            if saw_extra_col:
                truncated.append(
                    f"sheet stops at column {MAX_COLS_PER_SHEET}")
            while rows and not any(rows[-1]):
                rows.pop()
            # Trim trailing empty columns so sparse sheets do not
            # explode into empty Paragraphs (review P1).
            last_col = 0
            for texts in rows:
                for i, text in enumerate(texts):
                    if text:
                        last_col = max(last_col, i + 1)
            rows = [texts[:last_col] for texts in rows]
            rectangle_cells += len(rows) * max(last_col, 1)
            if rectangle_cells > MAX_RECTANGLE_CELLS:
                raise ToolError(
                    "This spreadsheet is too large to convert safely. "
                    "Split it into smaller files.", 413)
            if sheet_index:
                story.append(PageBreak())
            story.append(RLParagraph(_rich_text(str(name)), styles["h2"]))
            if not rows:
                story.append(RLParagraph("(This sheet is empty.)", styles["body"]))
                continue
            cols = max(len(r) for r in rows)
            total_w = sum(widths[:cols]) or 1
            col_widths = [max(28.0, usable_w * w / total_w) for w in widths[:cols]]
            scale = usable_w / sum(col_widths)
            col_widths = [w * scale for w in col_widths]
            table_rows = []
            for r_index, texts in enumerate(rows):
                style = styles["cellbold"] if r_index == 0 else styles["cell"]
                table_rows.append([
                    RLParagraph(_rich_text(t).replace("\n", "<br/>") or " ", style)
                    for t in texts + [""] * (cols - len(texts))
                ])
            tbl = RLTable(table_rows, colWidths=col_widths, repeatRows=1)
            tbl.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#b9bec9")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef0f4")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]))
            story.append(tbl)
            story.append(Spacer(1, 8))
    finally:
        workbook.close()
    if not story:
        raise ToolError("This Excel file has no sheets to convert.", 422)
    pdf, pages = _build_pdf(story, title="Excel workbook", landscape=True)
    note = ("Converted with basic fidelity: each sheet becomes a table; "
            "formulas show their last calculated values (they are not "
            "recalculated), and exact layout, colours, and charts are not kept.")
    if truncated:
        note += " Truncated honestly: " + "; ".join(truncated) + "."
    return ToolResult(pdf, pages, note)


def pptx_to_pdf(data: bytes) -> ToolResult:
    preflight_office(data, "pptx")
    from pptx import Presentation
    from reportlab.lib import colors
    from reportlab.platypus import PageBreak, Spacer, TableStyle
    from reportlab.platypus import Paragraph as RLParagraph
    from reportlab.platypus import Table as RLTable

    try:
        presentation = Presentation(io.BytesIO(data))
    except Exception:
        raise ToolError(
            "This PowerPoint file could not be read. It may be damaged "
            "or password-protected.", 422) from None
    slides = list(presentation.slides)
    if not slides:
        raise ToolError("This PowerPoint file has no slides to convert.", 422)
    if len(slides) > MAX_SLIDES:
        raise ToolError(
            f"This presentation has {len(slides)} slides — over the "
            f"{MAX_SLIDES}-slide converter limit. Split it first.", 413)
    styles = _styles()
    state = _RenderState()
    story = []
    usable_w = 842 - 96
    shape_total = 0
    hidden_slides = 0
    for index, slide in enumerate(slides, start=1):
        if slide.element.get("show") == "0":
            hidden_slides += 1
            continue
        shape_total += len(slide.shapes)
        if shape_total > MAX_SHAPES:
            raise ToolError(
                "This presentation has too many shapes to convert "
                "safely. Split it into smaller files.", 413)
        if story:
            story.append(PageBreak())
        title_text = ""
        try:
            if slide.shapes.title is not None:
                title_text = slide.shapes.title.text.strip()
        except Exception:
            title_text = ""
        title_shape = None
        if not title_text:
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                    candidate = shape.text_frame.text.strip()
                    if candidate and "\n" not in candidate and len(candidate) <= 120:
                        title_text = candidate
                        title_shape = shape
                    break
        heading = title_text or f"Slide {index}"
        state.add_text(heading)
        story.append(RLParagraph(_rich_text(heading), styles["h1"]))
        for shape in slide.shapes:
            if shape == slide.shapes.title or shape == title_shape:
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                if len(shape.table.rows) * len(shape.table.columns) > MAX_TABLE_CELLS:
                    raise ToolError(
                        "A table in this presentation is too large to "
                        "convert safely.", 413)
                rows = []
                for row in shape.table.rows:
                    cells = []
                    for cell in row.cells:
                        text = cell.text.strip()
                        state.add_text(text)
                        cells.append(RLParagraph(
                            _rich_text(text).replace("\n", "<br/>") or " ",
                            styles["cell"]))
                    rows.append(cells)
                if rows:
                    cols = max(len(r) for r in rows)
                    tbl = RLTable(rows, colWidths=[usable_w / cols] * cols)
                    tbl.setStyle(TableStyle([
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#b9bec9")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 5),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]))
                    story.append(tbl)
                    story.append(Spacer(1, 8))
                continue
            if getattr(shape, "shape_type", None) is not None and hasattr(shape, "image"):
                try:
                    blob = shape.image.blob
                except Exception:
                    blob = None
                if blob:
                    flow = _image_flowable(blob, state, usable_w, 420)
                    if flow is not None:
                        story.append(flow)
                        story.append(Spacer(1, 6))
                    continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs).strip()
                    if not text:
                        continue
                    state.add_text(text)
                    level = min(paragraph.level or 0, 4)
                    markup = _rich_text(text)
                    if level == 0:
                        story.append(RLParagraph(markup, styles["body"], bulletText="-"))
                    else:
                        story.append(RLParagraph(
                            "&nbsp;" * (level * 4) + markup, styles["body"],
                            bulletText="–"))
        story.append(RLParagraph(f"Slide {index} of {len(slides)}", styles["small"]))
    pdf, pages = _build_pdf(story, title="PowerPoint presentation", landscape=True)
    note = ("Converted with basic fidelity: one page per slide with its "
            "title, text, tables, and images; slide design, animations, "
            "speaker notes, grouped shapes, and exact positions are not "
            "kept. Hidden slides are left out"
            + (f" ({hidden_slides} skipped)." if hidden_slides else "."))
    if state.notes:
        note += " Note: " + "; ".join(sorted(set(state.notes))) + "."
    return ToolResult(pdf, pages, note)


def office_to_pdf(data: bytes) -> ToolResult:
    kind = preflight_office(data, None)
    if kind == "docx":
        return docx_to_pdf(data)
    if kind == "xlsx":
        return xlsx_to_pdf(data)
    return pptx_to_pdf(data)


# ------------------------------------------------------------------
# PDF -> Office
# ------------------------------------------------------------------


def _pdf_pages_text(data: bytes, password: str = "") -> list[list[tuple[str, float]]]:
    """Per page [(line, font_size)] from the text layer."""
    if len(data) > MAX_OFFICE_BYTES:
        raise ToolError("This file is larger than the 25 MB server-tool limit.", 413)
    if b"%PDF-" not in data[:1024]:
        raise ToolError("This file does not look like a PDF (no PDF header found).", 400)
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            if not password or reader.decrypt(password) == 0:
                raise ToolError(
                    "This PDF is password-protected. Type its password so "
                    "the tool can open it — only the password you type is "
                    "tried.", 400)
        if len(reader.pages) == 0:
            raise ToolError("This PDF has no pages, so there is nothing to convert.", 422)
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ToolError(
                f"This PDF has {len(reader.pages)} pages — over the "
                f"{MAX_PDF_PAGES}-page converter limit. Split it first.", 413)
        pages: list[list[tuple[str, float]]] = []
        total_chars = 0
        for page in reader.pages:
            collected: list[tuple[float, float, float, str]] = []  # y, x, size, text
            fragment_chars = [0]

            def visitor(text, cm, tm, _font, font_size,
                        _collected=collected, _chars=fragment_chars):
                if text and text.strip():
                    _chars[0] += len(text)
                    if len(_collected) > 200_000 or _chars[0] > MAX_CHARS:
                        raise ToolError(
                            "This PDF contains more text than the "
                            "converter handles at once. Split it into "
                            "smaller PDFs first.", 413)
                    # User-space position is text matrix x CTM.
                    x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                    y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                    size = float(font_size or 0) * max(abs(cm[3]), 0.01)
                    _collected.append((round(y, 1), x, size, text))

            try:
                page.extract_text(visitor_text=visitor)
            except ToolError:
                raise
            except Exception:
                collected = []
            if collected:
                # Bucketed row grouping (review P1: no quadratic
                # scan over every existing row per fragment).
                rows: dict[float, list[tuple[float, float, str]]] = {}
                for y, x, size, text in collected:
                    bucket = round(y / 4.0) * 4.0
                    key = None
                    for candidate in (bucket - 4.0, bucket, bucket + 4.0):
                        if candidate in rows and abs(candidate - y) <= max(
                                2.0, size * 0.4):
                            key = candidate
                            break
                    if key is None:
                        key = bucket
                        rows.setdefault(key, [])
                    rows[key].append((x, size, text))
                lines = []
                for y in sorted(rows, reverse=True):
                    parts = sorted(rows[y])
                    text = ""
                    prev_end = None
                    for x, size, part in parts:
                        if text and not text.endswith((" ", "\t")) \
                                and not part.startswith((" ", "\t")):
                            gap = x - prev_end if prev_end is not None else 0
                            # Wide gap = table column boundary.
                            text += "  " if gap > max(12.0, size * 1.6) else " "
                        text += part
                        prev_end = x + len(part) * max(size, 8) * 0.5
                    text = re.sub(r"\n+", " ", text).strip()
                    if text:
                        lines.append((text, max(p[1] for p in parts)))
            else:
                raw = page.extract_text() or ""
                lines = [(line.strip(), 0.0) for line in raw.splitlines()
                         if line.strip()]
            total_chars += sum(len(t) for t, _ in lines)
            if total_chars > MAX_CHARS:
                raise ToolError(
                    "This PDF contains more text than the converter "
                    "handles at once. Split it into smaller PDFs first.", 413)
            pages.append(lines)
        return pages
    except ToolError:
        raise
    except Exception:
        raise ToolError(
            "This PDF could not be read. It may be damaged — try the "
            "Repair PDF tool first.", 422) from None


def _require_text(pages: list[list[tuple[str, float]]], ocr_tool: str) -> None:
    if not any(lines for lines in pages):
        raise ToolError(
            "This PDF has no text layer — it is probably scanned images. "
            f"Use the {ocr_tool} tool instead: it reads the pages with "
            "OCR in your browser first.", 422)


def _split_columns(line: str) -> list[str]:
    parts = re.split(r"\t+|\s{2,}|\s*\|\s*", line.strip())
    return [p.strip() for p in parts if p.strip()]


def _is_heading(text: str, size: float, median_size: float) -> int:
    if len(text) > 120 or text.endswith((".", ",", ";", ":")):
        return 0
    if median_size and size >= median_size * 1.5:
        return 1
    if median_size and size >= median_size * 1.25:
        return 2
    if text.isupper() and 3 <= len(text) <= 80:
        return 2
    return 0


def _median_size(pages) -> float:
    sizes = sorted(s for lines in pages for _t, s in lines if s > 0)
    return sizes[len(sizes) // 2] if sizes else 0.0


def pdf_to_docx(data: bytes, password: str = "",
                ocr_pages: list[list[str]] | None = None) -> ToolResult:
    if ocr_pages is not None:
        pages = [[(line, 0.0) for line in page if line.strip()]
                 for page in ocr_pages]
        if not any(pages):
            raise ToolError(
                "OCR found no readable text in those pages. Try a "
                "sharper scan or the other language.", 422)
    else:
        pages = _pdf_pages_text(data, password)
        _require_text(pages, "PDF to Word (OCR)")
    from docx import Document

    document = Document()
    median = _median_size(pages)
    table_cells_total = 0
    for page_index, lines in enumerate(pages):
        if page_index:
            document.add_page_break()
        i = 0
        while i < len(lines):
            text, size = lines[i]
            cols = _split_columns(text)
            if 2 <= len(cols) <= MAX_TABLE_COLS:
                table_rows = [cols]
                j = i + 1
                while j < len(lines):
                    next_cols = _split_columns(lines[j][0])
                    if len(next_cols) != len(cols):
                        break
                    table_rows.append(next_cols)
                    j += 1
                    if len(table_rows) * len(cols) > MAX_TABLE_CELLS:
                        break
                if len(table_rows) >= 2:
                    table_cells_total += len(table_rows) * len(cols)
                    if table_cells_total > MAX_TABLE_CELLS:
                        raise ToolError(
                            "This document's tables are too large to "
                            "convert safely. Split the PDF first.", 413)
                    table = document.add_table(rows=len(table_rows), cols=len(cols))
                    table.style = "Table Grid"
                    for r, row in enumerate(table_rows):
                        for c, value in enumerate(row):
                            cell = table.cell(r, c)
                            cell.text = value
                            if r == 0:
                                for run in cell.paragraphs[0].runs:
                                    run.bold = True
                    i = j
                    continue
            heading = _is_heading(text, size, median)
            if heading:
                document.add_heading(text, level=heading)
            elif re.match(r"^[•\-*]\s+", text):
                document.add_paragraph(
                    re.sub(r"^[•\-*]\s+", "", text), style="List Bullet")
            else:
                # Join wrapped lines into one paragraph.
                paragraph = [text]
                j = i + 1
                while j < len(lines):
                    nxt, nxt_size = lines[j]
                    if (_is_heading(nxt, nxt_size, median)
                            or re.match(r"^[•\-*]\s+", nxt)
                            or len(_split_columns(nxt)) >= 2
                            or paragraph[-1].endswith((".", "!", "?", ":", ";"))):
                        break
                    paragraph.append(nxt)
                    j += 1
                document.add_paragraph(" ".join(paragraph))
                i = j
                continue
            i += 1
    out = io.BytesIO()
    document.save(out)
    source = "OCR text" if ocr_pages is not None else "the PDF text layer"
    return ToolResult(
        out.getvalue(), len(pages),
        f"Converted from {source} with basic fidelity: headings, "
        "paragraphs, lists, and simple tables are rebuilt; exact layout, "
        "fonts, columns, and images are not kept. Check tables and "
        "reading order before relying on it.")


def _safe_cell_value(text: str) -> str:
    """Spreadsheet formula-injection guard: a cell starting with
    = + - @ (after whitespace) must stay text, never a formula."""
    stripped = text.lstrip(" \t\r\n")
    if stripped[:1] in ("=", "+", "-", "@", "|", "%"):
        return "'" + text
    return text


def pdf_to_xlsx(data: bytes, password: str = "",
                ocr_pages: list[list[str]] | None = None) -> ToolResult:
    if ocr_pages is not None:
        pages = [[(line, 0.0) for line in page if line.strip()]
                 for page in ocr_pages]
        if not any(pages):
            raise ToolError(
                "OCR found no readable text in those pages. Try a "
                "sharper scan or the other language.", 422)
    else:
        pages = _pdf_pages_text(data, password)
        _require_text(pages, "PDF to Excel (OCR)")
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    workbook.remove(workbook.active)
    table_pages = 0
    truncated = False
    for index, lines in enumerate(pages, start=1):
        sheet = workbook.create_sheet(f"Page {index}"[:31])
        rows = [_split_columns(text) or [text] for text, _ in lines]
        multi = [r for r in rows if len(r) >= 2]
        if len(multi) >= 2:
            table_pages += 1
        widths: dict[int, int] = {}
        if len(rows) > MAX_ROWS_PER_SHEET or any(
                len(r) > MAX_COLS_PER_SHEET for r in rows):
            truncated = True
        for r, row in enumerate(rows[:MAX_ROWS_PER_SHEET], start=1):
            for c, value in enumerate(row[:MAX_COLS_PER_SHEET], start=1):
                cell = sheet.cell(row=r, column=c, value=_safe_cell_value(value))
                cell.data_type = "s"
                if r == 1 and len(multi) >= 2:
                    cell.font = Font(bold=True)
                widths[c] = max(widths.get(c, 10), min(len(value) + 2, 50))
        for c, width in widths.items():
            from openpyxl.utils import get_column_letter
            sheet.column_dimensions[get_column_letter(c)].width = width
        if rows:
            sheet.freeze_panes = "A2"
    if not workbook.sheetnames:
        workbook.create_sheet("Page 1")
    out = io.BytesIO()
    workbook.save(out)
    source = "OCR text" if ocr_pages is not None else "the PDF text layer"
    return ToolResult(
        out.getvalue(), len(pages),
        f"Converted from {source} with basic fidelity: one sheet per "
        f"page, table-like rows split into columns on {table_pages} "
        "page(s); other pages keep one line per row. Numbers stay text, "
        "and exact layout is not kept."
        + (" Rows/columns past the converter caps were trimmed."
           if truncated else ""))


def pdf_to_pptx(data: bytes, password: str = "") -> ToolResult:
    pages = _pdf_pages_text(data, password)
    _require_text(pages, "OCR PDF")
    if len(pages) > MAX_SLIDES:
        raise ToolError(
            f"This PDF has {len(pages)} pages — over the {MAX_SLIDES}-slide "
            "converter limit. Split it first.", 413)
    from pptx import Presentation
    from pptx.util import Inches, Pt

    presentation = Presentation()
    blank = presentation.slide_layouts[6]
    median = _median_size(pages)
    for index, lines in enumerate(pages, start=1):
        slide = presentation.slides.add_slide(blank)
        texts = [t for t, _ in lines]
        if texts and (len(texts[0]) <= 100
                      and (_is_heading(texts[0], lines[0][1], median)
                           or len(texts) > 1)):
            title, body = texts[0], texts[1:]
        else:
            title, body = f"Page {index}", texts
        title_box = slide.shapes.add_textbox(
            Inches(0.6), Inches(0.4), Inches(8.8), Inches(0.9))
        title_frame = title_box.text_frame
        title_frame.word_wrap = True
        title_para = title_frame.paragraphs[0]
        run = title_para.add_run()
        run.text = title
        run.font.size = Pt(28)
        run.font.bold = True
        body_box = slide.shapes.add_textbox(
            Inches(0.6), Inches(1.5), Inches(8.8), Inches(5.6))
        body_frame = body_box.text_frame
        body_frame.word_wrap = True
        for line_index, text in enumerate(body[:60]):
            paragraph = (body_frame.paragraphs[0] if line_index == 0
                         else body_frame.add_paragraph())
            run = paragraph.add_run()
            run.text = re.sub(r"^[•\-*]\s+", "", text)
            run.font.size = Pt(16)
            paragraph.space_after = Pt(6)
        if len(body) > 60:
            paragraph = body_frame.add_paragraph()
            run = paragraph.add_run()
            run.text = f"…and {len(body) - 60} more lines on this page (see the PDF)."
            run.font.size = Pt(12)
            run.font.italic = True
    out = io.BytesIO()
    presentation.save(out)
    return ToolResult(
        out.getvalue(), len(pages),
        "Converted with basic fidelity: one slide per page with a title "
        "and text bullets; exact layout, design, and images are not kept.")


# ------------------------------------------------------------------
# HTML -> PDF (paste/upload; sanitised, nothing fetched or executed)
# ------------------------------------------------------------------

MAX_HTML_BYTES = 2 * 1024 * 1024


def html_to_pdf(html: str) -> ToolResult:
    if not html or not html.strip():
        raise ToolError("Paste some HTML, or choose an .html file, first.", 400)
    if len(html.encode("utf-8", "replace")) > MAX_HTML_BYTES:
        raise ToolError("That HTML is larger than the 2 MB limit.", 413)
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor._flush()
    except Exception:
        raise ToolError("That HTML could not be understood.", 422) from None
    if not extractor.blocks:
        raise ToolError(
            "That HTML had no readable text (scripts and styles are "
            "ignored, and nothing is fetched from the web).", 422)
    from reportlab.platypus import Paragraph as RLParagraph

    styles = _styles()
    state = _RenderState()
    story = []
    if extractor.title.strip():
        story.append(RLParagraph(_rich_text(extractor.title.strip()[:200]),
                                 styles["h1"]))
    if len(extractor.blocks) > MAX_HTML_BLOCKS:
        raise ToolError(
            "That HTML has too many separate blocks to convert safely. "
            "Convert a smaller part at a time.", 413)
    size_style = {20: "h1", 16: "h2", 13: "h3"}
    long_block = any(len(text) >= 4000 for _size, text in extractor.blocks)
    for size, text in extractor.blocks:
        state.add_text(text)
        story.append(RLParagraph(_rich_text(text),
                                 styles[size_style.get(size, "body")]))
    pdf, pages = _build_pdf(story, title=extractor.title.strip()[:200] or "HTML document")
    return ToolResult(
        pdf, pages,
        "Converted with basic fidelity: headings, paragraphs, and lists "
        "become a clean text-layout PDF. Scripts never run, styles and "
        "images are not included, and nothing was fetched from the web."
        + (" Very long paragraphs were trimmed." if long_block else ""))
