"""Closing an issue doesn't fix the study: if the next check still finds it, it reopens.

Needs the sandbox database (see test_audit_log.py). Runs in CI."""

import os
import uuid

import pytest

if not os.environ.get("DATABASE_URL"):  # app.py reads it on import, so skip before importing
    pytest.skip("DATABASE_URL not set", allow_module_level=True)
psycopg = pytest.importorskip("psycopg")

from psycopg.rows import dict_row  # noqa: E402

import app as service  # noqa: E402
from checks import Issue  # noqa: E402


def save(issue: Issue) -> tuple[int, int]:
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        return service.save_issues(cur, [issue])


def row(issue: Issue) -> dict:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM study_issues WHERE orthanc_id = %s AND issue = %s",
                           (issue.orthanc_id, issue.issue)).fetchone()


@pytest.fixture
def issue() -> Issue:
    tag = uuid.uuid4().hex[:8]
    return Issue(f"orthanc-{tag}", f"1.2.3.{int(tag, 16)}", f"ACC-I{tag[:6].upper()}",
                 "patient_mismatch", "Images are for SYN-1, order is for SYN-2.")


def test_new_issue_is_queued_once(issue):
    assert save(issue) == (1, 0)
    assert save(issue) == (0, 0)  # still open: no duplicate, no reopen


def test_resolved_issue_still_present_is_reopened_and_logged(issue):
    save(issue)
    issue_id = row(issue)["id"]
    service.resolve_issue(issue_id, service.Resolution(by="pytest", note="closed without fixing"))
    assert row(issue)["resolved_at"] is not None

    assert save(issue) == (0, 1)
    assert row(issue)["resolved_at"] is None
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        detail = conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'issue_reopened' AND detail->>'issue_id' = %s",
            (str(issue_id),)).fetchone()[0]
    assert detail["previous_note"] == "closed without fixing"
