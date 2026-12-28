"""The order is saved, then the connection drops before the reply gets back.

The sender never hears "saved", so it sends the same message again. That resend must not
create a second order, change anything, or look like a second new order in the audit log.

Runs the real service over a socket, behind a proxy that forwards the request, waits for the
service's reply (so the commit has happened) and then hangs up instead of passing it on.
Needs the sandbox database (see test_audit_log.py). Runs in CI."""

import os
import socket
import threading
import time
import uuid

import pytest

if not os.environ.get("DATABASE_URL"):  # app.py reads it on import, so skip before importing
    pytest.skip("DATABASE_URL not set", allow_module_level=True)
psycopg = pytest.importorskip("psycopg")
httpx = pytest.importorskip("httpx")
uvicorn = pytest.importorskip("uvicorn")

import app as service  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def read_http_message(sock: socket.socket) -> bytes:
    """Read one HTTP request or response with a Content-Length body."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            return data
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    while len(body) < length:
        chunk = sock.recv(65536)
        if not chunk:
            break
        body += chunk
    return head + b"\r\n\r\n" + body


class ReplyDroppingProxy:
    """Forwards each request to the service, waits for the full reply, then closes the
    client's connection without sending it: the reply is lost after the write happened."""

    def __init__(self, upstream_port: int):
        self.upstream_port = upstream_port
        self.port = free_port()
        self.replies_dropped = 0
        self._listener = socket.create_server(("127.0.0.1", self.port))
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            with client:
                request = read_http_message(client)
                with socket.create_connection(("127.0.0.1", self.upstream_port)) as upstream:
                    upstream.sendall(request)
                    reply = read_http_message(upstream)
                if reply.startswith(b"HTTP/1.1 200"):
                    self.replies_dropped += 1
                # Hang up without forwarding the reply.

    def close(self):
        self._listener.close()


@pytest.fixture(scope="module")
def service_port():
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            pytest.fail("orders service did not start")
        time.sleep(0.05)
    yield port
    server.should_exit = True


@pytest.fixture
def accession() -> str:
    return f"ACC-L{uuid.uuid4().hex[:6].upper()}"


def order(accession: str) -> dict:
    return {"accession": accession, "patient_id": "SYN-9101", "patient_name": "TEST^LOSTACK",
            "procedure_text": "MR BRAIN", "order_control": "NW",
            "message_time": "20261228093000", "message_control_id": f"MSG-{accession}"}


def rows_and_audit(accession: str) -> tuple[int, list[str]]:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute("SELECT count(*) FROM orders WHERE accession = %s", (accession,)).fetchone()[0]
        actions = [r[0] for r in conn.execute(
            "SELECT action FROM audit_log WHERE subject = %s ORDER BY id", (accession,))]
    return rows, actions


def test_resend_after_lost_reply_is_recorded_once(service_port, accession):
    proxy = ReplyDroppingProxy(service_port)
    try:
        # 1. First send: the service saves the order, but the reply never arrives.
        with pytest.raises(httpx.TransportError):
            httpx.post(f"http://127.0.0.1:{proxy.port}/orders", json=order(accession), timeout=5)
        assert proxy.replies_dropped == 1
        assert rows_and_audit(accession) == (1, ["order_ordered"])  # saved even though the sender saw a failure

        # 2. The sender retries the same message, and this time hears back.
        reply = httpx.post(f"http://127.0.0.1:{service_port}/orders", json=order(accession), timeout=5)
        assert reply.status_code == 200
        assert reply.json() == {"accession": accession, "status": "ordered", "duplicate": True}
    finally:
        proxy.close()

    # One order, and the audit log shows a resend rather than a second new order.
    assert rows_and_audit(accession) == (1, ["order_ordered", "order_duplicate_ignored"])


def test_new_message_for_same_order_still_applies(service_port, accession):
    first = order(accession)
    httpx.post(f"http://127.0.0.1:{service_port}/orders", json=first, timeout=5).raise_for_status()
    change = {**first, "order_control": "XO", "procedure_text": "MR BRAIN W CONTRAST",
              "message_time": "20261228094000", "message_control_id": f"MSG2-{accession}"}
    reply = httpx.post(f"http://127.0.0.1:{service_port}/orders", json=change, timeout=5)
    assert reply.json() == {"accession": accession, "status": "ordered"}
    assert rows_and_audit(accession) == (1, ["order_ordered", "order_ordered"])
