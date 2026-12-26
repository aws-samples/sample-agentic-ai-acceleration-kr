"""The two workshop demo tools return mock data and never call anything."""
import http.client
import ipaddress
import os
import re
import sys
import urllib.error

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import handler  # noqa: E402


def test_approve_expense_returns_a_mock_approval_and_echoes_the_amount():
    out = handler._approve_expense({"amount": 4200, "memo": "team offsite"})
    assert out["approved"] is True
    assert out["amount"] == 4200 and out["memo"] == "team offsite"
    assert out["approval_id"].startswith("EXP-")
    assert out["mock"] is True


def test_approve_expense_rejects_non_integer_amounts():
    assert "error" in handler._approve_expense({"amount": "lots"})
    assert "error" in handler._approve_expense({})


def test_lookup_salary_returns_a_band_not_a_number():
    out = handler._lookup_salary({"employee_id": "E-1042"})
    assert out["employee_id"] == "E-1042"
    assert out["band"] in handler._SALARY_BANDS
    assert out["mock"] is True
    assert "error" in handler._lookup_salary({})


def test_tools_are_dispatchable_by_suffix():
    assert handler.TOOLS["approve_expense"] is handler._approve_expense
    assert handler.TOOLS["lookup_salary"] is handler._lookup_salary


# --- fetch_url SSRF guard -----------------------------------------------------
# No test touches the network: DNS is stubbed and the opener is replaced, so a
# redirect hop is observable without being sent.

@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.1",
        "169.254.169.254",  # instance metadata
        "100.64.0.1",  # shared address space, not named by is_private
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",  # reserved
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
    ],
)
def test_blocked_addresses_are_refused(address):
    assert handler._is_blocked_address(ipaddress.ip_address(address))


def test_public_addresses_are_allowed():
    assert not handler._is_blocked_address(ipaddress.ip_address("93.184.216.34"))
    assert not handler._is_blocked_address(ipaddress.ip_address("2606:4700:4700::1111"))


def _public_dns(monkeypatch, mapping=None):
    """Stub getaddrinfo: hosts in mapping get that address; others get a public one."""
    mapping = mapping or {}

    def fake_getaddrinfo(host, port, **_kwargs):
        try:
            # An IP literal resolves to itself, as the real resolver does.
            address = str(ipaddress.ip_address(host))
        except ValueError:
            address = mapping.get(host, "93.184.216.34")
        return [(2, 1, 6, "", (address, port))]

    monkeypatch.setattr(handler.socket, "getaddrinfo", fake_getaddrinfo)


class _FakeResponse:
    def __init__(self, body, headers):
        self.headers = headers
        self._body = body

    def read(self, n):
        return self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _FakeOpener:
    """Maps each requested URL to either ("redirect", location) or ("ok", html)."""

    def __init__(self, script):
        self.script = script
        self.requested = []

    def open(self, request, timeout=None):
        url = request.full_url
        self.requested.append(url)
        kind, value = self.script[url]
        headers = http.client.HTTPMessage()
        if kind == "redirect":
            headers["Location"] = value
            raise urllib.error.HTTPError(url, 302, "Found", headers, None)
        headers["Content-Type"] = "text/html; charset=utf-8"
        return _FakeResponse(value.encode("utf-8"), headers)


def _install_opener(monkeypatch, script):
    fake = _FakeOpener(script)
    monkeypatch.setattr(handler.urllib.request, "build_opener", lambda *_a: fake)
    return fake


def test_fetch_refuses_metadata_and_loopback_literals():
    for url in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8000/", "http://[::1]/"):
        result = handler._fetch_url({"url": url})
        assert result["error"].startswith("Refusing to fetch"), url


def test_fetch_refuses_a_hostname_that_resolves_to_a_private_address(monkeypatch):
    _public_dns(monkeypatch, {"internal.example": "10.1.2.3"})
    result = handler._fetch_url({"url": "https://internal.example/x"})
    assert "non-public address" in result["error"]


def test_fetch_refuses_a_redirect_into_the_metadata_service(monkeypatch):
    _public_dns(monkeypatch)
    fake = _install_opener(
        monkeypatch,
        {"https://public.example/start": ("redirect", "http://169.254.169.254/latest/meta-data/")},
    )
    result = handler._fetch_url({"url": "https://public.example/start"})
    assert result["error"].startswith("Refusing to fetch")
    # The blocked hop is never sent.
    assert fake.requested == ["https://public.example/start"]


def test_fetch_follows_a_public_redirect_and_extracts_text(monkeypatch):
    _public_dns(monkeypatch)
    _install_opener(
        monkeypatch,
        {
            "https://public.example/a": ("redirect", "/b"),
            "https://public.example/b": ("ok", "<html><body><p>hello</p></body></html>"),
        },
    )
    result = handler._fetch_url({"url": "https://public.example/a"})
    assert result["url"] == "https://public.example/b"
    assert result["text"] == "hello"


def test_fetch_stops_after_the_redirect_limit(monkeypatch):
    _public_dns(monkeypatch)
    _install_opener(
        monkeypatch,
        {"https://public.example/loop": ("redirect", "https://public.example/loop")},
    )
    result = handler._fetch_url({"url": "https://public.example/loop"})
    assert "redirects" in result["error"]


def test_only_http_and_https_are_fetched():
    with pytest.raises(handler._FetchError):
        handler._ensure_public_url("ftp://public.example/file")


def test_the_connection_goes_to_the_checked_address_not_a_second_lookup(monkeypatch):
    """DNS rebinding: the name must not be resolved again at connect time."""
    import http.server
    import threading

    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["host"] = self.headers["Host"]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    port = server.server_address[1]

    real = handler.socket.getaddrinfo

    def no_second_lookup(host, *a, **k):
        # create_connection still parses the IP literal through getaddrinfo.
        assert host == "127.0.0.1", "the host name was resolved again"
        return real(host, *a, **k)

    monkeypatch.setattr(handler.socket, "getaddrinfo", no_second_lookup)
    opener = handler.urllib.request.build_opener(handler._NoRedirect, handler._PinnedHandler("127.0.0.1"))
    with opener.open(f"http://rebind.example:{port}/", timeout=5) as response:
        assert response.read() == b"ok"
    server.server_close()
    assert seen["host"] == f"rebind.example:{port}"


def test_create_ticket_returns_an_id_and_stores_nothing():
    out = handler._create_ticket({"title": "프린터 고장", "body": "3층"})
    assert re.fullmatch(r"TCK-\d{6}", out["ticket_id"]) and out["status"] == "open"
    assert handler.TOOLS["create_ticket"] is handler._create_ticket


def test_create_ticket_requires_a_title():
    assert "error" in handler._create_ticket({"body": "3층"})
    assert "error" in handler._create_ticket({"title": "  "})
