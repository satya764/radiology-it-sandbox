"""/health must check the database, not just answer: a health check that says "ok" while
orders can't be saved is the same mistake as an ACK sent before the save. Runs in CI."""

import os

import pytest

if not os.environ.get("DATABASE_URL"):  # app.py reads it on import, so skip before importing
    pytest.skip("DATABASE_URL not set", allow_module_level=True)
pytest.importorskip("psycopg")

import app as service  # noqa: E402


def test_health_is_ok_when_the_database_answers():
    assert service.health() == {"status": "ok", "database": "ok"}


def test_health_fails_when_the_database_is_down(monkeypatch):
    monkeypatch.setattr(service, "DATABASE_URL", "postgresql://nobody@/none?host=/nonexistent&port=1")
    with pytest.raises(service.HTTPException) as err:
        service.health()
    assert err.value.status_code == 503
