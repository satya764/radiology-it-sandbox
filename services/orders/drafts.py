"""Draft a fix note for a broken-study issue with an LLM. A person approves, edits or rejects it.

The model never closes an issue. It gets the minimum it needs (issue type, detail, accession
numbers, patient IDs, order status), never names or birth dates, and its answer is rejected if it
mentions an accession number or patient ID that wasn't in what it was given.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

# "ollama" runs a local model on this machine (free, nothing leaves it); "anthropic" calls Claude.
# `or` rather than a get() default: docker compose passes unset variables as empty strings.
PROVIDER = os.environ.get("DRAFT_PROVIDER") or "ollama"
MODEL = os.environ.get("DRAFT_MODEL") or ("qwen3:8b" if PROVIDER == "ollama" else "claude-haiku-5-5")
OLLAMA_URL = os.environ.get("OLLAMA_URL") or "http://host.docker.internal:11434"

# What an imaging team can actually do about each kind of issue. The model must pick from these.
ACTIONS = {
    "move_to_correct_patient": "Move the study to the patient on the order, in the PACS",
    "add_accession_from_ris": "Look up the exam in the RIS and add the missing accession number",
    "find_or_create_order": "Find the real order, or ask the ordering provider to place one",
    "review_cancelled_exam": "Ask the ordering provider whether the cancelled exam should be kept or voided",
    "fix_patient_id": "Correct the missing patient ID from the scanner worklist",
    "escalate": "Not enough information: send to the PACS administrator",
}

SYSTEM = """You help a hospital imaging team fix studies that don't match their orders.
You get one issue as JSON. Reply with JSON only, no prose, in this shape:
{"action": one of %s,
 "note": "2-3 sentences for the work queue: what is wrong, what to do, what to check after",
 "confidence": a number from 0 to 1}
Only mention accession numbers and patient IDs that appear in the issue. If unsure, use "escalate".""" % (
    ", ".join(f'"{a}"' for a in ACTIONS),
)

# Identifier formats used in this sandbox. A real deployment must swap in the hospital's own accession and
# MRN formats, or the invented-identifier check below quietly stops catching anything.
ACC = re.compile(r"\bACC-\d+\b")
PID = re.compile(r"\bSYN-\d+\b")


class DraftRejected(ValueError):
    """The model's answer failed a check; nothing is shown to the reviewer as a suggestion."""


@dataclass(frozen=True)
class Draft:
    action: str
    note: str
    confidence: float


def context(issue: dict, order: dict | None) -> dict:
    """What the model is allowed to see. No names, no birth dates."""
    ctx = {"issue": issue["issue"], "detail": issue["detail"], "accession": issue.get("accession")}
    if order is not None:
        ctx["order"] = {"accession": order["accession"], "patient_id": order["patient_id"],
                        "status": order["status"], "procedure": order.get("procedure_text")}
    return ctx


def parse(raw: str, ctx: dict) -> Draft:
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()  # reasoning models
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise DraftRejected("answer was not JSON") from err
    action, note, conf = data.get("action"), str(data.get("note") or "").strip(), data.get("confidence")
    if action not in ACTIONS:
        raise DraftRejected(f"unknown action {action!r}")
    if not note:
        raise DraftRejected("empty note")
    if not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        raise DraftRejected("confidence must be a number from 0 to 1")
    # Whole IDs, not substrings: "SYN-1" is not in the issue just because "SYN-10" is.
    given = json.dumps(ctx)
    known = set(ACC.findall(given) + PID.findall(given))
    invented = sorted({m for m in ACC.findall(note) + PID.findall(note) if m not in known})
    if invented:
        raise DraftRejected(f"note mentions identifiers that weren't in the issue: {', '.join(invented)}")
    return Draft(action, note, float(conf))


def ask_model(ctx: dict) -> str:
    """The real model call. Tests replace this."""
    return ask_ollama(ctx) if PROVIDER == "ollama" else ask_claude(ctx)


def ask_ollama(ctx: dict) -> str:
    import urllib.request

    body = {"model": MODEL, "stream": False, "format": "json", "think": False,
            "options": {"temperature": 0},
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": json.dumps(ctx)}]}
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)["message"]["content"]


def ask_claude(ctx: dict) -> str:
    import anthropic  # imported here so tests and the rest of the service don't need it

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    msg = client.messages.create(model=MODEL, max_tokens=400, system=SYSTEM,
                                 messages=[{"role": "user", "content": json.dumps(ctx)}])
    return "".join(block.text for block in msg.content if block.type == "text")
