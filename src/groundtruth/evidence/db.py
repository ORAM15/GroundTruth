from __future__ import annotations

from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


class Base(DeclarativeBase):
    pass


class DocumentRow(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    # Issue #94: owning workspace. Existing/demo rows are the public
    # demo workspace; private rows carry their owner's workspace id.
    # Every read/write path filters on this in SQL.
    workspace_id: Mapped[str] = mapped_column(
        String(64), default="public-demo", server_default="public-demo", index=True
    )
    title: Mapped[str] = mapped_column(String(500))
    source_type: Mapped[str] = mapped_column(String(50))
    source_uri: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    versions: Mapped[list[DocumentVersionRow]] = relationship(back_populates="document", cascade="all, delete-orphan")


class DocumentVersionRow(Base):
    __tablename__ = "document_versions"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    version_label: Mapped[str] = mapped_column(String(100))
    source_uri: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_until: Mapped[date | None] = mapped_column(Date)
    document: Mapped[DocumentRow] = relationship(back_populates="versions")
    chunks: Mapped[list[ChunkRow]] = relationship(back_populates="version", cascade="all, delete-orphan")


class ChunkRow(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"), index=True)
    section_id: Mapped[str | None] = mapped_column(String(128), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    canonical_embedding_text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    source_span: Mapped[dict] = mapped_column(JSON, default=dict)
    structural_path: Mapped[list] = mapped_column(JSON, default=list)
    representation_version: Mapped[str] = mapped_column(String(50), default="REP-01")
    version: Mapped[DocumentVersionRow] = relationship(back_populates="chunks")


class IngestionJobRow(Base):
    """One background ingestion job (GT-11).

    Created synchronously by the upload endpoint for large documents, then
    updated by the background worker. ``document_id`` carries no FK: the job
    row must exist before the worker creates the document rows, and must
    survive the worker deleting a partially ingested document on failure.
    Documents with no job row are synchronous ingests, which are complete
    by definition; documents with a ``processing`` or ``failed`` job row
    must be hidden from the documents list and from retrieval.
    """

    __tablename__ = "ingestion_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    # Issue #94: workspace that owns this job/document (see DocumentRow).
    workspace_id: Mapped[str] = mapped_column(
        String(64), default="public-demo", server_default="public-demo", index=True
    )
    version_id: Mapped[str] = mapped_column(String(128))
    filename: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(50))  # processing | succeeded | failed
    chunks_done: Mapped[int] = mapped_column(Integer, default=0)
    chunks_total: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    # Issue #82 retry bookkeeping. Additive columns: existing Neon rows
    # get retry_count=0 / last_retry_at=NULL from ensure_additive_columns
    # below (create_all alone cannot add columns to a deployed table).
    retry_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_retry_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Ownership token for the current attempt (#82): only the worker
    # holding this token may write progress/terminal status, so a
    # stale worker from a previous attempt cannot overwrite a newer
    # attempt's state.
    attempt_token: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class ChunkEmbeddingRow(Base):
    __tablename__ = "chunk_embeddings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chunk_id: Mapped[str] = mapped_column(ForeignKey("chunks.id"), index=True)
    model_provider: Mapped[str] = mapped_column(String(100))
    model_name: Mapped[str] = mapped_column(String(200))
    model_version: Mapped[str | None] = mapped_column(String(200))
    representation_version: Mapped[str] = mapped_column(String(50))
    dimensions: Mapped[int] = mapped_column(Integer)
    vector: Mapped[list[float]] = mapped_column(Vector())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


def normalize_database_url(database_url: str) -> str:
    """Rewrite a bare Postgres URL to use the psycopg (v3) driver.

    Hosted providers such as Neon hand out ``postgresql://`` (or the older
    ``postgres://``) connection strings. SQLAlchemy resolves those to the
    psycopg2 dialect by default, but this project ships psycopg v3, so a
    bare URL would fail at connect time in production. Already-qualified
    URLs (``postgresql+psycopg://``, ``postgresql+psycopg2://``) and
    non-Postgres URLs (``sqlite://``) are returned untouched.
    """
    database_url = database_url.strip()
    for prefix in ("postgresql://", "postgres://"):
        if database_url.startswith(prefix):
            return "postgresql+psycopg://" + database_url[len(prefix) :]
    return database_url


def ensure_extensions(engine) -> None:
    """Create the Postgres extensions the schema depends on, if any.

    The ``chunk_embeddings`` table uses the pgvector ``vector`` type, which
    requires ``CREATE EXTENSION vector`` on a fresh database (e.g. Neon)
    before ``create_all`` can create the table. This is a no-op for every
    other dialect (SQLite in tests/development has no extensions).
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as connection:
        # Issue #100 portability: some providers (e.g. Supabase) let an
        # admin pre-enable pgvector into a dedicated ``extensions``
        # schema. If it already exists anywhere, creating it again is
        # unnecessary (and may need privileges the app role lacks);
        # the engine's search_path includes ``extensions`` so the
        # ``vector`` type resolves either way. On a fresh database the
        # app creates it in ``public`` as the owner role.
        row = connection.execute(
            text(
                "SELECT extnamespace::regnamespace::text FROM pg_extension "
                "WHERE extname = 'vector'"
            )
        ).first()
        if row is not None and row[0] not in ("public", "extensions"):
            # Installed where the engine search_path (public,extensions)
            # cannot resolve the vector type; fail with guidance instead
            # of a bare "type vector does not exist" from create_all.
            raise RuntimeError(
                f"pgvector is installed in schema {row[0]!r}, which is not "
                "on the app search_path (public,extensions). Move it with "
                "ALTER EXTENSION vector SET SCHEMA public, or reinstall "
                "it in public/extensions."
            )
        if row is None:
            connection.execute(
                text("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            )


def engine_kwargs_for(database_url: str) -> dict:
    """Engine settings, portable across hosted Postgres providers (#100).

    Postgres gets: a bounded pool (5 + 5 overflow = 10 connections,
    inside low free-tier caps such as Aiven's 20), a connect timeout
    so a paused/unreachable database fails fast instead of hanging
    startup, ``prepare_threshold=None`` so transaction-mode poolers
    (Supabase Supavisor/PgBouncer, which cannot keep prepared
    statements across transactions) work, and a search_path covering
    ``public`` plus ``extensions`` (where Supabase pre-installs
    pgvector). Behaviour on a direct connection is unchanged apart
    from losing psycopg's automatic statement preparation.
    """
    kwargs: dict = {"pool_pre_ping": True, "pool_recycle": 300}
    normalized = normalize_database_url(database_url)
    # Only bare URLs (normalised to psycopg v3 above) and explicit
    # postgresql+psycopg:// get psycopg-v3 connect_args. Other drivers
    # (psycopg2/asyncpg/pg8000) keep their previous behaviour exactly.
    if normalized.startswith("postgresql+psycopg://"):
        # Preserve any operator-supplied libpq options from the URL;
        # only add our search_path when they did not set one.
        from urllib.parse import parse_qsl, urlsplit

        user_options = dict(parse_qsl(urlsplit(normalized).query)).get(
            "options", ""
        )
        if "search_path" in user_options:
            options = user_options
        elif user_options:
            options = user_options + " -c search_path=public,extensions"
        else:
            options = "-c search_path=public,extensions"
        kwargs.update(
            pool_size=5,
            max_overflow=5,
            connect_args={
                "connect_timeout": 15,
                "prepare_threshold": None,
                "options": options,
            },
        )
    return kwargs


def create_session_factory(database_url: str):
    # pool_pre_ping discards dead connections on checkout; pool_recycle
    # additionally retires connections before hosted Postgres (Neon
    # autosuspend) can strand them (issue #86).
    engine = create_engine(
        normalize_database_url(database_url),
        **engine_kwargs_for(database_url),
    )
    if engine.dialect.name == "sqlite":
        # SQLite does not enforce foreign keys unless asked, per connection.
        # Postgres (production) always enforces them, so turn enforcement on
        # here to make local behaviour match production: an FK violation
        # should fail a test, not a live upload.
        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    ensure_extensions(engine)
    Base.metadata.create_all(engine)
    ensure_additive_columns(engine)
    return sessionmaker(bind=engine), engine


# Columns added after the first deployment (issue #82). Each entry is
# (table, column, DDL type + default). Only ever additive and nullable
# or defaulted, so old code can run against the migrated schema and
# existing rows keep working — no destructive migration, and deploy
# order is simply: new code starts, migrates, then serves requests
# (the lifespan handler builds the session factory before traffic).
_ADDITIVE_COLUMNS = (
    ("ingestion_jobs", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
    ("ingestion_jobs", "last_retry_at", "TIMESTAMP"),
    ("ingestion_jobs", "attempt_token", "VARCHAR(64)"),
    # Issue #94 workspace ownership: existing rows are the public
    # demo corpus, which is exactly what the default says.
    ("documents", "workspace_id", "VARCHAR(64) NOT NULL DEFAULT 'public-demo'"),
    ("ingestion_jobs", "workspace_id", "VARCHAR(64) NOT NULL DEFAULT 'public-demo'"),
)


def ensure_additive_columns(engine) -> None:
    """Add post-deployment columns to existing tables, idempotently.

    ``create_all`` creates missing tables but never alters existing
    ones, so a deployed Neon database would otherwise lack the #82
    retry columns and every job query would fail. Postgres gets
    ``ADD COLUMN IF NOT EXISTS``; SQLite (tests/dev) is checked via
    PRAGMA first. Safe to run on every startup.
    """
    with engine.begin() as connection:
        for table, column, ddl in _ADDITIVE_COLUMNS:
            if engine.dialect.name == "postgresql":
                connection.execute(
                    text(
                        f"ALTER TABLE {table} "
                        f"ADD COLUMN IF NOT EXISTS {column} {ddl}"
                    )
                )
            elif engine.dialect.name == "sqlite":
                existing = {
                    row[1]
                    for row in connection.execute(
                        text(f"PRAGMA table_info({table})")
                    )
                }
                if existing and column not in existing:
                    connection.execute(
                        text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
                    )
