"""Issue #100: DB portability hardening for generic Postgres+pgvector.

No live Postgres: pure-function and fake-engine checks that the app
can move between hosted providers (Neon/Supabase/Aiven/Render) by
changing DATABASE_URL only.
"""

from __future__ import annotations

from types import SimpleNamespace

from groundtruth.evidence.db import (
    engine_kwargs_for,
    ensure_extensions,
    normalize_database_url,
)


def test_normalize_strips_paste_whitespace():
    assert (
        normalize_database_url("  postgresql://u:p@host/db?sslmode=require\n")
        == "postgresql+psycopg://u:p@host/db?sslmode=require"
    )


def test_postgres_engine_kwargs_are_pooler_and_free_tier_safe():
    kwargs = engine_kwargs_for("postgresql://u:p@host:6543/db")
    # Bounded pool inside low free-tier connection caps (Aiven: 20).
    assert kwargs["pool_size"] + kwargs["max_overflow"] <= 10
    connect = kwargs["connect_args"]
    assert connect["connect_timeout"] == 15
    # Transaction-mode poolers cannot keep prepared statements.
    assert connect["prepare_threshold"] is None
    # pgvector may live in public (app-created) or extensions (Supabase).
    assert "search_path=public,extensions" in connect["options"]


def test_sqlite_engine_kwargs_unchanged():
    kwargs = engine_kwargs_for("sqlite:///./groundtruth.db")
    assert "connect_args" not in kwargs
    assert "pool_size" not in kwargs


class _Conn:
    def __init__(self, extension_exists: bool) -> None:
        self.statements: list[str] = []
        self._exists = extension_exists

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def execute(self, clause, *args, **kwargs):
        self.statements.append(str(clause))
        row = ('extensions',) if self._exists else None
        return SimpleNamespace(first=lambda: row)


class _Engine:
    def __init__(self, extension_exists: bool) -> None:
        self.dialect = SimpleNamespace(name="postgresql")
        self.connection = _Conn(extension_exists)

    def begin(self):
        return self.connection


def test_ensure_extensions_skips_create_when_preinstalled():
    """Admin pre-enabled pgvector (e.g. Supabase extensions schema):
    the app role may lack CREATE EXTENSION privilege, so it must not
    attempt it when the extension already exists."""
    engine = _Engine(extension_exists=True)
    ensure_extensions(engine)
    assert len(engine.connection.statements) == 1
    assert "pg_extension" in engine.connection.statements[0]


def test_ensure_extensions_creates_in_public_when_absent():
    engine = _Engine(extension_exists=False)
    ensure_extensions(engine)
    assert engine.connection.statements[-1] == (
        "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public"
    )


def test_other_drivers_get_no_psycopg3_kwargs():
    for url in (
        "postgresql+psycopg2://u:p@host/db",
        "postgresql+asyncpg://u:p@host/db",
    ):
        assert "connect_args" not in engine_kwargs_for(url)


def test_user_options_preserved_and_search_path_appended():
    kwargs = engine_kwargs_for(
        "postgresql://u:p@host/db?options=-c%20statement_timeout%3D5000"
    )
    options = kwargs["connect_args"]["options"]
    assert "statement_timeout=5000" in options
    assert "search_path=public,extensions" in options


def test_user_search_path_respected():
    kwargs = engine_kwargs_for(
        "postgresql://u:p@host/db?options=-c%20search_path%3Dtenant"
    )
    assert kwargs["connect_args"]["options"] == "-c search_path=tenant"


def test_ensure_extensions_rejects_unresolvable_schema():
    import pytest

    engine = _Engine(extension_exists=True)
    engine.connection._exists = True
    # Simulate pgvector installed in a schema off the search_path.

    def execute(clause, *args, **kwargs):
        engine.connection.statements.append(str(clause))
        return SimpleNamespace(first=lambda: ("private_ext",))

    engine.connection.execute = execute
    with pytest.raises(RuntimeError, match="search_path"):
        ensure_extensions(engine)
