# /// script
# requires-python = ">=3.11"
# dependencies = ["pydicom>=3", "requests>=2.31"]
# ///
"""Create synthetic CT studies for made-up patients and send them to the sandbox PACS.

No real patient data: every image starts from pydicom's bundled test file, and every name, ID and
date below is invented. Run: uv run scripts/seed_studies.py
"""

from __future__ import annotations

import io
import sys

import pydicom
import requests
from pydicom.data import get_testdata_file
from pydicom.uid import generate_uid

ORTHANC = "http://localhost:8042"

# (patient name, patient ID, birth date, accession number, study description)
PATIENTS = [
    ("DOE^JANE", "SYN-0001", "19800101", "ACC-1001", "CT CHEST WITHOUT CONTRAST"),
    ("ROE^RICHARD", "SYN-0002", "19750615", "ACC-1002", "CT ABDOMEN PELVIS"),
    ("POE^PAT", "SYN-0003", "19920930", "ACC-1003", "CT HEAD"),
]


def make_study(name: str, pid: str, birth: str, accession: str, description: str, images: int = 3) -> list[bytes]:
    study_uid, series_uid = generate_uid(), generate_uid()
    out = []
    for n in range(1, images + 1):
        ds = pydicom.dcmread(get_testdata_file("CT_small.dcm"))
        ds.PatientName, ds.PatientID, ds.PatientBirthDate = name, pid, birth
        ds.AccessionNumber, ds.StudyDescription = accession, description
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
        ds.SOPInstanceUID = generate_uid()
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.InstanceNumber = n
        buf = io.BytesIO()
        ds.save_as(buf)
        out.append(buf.getvalue())
    return out


def main() -> int:
    try:
        requests.get(f"{ORTHANC}/system", timeout=5).raise_for_status()
    except requests.RequestException as err:
        print(f"Orthanc is not reachable at {ORTHANC}: {err}\nStart it with: docker compose up -d")
        return 1
    for patient in PATIENTS:
        for blob in make_study(*patient):
            r = requests.post(f"{ORTHANC}/instances", data=blob, headers={"Content-Type": "application/dicom"}, timeout=30)
            r.raise_for_status()
        print(f"sent {patient[3]}  {patient[0]}  {patient[4]}")
    studies = requests.get(f"{ORTHANC}/studies", timeout=10).json()
    print(f"Orthanc now holds {len(studies)} studies. Open the viewer: {ORTHANC}/ohif/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
