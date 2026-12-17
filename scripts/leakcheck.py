"""Independent check that a de-identified DICOM file leaks none of the original identifiers.

Orthanc does the de-identification. This module doesn't trust it: it searches every element,
including nested sequences, private tags and file meta, for the original values.
"""

from __future__ import annotations

from pydicom.dataset import Dataset

# Identifying attributes whose original values must not appear anywhere in the output.
PHI_KEYWORDS = (
    "PatientName", "PatientID", "PatientBirthDate", "OtherPatientIDs", "OtherPatientNames",
    "PatientAddress", "PatientTelephoneNumbers", "AccessionNumber", "InstitutionName",
    "InstitutionAddress", "ReferringPhysicianName", "PerformingPhysicianName", "OperatorsName",
    "StationName", "DeviceSerialNumber",
)
NAME_KEYWORDS = {"PatientName", "OtherPatientNames", "ReferringPhysicianName", "PerformingPhysicianName",
                 "OperatorsName"}
# Instance UIDs that must be replaced, or the file can be linked back to the original.
UID_KEYWORDS = ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID", "FrameOfReferenceUID")
TEXT_VRS = {"AE", "AS", "CS", "DA", "DS", "DT", "IS", "LO", "LT", "PN", "SH", "ST", "TM", "UC", "UI", "UR", "UT"}
PIXEL_DATA = 0x7FE00010
MIN_LEN = 4  # shorter fragments (e.g. a 3-letter surname) match too much innocent text


def identifiers(original: Dataset) -> tuple[set[str], set[str]]:
    """Values that must not appear in the output, and UIDs that must have been replaced."""
    values: set[str] = set()
    for kw in PHI_KEYWORDS:
        text = str(original.get(kw) or "").strip()
        if not text:
            continue
        values.add(text)
        if kw in NAME_KEYWORDS:  # also catch "Jane" typed into a free-text comment
            values.update(text.replace("^", " ").split())
    uids = {str(original.get(kw)) for kw in UID_KEYWORDS if original.get(kw)}
    return {v.upper() for v in values if len(v) >= MIN_LEN}, uids


def find_leaks(ds: Dataset, values: set[str], uids: set[str]) -> list[str]:
    leaks = []
    if ds.get("PatientIdentityRemoved") != "YES":
        leaks.append("PatientIdentityRemoved is not YES")
    if str(ds.get("BurnedInAnnotation", "")).upper() == "YES":
        leaks.append("BurnedInAnnotation is YES: text may be burned into the pixels")
    meta = getattr(ds, "file_meta", None)
    elements = [*(meta.iterall() if meta is not None else []), *ds.iterall()]
    for elem in elements:
        where = f"{elem.tag} {elem.keyword or 'private'}"
        if elem.tag.is_private:
            leaks.append(f"{where}: private tag kept")
        if elem.VR == "SQ" or elem.value is None or elem.tag == PIXEL_DATA:
            continue
        if elem.VR in TEXT_VRS:
            text = str(elem.value)
        elif isinstance(elem.value, bytes):
            text = elem.value.decode("latin-1", "ignore")
        else:
            continue
        if elem.VR == "UI" and any(uid in text for uid in uids):
            leaks.append(f"{where}: original UID kept")
        upper = text.upper()
        leaks += [f"{where}: contains original value {v!r}" for v in sorted(values) if v in upper]
    return leaks
