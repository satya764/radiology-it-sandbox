import copy

import pytest
from pydicom import dcmread
from pydicom.data import get_testdata_file
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import generate_uid

from leakcheck import PHI_KEYWORDS, UID_KEYWORDS, find_leaks, identifiers


@pytest.fixture
def original():
    ds = dcmread(get_testdata_file("CT_small.dcm"))
    ds.PatientName, ds.PatientID = "DOE^JANE", "SYN-0001"
    ds.PatientBirthDate, ds.AccessionNumber = "19800101", "ACC-1001"
    return ds


def deidentified(ds):
    """What a correct de-identifier should produce."""
    out = copy.deepcopy(ds)
    for kw in PHI_KEYWORDS:
        if kw in out:
            delattr(out, kw)
    out.PatientName, out.PatientID = "ANON^0042", "ANON-0042"
    out.remove_private_tags()
    for kw in UID_KEYWORDS:
        if kw in out:
            setattr(out, kw, generate_uid())
    out.file_meta.MediaStorageSOPInstanceUID = out.SOPInstanceUID
    out.PatientIdentityRemoved = "YES"
    return out


def leaks(original, ds):
    return find_leaks(ds, *identifiers(original))


def test_correct_output_has_no_leaks(original):
    assert leaks(original, deidentified(original)) == []


def test_name_left_in_place(original):
    ds = deidentified(original)
    ds.PatientName = "DOE^JANE"
    assert any("PatientName" in line and "DOE^JANE" in line for line in leaks(original, ds))


def test_id_hidden_in_a_nested_sequence(original):
    ds = deidentified(original)
    item = Dataset()
    item.PatientID = "SYN-0001"
    ds.OtherPatientIDsSequence = Sequence([item])
    assert any("SYN-0001" in line for line in leaks(original, ds))


def test_first_name_typed_into_a_comment(original):
    ds = deidentified(original)
    ds.ImageComments = "Called Jane back about motion on slice 2"
    assert any("ImageComments" in line and "JANE" in line for line in leaks(original, ds))


def test_private_tag_with_an_identifier(original):
    ds = deidentified(original)
    ds.add_new(0x00110010, "LO", "SANDBOX VENDOR")
    ds.add_new(0x00111001, "LO", "ACC-1001")
    found = leaks(original, ds)
    assert any("private tag kept" in line for line in found)
    assert any("ACC-1001" in line for line in found)


def test_original_study_uid_kept(original):
    ds = deidentified(original)
    ds.StudyInstanceUID = original.StudyInstanceUID
    assert any("StudyInstanceUID" in line and "original UID" in line for line in leaks(original, ds))


def test_burned_in_text_flag_blocks_export(original):
    ds = deidentified(original)
    ds.BurnedInAnnotation = "YES"
    assert any("BurnedInAnnotation" in line for line in leaks(original, ds))


def test_output_must_say_identity_removed(original):
    ds = deidentified(original)
    del ds.PatientIdentityRemoved
    assert "PatientIdentityRemoved is not YES" in leaks(original, ds)
