# Radiology IT sandbox

A hospital radiology workflow on one machine: order to image to radiologist, with broken-study
detection, DICOM de-identification and an audit trail. Built with synthetic data only.

> Status: step 1 of 6 (PACS and viewer).

## Run it

```
docker compose up -d
uv run scripts/seed_studies.py
```

- Orthanc (PACS): http://localhost:8042/ui/app/
- OHIF viewer: http://localhost:8042/ohif/

## Steps

1. PACS (Orthanc) and zero-footprint viewer (OHIF) **(done)**
2. HL7 v2 orders through an interface engine (Open Integration Engine, the open-source fork of Mirth Connect 4.5.2)
3. Broken-study checker: missing accession number, mismatched patient ID, malformed headers, logged to a SQL queue
4. De-identification following the DICOM basic confidentiality profile, with tests that no identifiers leak
5. Append-only audit log of every ingest, view and de-identification
6. Demo GIF and troubleshooting guide
