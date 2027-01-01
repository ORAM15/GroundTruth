"""Issue #108 PDF Loves Me slice 8a: in-browser core organize tools.

Pins: the /pdf-loves-me route and tool catalogue, vendored libraries
with licences (no CDN), the minimal CSP extension (worker-src for
the vendored PDF.js worker), the never-upload property at code level
(no fetch/XHR/beacon/FormData in the tools script, textContent-only
rendering), privacy/limitations doc updates, and the Node unit
tests for the pure logic + vendored pdf-lib operations.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from groundtruth.api.app import app

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"

TOOLS = [
    "Merge PDF",
    "Split / Extract pages",
    "Remove pages",
    "Organize pages",
    "Rotate PDF",
    "Image to PDF",
    "PDF to JPG",
    "Add page numbers",
    "Add watermark",
    "Crop PDF",
]


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_pdf_loves_me_route_serves_page_with_privacy_property(client):
    response = client.get("/pdf-loves-me")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    body = response.text
    assert "PDF loves me" in body
    assert "Your files stay on your device" in body
    assert "most tools on this page run entirely in your browser" in body.lower()
    # Vendored assets only — no CDN scripts/styles on this page.
    assert "/static/vendor/pdf-lib.min.js" in body
    assert "/static/pdf-tools-core.js" in body
    assert "/static/pdf-loves-me.js" in body
    assert "https://cdn" not in body
    assert "unpkg" not in body and "jsdelivr" not in body


def test_tool_catalogue_present_in_script():
    script = (STATIC / "pdf-loves-me.js").read_text(encoding="utf-8")
    for tool in TOOLS:
        assert tool in script, tool


def test_csp_extended_minimally_for_vendored_worker(client):
    csp = client.get("/pdf-loves-me").headers["content-security-policy"]
    assert "worker-src 'self';" in csp
    # Issue #114: 'wasm-unsafe-eval' added on this page only for
    # client OCR WASM compilation. No unsafe-inline, no plain
    # 'unsafe-eval', no new origins beyond Google sign-in.
    assert "unsafe-inline" not in csp
    assert "'unsafe-eval'" not in csp
    assert "'wasm-unsafe-eval'" in csp
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    # The main page does NOT carry the OCR allowance.
    assert "wasm-unsafe-eval" not in \
        client.get("/").headers["content-security-policy"]


def test_vendored_libraries_and_licences_present(client):
    vendor = STATIC / "vendor"
    for name in ("pdf-lib.min.js", "pdf.min.mjs", "pdf.worker.min.mjs"):
        path = vendor / name
        assert path.is_file() and path.stat().st_size > 100_000, name
        response = client.get(f"/static/vendor/{name}")
        assert response.status_code == 200, name
    assert "MIT License" in (vendor / "LICENSE-pdf-lib.txt").read_text(encoding="utf-8")
    assert "Apache License" in (vendor / "LICENSE-pdfjs.txt").read_text(encoding="utf-8")
    readme = (vendor / "README.md").read_text(encoding="utf-8")
    assert "pdf-lib 1.17.1" in readme and "PDF.js 4.10.38" in readme
    # Bundle hashes pinned so a vendor swap cannot slip in silently.
    import hashlib

    pins = {
        "pdf-lib.min.js": "0f9a5cad07941f0826586c94e089d89b918c46e5c17cf2d5a3c6f666e3bc694f",
        "pdf.min.mjs": "27fc2a057a00f92a4334ad06e17dbd7259912954e9fb7f76400bcca5fd190a9c",
        "pdf.worker.min.mjs": "1baa1844c89c80a5b2797c916e75ab29254be46d8e9cb53cb6364d7aad84be36",
    }
    for name, expected in pins.items():
        digest = hashlib.sha256((vendor / name).read_bytes()).hexdigest()
        assert digest == expected, name
        assert expected in readme, name
    # PDF.js character maps + standard fonts vendored for rendering
    # PDFs with non-embedded fonts.
    assert (vendor / "cmaps").is_dir() and any((vendor / "cmaps").iterdir())
    assert (vendor / "standard_fonts").is_dir() and any(
        (vendor / "standard_fonts").iterdir()
    )



def _outside_server_tools(script: str) -> str:
    """Issue #112: upload code is fenced between SERVER-TOOLS
    markers; everything outside must stay no-network (tool-scoped
    pin, equal strength to the original blanket pin)."""
    begin = script.index("SERVER-TOOLS-BEGIN")
    end = script.index("SERVER-TOOLS-END")
    assert begin < end
    inside = script[begin:end]
    # Inside the fence: same-origin tool endpoints only.
    assert 'fetch("/api/v1/pdf-tools/' in inside
    for forbidden in ("XMLHttpRequest", "sendBeacon", "WebSocket"):
        assert forbidden not in inside, forbidden
    # Every fetch target inside the fence is a same-origin tool path.
    import re

    targets = re.findall(r'fetch\("([^"]+)"', inside)
    assert targets and all(t.startswith("/api/v1/pdf-tools/") for t in targets)
    return script[:begin] + script[end:]

def test_tools_never_upload_and_render_via_textcontent():
    script = (STATIC / "pdf-loves-me.js").read_text(encoding="utf-8")
    # The privacy property at code level, tool-scoped since #112:
    # outside the fenced server-tool runner there are still no
    # network send primitives at all.
    outside = _outside_server_tools(script)
    for forbidden in ("fetch(", "XMLHttpRequest", "sendBeacon", "FormData", "WebSocket"):
        assert forbidden not in outside, forbidden
    # User strings (filenames, watermark text) never become markup.
    assert "innerHTML" not in script
    core = (STATIC / "pdf-tools-core.js").read_text(encoding="utf-8")
    assert "innerHTML" not in core
    # PDF.js is loaded lazily from the vendored copy, worker included.
    assert 'import("/static/vendor/pdf.min.mjs")' in script
    assert 'workerSrc = "/static/vendor/pdf.worker.min.mjs"' in script


def test_index_links_to_pdf_loves_me(client):
    body = client.get("/").text
    assert 'href="/pdf-loves-me"' in body
    assert "PDF loves me" in body


def test_privacy_and_limitations_docs_cover_in_browser_tools(client):
    privacy = client.get("/privacy").text
    assert "Most PDF loves me tools never upload" in privacy
    assert "not uploaded to GroundTruth" in privacy
    retention = (ROOT / "docs" / "PRIVACY_AND_RETENTION.md").read_text(encoding="utf-8")
    assert "never uploaded to this" in retention
    limitations = (ROOT / "docs" / "release" / "LIMITATIONS.md").read_text(encoding="utf-8")
    assert "PDF loves me tools (issue #108, slice 8a)" in limitations
    assert "crop is not redaction" in limitations


def test_node_unit_tests_pass():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    result = subprocess.run(
        [
            node,
            "--test",
            str(ROOT / "tests" / "js" / "pdf-tools-core.test.mjs"),
            str(ROOT / "tests" / "js" / "pdf-lib-vendor.test.mjs"),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fail 0" in result.stdout
