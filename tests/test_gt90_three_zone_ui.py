"""Issue #90: three-zone dark-premium UI + evidence inspector.

Desktop is library | conversation | inspector; narrow screens get a
drawer, phones a bottom sheet. A citation click opens the exact
document/page/passage with the verified quote highlighted. The only
API change is additive: evidence/citation items carry the full
``passage`` text (bounded by chunking, final hits only) so the
inspector can show the chunk the quote came from.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from test_gt1_persistence import make_pdf_bytes
from test_gt2_retrieval import TopicEmbeddingProvider
from test_gt3_generation import FakeGenerationProvider

import groundtruth.api
from groundtruth.api.app import (
    app,
    get_embedding_provider,
    get_generation_provider,
    get_session_factory,
)
from groundtruth.evidence.db import Base

STATIC_DIR = Path(groundtruth.api.__file__).parent / "static"


def _html() -> str:
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (STATIC_DIR / "app.js").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC_DIR / "style.css").read_text(encoding="utf-8")


def test_three_zones_in_markup_and_grid():
    html, css = _html(), _css()
    for marker in (
        'class="panel library-panel"',
        'class="panel conversation-panel"',
        'class="panel inspector-panel"',
        'id="inspector"',
        'id="inspector-body"',
        'id="inspector-close"',
        'id="inspector-backdrop"',
    ):
        assert marker in html, marker
    assert '"upload conversation inspector"' in css
    assert '"library conversation inspector"' in css
    assert "grid-template-columns: 320px minmax(0, 1fr) 340px" in css


def test_inspector_drawer_and_bottom_sheet_breakpoints():
    css = _css()
    # Drawer below three-zone width, bottom sheet on phones.
    assert "@media (max-width: 1180px)" in css
    assert "transform: translateX(105%)" in css
    assert ".inspector-panel.inspector-open" in css
    assert "@media (max-width: 820px)" in css
    assert "transform: translateY(105%)" in css
    assert "max-height: 78vh" in css
    # Mobile single-column order preserved from #58/#70.
    assert '"upload"\n      "conversation"\n      "library"' in css


def test_citation_click_opens_inspector_with_highlight():
    js = _js()
    assert "function openInspector" in js
    assert "function extractQuotes" in js
    assert "renderPassageWithHighlight" in js
    assert 'makeEl("mark", "inspector-highlight"' in js
    assert "Inspect evidence " in js
    assert "Inspect passage" in js
    # Keyboard path: focus moves into the inspector, Escape closes,
    # focus returns to the chip that opened it.
    assert '$("inspector-heading").focus({ preventScroll: true })' in js
    assert 'event.key === "Escape"' in js
    assert "inspectorReturnFocus" in js


def test_no_markup_injection_paths_anywhere():
    """XSS regression: document/model text reaches the DOM only via
    textContent/createTextNode — inspector included."""
    js = _js()
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in js, banned
    assert "textContent" in js


def test_accessibility_states():
    css, html, js = _css(), _html(), _js()
    assert ":focus-visible" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    assert 'aria-live="polite"' in html
    assert 'tabindex="-1"' in html  # inspector heading focus target
    # Searching + store-unavailable are designed, announced states.
    assert "Searching the stored evidence…" in js
    assert "Document store temporarily unavailable" in js
    assert "Your documents are not " in js


def test_long_names_wrap_in_all_zones():
    css = _css()
    for selector in (".doc-name", ".inspector-title", ".inspector-passage",
                     ".scope-header", ".broad-section-heading"):
        block = css.split(selector, 1)[1].split("}", 1)[0]
        assert "break-word" in block, selector
    assert "min-width: 0" in css


@pytest.fixture()
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/gt90.db")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_embedding_provider] = lambda: TopicEmbeddingProvider()
    app.dependency_overrides[get_generation_provider] = lambda: FakeGenerationProvider()
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_evidence_and_citations_carry_bounded_passage(client):
    pdf = make_pdf_bytes([["GroundTruth stores uploaded documents as evidence."]])
    up = client.post(
        "/api/v1/documents",
        files={"file": ("alpha.pdf", pdf, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    response = client.post(
        "/api/v1/query",
        json={"question": "How does GroundTruth stores uploaded documents as evidence?"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["decision"] == "ANSWERED"
    for item in payload["evidence"]:
        assert "GroundTruth stores uploaded documents as evidence." in item["passage"]
        assert len(item["passage"]) <= 1800
        assert item["snippet"] == item["passage"][:300]
    # Passage is sent once (evidence), never duplicated per citation.
    for item in payload["citations"]:
        assert item["passage"] == ""


def test_quote_span_logic_behavioural():
    """Run the pure quote/span functions in node: per-claim quotes,
    exact reflow span, and no approximate highlight."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    js = _js()
    pure = js.split("/* gt90-pure:start")[1].split("*/",1)[1].split("/* gt90-pure:end */")[0]
    script = pure + r"""
const assert = require("assert");
// Same chunk cited twice: both quotes, in order.
const ans = 'A "first verified quote here" [doc:v1:chunk:1] B "second different quote here" [doc:v1:chunk:1]';
assert.deepStrictEqual(extractQuotes(ans, "doc:v1:chunk:1"),
  ["first verified quote here", "second different quote here"]);
assert.strictEqual(quoteBeforeMarker('B "second different quote here" '),
  "second different quote here");
// Reflow: exact raw span, not first-four-words approximation.
const passage = "alpha beta gamma delta WRONG words follow. Later alpha beta" + String.fromCharCode(10) + "gamma delta correct continuation here.";
const span = findQuoteSpan(passage, "alpha beta gamma delta correct continuation");
assert.strictEqual(passage.slice(span[0], span[1]).replace(/\s+/g, " "),
  "alpha beta gamma delta correct continuation");
// Absent quote: null, never a guessed span.
assert.strictEqual(findQuoteSpan(passage, "not present at all here"), null);
console.log("gt90 pure ok");
"""
    result = subprocess.run([node, "-e", script], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "gt90 pure ok" in result.stdout
