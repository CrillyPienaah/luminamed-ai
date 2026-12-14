"""Database engine and session management."""
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from apps.api.app.config import get_settings
from services.storage.models import Base


_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def normalise_database_url(url: str) -> str:
    """Make a provider-supplied URL usable by SQLAlchemy.

    Railway and Heroku hand out ``postgres://``, a scheme SQLAlchemy dropped in
    1.4 and now rejects outright.
    """
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def _is_in_memory_sqlite(url: str) -> bool:
    """True for ``sqlite://`` and ``sqlite:///:memory:``."""
    if not url.startswith("sqlite"):
        return False
    _, _, target = url.partition("://")
    return target.strip("/") in ("", ":memory:")


def get_engine() -> Engine:
    """Return the process-wide engine, creating it on first use."""
    global _engine
    if _engine is None:
        settings = get_settings()
        url = normalise_database_url(settings.database_url)

        kwargs: dict = {"pool_pre_ping": True, "future": True}
        if url.startswith("sqlite"):
            # Streamlit and FastAPI both touch the session from worker threads.
            kwargs["connect_args"] = {"check_same_thread": False}
            kwargs.pop("pool_pre_ping")
            if _is_in_memory_sqlite(url):
                # An in-memory database lives inside its connection. The default
                # pool hands out a new connection per thread, and FastAPI runs
                # sync routes on a thread pool, so each request would otherwise
                # see an empty database.
                kwargs["poolclass"] = StaticPool

        _engine = create_engine(url, **kwargs)
    return _engine


def get_session_factory() -> sessionmaker:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(), expire_on_commit=False, future=True
        )
    return _session_factory


def init_db() -> None:
    """Create tables that do not yet exist.

    Adequate while the schema is new and there is no stored data. Before any
    real study is kept, this needs to move to Alembic migrations: create_all
    adds missing tables but will not alter an existing one, so a column change
    would silently fail to apply.
    """
    Base.metadata.create_all(bind=get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session scope; commits on success, rolls back on error."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine() -> None:
    """Drop the cached engine and session factory. Used by tests."""
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
