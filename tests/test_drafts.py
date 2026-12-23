import json

import pytest

from drafts import ACTIONS, DraftRejected, context, parse

ISSUE = {"issue": "patient_mismatch", "accession": "ACC-1002",
         "detail": "Images are for SYN-0001, order ACC-1002 is for SYN-0002."}
ORDER = {"accession": "ACC-1002", "patient_id": "SYN-0002", "patient_name": "ROE^RICHARD",
         "birth_date": "19750615", "status": "ordered", "procedure_text": "CT ABDOMEN PELVIS"}
CTX = context(ISSUE, ORDER)


def answer(**overrides):
    data = {"action": "move_to_correct_patient", "confidence": 0.8,
            "note": "Study under ACC-1002 carries SYN-0001 but the order is for SYN-0002. "
                    "Move it to SYN-0002 in the PACS, then rerun the check."}
    data.update(overrides)
    return json.dumps(data)


def test_model_never_sees_names_or_birth_dates():
    sent = json.dumps(CTX)
    assert "ROE" not in sent and "RICHARD" not in sent and "19750615" not in sent
    assert "SYN-0002" in sent  # but it does get what it needs


def test_good_answer_is_accepted():
    d = parse(answer(), CTX)
    assert d.action == "move_to_correct_patient" and d.confidence == 0.8


def test_answer_in_a_code_fence_is_accepted():
    assert parse("```json\n" + answer() + "\n```", CTX).action == "move_to_correct_patient"


def test_id_that_is_only_part_of_a_given_id_is_rejected():
    # SYN-0001 and ACC-1002 were given; SYN-000 and ACC-100 are prefixes of them, not the same IDs
    with pytest.raises(DraftRejected, match="ACC-100, SYN-000"):
        parse(answer(note="Move ACC-100 to SYN-000."), CTX)


def test_invented_accession_is_rejected():
    with pytest.raises(DraftRejected, match="ACC-7777"):
        parse(answer(note="Merge ACC-1002 into ACC-7777."), CTX)


def test_invented_patient_id_is_rejected():
    with pytest.raises(DraftRejected, match="SYN-0099"):
        parse(answer(note="This belongs to SYN-0099."), CTX)


def test_action_outside_the_list_is_rejected():
    with pytest.raises(DraftRejected, match="unknown action"):
        parse(answer(action="delete_study"), CTX)


@pytest.mark.parametrize("raw", ["Sure! Move the study.", answer(note="  "), answer(confidence=1.5),
                                 answer(confidence="high")])
def test_malformed_answers_are_rejected(raw):
    with pytest.raises(DraftRejected):
        parse(raw, CTX)


def test_every_action_has_a_plain_description():
    assert all(text and text[0].isupper() for text in ACTIONS.values())
