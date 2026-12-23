"""Find studies in the PACS that don't line up with an order.

Plain functions over Orthanc's /studies?expand output and the orders table, so they can be
tested without Orthanc or Postgres.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Issue:
    orthanc_id: str
    study_uid: str
    accession: str | None
    issue: str
    detail: str


def find_issues(studies: list[dict], orders: dict[str, dict]) -> list[Issue]:
    """studies: Orthanc /studies?expand items. orders: accession -> order row."""
    issues: list[Issue] = []
    per_accession: dict[str, int] = {}
    for study in studies:
        acc = (study.get("MainDicomTags", {}).get("AccessionNumber") or "").strip()
        if acc:
            per_accession[acc] = per_accession.get(acc, 0) + 1
    for study in studies:
        tags = study.get("MainDicomTags", {})
        patient_id = (study.get("PatientMainDicomTags", {}).get("PatientID") or "").strip()
        accession = (tags.get("AccessionNumber") or "").strip()

        def flag(issue: str, detail: str) -> None:
            issues.append(Issue(study["ID"], tags.get("StudyInstanceUID", ""), accession or None, issue, detail))

        if not patient_id:
            flag("missing_patient_id", "Study has no PatientID.")
        if not accession:
            flag("missing_accession", "Study has no AccessionNumber, so it can't be matched to an order.")
            continue
        if per_accession[accession] > 1:
            # Often two patients' exams under one number: matching either to the order is a guess.
            flag("duplicate_accession", f"Accession {accession} is on {per_accession[accession]} studies in the PACS.")
        order = orders.get(accession)
        if order is None:
            flag("no_matching_order", f"No order with accession {accession}.")
            continue
        if patient_id and patient_id != order["patient_id"]:
            flag("patient_mismatch", f"Images are for {patient_id}, order {accession} is for {order['patient_id']}.")
        if order["status"] == "cancelled":
            flag("order_cancelled", f"Order {accession} was cancelled, but images arrived.")
    return issues
