# Radiology IT sandbox

[![tests](https://github.com/satya764/radiology-it-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/satya764/radiology-it-sandbox/actions/workflows/ci.yml)

A hospital radiology workflow on one machine: order to image to radiologist, with broken-study
detection, DICOM de-identification and an audit trail. When a study doesn't match its order, a local
language model drafts the fix and a named person approves, edits or rejects it.

**Synthetic data only: no PHI, no real patient images.** Every image is built from pydicom's
bundled test file, and every name, ID and date is made up.

```mermaid
flowchart LR
    EHR["Fake EHR<br/>send_order.py"] -- "HL7 ORM^O01<br/>MLLP :6661" --> OIE["Interface engine<br/>Open Integration Engine"]
    OIE -- "JSON POST" --> API["Orders API<br/>FastAPI"]
    API --- DB[("Postgres<br/>orders, issues,<br/>audit_log")]
    SCAN["Scanner<br/>seed_studies.py"] -- "DICOM" --> PACS["PACS<br/>Orthanc"]
    PACS --- OHIF["OHIF viewer"]
    PACS -- "study received" --> API
    API -- "checks/run" --> PACS
    API -- "draft a fix" --> LLM["Local LLM<br/>Ollama"]
    LLM -- "approve / edit / reject" --> TECH["Imaging tech"]
    PACS -- "anonymize" --> DEID["deidentify.py<br/>+ leak check"]
    DEID --> EXP["exports/"]
```

## Run the whole thing

Needs Docker, [uv](https://docs.astral.sh/uv/) and Python 3.

```
scripts/demo.sh
```

Starts a clean sandbox (this wipes earlier sandbox data), loads the HL7 channel, sends orders,
sends good and broken studies, runs the check, fixes one issue, exports one study for research
and prints its audit trail. Takes about a minute, most of it waiting for the engine to start.

<img src="docs/demo.gif" alt="scripts/demo.sh running end to end" width="720">

A seeded CT study in the OHIF viewer:

<img src="docs/ohif-viewer.png" alt="Synthetic CT study open in the OHIF viewer" width="720">

The OHIF study list after the demo. The mistakes are visible if you know where to look: Jane Doe
has a study filed under Richard Roe's accession ACC-1002, and Richard has a CT chest with no
accession at all. The checker finds these without anyone reading the list.

<img src="docs/ohif-study-list.png" alt="OHIF study list with a mismatched and a missing accession number" width="720">

The parts that handle failure: four kinds of broken study caught, a research export checked for
leaks, and Postgres refusing to delete the audit trail.

<img src="docs/failure-handling.png" alt="Broken-study queue, leak-checked export, audit log refusing DELETE" width="720">

- OHIF viewer: http://localhost:8042/ohif/
- Orthanc (PACS): http://localhost:8042/ui/app/
- Orders API docs: http://localhost:8000/docs
- Interface engine admin: `python3 scripts/admin_client.py` (needs Java 17), server
  `https://127.0.0.1:8443`, login `admin` / `admin` on a fresh sandbox

To load the HL7 channel without the demo: `scripts/load_channel.sh`.

## How each piece works

### Send an order

```
python3 scripts/send_order.py                 # new order ACC-1004, expect MSA|AA
python3 scripts/send_order.py --cancel        # cancel it
curl -s http://localhost:8000/orders/ACC-1004
```

Flow: fake EHR sends ORM^O01 over MLLP (port 6661) > engine maps PID/ORC/OBR to JSON >
HTTP POST to the orders API > Postgres. The engine only ACKs `AA` after the API accepts the
order. If the API is down the sender gets `AE` and the message stays in the engine as errored.

### Check for broken studies

Compares every study in the PACS with the orders table and queues what doesn't line up:
`missing_accession`, `no_matching_order`, `patient_mismatch`, `order_cancelled`, `missing_patient_id`.

```
uv run scripts/seed_studies.py --broken       # 4 studies with scanner-side mistakes
curl -s -X POST http://localhost:8000/checks/run
curl -s http://localhost:8000/issues
curl -s -X POST http://localhost:8000/issues/1/resolve -H 'Content-Type: application/json' \
     -d '{"by": "imaging-tech-1", "note": "Merged into correct patient in PACS"}'
```

Re-running the check doesn't duplicate issues.

### AI-drafted fixes, approved by a person

A language model can suggest how to fix an issue in the queue. It never closes one: a named person
approves the note, edits it, or rejects it, and every step lands in the audit log.

```
curl -s -X POST http://localhost:8000/issues/2/draft            # model suggests an action and a note
curl -s -X POST http://localhost:8000/drafts/1/decide -H 'Content-Type: application/json' \
     -d '{"by": "imaging-tech-1", "decision": "approve"}'      # or "edit" / "reject" with a "note"
```

What keeps the model in bounds:

- It sees the issue type, detail, accession numbers, patient IDs and order status. Never names
  or birth dates (tested).
- It must pick one action from a fixed list (move to correct patient, add accession from RIS,
  find or create order, review cancelled exam, fix patient ID, escalate).
- If its note mentions an accession number or patient ID that wasn't in the issue, the draft is
  thrown out before anyone sees it, and the rejection is logged.
- No API key, timeout or outage returns 503. The queue still works by hand.

By default it runs a local model through [Ollama](https://ollama.com) (`ollama pull qwen3:8b`), so
nothing leaves the machine, the way many hospitals want it. To use Claude instead, set
`DRAFT_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` in `.env` (see `.env.example`).

### De-identify a study for research

```
uv run scripts/deidentify.py ACC-1001
```

Orthanc anonymizes the study (PS3.15 Table E.1-1 basic profile). Then `scripts/leakcheck.py`
checks every file on its own terms: the original name, ID, birth date, accession number and staff
names must not appear in any tag, nested sequence, private tag or file meta; every instance UID
must be new; the file must say `PatientIdentityRemoved = YES`; and anything flagged with text
burned into the pixels is refused. One leak and nothing is exported. The anonymized copy is
deleted from the PACS either way.

Not covered: identifiers burned into pixels without the `BurnedInAnnotation` flag (needs OCR), and
face reconstruction from head CT/MR. Don't treat this as a full HIPAA Safe Harbor review.
The leak check also skips original values shorter than 4 characters (a 3-letter surname would match
too much innocent text), and of the dates it only checks the birth date; study and acquisition dates
are left to Orthanc's profile. If writing the export fails after the audit row, `export_write_failed`
is logged too.

### Compliance scope

This is a learning sandbox, not a compliance product, and nothing here has been audited. The
de-identification follows the DICOM basic profile; HIPAA Safe Harbor asks for more (all dates
except the year, burned-in text, full-face images). The audit log is the kind of control HIPAA's
audit-controls standard (45 CFR 164.312(b)) calls for, but a real deployment would also need
access control, log retention and review.

### Audit log

Every order received or cancelled, study received by the PACS, check run, issue resolved and
study de-identified (or blocked) adds one row to `audit_log`: when, who, what, which accession.

```
curl -s "http://localhost:8000/audit?subject=ACC-1001"
```

Postgres triggers reject UPDATE, DELETE and TRUNCATE on the table, even from its owner. The
owner could still switch the triggers off, so the service doesn't log in as the owner: `db-init`
creates a separate `orders_app` login that can add and read audit rows but can't alter, drop or
disable anything (`tests/test_audit_log.py` tries). The owner login is used only to create the
schema. `/health` checks the database too, so it reports 503 when orders can't be saved. An order
and its audit row are written in one transaction: if the audit write fails, the order fails and
the engine sends `AE`. Image views in OHIF are not logged yet; that needs Orthanc's
authorization plugin in front of DICOMweb.

The APIs have no login. "Who" in the audit log is whatever name the caller sends (`by`, `actor`),
which is fine on a laptop where every port binds to 127.0.0.1 but not in a hospital, where it
would come from the signed-in user.

Replays and conflicts are logged too. A stuck order replayed after its cancel, or any message older
than the last one applied (by MSH-7), is skipped as `order_replay_ignored`. A message that would
move an accession to a different patient is refused (`order_patient_conflict`) and the engine
replies `AR`, not `AE`: the problem is permanent, so the sender must not keep resending it and
hold up every order queued behind it. `AE` is kept for "not saved this time, resend".
If an order is saved but the reply is lost on the way back, the sender resends the same message;
the service matches it by MSH-10 (message control ID), changes nothing and logs
`order_duplicate_ignored`. `tests/test_lost_ack.py` drops the reply after the save to check this.
The engine's destination doesn't queue or retry (`retryCount` 0), so the retry comes from the
sender, which gets `AE` until a reply gets through. Known limit: two copies of a brand-new order
arriving at the same instant could both be logged as new (still one order row). The channel
handles one message at a time (`processingThreads` 1), so this can't happen through the engine.
A broken-study issue closed while the study is still broken is reopened on the next check
(`issue_reopened`).

The accession number comes from ORC-2, the number the ordering system gives the order. In many
hospitals the radiology system assigns its own (ORC-3 or OBR-18); a real interface would map that
field instead. Order cancels are ORC-1 `CA`, `OC` or `DC`.

### Tests

```
uvx --with pydicom pytest -q        # unit tests; DB tests skip

# plus the audit-log and AI review-flow tests, in a separate database so the demo data stays clean
docker compose exec db createdb -U radiology radiology_test    # once
ADMIN_DATABASE_URL=postgresql://radiology:sandbox-only@localhost:5432/radiology_test \
DATABASE_URL=postgresql://orders_app:sandbox-only@localhost:5432/radiology_test \
    uvx --with pydicom --with "psycopg[binary]" --with fastapi --with httpx2 --with httpx --with uvicorn pytest -q
```

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for problems hit while building this.

## Build order

1. PACS (Orthanc) and zero-footprint viewer (OHIF) **(done)**
2. HL7 v2 orders through an interface engine (Open Integration Engine, the open-source fork of Mirth Connect 4.5.2) **(done)**
3. Broken-study checker: missing accession number, mismatched patient ID, no matching or cancelled order, logged to a SQL queue **(done)**
4. De-identification following the DICOM basic confidentiality profile, with tests that no identifiers leak **(done)**
5. Append-only audit log of orders, ingests, checks, fixes and de-identification **(done)**
6. One-command demo and troubleshooting guide **(done)**
7. AI-drafted fixes for broken studies, approved by a person; the model never sees names or birth dates **(done)**
