"""Proves the audit log can't be edited. Needs the sandbox database running:

ADMIN_DATABASE_URL=postgresql://radiology:sandbox-only@localhost:5432/radiology \\
DATABASE_URL=postgresql://orders_app:sandbox-only@localhost:5432/radiology \\
    uvx --with pydicom --with "psycopg[binary]" pytest -q

The triggers are checked as the database owner (ADMIN_DATABASE_URL): even it can't change a row.
The service's own login (DATABASE_URL) can't even switch the triggers off.
"""

import os

import pytest

psycopg = pytest.importorskip("psycopg")
URL = os.environ.get("ADMIN_DATABASE_URL") or os.environ.get("DATABASE_URL")
APP_URL = os.environ.get("DATABASE_URL")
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


needs_app_role = pytest.mark.skipif(
    not os.environ.get("ADMIN_DATABASE_URL"), reason="service and owner use the same login; set ADMIN_DATABASE_URL")


@needs_app_role
@pytest.mark.parametrize("sql", [
    "ALTER TABLE audit_log DISABLE TRIGGER ALL",
    "DROP TRIGGER audit_log_no_change ON audit_log",
    "DROP TABLE audit_log",
    "DELETE FROM audit_log",
    "UPDATE audit_log SET actor = 'x'",
])
def test_service_login_cannot_get_around_the_triggers(sql):
    with psycopg.connect(APP_URL, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)


@needs_app_role
def test_service_login_can_still_add_and_read_audit_rows():
    with psycopg.connect(APP_URL, autocommit=True) as conn:
        row_id = conn.execute("INSERT INTO audit_log (actor, action, subject) VALUES ('pytest', 'test_event', 'TEST') "
                              "RETURNING id").fetchone()[0]
        assert conn.execute("SELECT actor FROM audit_log WHERE id = %s", (row_id,)).fetchone() == ("pytest",)
