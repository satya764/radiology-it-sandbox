"""A stuck order replayed after its cancel must not bring the order back.

Needs the sandbox database (see test_audit_log.py). Runs in CI."""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

if not os.environ.get("DATABASE_URL"):  # app.py reads it on import, so skip before importing
    pytest.skip("DATABASE_URL not set", allow_module_level=True)
psycopg = pytest.importorskip("psycopg")

import app as service  # noqa: E402

T0 = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


def hl7(t: datetime) -> str:
    return t.strftime("%Y%m%d%H%M%S")


def send(accession: str, control: str, sent: datetime | None, procedure: str = "CT CHEST") -> dict:
    return service.receive_order(service.Order(
        accession=accession, patient_id="SYN-9001", patient_name="TEST^REPLAY",
        procedure_text=procedure, order_control=control,
        message_time=hl7(sent) if sent else None))


def status(accession: str) -> str:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        return conn.execute("SELECT status FROM orders WHERE accession = %s", (accession,)).fetchone()[0]


def audit_actions(accession: str) -> list[str]:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute("SELECT action FROM audit_log WHERE subject = %s ORDER BY id", (accession,))
        return [r[0] for r in rows]


@pytest.fixture
def accession() -> str:
    return f"ACC-R{uuid.uuid4().hex[:6].upper()}"


def test_order_replayed_after_cancel_stays_cancelled(accession):
    send(accession, "NW", T0)
    send(accession, "CA", T0 + timedelta(minutes=5))
    reply = send(accession, "NW", T0)  # the stuck order, replayed late

    assert reply == {"accession": accession, "status": "cancelled", "ignored": True}
    assert status(accession) == "cancelled"
    assert audit_actions(accession) == ["order_ordered", "order_cancelled", "order_replay_ignored"]


def test_cancel_is_final_even_for_a_newer_order_message(accession):
    send(accession, "NW", T0)
    send(accession, "CA", T0 + timedelta(minutes=5))
    send(accession, "NW", T0 + timedelta(minutes=10))
    assert status(accession) == "cancelled"


def test_older_update_does_not_overwrite_newer_one(accession):
    send(accession, "NW", T0 + timedelta(minutes=5), procedure="CT CHEST W CONTRAST")
    send(accession, "XO", T0, procedure="CT CHEST")  # older change arriving late
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        text = conn.execute("SELECT procedure_text FROM orders WHERE accession = %s", (accession,)).fetchone()[0]
    assert text == "CT CHEST W CONTRAST"


def test_newer_update_and_duplicates_still_apply(accession):
    send(accession, "NW", T0)
    send(accession, "NW", T0)  # exact duplicate: same result, no error
    send(accession, "XO", T0 + timedelta(minutes=1), procedure="CT ABDOMEN")
    assert status(accession) == "ordered"
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        text = conn.execute("SELECT procedure_text FROM orders WHERE accession = %s", (accession,)).fetchone()[0]
    assert text == "CT ABDOMEN"


@pytest.mark.parametrize("raw, expected", [
    ("20261223090000", datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)),
    ("202612230900", datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)),
    ("20261223090000.1234-0600", datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)),
    ("", None),
    ("not a time", None),
])
def test_parse_hl7_time(raw, expected):
    assert service.parse_hl7_time(raw) == expected


def test_message_for_a_different_patient_is_refused_and_logged(accession):
    send(accession, "NW", T0)
    with pytest.raises(service.HTTPException) as err:
        service.receive_order(service.Order(
            accession=accession, patient_id="SYN-9999", patient_name="OTHER^PERSON",
            order_control="XO", message_time=hl7(T0 + timedelta(minutes=1))))
    assert err.value.status_code == 409
    assert err.value.detail["code"] == "patient_conflict"  # the engine turns this into AR, not AE
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        pid = conn.execute("SELECT patient_id FROM orders WHERE accession = %s", (accession,)).fetchone()[0]
    assert pid == "SYN-9001"
    assert audit_actions(accession) == ["order_ordered", "order_patient_conflict"]


@pytest.mark.parametrize("code", ["OC", "DC", "ca"])
def test_filler_cancel_and_discontinue_count_as_cancels(accession, code):
    send(accession, "NW", T0)
    send(accession, code, T0 + timedelta(minutes=1))
    assert status(accession) == "cancelled"
