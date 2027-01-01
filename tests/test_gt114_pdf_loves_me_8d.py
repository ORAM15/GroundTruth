"""Issue #114 PDF Loves Me slice 8d: Office conversions & OCR.

Pins: every conversion carries a planted string into its output,
basic-fidelity labelling, zip-bomb/macro/XML/external-link guards,
spreadsheet formula-injection guard, scanned-PDF plain-words
pointing at OCR, OCR-text endpoints, HTML sanitisation, UI grid
(36 tools) + upload labels, CSP wasm allowance scoped to the OCR
page/assets only, vendored Tesseract hashes, no content logging.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import zipfile
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfReader

from groundtruth.api import pdf_office as office
from groundtruth.api.app import app
from groundtruth.api.pdf_tools_server import ToolError

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def make_docx() -> bytes:
    doc = Document()
    doc.add_heading("Zorath Report amber-7421", level=1)
    para = doc.add_paragraph()
    run = para.add_run("Bold keeper ")
    run.bold = True
    para.add_run("Tomas Vale, हिन्दी note")
    doc.add_paragraph("First bullet point", style="List Bullet")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Code"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "beacon"
    table.cell(1, 1).text = "violet-3310"
    img = Image.new("RGB", (120, 80), (30, 90, 160))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    doc.add_picture(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def make_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Keepers"
    ws.append(["Name", "Code"])
    ws.append(["keeper", "scarlet-5520"])
    ws2 = wb.create_sheet("Second")
    ws2.append(["lamp", "cobalt-9917"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def make_pptx() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(8), Inches(0.8))
    box.text_frame.text = "Harbour Lights indigo-7788"
    body = slide.shapes.add_textbox(Inches(0.5), Inches(1.4), Inches(8), Inches(2))
    body.text_frame.text = "The lamp code is cobalt-9917"
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def pdf_text(data: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)


def text_pdf() -> bytes:
    return office.docx_to_pdf(make_docx()).data


def scanned_pdf() -> bytes:
    img = Image.new("RGB", (800, 300), "white")
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)
    return buf.getvalue()


# --- Office -> PDF ----------------------------------------------------


def test_word_to_pdf_planted_strings_and_fidelity_note():
    result = office.docx_to_pdf(make_docx())
    text = pdf_text(result.data)
    assert "amber-7421" in text
    assert "Tomas Vale" in text
    assert "हिन्दी" in text
    assert "violet-3310" in text
    assert "basic fidelity" in result.note
    assert result.pages >= 1


def test_excel_to_pdf_sheets_and_planted_strings():
    result = office.xlsx_to_pdf(make_xlsx())
    text = pdf_text(result.data)
    assert "Keepers" in text and "scarlet-5520" in text
    assert "cobalt-9917" in text
    assert "basic fidelity" in result.note
    assert "not recalculated" in result.note


def test_powerpoint_to_pdf_title_and_text():
    result = office.pptx_to_pdf(make_pptx())
    text = pdf_text(result.data)
    assert "indigo-7788" in text
    assert "cobalt-9917" in text
    assert "Slide 1 of 1" in text
    assert "basic fidelity" in result.note


def test_office_to_pdf_sniffs_kind_and_mismatch_is_plain():
    assert "scarlet-5520" in pdf_text(office.office_to_pdf(make_xlsx()).data)
    with pytest.raises(ToolError, match="not a Word file"):
        office.docx_to_pdf(make_xlsx())
    with pytest.raises(ToolError, match="does not look like"):
        office.office_to_pdf(b"not a zip at all")


def test_excel_truncation_is_honest():
    wb = Workbook()
    ws = wb.active
    ws.append(["h"])
    for i in range(office.MAX_ROWS_PER_SHEET + 5):
        ws.append([f"row-{i}"])
    out = io.BytesIO()
    wb.save(out)
    result = office.xlsx_to_pdf(out.getvalue())
    assert "Truncated honestly" in result.note
    assert f"row-{office.MAX_ROWS_PER_SHEET + 4}" not in pdf_text(result.data)


# --- PDF -> Office ----------------------------------------------------


def test_pdf_to_word_planted_strings_heading_table():
    result = office.pdf_to_docx(text_pdf())
    doc = Document(io.BytesIO(result.data))
    texts = [p.text for p in doc.paragraphs]
    assert any("amber-7421" in t for t in texts)
    assert any(p.style.name.startswith("Heading") for p in doc.paragraphs)
    cells = [c.text for t in doc.tables for row in t.rows for c in row.cells]
    assert "violet-3310" in cells
    assert "basic fidelity" in result.note


def test_pdf_to_excel_sheets_and_formula_guard():
    result = office.pdf_to_xlsx(text_pdf())
    wb = load_workbook(io.BytesIO(result.data))
    assert wb.sheetnames == ["Page 1"]
    values = [c.value for row in wb.active.iter_rows() for c in row if c.value]
    assert any("amber-7421" in str(v) for v in values)
    # Formula injection: OCR/PDF lines starting with = + - @ stay text.
    evil = office.pdf_to_xlsx(
        b"", ocr_pages=[["=cmd|' /C calc'!A0", "+2+2", "-2+2", "@SUM(A1:A2)",
                         "normal line"]])
    wb2 = load_workbook(io.BytesIO(evil.data))
    for row in wb2.active.iter_rows():
        for cell in row:
            if cell.value:
                assert cell.data_type != "f", cell.value
    assert "'=cmd" in str(wb2.active["A1"].value)


def test_pdf_to_powerpoint_one_slide_per_page():
    result = office.pdf_to_pptx(text_pdf())
    prs = Presentation(io.BytesIO(result.data))
    assert len(prs.slides) == 1
    texts = [shape.text_frame.text for shape in prs.slides[0].shapes
             if shape.has_text_frame]
    assert any("amber-7421" in t for t in texts)
    assert "basic fidelity" in result.note


def test_scanned_pdf_points_at_ocr_plainly():
    with pytest.raises(ToolError, match=r"PDF to Word \(OCR\)"):
        office.pdf_to_docx(scanned_pdf())
    with pytest.raises(ToolError, match=r"PDF to Excel \(OCR\)"):
        office.pdf_to_xlsx(scanned_pdf())


def test_ocr_pages_route_into_word_and_excel():
    pages = [["Scanned heading orchid-4815", "keeper Tomas Vale"],
             ["second page line"]]
    doc = Document(io.BytesIO(office.pdf_to_docx(b"", ocr_pages=pages).data))
    assert any("orchid-4815" in p.text for p in doc.paragraphs)
    wb = load_workbook(io.BytesIO(office.pdf_to_xlsx(b"", ocr_pages=pages).data))
    assert wb.sheetnames == ["Page 1", "Page 2"]
    with pytest.raises(ToolError, match="no readable text"):
        office.pdf_to_docx(b"", ocr_pages=[[]])


# --- HTML -------------------------------------------------------------


def test_html_to_pdf_sanitised_no_script_no_fetch():
    result = office.html_to_pdf(
        "<html><head><title>Notes</title><script>alert('x')</script></head>"
        "<body><h1>Harbour html-1234</h1><p>Para text</p>"
        "<img src='https://evil.example/x.png'>"
        "<p onclick='evil()'>Second para</p></body></html>")
    text = pdf_text(result.data)
    assert "html-1234" in text and "Second para" in text
    assert "alert" not in text
    assert "basic fidelity" in result.note
    with pytest.raises(ToolError, match="Paste some HTML"):
        office.html_to_pdf("   ")


# --- Preflight guards ---------------------------------------------------


def _rezip(data: bytes, mutate) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            content = src.read(item.filename)
            replacement = mutate(item.filename, content)
            if replacement is None:
                continue
            dst.writestr(item.filename, replacement)
        extra = mutate("__extra__", b"")
        if extra:
            name, content = extra
            dst.writestr(name, content)
    return out.getvalue()


def test_zip_bomb_ratio_and_entry_count_refused():
    bomb = _rezip(make_docx(), lambda name, content:
                  b"\0" * (6 * 1024 * 1024) if name == "word/document.xml"
                  else content)
    with pytest.raises(ToolError, match="expands to too much"):
        office.docx_to_pdf(bomb)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("word/document.xml", "<x/>")
        for i in range(office.MAX_ZIP_ENTRIES + 1):
            zf.writestr(f"word/media/x{i}.bin", b"x")
    with pytest.raises(ToolError, match="unusually large number"):
        office.docx_to_pdf(out.getvalue())


def test_macro_and_embedded_and_external_link_refused():
    macro = _rezip(make_docx(), lambda name, content:
                   ("word/vbaProject.bin", b"MZ") if name == "__extra__" else content)
    with pytest.raises(ToolError, match="Macro-enabled"):
        office.docx_to_pdf(macro)
    embedded = _rezip(make_docx(), lambda name, content:
                      ("word/embeddings/oleObject1.bin", b"PK")
                      if name == "__extra__" else content)
    with pytest.raises(ToolError, match="embedded objects"):
        office.docx_to_pdf(embedded)
    external = _rezip(make_xlsx(), lambda name, content:
                      ("xl/externalLinks/externalLink1.xml", b"<x/>")
                      if name == "__extra__" else content)
    with pytest.raises(ToolError, match="links to outside data"):
        office.xlsx_to_pdf(external)


def test_xml_entity_and_traversal_refused():
    xxe = _rezip(make_docx(), lambda name, content:
                 b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY xxe SYSTEM '
                 b'"file:///etc/passwd">]><w:document>&xxe;</w:document>'
                 if name == "word/document.xml" else content)
    with pytest.raises(ToolError, match="unsafe XML"):
        office.docx_to_pdf(xxe)
    traversal = _rezip(make_docx(), lambda name, content:
                       ("../../evil.xml", b"<x/>") if name == "__extra__" else content)
    with pytest.raises(ToolError, match="unsafe internal paths"):
        office.docx_to_pdf(traversal)


def test_reportlab_markup_injection_stays_literal():
    doc = Document()
    doc.add_paragraph('<font color="red">literal-9999</font> &entity; <b>not bold</b>')
    out = io.BytesIO()
    doc.save(out)
    text = pdf_text(office.docx_to_pdf(out.getvalue()).data)
    assert "literal-9999" in text
    assert "<font" in text  # shown literally, not interpreted


# --- Endpoints ----------------------------------------------------------


def test_endpoints_convert_and_label(client):
    resp = client.post(
        "/api/v1/pdf-tools/word-to-pdf",
        files={"file": ("report.docx", make_docx(),
                        "application/octet-stream")})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/pdf"
    assert "amber-7421" in pdf_text(resp.content)
    assert "basic fidelity" in resp.headers["x-gt-note"]
    assert resp.headers["cache-control"] == "no-store"

    resp = client.post(
        "/api/v1/pdf-tools/pdf-to-word",
        files={"file": ("scan.pdf", text_pdf(), "application/pdf")},
        data={"password": ""})
    assert resp.status_code == 200, resp.text
    assert ".docx" in resp.headers["content-disposition"]
    doc = Document(io.BytesIO(resp.content))
    assert any("amber-7421" in p.text for p in doc.paragraphs)

    resp = client.post(
        "/api/v1/pdf-tools/ocr-to-excel",
        json={"pages": [["code", "orchid-4815"]], "filename": "scan.pdf"})
    assert resp.status_code == 200, resp.text
    assert "only the extracted text" in resp.headers["x-gt-note"] or \
        "OCR text" in resp.headers["x-gt-note"]

    resp = client.post("/api/v1/pdf-tools/html-to-pdf",
                       json={"html": "<h1>Pasted html-7777</h1><p>body</p>"})
    assert resp.status_code == 200, resp.text
    assert "html-7777" in pdf_text(resp.content)


def test_endpoint_macro_refused_plainly(client):
    macro = _rezip(make_docx(), lambda name, content:
                   ("word/vbaProject.bin", b"MZ") if name == "__extra__" else content)
    resp = client.post(
        "/api/v1/pdf-tools/office-to-pdf",
        files={"file": ("evil.docx", macro, "application/octet-stream")})
    assert resp.status_code == 400
    assert "Macro-enabled" in resp.json()["detail"]


def test_no_content_in_tool_logs(client, caplog):
    with caplog.at_level(logging.INFO):
        client.post(
            "/api/v1/pdf-tools/word-to-pdf",
            files={"file": ("secret-name.docx", make_docx(),
                            "application/octet-stream")})
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "secret-name" not in log_text
    assert "amber-7421" not in log_text
    assert "Tomas" not in log_text


# --- UI / CSP / vendor pins ---------------------------------------------


def test_ui_grid_39_tools_labels_and_ocr_copy(client):
    script = (STATIC / "pdf-loves-me.js").read_text(encoding="utf-8")
    for name in ("Word to PDF", "Excel to PDF", "PowerPoint to PDF",
                 "Office to PDF", "PDF to Word", "PDF to Excel",
                 "PDF to PowerPoint", "OCR PDF", "PDF to Word (OCR)",
                 "PDF to Excel (OCR)", "HTML to PDF"):
        assert name in script, name
    assert script.count('id: "') == 39
    assert script.count("server: true,") == 18
    assert "basic fidelity" in script
    assert "OCR in your browser · extracted text uploads, not stored" in script
    assert "Heavy one-time download" in script
    assert 'corePath: core' in script
    assert 'cacheMethod: "none"' in script
    assert "workerBlobURL: false" in script
    # Every fetch stays inside the SERVER-TOOLS fence.
    begin = script.index("SERVER-TOOLS-BEGIN")
    end = script.index("SERVER-TOOLS-END")
    for index in [i for i in range(len(script)) if script.startswith("fetch(", i)]:
        assert begin < index < end
    page = client.get("/pdf-loves-me").text
    assert "Office conversions are basic fidelity" in page
    assert "The full toolbox, honestly labelled" in page
    assert "More tools are on the way" not in page
    privacy = client.get("/privacy").text
    assert "only the extracted" in privacy
    assert "scanned file itself stays on your device" in privacy


def test_csp_wasm_scoped_to_ocr_page_and_assets(client):
    page_csp = client.get("/pdf-loves-me").headers["content-security-policy"]
    assert "'wasm-unsafe-eval'" in page_csp
    assert "'unsafe-eval'" not in page_csp
    assert "worker-src 'self';" in page_csp
    assert "blob:" not in page_csp
    home_csp = client.get("/").headers["content-security-policy"]
    assert "wasm-unsafe-eval" not in home_csp
    asset = client.get("/static/vendor/tesseract/tesseract.min.js")
    assert asset.status_code == 200
    assert "'wasm-unsafe-eval'" in asset.headers["content-security-policy"]
    other = client.get("/static/pdf-loves-me.js")
    assert "wasm-unsafe-eval" not in other.headers["content-security-policy"]


def test_vendored_tesseract_hashes_and_licences():
    vendor = STATIC / "vendor"
    expected = {
        "tesseract/tesseract.min.js":
            "000c27d9cd0def655f77b36c72a389c0ab13793aa31cb4d7aab56d09c0afbc7e",
        "tesseract/worker.min.js":
            "576b7df7e3393e137e51849357c9adb53fe7ac1bb69bfa06cf3d61520f182c6d",
        "tesseract/tesseract-core-simd-lstm.wasm.js":
            "c58b46a4c796c0b8afccf77591d5b875b6896b45d402bbce8caa6f5362447b38",
        "tesseract/tesseract-core-lstm.wasm.js":
            "eef5f8b2f8e20e150680b20adaec4a60babafee3adbe8a94583c81fee46e8680",
        "tesseract/tesseract-core-relaxedsimd-lstm.wasm.js":
            "861a536cf9ef8e63cb644d57bab39c388f37f7d6b6f60024b741c5f6b39a59b3",
        "fontkit.umd.min.js":
            "d8df561b9fba98e24f2e5130e40948809281bbbc55a20c412359f1a0a5eb35a6",
        "tesseract-lang/eng.traineddata.gz":
            "45b4cb346724ac1774f1c36f42f182b887bcdb28ebe63e6fff90ac41f3fcff91",
        "tesseract-lang/hin.traineddata.gz":
            "f3b6a0d320df38d886178cdd727b90dbf9df3db053adb32bd9cf73f0463cda07",
    }
    for name, digest in expected.items():
        actual = hashlib.sha256((vendor / name).read_bytes()).hexdigest()
        assert actual == digest, name
    assert (vendor / "tesseract" / "LICENSE-tesseract-js.txt").exists()
    assert (vendor / "tesseract" / "LICENSE-tesseract-core.txt").exists()
    assert (vendor / "fonts" / "LICENSE-OFL.txt").exists()
    readme = (vendor / "README.md").read_text(encoding="utf-8")
    assert "Tesseract.js 7.0.0" in readme
    assert "wasm-unsafe-eval" in readme


# --- Reviewer P1/P2 regressions -------------------------------------------

def test_dimension_lie_still_converts_all_rows():
    def lie(name, data):
        if name == "xl/worksheets/sheet1.xml":
            return re.sub(rb'<dimension ref="[^"]*"/>', b'<dimension ref="A1"/>', data)
        return data
    result = office.xlsx_to_pdf(_rezip(make_xlsx(), lie))
    text = pdf_text(result.data)
    assert "scarlet-5520" in text and "cobalt-9917" in text


def test_hidden_sheet_left_out():
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Visible", "amber-7421"])
    hidden = wb.create_sheet("Secret")
    hidden.append(["hidden-code-9999"])
    hidden.sheet_state = "hidden"
    buf = io.BytesIO(); wb.save(buf)
    result = office.xlsx_to_pdf(buf.getvalue())
    assert "amber-7421" in pdf_text(result.data)
    assert "hidden-code-9999" not in pdf_text(result.data)
    assert "hidden sheets are left out" in result.note


def test_macro_content_type_entity_encoded_refused():
    def encode(name, data):
        if name == "[Content_Types].xml":
            return data.replace(b"wordprocessingml.document",
                                b"wordprocessingml.macro&#69;nabledDocument")
        return data
    with pytest.raises(ToolError):
        office.docx_to_pdf(_rezip(make_docx(), encode))


def test_doctype_after_long_padding_refused():
    def pad(name, data):
        if name == "word/document.xml":
            return data.replace(b"?>", b"?><!--" + b"x" * 70000 +
                                b'--><!DOCTYPE w [<!ENTITY x "y">]>', 1)
        return data
    with pytest.raises(ToolError):
        office.docx_to_pdf(_rezip(make_docx(), pad))


def test_spoofed_zip_size_refused():
    # Patch the central directory to declare a tiny uncompressed size
    # while the deflate stream expands far beyond it.
    data = bytearray(make_docx())
    idx = data.rfind(b"PK\x01\x02")
    assert idx > 0
    # Walk central directory entries; shrink every declared size.
    pos = data.find(b"PK\x01\x02")
    while pos != -1:
        data[pos + 24:pos + 28] = (10).to_bytes(4, "little")
        name_len = int.from_bytes(data[pos + 28:pos + 30], "little")
        extra_len = int.from_bytes(data[pos + 30:pos + 32], "little")
        comment_len = int.from_bytes(data[pos + 32:pos + 34], "little")
        pos = data.find(b"PK\x01\x02", pos + 46 + name_len + extra_len + comment_len)
    with pytest.raises(ToolError):
        office.docx_to_pdf(bytes(data))


def test_unicode_download_name_header_safe(client):
    resp = client.post(
        "/api/v1/pdf-tools/word-to-pdf",
        files={"file": ("नमस्ते.docx", make_docx(),
                        "application/octet-stream")},
        headers={"Origin": "http://testserver"})
    assert resp.status_code == 200
    assert "filename*=UTF-8''" in resp.headers["content-disposition"]
    assert ".pdf" in resp.headers["content-disposition"]


def test_ocr_inner_list_capped(client):
    resp = client.post(
        "/api/v1/pdf-tools/ocr-to-word",
        json={"pages": [["line"] * 501]},
        headers={"Origin": "http://testserver"})
    assert resp.status_code == 422
