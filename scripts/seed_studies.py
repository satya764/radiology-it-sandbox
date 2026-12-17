# /// script
# requires-python = ">=3.11"
# dependencies = ["pydicom>=3", "requests>=2.31"]
# ///
"""Create synthetic CT studies for made-up patients and send them to the sandbox PACS.

No real patient data: every image starts from pydicom's bundled test file, and every name, ID and
date below is invented.

Run: uv run scripts/seed_studies.py                  normal studies
     uv run scripts/seed_studies.py --broken         studies with the mistakes the checker should catch
     uv run scripts/seed_studies.py --only ACC-1007  one study by accession number
"""

from __future__ import annotations

import io
import sys
from datetime import datetime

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
    ("LOE^LEE", "SYN-0006", "19900303", "ACC-1007", "CT HEAD"),
]

# Mistakes that happen at the scanner, one per row.
BROKEN = [
    ("DOE^JANE", "SYN-0001", "19800101", "ACC-1002", "CT ABDOMEN PELVIS"),  # wrong patient picked for ACC-1002
    ("ROE^RICHARD", "SYN-0002", "19750615", "", "CT CHEST"),  # accession never entered
    ("MOE^MAX", "SYN-0005", "19660204", "ACC-9999", "CT HEAD"),  # no order exists
    ("KOE^KIM", "SYN-0004", "19880412", "ACC-1004", "CT CHEST"),  # scanned after the order was cancelled
]


def make_study(name: str, pid: str, birth: str, accession: str, description: str, images: int = 3) -> list[bytes]:
    study_uid, series_uid = generate_uid(), generate_uid()
    now = datetime.now()
    out = []
    for n in range(1, images + 1):
        ds = pydicom.dcmread(get_testdata_file("CT_small.dcm"))
        ds.PatientName, ds.PatientID, ds.PatientBirthDate = name, pid, birth
        ds.AccessionNumber, ds.StudyDescription = accession, description
        ds.SeriesDescription = f"{description} AXIAL"
        ds.StudyDate = ds.SeriesDate = ds.ContentDate = now.strftime("%Y%m%d")
        ds.StudyTime = ds.SeriesTime = ds.ContentTime = now.strftime("%H%M%S")
        ds.StudyInstanceUID, ds.SeriesInstanceUID = study_uid, series_uid
        ds.SOPInstanceUID = generate_uid()
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.InstanceNumber = n
        # each slice 5 mm apart, so viewers see a consistent series instead of copies of one slice
        x, y, z = (float(v) for v in ds.ImagePositionPatient)
        ds.ImagePositionPatient = [x, y, z + 5.0 * (n - 1)]
        ds.SliceLocation = z + 5.0 * (n - 1)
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
    if "--only" in sys.argv:
        wanted = sys.argv[sys.argv.index("--only") + 1]
        chosen = [p for p in PATIENTS + BROKEN if p[3] == wanted]
    else:
        chosen = BROKEN if "--broken" in sys.argv else PATIENTS
    for patient in chosen:
        for blob in make_study(*patient):
            r = requests.post(f"{ORTHANC}/instances", data=blob, headers={"Content-Type": "application/dicom"}, timeout=30)
            r.raise_for_status()
        print(f"sent {patient[3]}  {patient[0]}  {patient[4]}")
    studies = requests.get(f"{ORTHANC}/studies", timeout=10).json()
    print(f"Orthanc now holds {len(studies)} studies. Open the viewer: {ORTHANC}/ohif/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
