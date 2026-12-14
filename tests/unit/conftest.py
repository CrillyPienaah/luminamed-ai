"""Shared test fixtures.

The report store is process-global: ``get_engine()`` caches an engine built
from ``settings.database_url`` on first use. Without this, any test that starts
the FastAPI lifespan writes a real ``luminamed.db`` into the repository and the
tests share state with each other.
"""
import pytest

from apps.api.app.config import get_settings
from services.storage import database


@pytest.fixture(autouse=True)
def isolated_report_store(monkeypatch):
    """Point the store at a throwaway in-memory database for one test."""
    database.reset_engine()
    monkeypatch.setattr(get_settings(), "database_url", "sqlite://")
    yield
    database.reset_engine()
