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


def _theme_block(css: str, selector: str) -> str:
    return css.split(selector, 1)[1].split("\n}\n", 1)[0]


def _token_in(block: str, name: str) -> str:
    import re

    match = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", block)
    assert match, f"missing token --{name}"
    return match.group(1).lower()


def _contrast(foreground: str, background: str) -> float:
    def luminance(hex_color: str) -> float:
        def channel(value: int) -> float:
            s = value / 255.0
            return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

        r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)

    light = max(luminance(foreground), luminance(background))
    dark = min(luminance(foreground), luminance(background))
    return (light + 0.05) / (dark + 0.05)


def test_dual_theme_tokens_owner_palettes_no_gold():
    """Owner 2026-12-29: dark ink/indigo/teal, light ivory/coral/
    chartreuse; gold-on-black rejected and absent."""
    css = _css()
    assert "#d4af6a" not in css.lower()
    dark = _theme_block(css, ':root[data-theme="dark"]')
    light = _theme_block(css, ':root[data-theme="light"]')
    assert _token_in(dark, "page-bg") == "#081425"
    assert _token_in(dark, "accent-strong") == "#4f46e5"
    assert _token_in(dark, "verified-line") == "#0d9488"
    assert _token_in(dark, "decline-line") == "#e05a47"
    assert _token_in(light, "page-bg") == "#fbf9f5"
    assert _token_in(light, "accent") == "#b83227"  # AA-safe coral
    assert _token_in(light, "accent-strong") == "#d9483b"  # vivid coral
    assert _token_in(light, "scope-pill-bg") == "#d9f99d"  # chartreuse
    assert _token_in(light, "highlight-bg") == "#d9f99d"
    # Distinct zone tints in both themes.
    for block in (dark, light):
        zones = {_token_in(block, name) for name in
                 ("zone-library", "zone-conversation", "zone-inspector")}
        assert len(zones) == 3, zones


def test_theme_toggle_persistence_and_system_default():
    html, js = _html(), _js()
    assert 'id="theme-toggle"' in html
    assert 'class="theme-toggle"' in html
    assert 'aria-label="Switch to light theme"' in html
    # Before-paint init: saved choice, else prefers-color-scheme.
    assert 'localStorage.getItem("gt-theme")' in html
    assert 'matchMedia("(prefers-color-scheme: light)")' in html
    assert 'setAttribute("data-theme", theme)' in html
    assert html.index("gt-theme") < html.index("/static/style.css")
    # Toggle flips + persists, storage failure tolerated.
    assert "function toggleTheme" in js
    assert 'localStorage.setItem(THEME_STORAGE_KEY, theme)' in js
    assert '$("theme-toggle").addEventListener("click", toggleTheme)' in js
    assert "syncThemeToggle" in js
    assert "watchThemeChanges" in js
    assert 'addEventListener("storage"' in js
    # Long unbroken filenames / down-status text must wrap, not overflow.
    for selector in (".status", ".activity-label", "#dropzone-text",
                     ".upload-result", ".error-banner"):
        block = _css().split(selector, 1)[1].split("}", 1)[0]
        assert "anywhere" in block, selector


def test_serif_headings_and_flowy_motion():
    css = _css()
    assert '"STIX Two Text", "Times New Roman"' in css
    assert "font-family: var(--font-serif)" in css
    assert "--radius: 20px" in css
    assert "border-radius: 24px" in css
    # Animations: lift, chip glow, inspector slide, highlight sweep.
    assert ".doc-card:hover { transform: translateY(-1px)" in css
    assert ".chip:hover" in css and "box-shadow: var(--glow)" in css
    assert "@keyframes gt-sweep" in css
    assert "animation: gt-sweep 360ms" in css
    assert "transition: transform 240ms var(--ease)" in css
    # Reduced motion kills animation/transition entirely.
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none !important" in reduced
    assert "transition: none !important" in reduced
    # No external font/CDN dependency.
    assert "http://" not in css and "https://" not in css
    assert "@import" not in css and "@font-face" not in css


def test_contrast_aa_both_themes():
    css = _css()
    for selector in (':root[data-theme="dark"]', ':root[data-theme="light"]'):
        block = _theme_block(css, selector)
        text = _token_in(block, "text")
        muted = _token_in(block, "muted")
        for surface in ("page-bg", "zone-library", "zone-inspector",
                        "panel-bg-raised"):
            bg = _token_in(block, surface)
            assert _contrast(text, bg) >= 4.5, (selector, surface, "text")
            assert _contrast(muted, bg) >= 4.5, (selector, surface, "muted")
        # Button ink on accent, chip text, scope pill, highlight.
        assert _contrast(_token_in(block, "accent-ink"),
                         _token_in(block, "accent")) >= 4.5, selector
        assert _contrast(_token_in(block, "accent-text"),
                         _token_in(block, "accent-soft")) >= 4.5, selector
        assert _contrast(_token_in(block, "scope-pill-text"),
                         _token_in(block, "scope-pill-bg")) >= 4.5, selector
        assert _contrast(_token_in(block, "highlight-text"),
                         _token_in(block, "highlight-bg")) >= 4.5, selector
        assert _contrast(_token_in(block, "decline-text"),
                         _token_in(block, "decline-bg")) >= 4.5, selector
        assert _contrast(_token_in(block, "error-ink"),
                         _token_in(block, "error-bg")) >= 4.5, selector
        assert _contrast(_token_in(block, "question-text"),
                         _token_in(block, "question-bg")) >= 4.5, selector
