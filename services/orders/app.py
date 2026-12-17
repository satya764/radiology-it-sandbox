"""Order service: the interface engine turns HL7 ORM^O01 orders into JSON and posts them here.

Run by docker compose. API docs: http://localhost:8000/docs
"""

from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ["DATABASE_URL"]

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


def connect() -> psycopg.Connection:
    return psycopg.connect(DATABASE_URL, autocommit=True)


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
    with connect() as conn:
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
