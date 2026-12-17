"""Pretend EHR: send an HL7 v2 radiology order (ORM^O01) to the interface engine over MLLP.

Standard library only. Run: python3 scripts/send_order.py
Options: --accession ACC-1004 --patient-id SYN-0004 --name "KOE^KIM" --birth 19880412 --procedure "CT CHEST"
         --cancel   sends a cancel (ORC-1 = CA) for the accession instead of a new order
All names and IDs are invented.
"""

from __future__ import annotations

import argparse
import socket
import sys
from datetime import datetime

# MLLP framing: <VT> message <FS><CR>
START, END = b"\x0b", b"\x1c\x0d"


def build_orm(accession: str, patient_id: str, name: str, birth: str, procedure: str, modality: str,
              control: str) -> str:
    now = datetime.now().strftime("%Y%m%d%H%M%S")
    code = procedure.upper().replace(" ", "")[:10]
    segments = [
        f"MSH|^~\\&|SANDBOX_EHR|GENERAL_HOSP|SANDBOX_ENGINE|RADIOLOGY|{now}||ORM^O01|MSG{now}|P|2.3",
        f"PID|1||{patient_id}^^^GENERAL_HOSP^MR||{name}||{birth}|U",
        f"ORC|{control}|{accession}|{accession}||SC||||{now}|||1234^SMITH^ALEX^^^DR",
        f"OBR|1|{accession}|{accession}|{code}^{procedure.upper()}|||{now}|||||||||1234^SMITH^ALEX^^^DR"
        f"||||||||{modality}",
    ]
    return "\r".join(segments) + "\r"


def send(message: str, host: str, port: int) -> str:
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(START + message.encode() + END)
        reply = b""
        while not reply.endswith(END):
            chunk = sock.recv(4096)
            if not chunk:
                break
            reply += chunk
    return reply.strip(START + END).decode(errors="replace")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--accession", default="ACC-1004")
    p.add_argument("--patient-id", default="SYN-0004")
    p.add_argument("--name", default="KOE^KIM")
    p.add_argument("--birth", default="19880412")
    p.add_argument("--procedure", default="CT CHEST")
    p.add_argument("--modality", default="CT")
    p.add_argument("--cancel", action="store_true")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=6661)
    a = p.parse_args()

    msg = build_orm(a.accession, a.patient_id, a.name, a.birth, a.procedure, a.modality, "CA" if a.cancel else "NW")
    print("Sending:\n" + msg.replace("\r", "\n"))
    try:
        ack = send(msg, a.host, a.port)
    except OSError as err:
        print(f"Could not reach the engine at {a.host}:{a.port}: {err}\nIs the HL7 channel deployed and started?")
        return 1
    print("ACK:\n" + ack.replace("\r", "\n"))
    # MSA-1: AA = accepted, AE = error, AR = rejected
    ok = any(seg.startswith("MSA|AA") for seg in ack.split("\r"))
    print("Accepted." if ok else "Not accepted: check the channel's message log in the engine.")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
