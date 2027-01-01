"""Issue #112 PDF Loves Me slice 8c: secure & optimize tools.

Pins: protect really encrypts (AES-256, password required, wrong
password refused), unlock only with the supplied password, compress
shrinks an image-heavy synthetic at strong level and reports
honestly, repair recovers a truncated/garbled synthetic, PDF/A-style
is labelled not-certified and strips active content, web-to-PDF
renders a local test page through the test seam while the public
path blocks SSRF targets (loopback/private/link-local/metadata,
non-standard ports, credentials, DNS answers that are private,
redirects into private space), endpoints rate-limit and never log
passwords/filenames/URLs, UI labels uploading tools, and the
no-upload pin stays tool-scoped.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pikepdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from groundtruth.api import pdf_tools_server as tools
from groundtruth.api.app import app

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def image_heavy_pdf() -> bytes:
    img = Image.new("RGB", (1400, 1000))
    px = img.load()
    for y in range(1000):
        for x in range(1400):
            px[x, y] = ((x * 7 + y) % 256, (x + y * 3) % 256, (x * x + y) % 256)
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=150)
    return buf.getvalue()


def text_pdf(pages: int = 10) -> bytes:
    pdf = pikepdf.Pdf.new()
    for i in range(pages):
        page = pdf.add_blank_page(page_size=(612, 792))
        page.Contents = pdf.make_stream(
            f"BT /F1 12 Tf 72 720 Td (Synthetic page {i + 1} {'word ' * 30}) Tj ET".encode()
        )
        page.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pdf.make_indirect(
                    pikepdf.Dictionary(
                        Type=pikepdf.Name.Font,
                        Subtype=pikepdf.Name.Type1,
                        BaseFont=pikepdf.Name.Helvetica,
                    )
                )
            )
        )
    buf = io.BytesIO()
    pdf.save(buf)
    return buf.getvalue()


# --- protect / unlock -------------------------------------------------


def test_protect_requires_password_and_unlock_round_trips():
    data = text_pdf(3)
    protected = tools.protect_pdf(data, password="secret123")
    assert protected.extra["algorithm"] == "AES-256"
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(io.BytesIO(protected.data))
    reader = PdfReader(io.BytesIO(protected.data))
    assert reader.is_encrypted
    assert reader.decrypt("wrong-password") == 0
    with pytest.raises(tools.ToolError, match="did not open"):
        tools.unlock_pdf(protected.data, password="wrong-password")
    unlocked = tools.unlock_pdf(protected.data, password="secret123")
    assert unlocked.pages == 3
    assert not PdfReader(io.BytesIO(unlocked.data)).is_encrypted


def test_protect_permissions_and_short_password_refused():
    with pytest.raises(tools.ToolError, match="at least 4"):
        tools.protect_pdf(text_pdf(1), password="abc")
    protected = tools.protect_pdf(
        text_pdf(1), password="secret123", allow_print=False, allow_copy=False
    )
    pdf = pikepdf.open(io.BytesIO(protected.data), password="secret123")
    assert pdf.allow.print_highres is False
    assert pdf.allow.extract is False
    pdf.close()


def test_unlock_unprotected_and_non_pdf_plain_errors():
    with pytest.raises(tools.ToolError, match="not password-protected"):
        tools.unlock_pdf(text_pdf(1), password="whatever1")
    with pytest.raises(tools.ToolError, match="does not look like a PDF"):
        tools.unlock_pdf(b"not a pdf at all", password="whatever1")


# --- compress ---------------------------------------------------------


def test_compress_strong_shrinks_image_heavy_and_keeps_pages():
    data = image_heavy_pdf()
    result = tools.compress_pdf(data, level="strong")
    assert result.pages == 1
    assert len(result.data) < len(data) * 0.7
    assert result.extra["larger"] == "0"
    assert len(PdfReader(io.BytesIO(result.data)).pages) == 1


def test_compress_light_and_honest_no_saving():
    data = text_pdf(2)
    result = tools.compress_pdf(data, level="light")
    assert result.pages == 2
    assert "before_bytes" in result.extra
    with pytest.raises(tools.ToolError, match="compression level"):
        tools.compress_pdf(data, level="extreme")


# --- repair -----------------------------------------------------------


def test_repair_truncated_and_garbled_xref():
    data = text_pdf(10)
    truncated = data[: int(len(data) * 0.7)]
    result = tools.repair_pdf(truncated)
    assert result.pages >= 5
    assert len(PdfReader(io.BytesIO(result.data)).pages) == result.pages
    garbled = re.sub(rb"startxref\s*\d+", b"startxref\n999999", data)
    result = tools.repair_pdf(garbled)
    assert result.pages == 10


def test_repair_healthy_and_hopeless():
    result = tools.repair_pdf(text_pdf(2))
    assert result.pages == 2
    assert "No structural damage" in result.note
    with pytest.raises(tools.ToolError, match="does not look like a PDF"):
        tools.repair_pdf(b"garbage bytes, no header")


# --- PDF/A-style ------------------------------------------------------


def test_pdfa_style_strips_actions_and_never_claims_certification():
    pdf = pikepdf.open(io.BytesIO(text_pdf(2)))
    pdf.Root.OpenAction = pdf.make_indirect(
        pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS="app.alert(1)")
    )
    buf = io.BytesIO()
    pdf.save(buf)
    result = tools.pdfa_style_pdf(buf.getvalue(), title="Synthetic Title")
    assert "not certified PDF/A" in result.note
    out = pikepdf.open(io.BytesIO(result.data))
    assert "/OpenAction" not in out.Root
    assert not out.is_encrypted
    assert str(out.docinfo["/Title"]) == "Synthetic Title"
    with out.open_metadata() as meta:
        assert not any(k.startswith("pdfaid") for k in meta)
    out.close()


# --- web to PDF / SSRF ------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redirect-private":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1/admin")
            self.end_headers()
            return
        body = (
            b"<html><head><title>Local Synthetic Page</title></head><body>"
            b"<h1>Hello synthetic</h1><p>First paragraph of the local test page.</p>"
            b"<script>alert('x')</script></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture()
def local_page():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def test_web_to_pdf_local_page_via_test_seam(local_page):
    result = tools.web_to_pdf(local_page, _allow_private=True)
    assert result.pages >= 1
    text = PdfReader(io.BytesIO(result.data)).pages[0].extract_text()
    assert "Hello synthetic" in text
    assert "First paragraph" in text
    assert "alert" not in text


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost/admin",
        "https://10.0.0.5/",
        "https://192.168.1.1/",
        "https://172.16.0.9/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "https://example.com:8443/",
        "https://user:pass@example.com/",
        "http://printer.local/",
    ],
)
def test_web_to_pdf_blocks_ssrf_targets(url):
    with pytest.raises(tools.ToolError):
        tools.web_to_pdf(url)


def test_web_to_pdf_blocks_private_dns_answer():
    def resolver(host, port):
        return [(2, 1, 6, "", ("93.184.216.34", port)), (2, 1, 6, "", ("10.1.2.3", port))]

    with pytest.raises(tools.ToolError, match="private network"):
        tools.web_to_pdf("https://rebinding.example/", _resolver=resolver)


def test_web_to_pdf_redirect_into_private_blocked(local_page):
    # Public entry simulated by the seam is not used here: the
    # redirect target itself must be re-validated on the public path.
    with pytest.raises(tools.ToolError):
        tools.fetch_public_page(local_page + "redirect-private")


# --- endpoints --------------------------------------------------------


def test_endpoints_protect_unlock_compress(client):
    data = text_pdf(2)
    resp = client.post(
        "/api/v1/pdf-tools/protect",
        files={"file": ("synthetic.pdf", data, "application/pdf")},
        data={"password": "secret123"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-gt-algorithm"] == "AES-256"
    assert PdfReader(io.BytesIO(resp.content)).is_encrypted

    resp = client.post(
        "/api/v1/pdf-tools/unlock",
        files={"file": ("synthetic.pdf", resp.content, "application/pdf")},
        data={"password": "wrong-password"},
    )
    assert resp.status_code == 400
    assert "does not guess" in resp.json()["detail"] or "did not open" in resp.json()["detail"]

    resp = client.post(
        "/api/v1/pdf-tools/compress",
        files={"file": ("synthetic.pdf", image_heavy_pdf(), "application/pdf")},
        data={"level": "strong"},
    )
    assert resp.status_code == 200
    assert int(resp.headers["x-gt-after-bytes"]) < int(resp.headers["x-gt-before-bytes"])


def test_endpoint_web_ssrf_and_rate_limit(client, monkeypatch):
    resp = client.post(
        "/api/v1/pdf-tools/web-to-pdf", json={"url": "http://127.0.0.1/admin"}
    )
    assert resp.status_code == 400
    assert "private network" in resp.json()["detail"]

    monkeypatch.setenv("GT_PDF_TOOL_RATE_LIMIT", "1")
    # Fresh caller key via forwarded-for so earlier tests do not count.
    headers = {"x-forwarded-for": "203.0.113.99"}
    first = client.post(
        "/api/v1/pdf-tools/web-to-pdf",
        json={"url": "http://127.0.0.1/admin"},
        headers=headers,
    )
    second = client.post(
        "/api/v1/pdf-tools/web-to-pdf",
        json={"url": "http://127.0.0.1/admin"},
        headers=headers,
    )
    assert first.status_code == 400
    assert second.status_code == 429


def test_tool_logs_never_contain_password_filename_or_url(client, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="groundtruth.api.app"):
        client.post(
            "/api/v1/pdf-tools/protect",
            files={"file": ("my-secret-diary.pdf", text_pdf(1), "application/pdf")},
            data={"password": "hunter2-secret"},
        )
        client.post(
            "/api/v1/pdf-tools/web-to-pdf",
            json={"url": "http://127.0.0.1/private-path"},
        )
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "pdf_tool_observability" in logs
    assert "hunter2-secret" not in logs
    assert "my-secret-diary" not in logs
    assert "private-path" not in logs


# --- UI / docs pins ---------------------------------------------------


def test_ui_catalogue_labels_and_honest_copy(client):
    script = (STATIC / "pdf-loves-me.js").read_text(encoding="utf-8")
    for tool in (
        "Protect PDF",
        "Unlock PDF",
        "Compress PDF",
        "Repair PDF",
        "PDF to PDF/A-style",
        "Web to PDF",
    ):
        assert tool in script, tool
    # 6 secure/optimize (8c) + 10 Office/HTML/OCR-text (8d, #114)
        # + 2 AI text-upload tools (8e, #116).
    assert script.count("server: true,") == 18
    assert "Uploads to GroundTruth · in memory, not stored" in script
    assert "Runs in your browser · no upload" in script
    assert "not certified PDF/A" in script
    assert "does not guess" in script
    page = client.get("/pdf-loves-me").text
    assert "mostly no upload" in page
    assert "processed in memory and not stored" in page
    assert "unlock a copy first" in page
    privacy = client.get("/privacy").text
    assert "the rest are labelled as uploading" in privacy
    assert "never filenames, passwords" in privacy


def test_csp_unchanged_for_server_tools(client):
    csp = client.get("/pdf-loves-me").headers["content-security-policy"]
    assert "default-src 'self'" in csp
    # Issue #114 consciously scoped 'wasm-unsafe-eval' to this page
    # (client OCR); the home page policy is unchanged.
    assert "'wasm-unsafe-eval'" in csp
    assert "'unsafe-eval'" not in csp
    home_csp = client.get("/").headers["content-security-policy"]
    assert "wasm-unsafe-eval" not in home_csp


def test_node_8c_unit_tests_pass():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    result = subprocess.run(
        [node, "--test", str(ROOT / "tests" / "js" / "pdf-tools-8c.test.mjs")],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fail 0" in result.stdout


# --- reviewer regression tests (issue #112 security review) -----------


def test_stream_bomb_refused_by_decoded_size(monkeypatch):
    monkeypatch.setattr(tools, "MAX_DECODED_STREAM_BYTES", 1_000_000)
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page()
    page.Contents = pdf.make_stream(b"\x00" * 5_000_000)  # flate: tiny on disk
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True)
    assert len(buf.getvalue()) < 100_000
    with pytest.raises(tools.ToolError, match="expands to an unusually large"):
        tools.compress_pdf(buf.getvalue(), level="light")


def test_chunked_oversized_body_rejected_before_parsing(client):
    def gen():
        yield b"--x\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.pdf\"\r\n\r\n"
        chunk = b"%PDF-" + b"A" * (1024 * 1024)
        for _ in range(30):
            yield chunk
        yield b"\r\n--x--\r\n"

    resp = client.post(
        "/api/v1/pdf-tools/protect",
        content=gen(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    assert resp.status_code == 413


def test_xff_first_hop_rotation_does_not_mint_buckets(client, monkeypatch):
    monkeypatch.setenv("GT_PDF_TOOL_RATE_LIMIT", "1")
    # Same last hop (proxy-appended), rotating first hop: one bucket.
    first = client.post(
        "/api/v1/pdf-tools/web-to-pdf",
        json={"url": "http://127.0.0.1/admin"},
        headers={"x-forwarded-for": "1.1.1.1, 198.51.100.7"},
    )
    second = client.post(
        "/api/v1/pdf-tools/web-to-pdf",
        json={"url": "http://127.0.0.1/admin"},
        headers={"x-forwarded-for": "2.2.2.2, 198.51.100.7"},
    )
    assert first.status_code == 400
    assert second.status_code == 429


def test_cross_site_origin_rejected(client):
    resp = client.post(
        "/api/v1/pdf-tools/web-to-pdf",
        json={"url": "https://example.com/"},
        headers={"origin": "https://evil.example"},
    )
    assert resp.status_code == 403


def test_web_slow_drip_hits_deadline():
    class Drip(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            import time as _time

            for _ in range(50):
                try:
                    self.wfile.write(b"<p>drip</p>")
                    self.wfile.flush()
                except Exception:
                    return
                _time.sleep(0.4)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(tools.ToolError, match="too long"):
            tools.fetch_public_page(
                f"http://127.0.0.1:{server.server_port}/",
                _allow_private=True,
                _deadline_seconds=1.5,
            )
    finally:
        server.shutdown()


def test_redirect_target_revalidated(monkeypatch):
    calls = []

    def fake_fetch(scheme, host, port, path, ips, deadline):
        calls.append(host)
        return 302, {"location": "http://127.0.0.1/admin"}, b""

    monkeypatch.setattr(tools, "_fetch_once", fake_fetch)
    real_resolve = tools._resolve_public_ips
    monkeypatch.setattr(
        tools,
        "_resolve_public_ips",
        lambda host, port, resolver=None: (
            real_resolve(host, port) if host[0].isdigit() else ["93.184.216.34"]
        ),
    )
    with pytest.raises(tools.ToolError, match="private network"):
        tools.fetch_public_page("https://public.example/start")
    assert calls == ["public.example"]  # never fetched the private target


def test_removed_payload_absent_from_output_bytes():
    pdf = pikepdf.open(io.BytesIO(text_pdf(1)))
    pdf.Root.Names = pdf.make_indirect(
        pikepdf.Dictionary(
            EmbeddedFiles=pdf.make_indirect(
                pikepdf.Dictionary(
                    Names=pikepdf.Array(
                        [
                            pikepdf.String("x"),
                            pdf.make_indirect(
                                pikepdf.Dictionary(
                                    EF=pikepdf.Dictionary(
                                        F=pdf.make_stream(b"SECRET-PAYLOAD-12345")
                                    )
                                )
                            ),
                        ]
                    )
                )
            )
        )
    )
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=False)
    assert b"SECRET-PAYLOAD-12345" in buf.getvalue()
    assert b"SECRET-PAYLOAD-12345" not in tools.pdfa_style_pdf(buf.getvalue()).data
    assert (
        b"SECRET-PAYLOAD-12345"
        not in tools.compress_pdf(buf.getvalue(), level="strong").data
    )


def test_signature_warning_and_restrictions_only_unlock():
    pdf = pikepdf.open(io.BytesIO(text_pdf(1)))
    pdf.Root.Perms = pikepdf.Dictionary(DocMDP=pdf.make_indirect(pikepdf.Dictionary()))
    buf = io.BytesIO()
    pdf.save(buf)
    assert "invalidates that signature" in tools.compress_pdf(buf.getvalue()).note

    # Restrictions-only: empty user password, owner password set.
    pdf = pikepdf.open(io.BytesIO(text_pdf(1)))
    out = io.BytesIO()
    pdf.save(
        out,
        encryption=pikepdf.Encryption(
            owner="owner-secret", user="", R=6,
            allow=pikepdf.Permissions(extract=False),
        ),
    )
    result = tools.unlock_pdf(out.getvalue(), password="")
    assert "Restrictions removed" in result.note
    assert not PdfReader(io.BytesIO(result.data)).is_encrypted
