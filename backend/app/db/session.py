"""app.db.session

SQLAlchemy session management.

Why this exists:
 - In production we use Postgres + pgvector.
 - In tests we often want SQLite (fast, no external services).

The original implementation eagerly created a Postgres engine at import-time.
That makes unit tests brittle because importing the module requires the
Postgres driver even when the test suite intends to run on SQLite.

This module therefore creates the engine lazily based on `settings.DATABASE_URL`.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings


# Lazily initialized engine to support test-time DATABASE_URL overrides.
_engine = None  # type: Optional[object]

# Session factory. We pass `bind=` at Session creation time to allow swapping engines.
SessionLocal = sessionmaker(autocommit=False, autoflush=False)

Base = declarative_base()


def get_engine():
    """Return a lazily-initialized SQLAlchemy engine."""
    global _engine
    if _engine is None:
        _engine = create_engine(
            settings.DATABASE_URL,
            pool_pre_ping=True,
            echo=False,
        )
    return _engine


def get_db():
    """FastAPI dependency that yields a request-scoped DB session."""
    db: Session = SessionLocal(bind=get_engine())
    try:
        yield db
    finally:
        db.close()
