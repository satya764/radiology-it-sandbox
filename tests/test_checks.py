from checks import find_issues

ORDERS = {
    "ACC-1001": {"patient_id": "SYN-0001", "status": "ordered"},
    "ACC-1002": {"patient_id": "SYN-0002", "status": "ordered"},
    "ACC-1004": {"patient_id": "SYN-0004", "status": "cancelled"},
}


def study(orthanc_id, accession, patient_id):
    main = {"StudyInstanceUID": f"1.2.{orthanc_id}"}
    if accession is not None:
        main["AccessionNumber"] = accession
    patient = {} if patient_id is None else {"PatientID": patient_id}
    return {"ID": orthanc_id, "MainDicomTags": main, "PatientMainDicomTags": patient}


def kinds(studies):
    return [(i.orthanc_id, i.issue) for i in find_issues(studies, ORDERS)]


def test_matching_study_has_no_issues():
    assert kinds([study("a", "ACC-1001", "SYN-0001")]) == []


def test_wrong_patient_on_an_existing_order():
    issues = find_issues([study("a", "ACC-1002", "SYN-0001")], ORDERS)
    assert [i.issue for i in issues] == ["patient_mismatch"]
    assert "SYN-0001" in issues[0].detail and "SYN-0002" in issues[0].detail


def test_missing_accession_tag_or_blank_value():
    assert kinds([study("a", None, "SYN-0002"), study("b", "  ", "SYN-0002")]) == [
        ("a", "missing_accession"),
        ("b", "missing_accession"),
    ]


def test_accession_with_no_order():
    assert kinds([study("a", "ACC-9999", "SYN-0005")]) == [("a", "no_matching_order")]


def test_images_for_a_cancelled_order():
    assert kinds([study("a", "ACC-1004", "SYN-0004")]) == [("a", "order_cancelled")]


def test_missing_patient_id_is_flagged_without_a_false_mismatch():
    assert kinds([study("a", "ACC-1001", None)]) == [("a", "missing_patient_id")]


def test_one_study_can_have_several_problems():
    assert kinds([study("a", "ACC-1004", "SYN-0001")]) == [("a", "patient_mismatch"), ("a", "order_cancelled")]


def test_two_studies_with_one_accession_are_both_flagged():
    assert kinds([study("a", "ACC-1001", "SYN-0001"), study("b", "ACC-1001", "SYN-0007")]) == [
        ("a", "duplicate_accession"),
        ("b", "duplicate_accession"),
        ("b", "patient_mismatch"),
    ]
