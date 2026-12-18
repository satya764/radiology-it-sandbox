"""The review flow end to end against Postgres, with the model replaced by canned answers.

Runs in CI and locally with DATABASE_URL set (see test_audit_log.py)."""

import json
import os
import uuid

import pytest

if not os.environ.get("DATABASE_URL"):  # app.py reads it on import, so skip before importing
    pytest.skip("DATABASE_URL not set", allow_module_level=True)
pytest.importorskip("psycopg")
pytest.importorskip("httpx2")

import app as service  # noqa: E402
import drafts  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client():
    with TestClient(service.app) as c:
        yield c


@pytest.fixture
def issue(client):
    """A fresh open issue with no order behind it."""
    acc = f"ACC-T{uuid.uuid4().hex[:6].upper()}"
    with service.connect() as conn:
        row = conn.execute(
            """INSERT INTO study_issues (orthanc_id, study_uid, accession, issue, detail)
               VALUES (%s, %s, %s, 'no_matching_order', %s) RETURNING id""",
            (uuid.uuid4().hex, "1.2.3", acc, f"No order with accession {acc}."),
        ).fetchone()
    return row[0], acc


def model_says(monkeypatch, **data):
    monkeypatch.setattr(drafts, "ask_model", lambda ctx: json.dumps(data))


def actions(client, acc):
    return [r["action"] for r in client.get("/audit", params={"subject": acc}).json()]


def test_approve_closes_issue_with_ai_note(client, issue, monkeypatch):
    issue_id, acc = issue
    model_says(monkeypatch, action="find_or_create_order", confidence=0.7,
               note=f"No order exists for {acc}. Ask the ordering provider to place one.")
    d = client.post(f"/issues/{issue_id}/draft").json()
    assert d["status"] == "pending"
    assert issue_id in [i["id"] for i in client.get("/issues").json()]  # still open until a person decides

    r = client.post(f"/drafts/{d['draft_id']}/decide", json={"by": "tech-1", "decision": "approve"})
    assert r.json()["issue_resolved"] is True
    assert issue_id not in [i["id"] for i in client.get("/issues").json()]
    assert actions(client, acc)[:2] == ["draft_approved", "draft_created"]


def test_edit_closes_issue_with_the_persons_note(client, issue, monkeypatch):
    issue_id, acc = issue
    model_says(monkeypatch, action="escalate", confidence=0.3, note="Unclear, send to PACS admin.")
    d = client.post(f"/issues/{issue_id}/draft").json()
    client.post(f"/drafts/{d['draft_id']}/decide", json={"by": "tech-1", "decision": "edit",
                                                         "note": "Order found in RIS under a typo; fixed."})
    resolved = [i for i in client.get("/issues", params={"include_resolved": True}).json() if i["id"] == issue_id]
    assert resolved[0]["resolved_note"] == "Order found in RIS under a typo; fixed."


def test_reject_keeps_issue_open(client, issue, monkeypatch):
    issue_id, acc = issue
    model_says(monkeypatch, action="review_cancelled_exam", confidence=0.9, note="Ask about the cancelled exam.")
    d = client.post(f"/issues/{issue_id}/draft").json()
    r = client.post(f"/drafts/{d['draft_id']}/decide",
                    json={"by": "tech-1", "decision": "reject", "note": "Nothing was cancelled; wrong action."})
    assert r.json()["issue_resolved"] is False
    assert issue_id in [i["id"] for i in client.get("/issues").json()]
    again = client.post(f"/drafts/{d['draft_id']}/decide", json={"by": "tech-2", "decision": "approve"})
    assert again.status_code == 409


def test_hallucinated_identifier_never_reaches_the_queue(client, issue, monkeypatch):
    issue_id, acc = issue
    model_says(monkeypatch, action="move_to_correct_patient", confidence=0.95, note="Move it to SYN-0042.")
    r = client.post(f"/issues/{issue_id}/draft")
    assert r.status_code == 422 and "SYN-0042" in r.json()["detail"]
    assert client.get(f"/issues/{issue_id}/drafts").json() == []
    assert actions(client, acc)[0] == "draft_rejected_by_check"


def test_no_model_available_means_503_and_queue_still_works(client, issue, monkeypatch):
    issue_id, _ = issue
    monkeypatch.setattr(drafts, "ask_model", lambda ctx: (_ for _ in ()).throw(RuntimeError("no API key")))
    assert client.post(f"/issues/{issue_id}/draft").status_code == 503
    r = client.post(f"/issues/{issue_id}/resolve", json={"by": "tech-1", "note": "Fixed by hand."})
    assert r.json()["resolved"] is True
