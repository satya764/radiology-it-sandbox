# Radiology IT sandbox

A hospital radiology workflow on one machine: order to image to radiologist, with broken-study
detection, DICOM de-identification and an audit trail. Synthetic data only, no real patients.

```mermaid
flowchart LR
    EHR["Fake EHR<br/>send_order.py"] -- "HL7 ORM^O01<br/>MLLP :6661" --> OIE["Interface engine<br/>Open Integration Engine"]
    OIE -- "JSON POST" --> API["Orders API<br/>FastAPI"]
    API --- DB[("Postgres<br/>orders, issues,<br/>audit_log")]
    SCAN["Scanner<br/>seed_studies.py"] -- "DICOM" --> PACS["PACS<br/>Orthanc"]
    PACS --- OHIF["OHIF viewer"]
    PACS -- "study received" --> API
    API -- "checks/run" --> PACS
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

### Audit log

Every order received or cancelled, study received by the PACS, check run, issue resolved and
study de-identified (or blocked) adds one row to `audit_log`: when, who, what, which accession.

```
curl -s "http://localhost:8000/audit?subject=ACC-1001"
```

Postgres triggers reject UPDATE, DELETE and TRUNCATE on the table, even from its owner. An order
and its audit row are written in one transaction: if the audit write fails, the order fails and
the engine sends `AE`. Image views in OHIF are not logged yet; that needs Orthanc's
authorization plugin in front of DICOMweb.

### Tests

```
uvx --with pydicom pytest -q        # unit tests; DB tests skip

DATABASE_URL=postgresql://radiology:sandbox-only@localhost:5432/radiology \
    uvx --with pydicom --with "psycopg[binary]" pytest -q   # plus the audit-log tests
```

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for problems hit while building this.

## Build order

1. PACS (Orthanc) and zero-footprint viewer (OHIF) **(done)**
2. HL7 v2 orders through an interface engine (Open Integration Engine, the open-source fork of Mirth Connect 4.5.2) **(done)**
3. Broken-study checker: missing accession number, mismatched patient ID, no matching or cancelled order, logged to a SQL queue **(done)**
4. De-identification following the DICOM basic confidentiality profile, with tests that no identifiers leak **(done)**
5. Append-only audit log of orders, ingests, checks, fixes and de-identification **(done)**
6. One-command demo and troubleshooting guide **(done)**
