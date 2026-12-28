"""Order service: the interface engine turns HL7 ORM^O01 orders into JSON and posts them here.

Run by docker compose. API docs: http://localhost:8000/docs
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

import drafts
from checks import find_issues

DATABASE_URL = os.environ["DATABASE_URL"]  # the service's own login
# The database owner, used only to create tables and the service's login. When set, the service
# logs in as a separate role that can add and read audit rows but can't drop or switch off the
# triggers that keep the audit log append-only. Unset: one login does both (quick local runs).
ADMIN_DATABASE_URL = os.environ.get("ADMIN_DATABASE_URL")
ORTHANC_URL = os.environ.get("ORTHANC_URL", "http://orthanc:8042")

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    accession         TEXT PRIMARY KEY,
    patient_id        TEXT NOT NULL,
    patient_name      TEXT NOT NULL,
    birth_date        TEXT,
    procedure_code    TEXT,
    procedure_text    TEXT,
    modality          TEXT,
    ordering_provider TEXT,
    status            TEXT NOT NULL DEFAULT 'ordered',
    received_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- When the EHR sent the message that last changed this order (HL7 MSH-7). A replayed older
-- message must not overwrite a newer one, e.g. a stuck order replayed after its cancel.
ALTER TABLE orders ADD COLUMN IF NOT EXISTS message_time TIMESTAMPTZ;
-- MSH-10 of the last message applied. A sender that never got our reply resends the same
-- message with the same control ID; that resend is recorded as a duplicate, not a new order.
ALTER TABLE orders ADD COLUMN IF NOT EXISTS message_control_id TEXT;

-- Work queue for the imaging team: one row per problem per study. Re-running the check
-- doesn't add duplicates; a fixed problem is closed by hand with a note.
CREATE TABLE IF NOT EXISTS study_issues (
    id            SERIAL PRIMARY KEY,
    orthanc_id    TEXT NOT NULL,
    study_uid     TEXT NOT NULL,
    accession     TEXT,
    issue         TEXT NOT NULL,
    detail        TEXT NOT NULL,
    found_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at   TIMESTAMPTZ,
    resolved_note TEXT,
    UNIQUE (orthanc_id, issue)
);

-- AI-drafted fix notes. The model only suggests; a named person approves, edits or rejects.
CREATE TABLE IF NOT EXISTS issue_drafts (
    id          SERIAL PRIMARY KEY,
    issue_id    INT NOT NULL REFERENCES study_issues(id),
    model       TEXT NOT NULL,
    action      TEXT NOT NULL,
    note        TEXT NOT NULL,
    confidence  REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending, approved, edited, rejected
    decided_by  TEXT,
    final_note  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at  TIMESTAMPTZ
);

-- Who did what to which order or study. Rows can be added, never changed or removed:
-- the triggers below reject UPDATE, DELETE and TRUNCATE, even from the table owner.
CREATE TABLE IF NOT EXISTS audit_log (
    id      BIGSERIAL PRIMARY KEY,
    at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    subject TEXT,
    detail  JSONB NOT NULL DEFAULT '{}'
);
CREATE OR REPLACE FUNCTION audit_log_reject() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % not allowed', TG_OP;
END $$;
CREATE OR REPLACE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_reject();
CREATE OR REPLACE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject();
"""



CANCEL_CODES = {"CA", "OC", "DC"}


class Order(BaseModel):
    accession: str = Field(min_length=1)
    patient_id: str = Field(min_length=1)
    patient_name: str = Field(min_length=1)
    birth_date: str | None = None
    procedure_code: str | None = None
    procedure_text: str | None = None
    modality: str | None = None
    ordering_provider: str | None = None
    # HL7 ORC-1 order control: NW = new order; CA, OC, DC = cancelled (by the placer, by the filler,
    # discontinued). Others are stored as an update.
    order_control: str = "NW"
    # HL7 MSH-7, when the EHR sent the message: YYYYMMDDHHMM[SS[.S...]][+/-ZZZZ]
    message_time: str | None = None
    message_control_id: str | None = None


class Resolution(BaseModel):
    by: str = Field(min_length=1)
    note: str = Field(min_length=1)


class Decision(BaseModel):
    by: str = Field(min_length=1)
    decision: Literal["approve", "edit", "reject"]
    note: str | None = None  # required for edit (the corrected note) and reject (why)


class AuditEvent(BaseModel):
    """Events reported by other systems. The service logs its own events directly."""
    actor: str = Field(min_length=1)
    action: Literal["study_received", "study_deidentified", "deidentify_blocked"]
    subject: str | None = None
    detail: dict = {}


def parse_hl7_time(ts: str | None) -> datetime | None:
    """HL7 v2 timestamp to datetime. No offset given: treated as UTC. Unreadable: None."""
    if not ts:
        return None
    zone = timezone.utc
    for sign in "+-":
        if sign in ts[8:]:
            ts, offset = ts[:ts.rindex(sign)], ts[ts.rindex(sign):]
            try:
                zone = datetime.strptime(offset, "%z").tzinfo
            except ValueError:
                return None
            break
    ts = ts.split(".")[0]
    for fmt in ("%Y%m%d%H%M%S", "%Y%m%d%H%M", "%Y%m%d"):
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=zone)
        except ValueError:
            continue
    return None


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, autocommit=True)


def audit(db, actor: str, action: str, subject: str | None, detail: dict) -> None:
    db.execute("INSERT INTO audit_log (actor, action, subject, detail) VALUES (%s, %s, %s, %s)",
               (actor, action, subject, Jsonb(detail)))


def create_schema() -> None:
    for _ in range(30):  # Postgres can take a few seconds to accept connections on first start
        try:
            with psycopg.connect(ADMIN_DATABASE_URL or DATABASE_URL, autocommit=True) as conn:
                conn.execute(SCHEMA)
                if ADMIN_DATABASE_URL:
                    create_service_role(conn)
            return
        except psycopg.OperationalError:
            time.sleep(1)
    raise RuntimeError("could not reach the database")


def create_service_role(conn) -> None:
    """The service's login: read and write orders and issues, add and read audit rows. Not the
    owner of any table, so it can't drop the audit log or switch off its triggers."""
    info = conninfo_to_dict(DATABASE_URL)
    role, password = info["user"], info.get("password")
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password)))
    r = sql.Identifier(role)
    for stmt in (
        "GRANT CONNECT ON DATABASE {db} TO {r}",
        "GRANT USAGE ON SCHEMA public TO {r}",
        "GRANT SELECT, INSERT, UPDATE ON orders, study_issues, issue_drafts TO {r}",
        "GRANT SELECT, INSERT ON audit_log TO {r}",
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {r}",
    ):
        conn.execute(sql.SQL(stmt).format(db=sql.Identifier(conn.info.dbname), r=r))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("SKIP_SCHEMA") != "1":  # docker compose sets up the schema in db-init instead
        create_schema()
    yield


app = FastAPI(title="Radiology order service", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    """Healthy only if orders can actually be saved: "ok" without checking the database would
    be the same mistake as acknowledging an order before it's written."""
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error as err:
        raise HTTPException(status_code=503, detail=f"Database not reachable: {err}") from err
    return {"status": "ok", "database": "ok"}


@app.post("/orders")
def receive_order(order: Order) -> dict:
    status = "cancelled" if order.order_control.strip().upper() in CANCEL_CODES else "ordered"
    sent = parse_hl7_time(order.message_time)
    with connect() as conn, conn.transaction():
        control_id = (order.message_control_id or "").strip() or None
        if control_id:
            # Same message again (our reply was lost and the sender retried): already applied,
            # so change nothing and log it as a resend rather than a second new order.
            seen = conn.execute(
                "SELECT status FROM orders WHERE accession = %s AND message_control_id = %s FOR UPDATE",
                (order.accession, control_id)).fetchone()
            if seen:
                audit(conn, "interface-engine", "order_duplicate_ignored", order.accession,
                      {"message_control_id": control_id, "current_status": seen[0]})
                return {"accession": order.accession, "status": seen[0], "duplicate": True}
        # The upsert covers duplicates. The WHERE covers replays: a cancelled order stays
        # cancelled, and a message older than the one already applied changes nothing. It also
        # never moves an order to a different patient: that needs a person, not an update.
        applied = conn.execute(
            """INSERT INTO orders (accession, patient_id, patient_name, birth_date, procedure_code,
                                   procedure_text, modality, ordering_provider, status, message_time,
                                   message_control_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (accession) DO UPDATE SET
                   patient_id = EXCLUDED.patient_id, patient_name = EXCLUDED.patient_name,
                   birth_date = EXCLUDED.birth_date, procedure_code = EXCLUDED.procedure_code,
                   procedure_text = EXCLUDED.procedure_text, modality = EXCLUDED.modality,
                   ordering_provider = EXCLUDED.ordering_provider, status = EXCLUDED.status,
                   message_time = EXCLUDED.message_time,
                   message_control_id = EXCLUDED.message_control_id, updated_at = now()
               WHERE orders.patient_id = EXCLUDED.patient_id
                 AND orders.status <> 'cancelled'
                 AND (orders.message_time IS NULL OR EXCLUDED.message_time IS NULL
                      OR EXCLUDED.message_time >= orders.message_time)
               RETURNING accession""",
            (order.accession, order.patient_id, order.patient_name, order.birth_date, order.procedure_code,
             order.procedure_text, order.modality, order.ordering_provider, status, sent, control_id),
        ).fetchone()
        conflict = False
        if applied is None:
            current = conn.execute("SELECT status, message_time, patient_id FROM orders WHERE accession = %s",
                                   (order.accession,)).fetchone()
            if current[2] != order.patient_id:
                # Same accession, different patient: a reused accession or a registration error.
                # Logged here (committed below), then refused so the engine sends AE.
                audit(conn, "interface-engine", "order_patient_conflict", order.accession,
                      {"order_control": order.order_control, "message_time": order.message_time,
                       "stored_patient_id": current[2], "incoming_patient_id": order.patient_id})
                conflict = True
            else:
                # Still a success for the engine: the message was read and deliberately not
                # applied, so retrying it would change nothing. The audit log records the skip.
                audit(conn, "interface-engine", "order_replay_ignored", order.accession,
                      {"order_control": order.order_control, "message_time": order.message_time,
                       "current_status": current[0],
                       "current_message_time": current[1].isoformat() if current[1] else None})
                return {"accession": order.accession, "status": current[0], "ignored": True}
        else:
            audit(conn, "interface-engine", f"order_{status}", order.accession,
                  {"patient_id": order.patient_id, "procedure": order.procedure_text})
    if conflict:
        # "code" tells the engine this is permanent: it replies AR (don't resend) instead of AE,
        # so one bad message can't sit at the front of the sender's queue forever.
        raise HTTPException(status_code=409, detail={
            "code": "patient_conflict",
            "message": f"Order {order.accession} belongs to a different patient. Not applied; "
                       "check the accession number with the ordering system."})
    return {"accession": order.accession, "status": status}


@app.get("/orders")
def list_orders() -> list[dict]:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM orders ORDER BY received_at DESC").fetchall()


@app.get("/orders/{accession}")
def get_order(accession: str) -> dict:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM orders WHERE accession = %s", (accession,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No order with that accession number.")
    return row


@app.post("/checks/run")
def run_checks() -> dict:
    """Compare every study in the PACS against the orders table and queue new problems."""
    try:
        with urllib.request.urlopen(f"{ORTHANC_URL}/studies?expand", timeout=30) as r:
            studies = json.load(r)
    except OSError as err:
        raise HTTPException(status_code=502, detail=f"PACS not reachable: {err}") from err
    with connect() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        orders = {row["accession"]: row for row in cur.execute("SELECT * FROM orders").fetchall()}
        new, reopened = save_issues(cur, find_issues(studies, orders))
        audit(cur, "checker", "checks_run", None,
              {"studies_checked": len(studies), "new_issues": new, "reopened_issues": reopened})
    return {"studies_checked": len(studies), "new_issues": new, "reopened_issues": reopened}


def save_issues(cur, issues) -> tuple[int, int]:
    """Queue new problems. A problem marked resolved that the check still finds is reopened:
    closing the ticket doesn't fix the study. Open problems already queued are left alone."""
    new = reopened = 0
    for i in issues:
        row = cur.execute(
            """INSERT INTO study_issues (orthanc_id, study_uid, accession, issue, detail)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (orthanc_id, issue) DO UPDATE SET
                   resolved_at = NULL, resolved_note = NULL, detail = EXCLUDED.detail, found_at = now()
               WHERE study_issues.resolved_at IS NOT NULL
               RETURNING id, (xmax = 0) AS inserted,
                   (SELECT resolved_note FROM study_issues WHERE orthanc_id = %s AND issue = %s) AS old_note""",
            (i.orthanc_id, i.study_uid, i.accession, i.issue, i.detail, i.orthanc_id, i.issue),
        ).fetchone()
        if row is None:  # already open
            continue
        if row["inserted"]:
            new += 1
        else:
            reopened += 1
            audit(cur, "checker", "issue_reopened", i.accession,
                  {"issue_id": row["id"], "issue": i.issue, "previous_note": row["old_note"]})
    return new, reopened


@app.get("/issues")
def list_issues(include_resolved: bool = False) -> list[dict]:
    where = "" if include_resolved else "WHERE resolved_at IS NULL"
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(f"SELECT * FROM study_issues {where} ORDER BY found_at, id").fetchall()


@app.post("/issues/{issue_id}/resolve")
def resolve_issue(issue_id: int, body: Resolution) -> dict:
    with connect() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM study_issues WHERE id = %s FOR UPDATE", (issue_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No issue with that id.")
        if row["resolved_at"] is not None:
            raise HTTPException(status_code=409, detail="Issue is already resolved.")
        cur.execute(
            "UPDATE study_issues SET resolved_at = now(), resolved_note = %s WHERE id = %s", (body.note, issue_id)
        )
        audit(cur, body.by, "issue_resolved", row["accession"],
              {"issue_id": issue_id, "issue": row["issue"], "note": body.note})
    return {"id": issue_id, "resolved": True}


@app.post("/audit")
def record_event(event: AuditEvent) -> dict:
    with connect() as conn:
        audit(conn, event.actor, event.action, event.subject, event.detail)
    return {"recorded": True}


@app.get("/audit")
def read_audit(subject: str | None = None, limit: int = Query(100, ge=1, le=1000)) -> list[dict]:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        if subject:
            return cur.execute("SELECT * FROM audit_log WHERE subject = %s ORDER BY id DESC LIMIT %s",
                               (subject, limit)).fetchall()
        return cur.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT %s", (limit,)).fetchall()


@app.post("/issues/{issue_id}/draft")
def draft_fix(issue_id: int) -> dict:
    """Ask the model for a suggested fix. The issue stays open until a person decides."""
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        issue = cur.execute("SELECT * FROM study_issues WHERE id = %s", (issue_id,)).fetchone()
        if issue is None:
            raise HTTPException(status_code=404, detail="No issue with that id.")
        if issue["resolved_at"] is not None:
            raise HTTPException(status_code=409, detail="Issue is already resolved.")
        order = None
        if issue["accession"]:
            order = cur.execute("SELECT * FROM orders WHERE accession = %s", (issue["accession"],)).fetchone()
    ctx = drafts.context(issue, order)
    try:
        raw = drafts.ask_model(ctx)
    except Exception as err:  # no key, network, rate limit: the human queue still works without AI
        raise HTTPException(status_code=503, detail=f"Drafting unavailable: {err}") from err
    try:
        d = drafts.parse(raw, ctx)
    except drafts.DraftRejected as err:
        with connect() as conn:  # logged outside any transaction so the 422 below can't roll it back
            audit(conn, "drafter", "draft_rejected_by_check", issue["accession"],
                  {"issue_id": issue_id, "reason": str(err), "model": drafts.MODEL})
        raise HTTPException(status_code=422, detail=f"Draft failed checks: {err}") from err
    with connect() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """INSERT INTO issue_drafts (issue_id, model, action, note, confidence)
               VALUES (%s, %s, %s, %s, %s) RETURNING id""",
            (issue_id, drafts.MODEL, d.action, d.note, d.confidence),
        ).fetchone()
        audit(cur, "drafter", "draft_created", issue["accession"],
              {"issue_id": issue_id, "draft_id": row["id"], "action": d.action, "confidence": d.confidence,
               "model": drafts.MODEL})
    return {"draft_id": row["id"], "issue_id": issue_id, "action": d.action,
            "action_text": drafts.ACTIONS[d.action], "note": d.note, "confidence": d.confidence,
            "status": "pending"}


@app.get("/issues/{issue_id}/drafts")
def list_drafts(issue_id: int) -> list[dict]:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT * FROM issue_drafts WHERE issue_id = %s ORDER BY id", (issue_id,)).fetchall()


@app.post("/drafts/{draft_id}/decide")
def decide_draft(draft_id: int, body: Decision) -> dict:
    """approve: close the issue with the AI note. edit: close it with the person's note.
    reject: keep the issue open and record why."""
    if body.decision in ("edit", "reject") and not (body.note or "").strip():
        raise HTTPException(status_code=422, detail=f"A note is required to {body.decision}.")
    with connect() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        d = cur.execute("SELECT * FROM issue_drafts WHERE id = %s FOR UPDATE", (draft_id,)).fetchone()
        if d is None:
            raise HTTPException(status_code=404, detail="No draft with that id.")
        if d["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"Draft was already {d['status']}.")
        issue = cur.execute("SELECT * FROM study_issues WHERE id = %s FOR UPDATE", (d["issue_id"],)).fetchone()
        if issue["resolved_at"] is not None:
            raise HTTPException(status_code=409, detail="Issue is already resolved.")
        status = {"approve": "approved", "edit": "edited", "reject": "rejected"}[body.decision]
        final = d["note"] if body.decision == "approve" else body.note.strip()
        cur.execute("UPDATE issue_drafts SET status = %s, decided_by = %s, final_note = %s, decided_at = now() "
                    "WHERE id = %s", (status, body.by, final, draft_id))
        if body.decision != "reject":
            cur.execute("UPDATE study_issues SET resolved_at = now(), resolved_note = %s WHERE id = %s",
                        (final, issue["id"]))
        audit(cur, body.by, f"draft_{status}", issue["accession"],
              {"issue_id": issue["id"], "draft_id": draft_id, "ai_note": d["note"], "final_note": final})
    return {"draft_id": draft_id, "status": status, "issue_resolved": body.decision != "reject"}
