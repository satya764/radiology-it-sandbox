# Radiology IT sandbox

A hospital radiology workflow on one machine: order to image to radiologist, with broken-study
detection, DICOM de-identification and an audit trail. Built with synthetic data only.

> Status: step 2 of 6 (HL7 orders through the interface engine).

## Run it

```
docker compose up -d
uv run scripts/seed_studies.py
```

- Orthanc (PACS): http://localhost:8042/ui/app/
- OHIF viewer: http://localhost:8042/ohif/
- Orders API: http://localhost:8000/orders
- Interface engine admin: `python3 scripts/admin_client.py` (needs Java 17), server `https://127.0.0.1:8443`

### Load the HL7 channel

In the admin client: Channels > Import Channel > `engine/channels/radiology-orders.xml`, then Deploy.

### Send an order

```
python3 scripts/send_order.py                 # new order ACC-1004, expect MSA|AA
python3 scripts/send_order.py --cancel        # cancel it
curl -s http://localhost:8000/orders/ACC-1004
```

Flow: fake EHR sends ORM^O01 over MLLP (port 6661) > engine maps PID/ORC/OBR to JSON >
HTTP POST to the orders API > Postgres. The engine only ACKs `AA` after the API accepts the
order. If the API is down the sender gets `AE` and the message stays in the engine as errored.

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for problems hit while building this.

## Steps

1. PACS (Orthanc) and zero-footprint viewer (OHIF) **(done)**
2. HL7 v2 orders through an interface engine (Open Integration Engine, the open-source fork of Mirth Connect 4.5.2) **(done)**
3. Broken-study checker: missing accession number, mismatched patient ID, malformed headers, logged to a SQL queue
4. De-identification following the DICOM basic confidentiality profile, with tests that no identifiers leak
5. Append-only audit log of every ingest, view and de-identification
6. Demo GIF and troubleshooting guide
