"""The channel's reply logic, run outside the engine: AA when saved, AR when refused for good
(wrong patient, so the sender must not resend), AE when not saved this time. Needs Node.
The engine itself is checked by hand; see README."""

import json
import shutil
import subprocess
import xml.dom.minidom
from pathlib import Path

import pytest

CHANNEL = Path(__file__).parent.parent / "engine/channels/radiology-orders.xml"
node = shutil.which("node")
pytestmark = pytest.mark.skipif(not node, reason="node not installed")

HARNESS = """
const f = new Function('$', '$r', 'ACKGenerator', 'ResponseFactory', SCRIPT);
const ack = {generateAckResponse: (raw, code, text) => code + '|' + text};
const rf = {getSentResponse: x => 'SENT ' + x, getErrorResponse: x => 'ERROR ' + x};
const d = RESPONSE && {getStatus: () => RESPONSE.status, getMessage: () => RESPONSE.body};
console.log(f(k => 'MSH|^~\\\\&|...', k => (k === 'orders-api' ? d : null), ack, rf));
"""


def reply(response: dict | None) -> str:
    dom = xml.dom.minidom.parse(str(CHANNEL))
    script = dom.getElementsByTagName("postprocessingScript")[0].firstChild.data
    js = f"const SCRIPT = {json.dumps(script)}; const RESPONSE = {json.dumps(response)};" + HARNESS
    return subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout.strip()


def test_saved_order_gets_aa():
    assert reply({"status": "SENT", "body": '{"status": "ordered"}'}) == "SENT AA|"


def test_wrong_patient_gets_ar_so_the_sender_stops_resending():
    body = json.dumps({"detail": {"code": "patient_conflict", "message": "Order A belongs to a different patient."}})
    assert reply({"status": "ERROR", "body": body}) == "ERROR AR|Order A belongs to a different patient."


@pytest.mark.parametrize("response", [{"status": "ERROR", "body": "Connection refused"}, None])
def test_not_saved_gets_ae_so_the_sender_resends(response):
    assert reply(response) == "ERROR AE|Order not saved. Please resend."
