"""GT-59 theme tokens, superseded by the owner's #90 v2 direction.

History: #59 locked a dark premium theme with champagne-gold accent.
On 2026-12-29 the owner rejected gold-on-black ("not so cool") and
chose Google Stitch concepts instead: dark = ink navy + electric
indigo + teal, light = warm ivory + charcoal-slate + vivid coral +
chartreuse, editorial serif headings. These tests now lock THAT
direction and check WCAG contrast numerically in both themes.
"""

from __future__ import annotations

import re
from pathlib import Path

import groundtruth.api

STATIC_DIR = Path(groundtruth.api.__file__).parent / "static"


def _css() -> str:
    return (STATIC_DIR / "style.css").read_text(encoding="utf-8")


def _block(css: str, selector: str) -> str:
    return css.split(selector, 1)[1].split("\n}\n", 1)[0]


def _token(block: str, name: str) -> str:
    match = re.search(rf"--{name}:\s*(#[0-9a-fA-F]{{6}})", block)
    assert match, f"missing token --{name}"
    return match.group(1).lower()


def _luminance(hex_color: str) -> float:
    def channel(value: int) -> float:
        s = value / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast_ratio(foreground: str, background: str) -> float:
    light = max(_luminance(foreground), _luminance(background))
    dark = min(_luminance(foreground), _luminance(background))
    return (light + 0.05) / (dark + 0.05)


def test_dark_ink_indigo_teal_tokens_no_gold():
    """Dark theme: ink navy surfaces, indigo primary, teal verified."""
    css = _css()
    assert "#d4af6a" not in css.lower()  # rejected gold is gone
    dark = _block(css, ':root[data-theme="dark"]')
    assert _token(dark, "page-bg") == "#081425"
    assert _token(dark, "zone-library") == "#0f1a2c"
    assert _token(dark, "zone-inspector") == "#152031"
    assert _token(dark, "accent-strong") == "#4f46e5"
    assert _token(dark, "verified-line") == "#0d9488"
    # Accent drives primary actions, progress, and citation chips.
    assert "accent-color: var(--accent)" in css
    assert ".chip" in css and "border: 1px solid var(--accent)" in css
    assert "background: var(--accent)" in css


def test_light_ivory_coral_chartreuse_tokens():
    """Light theme: ivory paper, coral primary, chartreuse scope."""
    css = _css()
    light = _block(css, ':root[data-theme="light"]')
    assert _token(light, "page-bg") == "#fbf9f5"
    assert _token(light, "text") == "#1c1917"
    # Button coral darkened from vivid #d9483b: white on vivid is
    # 4.25:1 (fails AA); #b83227 is 5.96:1. Vivid stays for borders.
    assert _token(light, "accent") == "#b83227"
    assert _token(light, "accent-strong") == "#d9483b"
    assert _token(light, "scope-pill-bg") == "#d9f99d"
    assert _token(light, "highlight-bg") == "#d9f99d"


def test_text_readable_both_themes():
    """Body + muted text meet WCAG AA on every zone surface."""
    css = _css()
    for selector in (':root[data-theme="dark"]', ':root[data-theme="light"]'):
        block = _block(css, selector)
        text, muted = _token(block, "text"), _token(block, "muted")
        for surface in ("page-bg", "zone-library", "zone-conversation",
                        "zone-inspector", "panel-bg-raised"):
            bg = _token(block, surface)
            assert _contrast_ratio(text, bg) >= 7.0, (selector, surface)
            assert _contrast_ratio(muted, bg) >= 4.5, (selector, surface)


def test_activity_and_status_states_present():
    css = _css()
    for selector in (
        ".activity.activity-done",
        ".activity.activity-alert",
        ".doc-status",
        ".turn-decline",
        ".turn-error",
        ".theme-toggle",
        ".inspector-badge",
    ):
        assert selector in css, selector


def test_structure_and_mobile_order_unchanged():
    """#90 three-zone grid; single-column mobile order still #58's."""
    css = _css()
    assert '"upload conversation inspector"' in css
    assert '"library conversation inspector"' in css
    assert "@media (max-width: 820px)" in css
    assert '"upload"\n      "conversation"\n      "library"' in css
