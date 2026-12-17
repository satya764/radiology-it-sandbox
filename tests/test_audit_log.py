"""Proves the audit log can't be edited. Needs the sandbox database running:

DATABASE_URL=postgresql://radiology:sandbox-only@localhost:5432/radiology \\
    uvx --with pydicom --with "psycopg[binary]" pytest -q
"""

import os

import pytest

psycopg = pytest.importorskip("psycopg")
URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL not set; start the sandbox to run")


@pytest.fixture
def db():
    """A connection and the id of a fresh row. The row stays forever: that's the point."""
    with psycopg.connect(URL, autocommit=True) as conn:
        row_id = conn.execute(
            "INSERT INTO audit_log (actor, action, subject) VALUES ('pytest', 'test_event', 'TEST') RETURNING id"
        ).fetchone()[0]
        yield conn, row_id


@pytest.mark.parametrize("sql", [
    "UPDATE audit_log SET actor = 'someone else' WHERE id = %s",
    "DELETE FROM audit_log WHERE id = %s",
])
def test_rows_cannot_be_changed_or_removed(db, sql):
    conn, row_id = db
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute(sql, (row_id,))


def test_table_cannot_be_truncated(db):
    conn, _ = db
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        conn.execute("TRUNCATE audit_log")


def test_row_survives_the_attempts(db):
    conn, row_id = db
    for sql in ("UPDATE audit_log SET actor = 'x' WHERE id = %s", "DELETE FROM audit_log WHERE id = %s"):
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute(sql, (row_id,))
    assert conn.execute("SELECT actor FROM audit_log WHERE id = %s", (row_id,)).fetchone() == ("pytest",)
