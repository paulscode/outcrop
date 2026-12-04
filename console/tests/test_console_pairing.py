"""The console's pairing routes (Connect, Pair a device) and HTTPS for apps, against the real gateway on the fake Strata."""
from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from outcrop.common import db, tokens
from outcrop.console import auth
from outcrop.console.app import create_app
from outcrop.console.ctx import Options

PW = "glacier lantern velvet orbit moss pilgrim"
H = {"X-Outcrop": "1", "Origin": "http://localhost"}


@pytest.fixture
def c(stack, tmp_path):
    auth.set_password(stack.con, "dev", PW)
    app = create_app(Options(dev=True, https=False, strata_url=stack.fake.url, db_path=stack.db_path, fake_units=True,
                             gateway_sock=stack.sock_path, web_dist=tmp_path / "dist", gateway_url=stack.url))
    with TestClient(app, base_url="http://localhost") as cl:
        assert cl.post("/api/auth/login", json={"username": "dev", "password": PW}, headers=H).status_code == 200
        cl.stack = stack
        yield cl


def ask(stack, name="my-laptop", wants=None):
    r = httpx.post(stack.url + "/v1/outcrop/pair", json={"name": name, **({"wants": wants} if wants else {})})
    assert r.status_code == 201, r.text
    return r.json()


def test_open_list_approve_collect(c):
    st = c.get("/api/pairing").json()
    assert st["open"] is False and st["requests"] == [] and st["https"] is None
    o = c.post("/api/pairing/open", json={"minutes": 10}, headers=H).json()
    assert o["open"] and o["by"] == "dev" and o["multi"] is False
    d = ask(c.stack)
    (item,) = c.get("/api/pairing").json()["requests"]
    assert item["code"] == d["code"][:4] and item["name"] == "my-laptop" and "secret" not in item
    wrong = c.post(f"/api/pairing/{item['id']}/approve", json={"code": "ZZZZ" if d["code"][5:] != "ZZZZ" else "YYYY",
                                                              "scopes": ["inference"]}, headers=H)
    assert wrong.status_code == 400 and wrong.json()["field"] == "code"
    ok = c.post(f"/api/pairing/{item['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference"],
                                                           "expires": "never"}, headers=H)
    assert ok.status_code == 200 and ok.json()["request"]["state"] == "approved"
    got = httpx.post(c.stack.url + "/v1/outcrop/pair/collect", json={"id": d["id"], "secret": d["secret"]}).json()
    assert got["status"] == "approved" and got["expires_at"] is None
    t = tokens.get(c.stack.con, got["token_id"])
    assert t["created_by"] == "dev" and t["kind"] == "user"
    ap = db.events(c.stack.con, 50, ["pair.approve"])[0]
    assert ap["actor"] == "dev" and ap["source"] == "testclient"


def test_the_routes_need_a_session_and_the_console_header(c):
    c.post("/api/pairing/open", json={}, headers=H)
    assert c.post("/api/pairing/close").status_code == 403            # no X-Outcrop header: CSRF
    with TestClient(c.app, base_url="http://localhost") as anon:
        assert anon.get("/api/pairing").status_code == 401
        assert anon.post("/api/pairing/open", json={}, headers=H).status_code == 401
    assert c.get("/api/pairing").json()["open"] is True


def test_open_is_ten_minutes_at_most(c):
    assert c.post("/api/pairing/open", json={"minutes": 11}, headers=H).status_code == 422
    assert c.post("/api/pairing/open", json={"minutes": 0}, headers=H).status_code == 422
    o = c.post("/api/pairing/open", json={"minutes": 2, "multi": True}, headers=H).json()
    assert 110 < o["until"] - time.time() <= 120 and o["multi"] is True


def test_web_needs_the_password_again(c, monkeypatch):
    c.post("/api/pairing/open", json={}, headers=H)
    d = ask(c.stack, wants=["inference", "web"])
    monkeypatch.setattr(auth, "REAUTH_S", 0)
    r = c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference", "web"]},
               headers=H)
    assert r.status_code == 403 and r.json()["detail"]["reauth"] is True
    # without web it needs nothing more
    assert c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference"]},
                  headers=H).status_code == 200


def test_scopes_must_be_given(c):
    c.post("/api/pairing/open", json={}, headers=H)
    d = ask(c.stack, wants=["inference", "web"])
    assert c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:]}, headers=H).status_code == 422
    assert c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": []},
                  headers=H).status_code == 422


def test_reject_and_close(c):
    c.post("/api/pairing/open", json={"multi": True}, headers=H)
    d = ask(c.stack, "a")
    ask(c.stack, "b")
    r = c.post(f"/api/pairing/{d['id']}/reject", headers=H).json()
    assert [x["name"] for x in r["requests"]] == ["b"]
    assert c.post(f"/api/pairing/{d['id']}/reject", headers=H).status_code == 404
    assert c.post("/api/pairing/close", headers=H).json()["open"] is False
    kinds = [e["kind"] for e in db.events(c.stack.con, 50, ["pair.*"])]
    assert "pair.reject" in kinds and "pair.close" in kinds and "pair.expire" in kinds


def test_the_name_taken_and_replace(c):
    c.stack.token("my-laptop")
    c.post("/api/pairing/open", json={}, headers=H)
    d = ask(c.stack)
    r = c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference"]}, headers=H)
    assert r.status_code == 400 and r.json()["field"] == "name" and "already exists" in r.json()["error"]
    other = c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference"],
                                                            "name": "my-laptop-2"}, headers=H)
    assert other.status_code == 200 and other.json()["request"]["approved"]["name"] == "my-laptop-2"


def test_without_the_gateway_pairing_says_so(tmp_path, stack):
    auth.set_password(stack.con, "dev", PW)
    app = create_app(Options(dev=True, https=False, strata_url=stack.fake.url, db_path=stack.db_path, fake_units=True,
                             gateway_sock=tmp_path / "none.sock", web_dist=tmp_path / "dist"))
    with TestClient(app, base_url="http://localhost") as cl:
        cl.post("/api/auth/login", json={"username": "dev", "password": PW}, headers=H)
        r = cl.get("/api/pairing")
        assert r.status_code == 503 and "gateway" in r.text
        assert cl.get("/api/connect/https").status_code == 503


def test_connect_https(c, tmp_path, monkeypatch):
    from outcrop.common import config
    from outcrop.console import tls
    tdir = tmp_path / "tls"
    tdir.mkdir()
    monkeypatch.setattr(config, "TLS_DIR", tdir)
    _, cert = tls.make_ca(tls.Names(["your-server.local"], ["127.0.0.1"]))
    (tdir / "ca.crt").write_bytes(tls.pem_cert(cert))
    assert c.get("/api/connect/https").json() == {"port": None}
    c.stack.gw.net.https_port, c.stack.gw.https_live = 8443, True
    d = c.get("/api/connect/https").json()
    assert d == {"port": 8443, "ca": "/v1/outcrop/ca.crt", "ca_sha256": tls.fingerprint(cert), "ca_from": "console",
                 "startos": False}


def test_the_live_topic_carries_the_list(c):
    c.post("/api/pairing/open", json={}, headers=H)
    live = c.app.state.live
    seen = []
    deadline = time.time() + 5
    ask(c.stack, "live-one")
    while time.time() < deadline:
        snap = live.snap.get("pairing")
        if snap and snap.get("requests"):
            seen = snap["requests"]
            break
        time.sleep(0.05)
    assert seen and seen[0]["name"] == "live-one" and "secret" not in str(snap)


def test_an_expiry_under_an_hour_is_refused(c):
    c.post("/api/pairing/open", json={}, headers=H)
    d = ask(c.stack, "brief")
    r = c.post(f"/api/pairing/{d['id']}/approve", json={"code": d["code"][5:], "scopes": ["inference"], "expires": "30m"},
               headers=H)
    assert r.status_code == 400 and r.json()["field"] == "expires"


def test_the_console_answers_at_a_tunnel_address(stack, tmp_path, monkeypatch):
    """An OpenVPN tun0 address is still one of the server's own names: the console accepts its page's changes there."""
    from outcrop.common import config

    class R:
        returncode = 0
        stdout = ("2: eth0    inet 10.20.30.4/24 scope global eth0\n"
                  "5: tun0    inet 10.8.0.1/24 scope global tun0\n")
    monkeypatch.setattr(config.subprocess, "run", lambda *a, **kw: R())
    auth.set_password(stack.con, "dev", PW)
    app = create_app(Options(dev=False, https=False, strata_url=stack.fake.url, db_path=stack.db_path, fake_units=True,
                             gateway_sock=stack.sock_path, web_dist=tmp_path / "dist"))
    with TestClient(app, base_url="http://10.8.0.1") as cl:
        hdr = {"X-Outcrop": "1", "Origin": "http://10.8.0.1"}
        assert cl.post("/api/auth/login", json={"username": "dev", "password": PW}, headers=hdr).status_code == 200
        assert cl.post("/api/pairing/open", json={}, headers=hdr).status_code == 200
        bad = cl.post("/api/pairing/close", headers={"X-Outcrop": "1", "Origin": "http://10.99.0.1"})
        assert bad.status_code == 403
