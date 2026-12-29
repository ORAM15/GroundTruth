"""Issue #96: production verification pack.

Smoke script unit-tested with fake transports (pass + failure modes —
a partial run must never false-pass), cold-start waking UI states,
operations docs present without secret-shaped content, and the
repaired uv.lock consistent with pyproject.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

import pytest

import groundtruth.api

REPO = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(groundtruth.api.__file__).parent / "static"

_spec = importlib.util.spec_from_file_location(
    "smoke_test", REPO / "scripts" / "smoke_test.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke  # dataclasses resolve via sys.modules
_spec.loader.exec_module(smoke)


def make_transport(overrides=None):
    """Happy-path fake deployment; `overrides` maps (method, path)
    prefixes to (status, payload) or a callable returning them."""
    overrides = overrides or {}
    calls = []

    def transport(method, url, body, headers, timeout):
        path = url.split("example.test", 1)[1]
        calls.append((method, path))
        for (want_method, prefix), value in overrides.items():
            if method == want_method and path.startswith(prefix):
                return value(method, path, body) if callable(value) else value
        if path == "/health":
            return 200, {"status": "ok"}
        if path == "/ready":
            return 200, {"status": "ready"}
        if path == "/api/v1/documents" and method == "GET":
            return 200, [
                {"document_id": "other-doc", "title": "other", "status": "stored"}
            ]
        if path == "/api/v1/documents" and method == "POST":
            return 200, {
                "status": "stored", "document_id": "smoke-doc", "chunks": 1,
            }
        if path == "/api/v1/query":
            payload = json.loads(body)
            question, scope = payload["question"], payload["document_ids"]
            if scope == ["smoke-doc"] and "beacon" in question:
                return 200, {
                    "decision": "ANSWERED",
                    "answer": f"code is {smoke.SMOKE_FACT_CODE}",
                    "citations": [{"document_id": "smoke-doc", "chunk_id": "c1", "page_start": 1}],
                    "evidence": [{"document_id": "smoke-doc"}],
                }
            return 200, {
                "decision": "ABSTAIN", "answer": None,
                "citations": [], "evidence": [],
                "scope": {"documents": ["doc"], "excluded_documents": []},
            }
        return 404, {"detail": "not found"}

    transport.calls = calls
    return transport


def run(transport):
    return smoke.SmokeRunner(
        "https://example.test", transport=transport, sleep=lambda _: None
    ).run()


def test_smoke_happy_path_passes_all_checks():
    report = run(make_transport())
    assert report.passed
    assert [r.name for r in report.results] == list(smoke.CHECK_NAMES)
    assert all(r.passed for r in report.results)


def test_smoke_main_exit_codes():
    assert smoke.main(
        ["--base-url", "https://example.test"], transport=make_transport()
    ) == 0
    failing = make_transport({("GET", "/health"): (500, None)})
    assert smoke.main(
        ["--base-url", "https://example.test"], transport=failing
    ) == 1


def test_smoke_health_failure_never_false_passes():
    report = run(make_transport({("GET", "/health"): (502, None)}))
    assert not report.passed
    assert len(report.results) == len(smoke.CHECK_NAMES)
    assert not any(r.passed for r in report.results)
    assert "not run" in report.results[-1].detail


def test_smoke_ready_503_store_unavailable_fails():
    report = run(make_transport({("GET", "/ready"): (503, {"detail": "x"})}))
    assert not report.passed
    ready = next(r for r in report.results if r.name == "ready")
    assert not ready.passed and "503" in ready.detail


def test_smoke_transport_error_fails_not_crashes():
    def boom(method, url, body, headers, timeout):
        raise smoke.SmokeTransportError("URLError")

    report = run(boom)
    assert not report.passed
    assert len(report.results) == len(smoke.CHECK_NAMES)


def test_smoke_decline_with_invented_citation_fails():
    def query(method, path, body):
        payload = json.loads(body)
        if "submarine" in payload["question"]:
            return 200, {
                "decision": "ABSTAIN", "answer": None,
                "citations": [{"document_id": "smoke-doc"}], "evidence": [],
            }
        return make_transport()(method, "https://example.test" + path, body, {}, 1)

    report = run(make_transport({("POST", "/api/v1/query"): query}))
    assert not report.passed
    decline = next(r for r in report.results if r.name == "decline")
    assert not decline.passed


def test_smoke_scope_leak_fails():
    def query(method, path, body):
        payload = json.loads(body)
        if payload["document_ids"] == ["other-doc"]:
            return 200, {
                "decision": "ANSWERED",
                "answer": f"code is {smoke.SMOKE_FACT_CODE}",
                "citations": [{"document_id": "smoke-doc"}],
                "evidence": [{"document_id": "smoke-doc"}],
            }
        return make_transport()(method, "https://example.test" + path, body, {}, 1)

    report = run(make_transport({("POST", "/api/v1/query"): query}))
    assert not report.passed
    exclusion = next(r for r in report.results if r.name == "scope_exclusion")
    assert not exclusion.passed and "leaked=True" in exclusion.detail


def test_smoke_upload_202_polls_to_stored():
    polls = {"n": 0}

    def ingestion(method, path, body):
        polls["n"] += 1
        status = "succeeded" if polls["n"] >= 2 else "processing"
        return 200, {"status": status}

    transport = make_transport({
        ("POST", "/api/v1/documents"): (
            202, {"status": "processing", "document_id": "smoke-doc"}
        ),
        ("GET", "/api/v1/documents/smoke-doc/ingestion"): ingestion,
    })
    report = run(transport)
    assert report.passed


def test_synthetic_pdf_is_deterministic_and_carries_fact():
    first, second = smoke.synthetic_pdf_bytes(), smoke.synthetic_pdf_bytes()
    assert first == second
    assert first.startswith(b"%PDF-")
    assert smoke.SMOKE_FACT_CODE.encode() in first


# ---------------- cold-start waking UX ----------------

def _static(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def test_waking_panel_markup_and_plain_words():
    html = _static("index.html")
    for marker in (
        'id="waking-panel"', 'id="waking-detail"', 'id="waking-elapsed"',
        'id="waking-retry"', "Waking the demo server",
        "first visit can take up to a minute",
        "stored separately and are not affected",
        'role="status"', 'aria-live="polite"',
    ):
        assert marker in html, marker
    # Hidden until a slow first check proves it is needed.
    assert 'id="waking-panel" class="waking-panel" hidden' in html
    assert 'class="waking-copy" role="status" aria-live="polite"' in html
    assert 'id="waking-elapsed" class="waking-elapsed" aria-hidden="true"' in html


def test_waking_state_machine_is_honest():
    js = _static("app.js")
    assert "WAKING_SHOW_AFTER_MS = 2500" in js
    assert "WAKING_MAX_ATTEMPTS" in js  # bounded retries, no loop forever
    assert "showWakingPanel" in js and "hideWakingPanel" in js
    # Definitive answers hide the panel: waking is never claimed over
    # a ready / store-unavailable / not-configured response.
    assert js.count("hideWakingPanel()") >= 2
    assert "refreshStatus({ waking: true })" in js
    assert '$("waking-retry").addEventListener' in js
    assert "Retrying automatically" in js
    # B3/B4 regressions: retry timer cleared on hide; stale checks dropped.
    assert "window.clearTimeout(wakingRetryTimer)" in js
    assert "statusCheckSeq" in js and "seq !== statusCheckSeq" in js
    # No fake instant-ready claim anywhere in the waking copy.
    assert "almost ready" not in js.lower()


def test_waking_styles_both_themes_and_reduced_motion():
    css = _static("style.css")
    for marker in (
        ".waking-panel", ".waking-progress-bar", ".status-waking",
        "@keyframes waking-slide", "@keyframes waking-pulse",
    ):
        assert marker in css, marker
    # Theme variables only — the panel inherits dark and light palettes.
    block = css.split(".waking-panel {", 1)[1].split("}", 1)[0]
    assert "var(--accent-soft)" in block and "var(--text)" in block
    # Reduced motion kills the waking animation with everything else.
    reduced = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none !important" in reduced.split("}", 1)[0] \
        or "animation: none !important" in reduced[:400]


# ---------------- docs + lockfile ----------------

def test_operations_docs_exist_and_carry_no_secrets():
    docs = {
        "POST_DEPLOY_SMOKE.md": ("SMOKE PASS", "scope_exclusion", "Exit codes"),
        "PERF_COST_BUDGET.md": ("200,000", "Gemini", "binds first", "not measured"),
        "BACKUP_RESTORE_AND_SECRETS.md": (
            "restore", "rotation", "never", "smoke",
        ),
    }
    secret_shapes = (
        re.compile(r"sk-[A-Za-z0-9]{16,}"),
        re.compile(r"postgres(?:ql)?://[^\s\"']+:[^\s\"'@]+@"),
        re.compile(r"AIza[A-Za-z0-9_-]{16,}"),
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    )
    for name, markers in docs.items():
        text = (REPO / "docs" / "operations" / name).read_text(encoding="utf-8")
        for marker in markers:
            assert marker.lower() in text.lower(), (name, marker)
        for shape in secret_shapes:
            assert not shape.search(text), (name, shape.pattern)
    script = (REPO / "scripts" / "smoke_test.py").read_text(encoding="utf-8")
    for shape in secret_shapes:
        assert not shape.search(script), shape.pattern


def test_uv_lock_consistent_with_pyproject():
    """#94 noted uv.lock malformed (fastapi wheel version mismatch,
    pyjwt missing). The regenerated lock must cover every declared
    dependency and carry only version-consistent wheels."""
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    declared = {
        re.split(r"[<>=!~\[]", dep)[0].strip().lower()
        for dep in project["project"]["dependencies"]
    }
    locked = {pkg["name"].lower() for pkg in lock["package"]}
    assert declared <= locked, declared - locked
    for pkg in lock["package"]:
        for wheel in pkg.get("wheels", []):
            filename = wheel["url"].rsplit("/", 1)[-1]
            assert f"-{pkg['version']}-" in filename, (pkg["name"], filename)


def test_smoke_rejects_credential_bearing_base_url(capsys):
    with pytest.raises(SystemExit) as excinfo:
        smoke.main(["--base-url", "https://user:secret@example.test"],
                   transport=make_transport())
    assert excinfo.value.code == 2
    assert "secret" not in capsys.readouterr().err


def test_smoke_decline_with_leaked_answer_fails():
    """B1 regression: ABSTAIN carrying an answer/evidence must fail."""
    def query(method, path, body):
        payload = json.loads(body)
        if "submarine" in payload["question"]:
            return 200, {
                "decision": "ABSTAIN",
                "answer": f"captain code {smoke.SMOKE_FACT_CODE}",
                "citations": [], "evidence": [{"document_id": "smoke-doc"}],
            }
        return make_transport()(method, "https://example.test" + path, body, {}, 1)

    report = run(make_transport({("POST", "/api/v1/query"): query}))
    assert not report.passed
    assert not next(r for r in report.results if r.name == "decline").passed


def test_smoke_scope_exclusion_vacuous_guidance_fails():
    """B2 regression: GUIDANCE with nothing searched must fail."""
    def query(method, path, body):
        payload = json.loads(body)
        if payload["document_ids"] == ["other-doc"]:
            return 200, {
                "decision": "GUIDANCE", "answer": None, "citations": [],
                "evidence": [],
                "scope": {"documents": [], "excluded_documents": ["other"]},
            }
        return make_transport()(method, "https://example.test" + path, body, {}, 1)

    report = run(make_transport({("POST", "/api/v1/query"): query}))
    assert not report.passed
    assert not next(
        r for r in report.results if r.name == "scope_exclusion"
    ).passed
