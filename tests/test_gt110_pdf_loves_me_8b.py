"""Issue #110 PDF Loves Me slice 8b: edit & sign tools.

Pins: the 8b tool catalogue, the never-upload property at code
level (still no fetch/XHR/beacon/FormData/WebSocket, textContent
only), honest labels (visual e-signature, not cryptographic;
redaction flattens pages and loses selectable text; compare/
extract are text-layer only), camera permission copy, privacy/
limitations doc updates, unchanged CSP (no new allowances needed:
camera uses srcObject, signature/report downloads are blob URLs
already covered by the 8a policy), and the Node unit tests.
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

TOOLS_8B = [
    "Edit PDF",
    "Sign PDF",
    "Redact PDF",
    "Fill PDF forms",
    "Compare PDF",
    "PDF to text / Markdown",
    "PDF metadata",
    "Scan to PDF",
    "Copy PDF pages",
]


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def script() -> str:
    return (STATIC / "pdf-loves-me.js").read_text(encoding="utf-8")


def test_8b_tool_catalogue_present():
    body = script()
    for tool in TOOLS_8B:
        assert tool in body, tool
    # 8a tools still there.
    for tool in ("Merge PDF", "Crop PDF", "Add watermark"):
        assert tool in body, tool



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

def test_tools_still_never_upload_and_render_via_textcontent():
    body = script()
    # Tool-scoped since #112: only the fenced server-tool runner may
    # touch the network; the 8a/8b tools still cannot.
    outside = _outside_server_tools(body)
    for forbidden in ("fetch(", "XMLHttpRequest", "sendBeacon", "FormData", "WebSocket"):
        assert forbidden not in outside, forbidden
    assert "innerHTML" not in body
    core = (STATIC / "pdf-tools-core.js").read_text(encoding="utf-8")
    assert "innerHTML" not in core
    # Camera is opt-in via getUserMedia; no upload path for video.
    assert "getUserMedia" in body
    assert "Camera permission was denied" in body


def test_honest_labels_in_ui_copy():
    body = script()
    # Sign: visual, not cryptographic — in blurb, options, result.
    assert body.count("not a cryptographic digital signature") >= 2
    # Redact: flattening trade-off stated before and after.
    assert "flattened into a picture" in body
    assert "lose selectable/searchable text" in body
    assert "text is removed, and those pages" in body
    # Compare/extract: text-layer honesty.
    assert "Only the text layer is compared" in body
    assert "no text layer" in body
    assert "basic size-based guess" in body
    # Forms: no-fields plain-words path.
    assert "has no fillable form fields" in body
    # Page copy about later slices no longer claims 8b tools.
    page = (STATIC / "pdf-loves-me.html").read_text(encoding="utf-8")
    assert "Edit, sign, protect" not in page
    assert "AI summary/translate" in page
    assert "More tools are on the way" not in page


def test_csp_unchanged_no_new_allowances(client):
    csp = client.get("/pdf-loves-me").headers["content-security-policy"]
    assert "worker-src 'self';" in csp
    assert "unsafe-inline" not in csp
    # Issue #114: OCR WASM needs 'wasm-unsafe-eval' on this page
    # only; plain 'unsafe-eval' stays banned everywhere.
    assert "'unsafe-eval'" not in csp
    assert "'wasm-unsafe-eval'" in csp
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    # No media-src/blob loosening was needed for camera srcObject
    # or blob downloads; pin that so a future change is conscious.
    assert "media-src" not in csp
    assert "blob:" not in csp
    assert "wasm-unsafe-eval" not in client.get("/").headers["content-security-policy"]


def test_privacy_and_limitations_docs_cover_8b(client):
    privacy = client.get("/privacy").text
    assert "Most PDF loves me tools never upload" in privacy
    assert "camera" in privacy.lower()
    assert "signature" in privacy.lower()
    retention = (ROOT / "docs" / "PRIVACY_AND_RETENTION.md").read_text(encoding="utf-8")
    assert "issues #108, #110, #112" in retention
    assert "visual e-signature images, not" in retention
    limitations = (ROOT / "docs" / "release" / "LIMITATIONS.md").read_text(encoding="utf-8")
    assert "PDF loves me edit & sign tools (issue #110, slice 8b)" in limitations
    assert "not a cryptographic digital signature" in limitations
    assert "crop is not redaction" in limitations  # 8a pin kept


def test_node_8b_unit_tests_pass():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    result = subprocess.run(
        [node, "--test", str(ROOT / "tests" / "js" / "pdf-tools-8b.test.mjs")],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fail 0" in result.stdout
