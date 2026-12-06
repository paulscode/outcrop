"""HTTPS for apps: GET /v1/outcrop/ca.crt, /health's `https`, the pairing answer's `https`, standalone and behind StartOS."""
from __future__ import annotations

import base64
import hashlib
import time

from pathlib import Path

import httpx
import pytest
from cryptography import x509

from conftest import Stack
from outcrop.common import cafile, config
from outcrop.console import tls

CA = "/v1/outcrop/ca.crt"


def make_ca(tmp_path, name="ca.crt"):
    names = tls.Names(["your-server.local", "your-server", "localhost"], ["127.0.0.1"])
    _, cert = tls.make_ca(names)
    p = tmp_path / name
    p.write_bytes(tls.pem_cert(cert))
    return p, cert


@pytest.fixture
def standalone(tmp_path, monkeypatch):
    """The gateway with its own TLS port (as on Ubuntu with gateway.https_port): the console's CA in tls/."""
    tdir = tmp_path / "tls"
    tdir.mkdir()
    monkeypatch.setattr(config, "TLS_DIR", tdir)
    _, cert = make_ca(tdir)
    s = Stack(tmp_path)
    s.gw.net.https_port = 8443
    s.gw.https_live = True
    try:
        yield s, cert
    finally:
        s.stop()


def test_no_https_no_ca(stack):
    r = httpx.get(stack.url + CA)
    assert r.status_code == 404 and r.json()["error"]["code"] == "no_ca" and "no HTTPS port" in r.json()["error"]["message"]
    assert httpx.get(stack.url + "/health").json()["https"] is None
    assert stack.control("GET", "/https") == {"port": None}


def test_https_configured_without_a_certificate_is_no_https(stack, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "TLS_DIR", tmp_path / "none")
    stack.gw.net.https_port = 8443                  # configured, but the gateway did not start it (no certificate)
    assert httpx.get(stack.url + "/health").json()["https"] is None
    assert httpx.get(stack.url + CA).status_code == 404


def test_standalone_serves_the_consoles_ca(standalone):
    s, cert = standalone
    r = httpx.get(s.url + CA)
    assert r.status_code == 200 and r.headers["content-type"] == "application/x-pem-file"
    assert 'filename="outcrop-ca.crt"' in r.headers["content-disposition"]
    got = x509.load_pem_x509_certificate(r.content)
    assert got == cert
    fp = tls.fingerprint(cert)
    assert cafile.parse(r.content).sha256 == fp and len(fp) == 95 and fp.count(":") == 31
    assert httpx.head(s.url + CA).status_code == 200
    # /health says where HTTPS is and where its CA is, never the fingerprint (it travels over plain HTTP too)
    assert httpx.get(s.url + "/health").json()["https"] == {"port": 8443, "ca": CA}
    d = s.control("GET", "/https")
    assert d == {"port": 8443, "ca": CA, "ca_sha256": fp, "ca_from": "console", "startos": False}
    # only the API port
    assert httpx.get(s.ollama_url + CA).status_code == 404
    # public: no token needed, and it is not a refused request
    assert s.gw.counts["denied"] == 0


def test_the_ca_is_read_again_when_it_changes(standalone, tmp_path):
    s, cert = standalone
    first = httpx.get(s.url + CA).content
    time.sleep(0.01)
    _, cert2 = make_ca(config.TLS_DIR)
    second = httpx.get(s.url + CA).content
    assert first != second and x509.load_pem_x509_certificate(second) == cert2


def test_a_paired_computer_gets_the_https_address_and_fingerprint(standalone):
    s, cert = standalone
    s.control("POST", "/pair/open", {"by": "dev"})
    d = httpx.post(s.url + "/v1/outcrop/pair", json={"name": "laptop"}, headers={"Host": "localhost"}).json()
    s.control("POST", "/pair/approve", {"id": d["id"], "last4": d["code"][5:], "by": "dev"})
    got = httpx.post(s.url + "/v1/outcrop/pair/collect", json={"id": d["id"], "secret": d["secret"]},
                     headers={"Host": "localhost"}).json()
    assert got["https"] == {"url": "https://localhost:8443", "port": 8443, "ca": CA, "ca_sha256": tls.fingerprint(cert)}
    # what the computer fetches matches what it was given
    pem = httpx.get(s.url + CA).content
    der = base64.b64decode(b"".join(pem.strip().splitlines()[1:-1]))
    assert ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest()) == got["https"]["ca_sha256"]


@pytest.fixture
def startos(tmp_path, monkeypatch):
    """Behind StartOS: the TLS port is StartOS's proxy (proxied_port), on the port StartOS assigned
    (https_public_port), and its CA is StartOS's root, which docker/prepare.sh writes to the file https_ca names."""
    monkeypatch.setenv("OUTCROP_PLATFORM", "startos")
    s = Stack(tmp_path, proxied=True)
    s.gw.net.https_public_port = 49443
    s.gw.startos = True
    try:
        yield s
    finally:
        s.stop()


def test_startos_serves_its_root_ca(startos, tmp_path):
    p, cert = make_ca(tmp_path, "startos-root-ca.crt")
    startos.gw.net.https_ca = str(p)
    r = httpx.get(startos.url + CA)
    assert r.status_code == 200 and x509.load_pem_x509_certificate(r.content) == cert
    assert httpx.get(startos.url + "/health").json()["https"] == {"port": 49443, "ca": CA}
    d = startos.control("GET", "/https")
    assert d["ca_from"] == "startos" and d["startos"] is True and d["ca_sha256"] == tls.fingerprint(cert)
    # through StartOS's proxy port too
    assert httpx.get(f"http://127.0.0.1:{startos.proxied_port}{CA}").status_code == 200


def test_startos_without_its_root_ca_says_so(startos, tmp_path):
    startos.gw.net.https_ca = str(tmp_path / "missing.crt")
    r = httpx.get(startos.url + CA)
    assert r.status_code == 404 and r.json()["error"]["code"] == "no_ca"
    assert "StartOS" in r.json()["error"]["message"]
    assert httpx.get(startos.url + "/health").json()["https"] == {"port": 49443}
    d = startos.control("GET", "/https")
    assert d["ca"] is None and d["ca_sha256"] is None and d["startos"] is True


def test_a_file_without_a_certificate_is_no_ca(startos, tmp_path):
    p = tmp_path / "junk.crt"
    p.write_text("-----BEGIN CERTIFICATE-----\n!!!!\n-----END CERTIFICATE-----\n")
    startos.gw.net.https_ca = str(p)
    assert httpx.get(startos.url + CA).status_code == 404


def test_parse_takes_the_first_certificate_only(tmp_path):
    a, ca = make_ca(tmp_path, "a.crt")
    b, cb = make_ca(tmp_path, "b.crt")
    both = cafile.parse(a.read_bytes() + b.read_bytes())
    assert x509.load_pem_x509_certificate(both.pem) == ca and both.sha256 == tls.fingerprint(ca)
    assert cafile.parse(b"") is None and cafile.parse(b"no pem here") is None


def test_net_reads_the_https_settings():
    n = config.net({"gateway": {"https_public_port": 49443, "https_ca": "/data/state/startos-root-ca.crt"}})
    assert n.https_public_port == 49443 and n.https_ca == "/data/state/startos-root-ca.crt"
    assert config.net({}).https_public_port == 0 and config.net({}).https_ca == ""


@pytest.mark.parametrize("files,port,live", [
    (("server-chain.pem", "server.key"), 8443, True),
    (("server-chain.pem",), 8443, False),
    (("server.key",), 8443, False),
    ((), 8443, False),
    (("server-chain.pem", "server.key"), 0, False),
])
def test_https_runs_only_with_a_port_and_the_certificate_and_key(tmp_path, monkeypatch, files, port, live):
    """As gateway/__main__.py starts the TLS port: https_port set, and both files in tls/."""
    import asyncio

    from outcrop.gateway.app import Gateway
    tdir = tmp_path / "tls"
    tdir.mkdir()
    for f in files:
        (tdir / f).write_text("x")
    monkeypatch.setattr(config, "TLS_DIR", tdir)
    gw = Gateway(config.Net(https_port=port), db_path=tmp_path / "g.db", pepper=b"p" * 32, upstream_key="k")
    try:
        assert gw.https_live is live
    finally:
        asyncio.run(gw.client.aclose())


def test_startos_gives_the_port_of_the_name_the_computer_paired_under(startos, tmp_path):
    p, cert = make_ca(tmp_path, "startos-root-ca.crt")
    startos.gw.net.https_ca = str(p)
    startos.gw.net.https_ports = {"localhost": 49443, "127.0.0.1": 50443}
    for host, port in (("127.0.0.1", 50443), ("localhost", 49443)):
        startos.control("POST", "/pair/open", {"by": "dev"})
        d = httpx.post(startos.url + "/v1/outcrop/pair", json={"name": f"n{port}"}, headers={"Host": host}).json()
        startos.control("POST", "/pair/approve", {"id": d["id"], "last4": d["code"][5:], "by": "dev"})
        got = httpx.post(startos.url + "/v1/outcrop/pair/collect", json={"id": d["id"], "secret": d["secret"]},
                         headers={"Host": host}).json()
        assert got["https"]["port"] == port and got["https"]["url"].endswith(f":{port}")
        assert got["https"]["ca_sha256"] == tls.fingerprint(cert)
    # a name StartOS did not list for the HTTPS interface (its onion, a public domain): no HTTPS rather than another
    # name's port
    assert startos.gw._https_for("abcdefgh.onion") is None
    # no list at all: the port /health lists
    startos.gw.net.https_ports = {}
    assert startos.gw._https_for("other.local")["port"] == 49443
    assert httpx.get(startos.url + "/health").json()["https"]["port"] == 49443


def test_net_reads_the_ports_by_name():
    n = config.net({"gateway": {"https_ports": {"Your-Server.local": 49443, "192.0.2.5": "50443", "bad": "x", "z": 0}}})
    assert n.https_ports == {"your-server.local": 49443, "192.0.2.5": 50443}


def test_ipv6_names_are_one_key_whatever_their_form(startos, tmp_path):
    n = config.net({"gateway": {"https_ports": {"[2001:DB8:0::1]": 50443, "Your-Server.local": 49443}}})
    assert n.https_ports == {"2001:db8::1": 50443, "your-server.local": 49443}
    startos.gw.net.https_ports = n.https_ports
    for host in ("2001:db8:0:0::1", "2001:DB8::1", "[2001:db8::1]"):
        assert startos.gw._https_for(host)["port"] == 50443
    assert startos.gw._https_for("2001:db8::1")["url"] == "https://[2001:db8::1]:50443"
    assert startos.gw._https_for("YOUR-SERVER.local")["port"] == 49443


def test_ports_with_other_digits_are_left_out():
    n = config.net({"gateway": {"https_ports": {"a": "٤٤٣", "b": "²", "c": "443", "d": "123456"}}})
    assert n.https_ports == {"c": 443}


def test_prepare_reads_ports_without_failing_on_strange_digits(tmp_path):
    """docker/prepare.sh's presets step, run alone: odd ports are left out rather than stopping the start (set -e)."""
    import re
    import subprocess
    import sys as _sys
    src = (Path(__file__).resolve().parents[2] / "docker" / "prepare.sh").read_text()
    py = re.search(r"<<'PY'\n(.*?)\nPY\n", src, re.S).group(1)
    presets = tmp_path / "presets.json"
    presets.write_text("{}")
    ca = tmp_path / "root.crt"
    ca.write_text("x")
    r = subprocess.run([_sys.executable, "-", str(presets), "10.0.3.1", "your-server.local", "٤٤٣", str(ca),
                        "your-server.local=49443,[2001:DB8::1]=50443,bad=²,x=99999",
                        "Your-Server.local=49800,[2001:DB8::1]=443,bad=٤٤٣",
                        "Your-Server.local, [2001:DB8:0::1],192.0.2.5,", "1"], input=py, text=True,
                       capture_output=True)
    assert r.returncode == 0, r.stderr
    import json as _json
    g = _json.loads(presets.read_text())["gateway"]
    assert g["https_public_port"] == 0 and g["https_ca"] == str(ca)
    assert g["https_ports"] == {"your-server.local": 49443, "2001:db8::1": 50443}
    assert g["console_ports"] == {"your-server.local": 49800, "2001:db8::1": 443}
    assert g["lan_names"] == ["192.0.2.5", "2001:db8::1", "your-server.local"]


def test_prepare_run_by_an_action_keeps_the_network_the_start_wrote(tmp_path):
    """Configure, the console password and Update hardware settings run docker/prepare.sh without StartOS's network
    (only the start passes it): the CA file and the gateway's HTTPS ports, names and console ports stay as the start
    wrote them, so the running gateway still serves the CA and pairing still hands it out."""
    import json as _json
    import re
    import subprocess
    import sys as _sys
    src = (Path(__file__).resolve().parents[2] / "docker" / "prepare.sh").read_text()
    assert "net=${OUTCROP_HOSTS+1}" in src and 'if [ -n "$net" ]; then' in src    # the CA file is touched only at start
    py = re.search(r"<<'PY'\n(.*?)\nPY\n", src, re.S).group(1)
    presets = tmp_path / "presets.json"
    ca = tmp_path / "root.crt"
    ca.write_text("x")
    start = {"https_public_port": 49443, "https_ca": str(ca), "https_ports": {"your-server.local": 49443},
             "console_ports": {"your-server.local": 49800}, "lan_names": ["your-server.local"],
             "hosts": ["your-server.local"]}
    presets.write_text(_json.dumps({"gateway": dict(start)}))
    r = subprocess.run([_sys.executable, "-", str(presets), "10.0.3.1", "", "", str(tmp_path / "gone.crt"), "", "", "",
                        "0"], input=py, text=True, capture_output=True)
    assert r.returncode == 0, r.stderr
    g = _json.loads(presets.read_text())["gateway"]
    assert {k: g[k] for k in start} == start and g["trusted_proxies"] == ["10.0.3.1"]
    # a start with no HTTPS details does replace them
    r = subprocess.run([_sys.executable, "-", str(presets), "10.0.3.1", "", "", str(tmp_path / "gone.crt"), "", "", "",
                        "1"], input=py, text=True, capture_output=True)
    assert r.returncode == 0, r.stderr
    g = _json.loads(presets.read_text())["gateway"]
    assert g["https_ca"] == "" and g["https_ports"] == {} and g["https_public_port"] == 0


def test_without_startos_https_is_offered_only_on_names_the_certificate_covers(startos, monkeypatch):
    """On Ubuntu the console's certificate (and its CA's name constraints) cover the server's own names and IPv4
    addresses: a computer that paired under an IPv6 address, or an address the connection arrived on that is none of
    them (a VPN's), gets no HTTPS address that could never pass TLS."""
    gw = startos.gw
    monkeypatch.setattr(gw, "startos", False)
    monkeypatch.setattr(gw.net, "proxied_port", 0)
    monkeypatch.setattr(gw, "https_info", lambda: {"port": 8443, "ca": CA})
    monkeypatch.setattr(gw, "names", frozenset({"localhost", "127.0.0.1", "your-server.local", "2001:db8::20"}))
    assert gw._https_for("your-server.local")["url"] == "https://your-server.local:8443"
    assert gw._https_for("2001:db8::20") is None
    assert gw._https_for("100.64.0.7") is None
