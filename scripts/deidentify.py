# /// script
# requires-python = ">=3.11"
# dependencies = ["pydicom>=3", "requests>=2.31"]
# ///
"""De-identify one study for research export, and prove nothing leaked before writing it out.

Orthanc anonymizes the study (DICOM PS3.15 basic confidentiality profile). Every resulting file is
then checked by leakcheck.py against the original identifiers. If anything leaks, nothing is
exported. The anonymized copy is deleted from the PACS either way, so research data never sits
next to clinical data.

Run: uv run scripts/deidentify.py ACC-1001
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pydicom
import requests

from leakcheck import find_leaks, identifiers

ORTHANC = "http://localhost:8042"
ORDERS = "http://localhost:8000"
EXPORTS = Path(__file__).resolve().parent.parent / "exports"


def read(instance_id: str) -> tuple[bytes, pydicom.Dataset]:
    raw = requests.get(f"{ORTHANC}/instances/{instance_id}/file", timeout=30).content
    return raw, pydicom.dcmread(io.BytesIO(raw))


def audit(action: str, accession: str, detail: dict) -> None:
    """Record the export (or the refusal) in the audit log. No audit row, no export."""
    event = {"actor": "deidentify.py", "action": action, "subject": accession, "detail": detail}
    requests.post(f"{ORDERS}/audit", json=event, timeout=10).raise_for_status()


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: uv run scripts/deidentify.py ACCESSION")
        return 1
    accession = sys.argv[1]
    found = requests.post(f"{ORTHANC}/tools/find", json={"Level": "Study", "Query": {"AccessionNumber": accession}},
                          timeout=10).json()
    if len(found) != 1:
        print(f"Expected 1 study with accession {accession}, found {len(found)}. Fix that first.")
        return 1

    values, uids = set(), set()
    for inst in requests.get(f"{ORTHANC}/studies/{found[0]}/instances", timeout=10).json():
        v, u = identifiers(read(inst["ID"])[1])
        values |= v
        uids |= u

    anon = requests.post(f"{ORTHANC}/studies/{found[0]}/anonymize", json={}, timeout=120)
    anon.raise_for_status()
    anon_id = anon.json()["ID"]
    files, leaks = [], []
    try:
        for inst in requests.get(f"{ORTHANC}/studies/{anon_id}/instances", timeout=10).json():
            raw, ds = read(inst["ID"])
            leaks += [f"{ds.SOPInstanceUID}: {problem}" for problem in find_leaks(ds, values, uids)]
            files.append((ds, raw))
    finally:
        requests.delete(f"{ORTHANC}/studies/{anon_id}", timeout=30)

    if leaks:
        audit("deidentify_blocked", accession, {"leaks": len(leaks)})
        print(f"LEAKS FOUND in {accession}, nothing exported:")
        print("\n".join(f"  {line}" for line in leaks))
        return 2
    first = files[0][0]
    out = EXPORTS / str(first.PatientID) / str(first.StudyInstanceUID)
    # the audit row links accession to pseudonym; it stays inside the hospital, the export doesn't carry it
    audit("study_deidentified", accession, {"pseudonym": str(first.PatientID), "files": len(files),
                                            "method": str(first.get("DeidentificationMethod", ""))})
    try:
        out.mkdir(parents=True, exist_ok=True)
        for ds, raw in files:
            (out / f"{ds.SOPInstanceUID}.dcm").write_bytes(raw)
    except OSError as err:  # the audit row above says exported; record that the write didn't finish
        audit("export_write_failed", accession, {"pseudonym": str(first.PatientID), "error": str(err)})
        raise
    print(f"{accession}: {len(files)} files, 0 leaks ({len(values)} identifiers and {len(uids)} UIDs checked).")
    print(f"Method: {first.get('DeidentificationMethod', 'not stated')}")
    print(f"Exported to {out.relative_to(EXPORTS.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
