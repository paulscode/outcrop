"""/health's `console`: where the web console is, on the name the request came in on, standalone and behind StartOS; and
`startos`, StartOS's own interface on the server's .local name or addresses; each absent when the server cannot say, and
never built from a Host that is not one of this server's names."""
from __future__ import annotations

import socket

import httpx
import pytest

from conftest import Stack
from outcrop.common import config

HOSTILE = ("evil.example", "evil.example:443", "localhost.evil.example", "localhost@evil.example", "localhost/evil.example",
           "evil.example#localhost", "127.0.0.1.evil.example", "[2001:db8::1]", "evil.example, localhost", "")


def tls_dir(tmp_path, monkeypatch, files=("server-chain.pem", "server.key")):
    d = tmp_path / "tls"
    d.mkdir(exist_ok=True)
    for f in files:
        (d / f).write_text("x")
    monkeypatch.setattr(config, "TLS_DIR", d)
    return d


def health(url: str, host: str | None = None) -> httpx.Response:
    return httpx.get(url + "/health", headers={"Host": host} if host is not None else None)


@pytest.fixture
def startos(tmp_path, monkeypatch):
    """Behind StartOS: the console on plain HTTP behind StartOS's proxy (console.proxied_port), its HTTPS port for each
    name from the package (gateway.console_ports, which docker/prepare.sh writes)."""
    monkeypatch.setenv("OUTCROP_PLATFORM", "startos")
    tls_dir(tmp_path, monkeypatch, files=())          # no certificate of the console's own: StartOS's proxy has it
    s = Stack(tmp_path, proxied=True)
    s.gw.startos = True
    s.gw.net.console_proxied_port = 8800
    s.gw.net.console_ports = {"localhost": 49800, "127.0.0.1": 443, "::1": 50800}
    s.gw.net.lan_names = frozenset({"localhost", "127.0.0.1", "::1"})   # as the package marks a .local name and addresses
    try:
        yield s
    finally:
        s.stop()


def test_standalone_on_the_name_the_client_used(stack, tmp_path, monkeypatch):
    tls_dir(tmp_path, monkeypatch)
    h = health(stack.url, "localhost").json()
    assert h["console"] == "https://localhost/"
    assert h["features"] == ["status", "self-revoke", "pairing", "ca", "switch"]   # the key's presence is the signal
    assert "startos" not in h                       # not on StartOS
    # the port is the console's own, never the one in Host
    assert health(stack.url, "localhost:8080").json()["console"] == "https://localhost/"
    assert health(stack.url, "127.0.0.1").json()["console"] == "https://127.0.0.1/"
    assert health(stack.url, "[::1]:8080").json()["console"] == "https://[::1]/"
    assert health(stack.url, "LOCALHOST.").json()["console"] == "https://localhost/"
    stack.gw.net.console_port = 9443
    assert health(stack.url, "localhost").json()["console"] == "https://localhost:9443/"
    # the server's own hostname, and on the Ollama port too
    me = socket.gethostname().lower()
    assert health(stack.url, f"{me}.local").json()["console"] == f"https://{me}.local:9443/"
    assert health(stack.ollama_url, "localhost").json()["console"] == "https://localhost:9443/"
    # a name added in the console's settings counts as the server's
    stack.gw.names = stack.gw.names | {"your-server.example"}
    assert health(stack.url, "your-server.example").json()["console"] == "https://your-server.example:9443/"
    assert stack.gw.counts["denied"] == 0


@pytest.mark.parametrize("files", [(), ("server-chain.pem",), ("server.key",)])
def test_standalone_without_the_consoles_certificate_says_nothing(stack, tmp_path, monkeypatch, files):
    """No certificate: no HTTPS console this gateway knows of (a dev console on plain HTTP, or none yet)."""
    tls_dir(tmp_path, monkeypatch, files)
    h = health(stack.url, "localhost").json()
    assert "console" not in h and h["status"] == "ok"


@pytest.mark.parametrize("host", HOSTILE)
def test_a_hostile_host_gets_no_console_address(stack, tmp_path, monkeypatch, host):
    tls_dir(tmp_path, monkeypatch)
    r = health(stack.url, host)
    assert r.status_code == 200
    assert "console" not in r.json() and "startos" not in r.json()
    assert b"evil" not in r.content and b"2001:db8" not in r.content


def test_no_host_gets_no_console_address(stack, tmp_path, monkeypatch):
    """HTTP/1.0 without Host: the server cannot tell which of its names the client used."""
    tls_dir(tmp_path, monkeypatch)
    with socket.create_connection(("127.0.0.1", stack.openai_port), timeout=5) as c:
        c.sendall(b"GET /health HTTP/1.0\r\n\r\n")
        data = b""
        while chunk := c.recv(65536):
            data += chunk
    assert data.startswith(b"HTTP/1.1 200") and b'"console":' not in data
    assert stack.gw._own_host({}) is None and stack.gw.console_url(None) is None


def test_the_address_the_connection_arrived_on_is_not_enough(stack, tmp_path, monkeypatch):
    """Unlike pairing, only the server's names count: the address a connection arrived on can be a VPN's, a tunnel's or a
    container bridge's, which the console's certificate does not cover."""
    tls_dir(tmp_path, monkeypatch)
    stack.gw.names = {"localhost"}
    assert stack.gw._own_host({"host": "192.0.2.7:8080"}) is None
    r = health(stack.url, "127.0.0.1")              # the address this connection arrived on, not among the names now
    assert "console" not in r.json() and b"127.0.0.1" not in r.content
    assert health(stack.url, "localhost").json()["console"] == "https://localhost/"


def test_the_certificate_is_looked_at_again_after_a_while(stack, tmp_path, monkeypatch):
    """The console makes its certificate at its first start, possibly after the gateway's: /health notices within
    CONSOLE_TLS_S, without a look at the disk at every request."""
    from outcrop.gateway import app as gwapp
    d = tls_dir(tmp_path, monkeypatch, files=())
    assert "console" not in health(stack.url, "localhost").json()
    for f in ("server-chain.pem", "server.key"):
        (d / f).write_text("x")
    assert "console" not in health(stack.url, "localhost").json()      # still the answer looked up a moment ago
    stack.gw._console_tls_at -= gwapp.CONSOLE_TLS_S
    assert health(stack.url, "localhost").json()["console"] == "https://localhost/"


def test_startos_gives_the_port_of_the_name_asked_under(startos):
    assert health(startos.url, "localhost").json()["console"] == "https://localhost:49800/"
    assert health(startos.url, "127.0.0.1").json()["console"] == "https://127.0.0.1/"
    # an IPv6 address in any of its forms
    for host in ("[::1]", "[0:0::1]:8080", "[0::0:1]"):
        assert health(startos.url, host).json()["console"] == "https://[::1]:50800/"
    # through StartOS's proxy port (the API's HTTPS interface) as well
    assert health(f"http://127.0.0.1:{startos.proxied_port}", "localhost").json()["console"] == "https://localhost:49800/"


def test_startos_says_nothing_for_a_name_it_did_not_list(startos):
    """One of the server's names that StartOS gave no console port for: no address rather than a guessed port."""
    me = socket.gethostname().lower()
    assert me in startos.gw.names
    assert "console" not in health(startos.url, me).json()
    startos.gw.net.console_ports = {}
    assert "console" not in health(startos.url, "localhost").json()


def test_startos_ignores_the_consoles_own_certificate(startos, tmp_path, monkeypatch):
    """Behind StartOS's proxy only the package's ports count, even with a certificate in tls/."""
    tls_dir(tmp_path, monkeypatch)
    startos.gw.net.console_ports = {}
    assert "console" not in health(startos.url, "localhost").json()


@pytest.mark.parametrize("host", HOSTILE)
def test_startos_a_hostile_host_gets_no_console_address(startos, host):
    # even a name in the package's list is not enough: it must be one of the server's names as well
    startos.gw.net.console_ports = {**startos.gw.net.console_ports, "evil.example": 443,
                                    "localhost.evil.example": 443, "2001:db8::1": 443}
    startos.gw.net.lan_names = startos.gw.net.lan_names | {"evil.example", "localhost.evil.example", "2001:db8::1"}
    r = health(startos.url, host)
    assert r.status_code == 200 and "console" not in r.json() and "startos" not in r.json()
    assert b"evil" not in r.content and b"2001:db8" not in r.content


def test_net_reads_the_console_ports_by_name():
    n = config.net({"gateway": {"console_ports": {"Your-Server.local": 49800, "[2001:DB8::1]": "443", "bad": "x",
                                                  "z": 0, "w": "٤٤٣", "v": 70000}}})
    assert n.console_ports == {"your-server.local": 49800, "2001:db8::1": 443}
    n = config.net({"gateway": {"lan_names": ["Your-Server.local", "[2001:DB8:0::1]", "", 5]}})
    assert n.lan_names == {"your-server.local", "2001:db8::1"} and config.net({}).lan_names == frozenset()
    assert config.net({}).console_ports == {} and config.net({"gateway": {"console_ports": ["x"]}}).console_ports == {}


def test_startos_gives_its_own_interface_on_the_servers_local_name_and_addresses(startos):
    assert health(startos.url, "localhost").json()["startos"] == "https://localhost/"
    assert health(startos.url, "127.0.0.1:8080").json()["startos"] == "https://127.0.0.1/"
    for host in ("[::1]", "[0:0::1]:8080"):
        assert health(startos.url, host).json()["startos"] == "https://[::1]/"
    # through StartOS's proxy port too, and whatever the console's port is (or none)
    startos.gw.net.console_ports = {}
    assert health(f"http://127.0.0.1:{startos.proxied_port}", "localhost").json()["startos"] == "https://localhost/"


def test_startos_says_nothing_of_its_interface_for_other_names(startos):
    """A name of the server that is no .local name or address (a domain, an onion): no `startos`."""
    startos.gw.names = startos.gw.names | {"your-server.example", "abcdefghij.onion"}
    for host in ("your-server.example", "abcdefghij.onion", socket.gethostname().lower()):
        h = health(startos.url, host).json()
        assert "startos" not in h, host


def test_no_startos_off_startos(stack, tmp_path, monkeypatch):
    """Standalone, even with the names set: StartOS's interface is only behind StartOS."""
    tls_dir(tmp_path, monkeypatch)
    stack.gw.net.lan_names = frozenset({"localhost", "127.0.0.1"})
    for host in ("localhost", "127.0.0.1"):
        assert "startos" not in health(stack.url, host).json()
    assert stack.gw.startos_url("localhost") is None and stack.gw.startos_url(None) is None
