"""Order service: the interface engine turns HL7 ORM^O01 orders into JSON and posts them here.

Run by docker compose. API docs: http://localhost:8000/docs
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from contextlib import asynccontextmanager
from typing import Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from checks import find_issues

DATABASE_URL = os.environ["DATABASE_URL"]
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



class Order(BaseModel):
    accession: str = Field(min_length=1)
    patient_id: str = Field(min_length=1)
    patient_name: str = Field(min_length=1)
    birth_date: str | None = None
    procedure_code: str | None = None
    procedure_text: str | None = None
    modality: str | None = None
    ordering_provider: str | None = None
    # HL7 ORC-1 order control: NW = new order, CA = cancel. Others are stored as an update.
    order_control: str = "NW"


class Resolution(BaseModel):
    by: str = Field(min_length=1)
    note: str = Field(min_length=1)


class AuditEvent(BaseModel):
    """Events reported by other systems. The service logs its own events directly."""
    actor: str = Field(min_length=1)
    action: Literal["study_received", "study_deidentified", "deidentify_blocked"]
    subject: str | None = None
    detail: dict = {}


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, autocommit=True)


def audit(db, actor: str, action: str, subject: str | None, detail: dict) -> None:
    db.execute("INSERT INTO audit_log (actor, action, subject, detail) VALUES (%s, %s, %s, %s)",
               (actor, action, subject, Jsonb(detail)))


def create_schema() -> None:
    for _ in range(30):  # Postgres can take a few seconds to accept connections on first start
        try:
            with connect() as conn:
                conn.execute(SCHEMA)
            return
        except psycopg.OperationalError:
            time.sleep(1)
    raise RuntimeError("could not reach the database")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_schema()
    yield


app = FastAPI(title="Radiology order service", lifespan=lifespan)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/orders")
def receive_order(order: Order) -> dict:
    status = "cancelled" if order.order_control.upper() == "CA" else "ordered"
    with connect() as conn, conn.transaction():
        conn.execute(
            """INSERT INTO orders (accession, patient_id, patient_name, birth_date, procedure_code,
                                   procedure_text, modality, ordering_provider, status)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (accession) DO UPDATE SET
                   patient_id = EXCLUDED.patient_id, patient_name = EXCLUDED.patient_name,
                   birth_date = EXCLUDED.birth_date, procedure_code = EXCLUDED.procedure_code,
                   procedure_text = EXCLUDED.procedure_text, modality = EXCLUDED.modality,
                   ordering_provider = EXCLUDED.ordering_provider, status = EXCLUDED.status,
                   updated_at = now()""",
            (order.accession, order.patient_id, order.patient_name, order.birth_date, order.procedure_code,
             order.procedure_text, order.modality, order.ordering_provider, status),
        )
        audit(conn, "interface-engine", f"order_{status}", order.accession,
              {"patient_id": order.patient_id, "procedure": order.procedure_text})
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
        new = 0
        for i in find_issues(studies, orders):
            cur.execute(
                """INSERT INTO study_issues (orthanc_id, study_uid, accession, issue, detail)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (orthanc_id, issue) DO NOTHING""",
                (i.orthanc_id, i.study_uid, i.accession, i.issue, i.detail),
            )
            new += cur.rowcount
        audit(cur, "checker", "checks_run", None, {"studies_checked": len(studies), "new_issues": new})
    return {"studies_checked": len(studies), "new_issues": new}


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
def read_audit(subject: str | None = None, limit: int = 100) -> list[dict]:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        if subject:
            return cur.execute("SELECT * FROM audit_log WHERE subject = %s ORDER BY id DESC LIMIT %s",
                               (subject, limit)).fetchall()
        return cur.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
