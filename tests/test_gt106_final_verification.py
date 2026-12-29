"""Phase 7b (#106): final verification report + stale-status cleanup.

Pins the 2026-12-29 live-proof status so docs cannot silently
regress to pre-proof claims (consent Testing, Neon-reset pending,
backup drill not run), and keeps the two remaining gates honest.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_final_verification_maps_objectives_phases_and_gates():
    report = _read(ROOT / "docs" / "release" / "FINAL_VERIFICATION.md")
    for marker in (
        "Your documents, fully in",
        "Answers with receipts",
        "Honest no's, in plain words",
        "Questions handled the way people ask",
        "No silent failures",
        "523 tests",
        "55 of 200,000",
        "Tomas Vale",
        "indigo-7788",
        "groundtruth-drill-20261229",
        "students/researchers",
        # Remaining gates stay pending, never claimed done.
        "real-phone UI verdict",
        "5-user test",
        "No real-user results exist yet",
        # Doubles vs live kept separate; gate decision recorded.
        "not a production",
        "0.35 dense gate is",
        "12 hours",
    ):
        assert marker in report, marker


def test_no_current_status_doc_claims_testing_or_neon_pending():
    current = [
        ROOT / "README.md",
        ROOT / "docs" / "PRIVACY_AND_RETENTION.md",
        ROOT / "docs" / "release" / "LIMITATIONS.md",
        ROOT / "docs" / "release" / "PORTFOLIO_PACK.md",
        ROOT / "docs" / "release" / "FIRST_AUDIENCE_AND_USER_TESTS.md",
        ROOT / "docs" / "release" / "FINAL_VERIFICATION.md",
        ROOT / "docs" / "operations" / "BACKUP_RESTORE_AND_SECRETS.md",
        ROOT / "docs" / "operations" / "POST_DEPLOY_SMOKE.md",
        ROOT / "docs" / "operations" / "PERF_COST_BUDGET.md",
        STATIC / "index.html",
        STATIC / "privacy.html",
    ]
    for path in current:
        text = _read(path)
        for stale in (
            "still in Testing",
            "consent screen in Testing",
            "only approved test users can sign in",
            "pending reset",
            "Neon reset",
            "not yet usable",
            "not yet drilled",
            "currently suspended",
            "pending live re-proof",
        ):
            assert stale not in text, (path.name, stale)


def test_consent_in_production_and_drill_executed_stated():
    privacy_html = _read(STATIC / "privacy.html")
    assert "In production" in privacy_html
    assert "any Google account can sign in" in privacy_html
    backup = _read(ROOT / "docs" / "operations" / "BACKUP_RESTORE_AND_SECRETS.md")
    assert "Drill executed live 2026-12-29" in backup
    assert "12-hour window" in backup
    assert "DATABASE_URL` (Prisma Postgres)" in backup
    audience = _read(ROOT / "docs" / "release" / "FIRST_AUDIENCE_AND_USER_TESTS.md")
    assert "first audience locked" in audience
    assert "ready to run" in audience
