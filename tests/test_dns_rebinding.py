"""DNS rebinding: the name looks public when checked, then httpx connects to a private address (real local server)."""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from jobbot.classroom import content
from jobbot.outreach import domains, emails
from jobbot.sources import public_page

URL = "http://piege.example/"


@pytest.fixture
def requests_received(monkeypatch):
    """Every connection lands on a local server, whatever the name; the DNS check sees a public address."""
    received: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"interne")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda address, *a, **kw: connect(server.server_address, *a, **kw))
    monkeypatch.setattr(public_page, "resolves_public", lambda host: True)
    yield received
    server.shutdown()
    server.server_close()


def test_rebound_name_is_refused_before_any_request(requests_received):
    with httpx.Client(trust_env=False) as client:
        with pytest.raises(public_page.UnsafeUrl):
            public_page.fetch_public_page(client, URL)
        assert domains.fetch_html(client, URL) is None
        assert emails._robots(client, URL) is None  # same client: its connection would be reused by fetch_html
        assert content.page_content(URL, client).kind == "error"
        assert requests_received == []
        assert client.get(URL).text == "interne"  # without the guard the server is reached: the trap works
    assert requests_received == ["/"]


@pytest.mark.parametrize(("address", "public"), [
    ("93.184.216.34", True), ("2606:4700::1111", True), ("::ffff:93.184.216.34", True),
    ("::ffff:127.0.0.1", False), ("169.254.169.254", False), ("fe80::1%eth0", False), ("::1", False),
])
def test_public_peer_addresses(address, public):
    assert public_page._is_public_address(address) is public
