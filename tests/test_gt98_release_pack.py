"""Phase 7a (#98): landing, limitations, portfolio evidence.

Claims discipline is the point of this slice: numbers on the landing
and in the release docs must carry method/sample-size caveats, local
doubles and live Gemini must stay separate, pending live gates must
be marked pending, and no user results may be fabricated.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"
RELEASE = ROOT / "docs" / "release"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _visible_html() -> str:
    """Landing HTML with comments stripped: claims must be user-visible."""
    import re

    return re.sub(r"<!--.*?-->", "", _read(STATIC / "index.html"), flags=re.DOTALL)


def test_landing_demonstrates_receipt_with_labelled_synthetic_example():
    html = _visible_html()
    assert "Every answer carries its receipt." in html
    assert "Illustrated example · synthetic document" in html
    assert 'id="receipt-chip"' in html
    assert 'aria-controls="receipt-inspector"' in html
    assert 'id="receipt-inspector"' in html
    assert "field_notes.pdf · page 7" in html
    assert "<mark>" in html
    # The example must not masquerade as a live answer.
    assert "not a live answer" in html


def test_landing_five_objectives_and_demo_boundaries():
    html = _visible_html()
    for heading in (
        "Your documents, fully in",
        "Answers with receipts",
        "Honest no's, in plain words",
        "Questions as people ask them",
        "No silent failures",
    ):
        assert heading in html
    assert "public demo with synthetic documents" in html
    assert "do not upload personal files" in html
    assert "free tiers" in html


def test_limitations_section_numbers_carry_caveats():
    html = _visible_html()
    assert 'id="limitations-heading"' in html
    # Live number with sample shape attached.
    assert "24/24" in html and "40/40" in html
    assert "12 invented facts, 88 scoped queries" in html
    assert "not a production accuracy rate" in html
    # Doubles kept separate, known failure visible.
    assert "deterministic doubles — not Gemini" in html
    assert "5/8" in html
    # Pending gates stated, OCR deferred.
    assert "OCR is deferred by decision" in html
    assert "sign-in" in html.lower()
    # #102 built the browser flow and live sign-in was proven
    # 2026-12-29; the consent screen was then published In
    # production the same day — #106 stale-status cleanup.
    assert "still needs the owner to register a Google sign-in client" not in html
    assert "consent screen is In production" in html
    assert "still in Testing" not in html
    assert "live-proven (2026-12-29)" in html


def test_landing_styles_use_owner_palettes_not_gold():
    css = _read(STATIC / "style.css")
    assert ".landing" in css and ".receipt-demo" in css
    assert ".limitations-grid" in css
    assert "#d4af6a" not in css.lower()
    # Dual-theme variables drive the landing (no hard-coded theme).
    landing_css = css[css.index(".landing {") :]
    assert "var(--zone-inspector)" in landing_css
    assert "var(--highlight-bg)" in landing_css


def test_receipt_demo_js_is_static_toggle_only():
    js = _read(STATIC / "app.js")
    assert "receipt-chip" in js
    assert "aria-expanded" in js
    # No innerHTML anywhere in the UI script (textContent-only rule).
    assert "innerHTML" not in js


def test_release_docs_exist_with_required_sections():
    limitations = _read(RELEASE / "LIMITATIONS.md")
    for needle in (
        "Local deterministic doubles",
        "Live Gemini, black-box",
        "62.5% (5/8)",
        "OCR deferred by decision",
        "Pending owner / live gates",
        "no real-user results",
    ):
        assert needle in limitations

    portfolio = _read(RELEASE / "PORTFOLIO_PACK.md")
    for needle in (
        "## Problem",
        "## Architecture",
        "## Trust design",
        "## Phase evidence table",
        "## Screenshots index",
        "### 2-minute version",
        "### 5-minute version",
        "## Resume bullets (verified claims only)",
        "FINAL_VERIFICATION.md",
    ):
        assert needle in portfolio

    audience = _read(RELEASE / "FIRST_AUDIENCE_AND_USER_TESTS.md")
    for needle in (
        "## Options",
        "## Decision (owner, 2026-12-29)",
        "## 5-user task-based test plan",
        "no user results",
        "students/researchers",
    ):
        assert needle in audience


def test_no_fabricated_user_or_production_claims():
    combined = "\n".join(
        _read(RELEASE / name)
        for name in ("LIMITATIONS.md", "PORTFOLIO_PACK.md", "FIRST_AUDIENCE_AND_USER_TESTS.md")
    )
    lowered = combined.lower()
    for banned in (
        "users love",
        "production accuracy of",
        "state of the art",
        "guaranteed correct",
        "zero hallucinations",
    ):
        assert banned not in lowered
    # Live-gated work is marked, never claimed done.
    assert lowered.count("pending") >= 5


def test_receipt_demo_initial_state_and_source_crosscheck():
    html = _visible_html()
    assert 'id="receipt-inspector" class="receipt-inspector" hidden' in html
    assert 'aria-expanded="false"' in html
    assert "not a live answer" in html
    # Headline numbers must exist in their source reports.
    calibration = _read(ROOT / "docs" / "evaluation" / "CALIBRATION_ADVERSARIAL_84.md")
    phase4 = _read(ROOT / "docs" / "evaluation" / "PHASE4_EVALUATION_92.md")
    for needle in ("24/24", "40/40"):
        assert needle in calibration and needle in html
    assert "5/8" in phase4 and "5/8" in html
    assert "62" in calibration
    # Screenshots referenced by the portfolio index exist.
    for name in (
        "01-desktop-dark-landing.png",
        "02-desktop-light-landing.png",
        "03-phone-dark-landing.png",
        "04-phone-light-landing.png",
        "05-desktop-light-limitations.png",
    ):
        assert (ROOT / "docs" / "ui" / "phase7a" / name).exists()
