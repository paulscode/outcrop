"""Pairing a computer (gateway/pairing.py, docs/SECURITY.md "Pairing"): every rule of the design, through the gateway's API
port and its control socket, and the parts that are pure logic on their own."""
from __future__ import annotations

import asyncio
import ipaddress
import threading
import time

import httpx
import pytest

from conftest import Stack, chat
from outcrop.common import db, policy, tokens
from outcrop.gateway import pairing
from outcrop.gateway.pairing import CODE_ALPHABET, PairError, Pairing, lan_subnet, norm_code

PAIR, COLLECT = "/v1/outcrop/pair", "/v1/outcrop/pair/collect"


@pytest.fixture
def pstack(tmp_path):
    """The gateway with the proxy port, so a test can come from any address (X-Forwarded-For from the trusted proxy)."""
    s = Stack(tmp_path, proxied=True)
    try:
        yield s
    finally:
        s.stop()


def ask(url, name="my-laptop", wants=None, **headers):
    body = {"name": name, **({"wants": wants} if wants is not None else {})}
    return httpx.post(url + PAIR, json=body, headers=headers, timeout=10)


def collect(url, rid, secret, **headers):
    return httpx.post(url + COLLECT, json={"id": rid, "secret": secret}, headers=headers, timeout=10)


def via(s, ip):
    """The proxy port, as a client at `ip`."""
    return f"http://127.0.0.1:{s.proxied_port}", {"X-Forwarded-For": ip}


def open_(s, seconds=600, multi=False):
    return s.control("POST", "/pair/open", {"seconds": seconds, "multi": multi, "by": "dev"})


def approve(s, rid, last4, **kw):
    return s.control("POST", "/pair/approve", {"id": rid, "last4": last4, "by": "dev", **kw})


def last4(d):
    return d["code"].split("-")[1]


def events(s, kind):
    return [e for e in db.events(s.con, 200, [kind])]


def wait_for(cond, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ------------------------------------------------------------------------------------------------- closed and open

def test_closed_both_endpoints_answer_403_and_nothing_is_stored(stack):
    r = ask(stack.url)
    assert r.status_code == 403 and r.json()["error"]["code"] == "pairing_closed"
    assert collect(stack.url, "pr_x", "y").status_code == 403
    assert stack.gw.pairing.requests == {}
    assert events(stack, "pair.ask") == []
    h = httpx.get(stack.url + "/health").json()
    assert h["pairing"] == "closed" and "pairing" in h["features"] and "ca" in h["features"]


def test_a_window_opens_and_health_says_so_and_it_lasts_ten_minutes_at_most(stack):
    assert stack.control("POST", "/pair/open", {"seconds": 601, "by": "dev"})["error"]
    w = open_(stack)
    assert w["open"] and 599 <= w["until"] - time.time() <= 600 and w["multi"] is False
    assert httpx.get(stack.url + "/health").json()["pairing"] == "open"
    assert httpx.get(stack.ollama_url + "/health").json()["pairing"] == "open"
    stack.control("POST", "/pair/close", {"by": "dev"})
    assert httpx.get(stack.url + "/health").json()["pairing"] == "closed"
    kinds = [e["kind"] for e in db.events(stack.con, 20, ["pair.*"])]
    assert kinds == ["pair.close", "pair.open"]


def test_the_ollama_port_has_no_pairing(stack):
    open_(stack)
    assert ask(stack.ollama_url).status_code == 404
    assert httpx.post(stack.ollama_url + COLLECT, json={}).status_code == 404


# -------------------------------------------------------------------------------------------------- the whole flow

def test_ask_approve_collect_and_the_token_works(stack):
    open_(stack)
    r = ask(stack.url, wants=["inference"], **{"User-Agent": "fieldbook/0.1.0"})
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    d = r.json()
    assert set(d) == {"id", "code", "secret", "name", "wants", "expires_at", "expires_in", "poll_s"}
    assert len(d["code"]) == 9 and d["code"][4] == "-" and all(c in CODE_ALPHABET for c in d["code"].replace("-", ""))
    assert len(d["secret"]) >= 43 and d["poll_s"] == 2 and 590 <= d["expires_in"] <= 600 and d["wants"] == ["inference"]
    # the console sees the name, the address, what it wants and half the code: never the secret or the other half
    lst = stack.control("GET", "/pair")
    (item,) = lst["requests"]
    assert item["code"] == d["code"][:4] and item["ip"] == "127.0.0.1" and item["name"] == "my-laptop"
    assert item["subnet"] is None                       # loopback is no LAN address: only this address is offered
    assert d["secret"] not in str(lst) and last4(d) not in str(lst).replace(item["code"], "")
    # waiting
    w = collect(stack.url, d["id"], d["secret"])
    assert w.status_code == 202 and w.json()["status"] == "waiting"
    time.sleep(1.05)
    # the wrong four characters approve nothing
    bad = approve(stack, d["id"], "2222" if last4(d) != "2222" else "3333")
    assert "error" in bad and bad["field"] == "code"
    ok = approve(stack, d["id"], last4(d).lower(), expires="30d")
    assert ok["ok"] and ok["request"]["state"] == "approved"
    row = stack.con.execute("SELECT * FROM tokens WHERE name='my-laptop'").fetchone()
    # the token's id is shown with the approval (the Connect page matches its requests by it); its plaintext never
    assert ok["request"]["approved"]["token_id"] == row["id"]
    assert stack.control("GET", "/pair")["requests"][0]["approved"]["token_id"] == row["id"]
    assert row["kind"] == "pairing" and 110 < row["expires_at"] - time.time() <= 120
    c = collect(stack.url, d["id"], d["secret"])
    assert c.status_code == 200
    got = c.json()
    assert got["status"] == "approved" and got["name"] == "my-laptop" and got["scopes"] == ["inference"]
    assert got["networks"] == ["127.0.0.1/32"] and got["listeners"] == ["openai"] and got["https"] is None
    assert 29 * 86400 < got["expires_at"] - time.time() <= 30 * 86400 and got["replaced"] is None
    assert got["token_id"] == row["id"]                 # the token the console saw approved is the one collected
    t = tokens.get(stack.con, got["token_id"])
    assert t["kind"] == "user" and t["expires_at"] == got["expires_at"]
    tok = got["token"]
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(),
                      headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    # the API port only: not the Ollama port
    assert httpx.post(stack.ollama_url + "/api/chat", json={"model": "m", "messages": []},
                      headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    # returned once: the request is forgotten
    time.sleep(1.05)
    again = collect(stack.url, d["id"], d["secret"])
    assert again.status_code in (403, 404) and "token" not in again.text
    kinds = [e["kind"] for e in db.events(stack.con, 50, ["pair.*"])]
    for k in ("pair.open", "pair.ask", "pair.approve", "pair.close", "pair.collect"):
        assert k in kinds
    ap = events(stack, "pair.approve")[0]
    assert ap["actor"] == "dev" and ap["details"]["scopes"] == ["inference"] and ap["details"]["cidrs"] == ["127.0.0.1/32"]
    assert tok not in str(db.events(stack.con, 200)) and d["secret"] not in str(db.events(stack.con, 200))


def test_one_device_closes_the_window_on_approval_and_the_others_are_told(pstack):
    open_(pstack)
    u1, h1 = via(pstack, "192.0.2.10")
    u2, h2 = via(pstack, "192.0.2.11")
    a = ask(u1, "one", **h1).json()
    b = ask(u2, "two", **h2).json()
    assert approve(pstack, a["id"], last4(a))["ok"]
    assert httpx.get(pstack.url + "/health").json()["pairing"] == "closed"
    # the other request ended with the window: its computer is told once, then it is forgotten
    e = collect(u2, b["id"], b["secret"], **h2)
    assert e.status_code == 410 and e.json()["status"] == "expired"
    time.sleep(1.05)
    assert collect(u2, b["id"], b["secret"], **h2).status_code == 404
    # collecting after the window closed still works within the two minutes
    assert collect(u1, a["id"], a["secret"], **h1).status_code == 200
    assert [e["details"]["reason"] for e in events(pstack, "pair.close")] == ["paired"]
    assert len(events(pstack, "pair.expire")) == 1


def test_more_than_one_device_keeps_the_window_open(pstack):
    open_(pstack, multi=True)
    u1, h1 = via(pstack, "192.0.2.10")
    a = ask(u1, "one", **h1).json()
    assert approve(pstack, a["id"], last4(a))["open"] is True
    assert httpx.get(pstack.url + "/health").json()["pairing"] == "open"


# ------------------------------------------------------------------------------------------------- what is asked

@pytest.mark.parametrize("wants", [["admin"], ["telemetry"], ["inference", "admin"], [], "inference", [1],
                                   ["inference", "web", "web"], ["switch", "switch"],
                                   ["inference", "web", "switch", "switch"]])
def test_only_inference_web_and_switch_can_be_asked_for(stack, wants):
    open_(stack)
    r = ask(stack.url, wants=wants)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_wants"
    assert stack.gw.pairing.requests == {}


@pytest.mark.parametrize("name", ["", " ", "-dash-first", "x" * 65, "bad/slash", None, 7])
def test_the_name_is_checked_when_the_request_arrives(stack, name):
    open_(stack)
    r = httpx.post(stack.url + PAIR, json={"name": name})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_name"
    assert stack.gw.pairing.requests == {}


def test_what_is_granted_is_what_was_asked_or_less(stack):
    open_(stack, multi=True)
    d = ask(stack.url, "a", wants=["inference"]).json()
    assert approve(stack, d["id"], last4(d), scopes=["inference", "web"])["field"] == "scopes"
    assert approve(stack, d["id"], last4(d), scopes=["admin"])["field"] == "scopes"
    d2 = ask(stack.url, "b", wants=["web", "inference"]).json()
    assert d2["wants"] == ["inference", "web"]
    assert approve(stack, d2["id"], last4(d2), scopes=["inference"])["ok"]
    time.sleep(1.05)
    assert collect(stack.url, d2["id"], d2["secret"]).json()["scopes"] == ["inference"]


def test_the_network_choice(stack, monkeypatch):
    open_(stack, multi=True)
    d = ask(stack.url, "a").json()
    # no LAN subnet for this request: only its address
    assert approve(stack, d["id"], last4(d), network="subnet")["field"] == "network"
    assert approve(stack, d["id"], last4(d), network="none")["field"] == "network"
    # a request from a real LAN address is offered its subnet, by default
    monkeypatch.setattr(pairing, "lan_subnet", lambda ip, nets, **kw: "127.0.0.0/8")
    d2 = ask(stack.url, "b").json()
    assert stack.gw.pairing.requests[d2["id"]].subnet == "127.0.0.0/8"
    assert approve(stack, d2["id"], last4(d2))["request"]["approved"]["networks"] == ["127.0.0.0/8"]
    d3 = ask(stack.url, "c").json()
    assert approve(stack, d3["id"], last4(d3), network="address")["request"]["approved"]["networks"] == ["127.0.0.1/32"]


# -------------------------------------------------------------------------------------------------- browsers

@pytest.mark.parametrize("headers", [{"Origin": "http://127.0.0.1"}, {"Origin": "null"},
                                     {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"},
                                     {"Host": "evil.example"}, {"Host": "rebind.example:8080"}])
def test_a_browser_can_neither_start_nor_collect(stack, headers):
    stack.set("cors.origins", ["*"])                # even when every origin is allowed elsewhere
    open_(stack)
    for path in (PAIR, COLLECT):
        r = httpx.post(stack.url + path, json={"name": "x"}, headers=headers)
        assert r.status_code == 403, (path, headers)
        assert not any(k.lower().startswith("access-control") for k in r.headers)
    assert stack.gw.pairing.requests == {}


def test_what_nodes_fetch_sends_is_no_browser(stack):
    """Node's fetch (Fieldbook's) sends Sec-Fetch-Mode: cors, but neither Origin nor Sec-Fetch-Site."""
    open_(stack)
    hdr = {"sec-fetch-mode": "cors", "accept-language": "*", "user-agent": "node"}
    assert httpx.post(stack.url + PAIR, json={"name": "node"}, headers=hdr).status_code == 201


def test_approving_after_the_window_ran_out(stack):
    open_(stack)
    d = ask(stack.url, "late").json()
    stack.gw.pairing.window.until = time.time() - 0.1      # ran out; the tick has not closed it yet
    assert "closed" in approve(stack, d["id"], last4(d))["error"]
    assert stack.con.execute("SELECT count(*) FROM tokens WHERE name='late'").fetchone()[0] == 0


def test_no_preflight_is_answered_for_pairing(stack):
    stack.set("cors.origins", ["*"])
    open_(stack)
    for path in (PAIR, COLLECT, PAIR + "/"):
        r = httpx.options(stack.url + path, headers={"Origin": "http://192.0.2.9", "Access-Control-Request-Method": "POST"})
        assert r.status_code == 403 and not any(k.lower().startswith("access-control") for k in r.headers)
    # other routes keep their preflight
    assert httpx.options(stack.url + "/v1/chat/completions", headers={"Origin": "http://192.0.2.9"}).status_code == 204


def test_a_get_is_405(stack):
    open_(stack)
    assert httpx.get(stack.url + PAIR).status_code == 405


# ------------------------------------------------------------------------------------------------------ the body

def test_the_body_is_one_kib_at_most_and_json(stack):
    open_(stack)
    big = httpx.post(stack.url + PAIR, content=b'{"name": "' + b"a" * 1100 + b'"}',
                     headers={"Content-Type": "application/json"})
    assert big.status_code == 413
    assert httpx.post(stack.url + PAIR, content=b"not json").status_code == 400
    assert httpx.post(stack.url + PAIR, json=["name"]).status_code == 400
    # chunked, no Content-Length: counted as it arrives
    def gen():
        yield b'{"name": "'
        yield b"b" * 2000
        yield b'"}'
    assert httpx.post(stack.url + PAIR, content=gen()).status_code == 413
    assert stack.gw.pairing.requests == {}


# ------------------------------------------------------------------------------------------------------ the limits

def test_five_waiting_in_a_window_three_from_one_address(pstack):
    open_(pstack, multi=True)
    u, h = via(pstack, "192.0.2.1")
    for i in range(3):
        assert ask(u, f"a{i}", **h).status_code == 201
    r = ask(u, "a3", **h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "pairing_full" and r.headers["retry-after"]
    u2, h2 = via(pstack, "192.0.2.2")
    assert ask(u2, "b0", **h2).status_code == 201
    assert ask(u2, "b1", **h2).status_code == 201
    u3, h3 = via(pstack, "192.0.2.3")
    full = ask(u3, "c0", **h3)
    assert full.status_code == 429 and full.json()["error"]["code"] == "pairing_full"
    # rejecting frees a place
    first = pstack.control("GET", "/pair")["requests"][0]
    assert pstack.control("POST", "/pair/reject", {"id": first["id"], "by": "dev"})["open"]
    assert ask(u3, "c0", **h3).status_code == 201


def test_an_ipv6_64_counts_as_one_address(pstack):
    open_(pstack, multi=True)
    for i in range(1, 4):
        u, h = via(pstack, f"2001:db8:1:2::{i}")
        assert ask(u, f"v{i}", **h).status_code == 201
    u, h = via(pstack, "2001:db8:1:2:ffff::9")
    assert ask(u, "v4", **h).status_code == 429
    u, h = via(pstack, "2001:db8:1:3::1")          # another /64
    assert ask(u, "w", **h).status_code == 201


def test_six_asks_a_minute_from_one_address(pstack):
    open_(pstack, multi=True)
    u, h = via(pstack, "192.0.2.50")
    for i in range(6):
        r = ask(u, f"n{i}", **h)
        assert r.status_code == 201
        pstack.control("POST", "/pair/reject", {"id": r.json()["id"], "by": "dev"})
    r = ask(u, "n6", **h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded"
    assert 1 <= int(r.headers["retry-after"]) <= 60
    # another address has its own minute
    u2, h2 = via(pstack, "192.0.2.51")
    assert ask(u2, "ok", **h2).status_code == 201


def test_an_invalid_ask_counts_too(pstack):
    open_(pstack, multi=True)
    u, h = via(pstack, "192.0.2.60")
    for _ in range(6):
        assert ask(u, "-bad name", **h).status_code == 400
    r = ask(u, "good", **h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded"


def test_collecting_once_a_second_from_its_own_address_with_its_secret(pstack):
    open_(pstack)
    u, h = via(pstack, "192.0.2.10")
    d = ask(u, "x", **h).json()
    assert collect(u, d["id"], d["secret"], **h).status_code == 202
    fast = collect(u, d["id"], d["secret"], **h)
    assert fast.status_code == 429 and fast.headers["retry-after"] == "1"
    time.sleep(1.05)
    # a wrong secret, an unknown id, another address: the same 404
    answers = [collect(u, d["id"], "wrong-secret", **h)]
    time.sleep(1.05)
    answers.append(collect(u, "pr_000000000000000000000000", d["secret"], **h))
    uo, ho = via(pstack, "192.0.2.11")
    answers.append(collect(uo, d["id"], d["secret"], **ho))
    answers.append(httpx.post(u + COLLECT, json={"id": d["id"]}, headers=h))
    assert {a.status_code for a in answers} == {404}
    assert len({a.json()["error"]["message"] for a in answers}) == 1
    # the same /64 is the same address for IPv6
    pstack.control("POST", "/pair/close", {"by": "dev"})
    open_(pstack)
    u6, h6 = via(pstack, "2001:db8::10")
    d6 = ask(u6, "six", **h6).json()
    u7, h7 = via(pstack, "2001:db8::99")
    assert collect(u7, d6["id"], d6["secret"], **h7).status_code == 202


def test_failed_collections_a_minute_from_one_address_are_limited():
    p = Pairing(b"k" * 32)
    p.open(0.0, 600, "dev", False)
    with pytest.raises(PairError) as e:
        for i in range(pairing.COLLECT_FAILS_PER_MIN + 1):
            try:
                p.collect(1.0 + i * 0.01, "192.0.2.1", {"id": "x", "secret": "y"})
            except PairError as err:
                if err.status != 404:
                    raise
    assert e.value.status == 429
    with pytest.raises(PairError) as e2:
        p.collect(2.0, "192.0.2.2", {"id": "x", "secret": "y"})
    assert e2.value.status == 404
    # a right collection is never refused by the budget of failures
    r, secret = p.ask(3.0, "192.0.2.1", {"name": "mine"}, subnet=None, app="x", host="h")
    assert p.collect(3.1, "192.0.2.1", {"id": r.id, "secret": secret}) is r


def test_a_neighbour_on_the_same_64_cannot_lock_a_computer_out(pstack):
    open_(pstack)
    u, h = via(pstack, "2001:db8:1:2::10")
    d = ask(u, "victim", **h).json()
    approve(pstack, d["id"], last4(d))
    ua, ha = via(pstack, "2001:db8:1:2::666")
    codes = [collect(ua, "pr_junk", "x", **ha).status_code for _ in range(pairing.COLLECT_FAILS_PER_MIN + 5)]
    assert codes.count(404) == pairing.COLLECT_FAILS_PER_MIN and set(codes[-5:]) == {429}
    r = collect(u, d["id"], d["secret"], **h)
    assert r.status_code == 200 and r.json()["status"] == "approved"


def test_only_this_address_is_collected_from_that_very_address(pstack):
    open_(pstack, multi=True)
    u, h = via(pstack, "2001:db8:1:2::10")
    d = ask(u, "v6", **h).json()
    got = approve(pstack, d["id"], last4(d), network="address")["request"]["approved"]
    assert got["networks"] == ["2001:db8:1:2::10/128"]
    # the same /64, another address: as the token would not work from there, it is not collected from there
    uo, ho = via(pstack, "2001:db8:1:2::99")
    assert collect(uo, d["id"], d["secret"], **ho).status_code == 404
    time.sleep(1.05)
    c = collect(u, d["id"], d["secret"], **h).json()
    assert c["networks"] == ["2001:db8:1:2::10/128"]
    # waiting (not yet approved), the /64 is one address, as for every limit
    d2 = ask(u, "v6b", **h).json()
    assert collect(uo, d2["id"], d2["secret"], **ho).status_code == 202


# --------------------------------------------------------------------------------------------------- time running out

def test_the_window_runs_out_and_its_requests_end(pstack):
    open_(pstack, seconds=1)
    u, h = via(pstack, "192.0.2.10")
    d = ask(u, "x", **h).json()
    assert wait_for(lambda: httpx.get(pstack.url + "/health").json()["pairing"] == "closed")
    assert ask(u, "y", **h).status_code == 403
    assert wait_for(lambda: events(pstack, "pair.expire"))
    e = collect(u, d["id"], d["secret"], **h)
    assert e.status_code == 410 and e.json()["status"] == "expired"
    assert events(pstack, "pair.close")[0]["details"]["reason"] == "expired"


def test_a_token_nobody_collects_is_revoked(stack, monkeypatch):
    monkeypatch.setattr(pairing, "UNCOLLECTED_S", 1.0)
    open_(stack)
    d = ask(stack.url, "gave-up").json()
    approve(stack, d["id"], last4(d))
    tid = stack.con.execute("SELECT id FROM tokens WHERE name='gave-up'").fetchone()["id"]
    assert wait_for(lambda: tokens.get(stack.con, tid)["revoked_at"] is not None)
    assert tokens.get(stack.con, tid)["revoke_reason"] == "not collected"
    assert wait_for(lambda: events(stack, "pair.uncollected"))
    # its computer is told once that it ended, then it is forgotten
    r = collect(stack.url, d["id"], d["secret"])
    assert r.status_code == 410 and r.json()["status"] == "expired" and "lls_" not in r.text
    assert "start pairing again" in r.json()["error"]["message"]
    assert stack.gw.pairing.requests == {}
    time.sleep(1.05)
    assert collect(stack.url, d["id"], d["secret"]).status_code in (403, 404)


def test_a_restart_while_a_token_waits_revokes_it(stack):
    open_(stack)
    d = ask(stack.url, "restarted").json()
    approve(stack, d["id"], last4(d))
    tid = stack.con.execute("SELECT id FROM tokens WHERE name='restarted'").fetchone()["id"]
    # the gateway restarts: its memory is gone, and at start it revokes what nobody holds any more
    stack.gw.pairing = Pairing(stack.pepper)
    asyncio.run_coroutine_threadsafe(stack.gw._revoke_unpaired(), stack.loop).result(5)
    t = tokens.get(stack.con, tid)
    assert t["revoked_at"] and t["revoke_reason"] == "not collected: the gateway restarted"
    assert events(stack, "pair.uncollected")
    # the computer's request is gone and the window closed with the restart: a 403 that says to start over
    r = collect(stack.url, d["id"], d["secret"])
    assert r.status_code == 403 and "start pairing again" in r.json()["error"]["message"]
    assert "Pair a device" not in r.json()["error"]["message"]
    assert httpx.get(stack.url + "/health").json()["pairing"] == "closed"


def test_a_restart_of_the_real_gateway_revokes_what_nobody_holds(tmp_path):
    s1 = Stack(tmp_path)
    try:
        open_(s1)
        d = ask(s1.url, "restarted").json()
        approve(s1, d["id"], last4(d))
        tid = s1.con.execute("SELECT id FROM tokens WHERE name='restarted'").fetchone()["id"]
        assert tokens.get(s1.con, tid)["revoked_at"] is None
    finally:
        s1.stop()
    s2 = Stack(tmp_path)                    # the same database: Gateway.start revokes it
    try:
        t = tokens.get(s2.con, tid)
        assert t["revoked_at"] and t["revoke_reason"] == "not collected: the gateway restarted"
        assert [e["kind"] for e in db.events(s2.con, 5, ["pair.uncollected"])] == ["pair.uncollected"]
        assert collect(s2.url, d["id"], d["secret"]).status_code == 403
    finally:
        s2.stop()


def test_a_restart_while_a_request_waits_forgets_it(stack):
    open_(stack)
    d = ask(stack.url, "waiting").json()
    stack.gw.pairing = Pairing(stack.pepper)
    assert collect(stack.url, d["id"], d["secret"]).status_code == 403
    assert stack.con.execute("SELECT count(*) FROM tokens WHERE kind='pairing'").fetchone()[0] == 0


# ------------------------------------------------------------------------------------------------- reject, replace

def test_a_rejected_request_is_told_once(stack):
    open_(stack)
    d = ask(stack.url, "nope").json()
    lst = stack.control("POST", "/pair/reject", {"id": d["id"], "by": "dev"})
    assert lst["requests"] == []
    r = collect(stack.url, d["id"], d["secret"])
    assert r.status_code == 410 and r.json()["status"] == "rejected" and "token" not in r.json()
    time.sleep(1.05)
    assert collect(stack.url, d["id"], d["secret"]).status_code in (403, 404)
    assert events(stack, "pair.reject")[0]["actor"] == "dev"
    assert stack.con.execute("SELECT count(*) FROM tokens WHERE name='nope'").fetchone()[0] == 0


def test_replace_revokes_the_old_token_only_when_the_new_one_is_collected(stack):
    old = stack.token("my-laptop")
    open_(stack)
    d = ask(stack.url).json()
    taken = approve(stack, d["id"], last4(d))
    assert taken["field"] == "name" and "already exists" in taken["error"]
    assert approve(stack, d["id"], last4(d), replace=True)["ok"]
    hdr = {"Authorization": f"Bearer {old}"}
    # approved, not collected: the old token still works
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(), headers=hdr).status_code == 200
    time.sleep(1.05)
    got = collect(stack.url, d["id"], d["secret"]).json()
    assert got["name"] == "my-laptop" and got["replaced"] == "my-laptop"
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(), headers=hdr).status_code == 401
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(),
                      headers={"Authorization": f"Bearer {got['token']}"}).status_code == 200
    olds = stack.con.execute("SELECT revoke_reason FROM tokens WHERE name='my-laptop' AND revoked_at IS NOT NULL").fetchall()
    assert [o[0] for o in olds] == ["replaced by pairing"]


def test_replace_when_the_new_token_is_never_collected_leaves_the_old_one(stack, monkeypatch):
    monkeypatch.setattr(pairing, "UNCOLLECTED_S", 1.0)
    old = stack.token("my-laptop")
    open_(stack)
    d = ask(stack.url).json()
    assert approve(stack, d["id"], last4(d), replace=True)["ok"]
    assert wait_for(lambda: events(stack, "pair.uncollected"))
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(),
                      headers={"Authorization": f"Bearer {old}"}).status_code == 200


def test_the_servers_own_tokens_cannot_be_replaced(stack):
    tokens.ensure_local_token(stack.con, stack.pepper)
    stack.reload()
    open_(stack)
    d = ask(stack.url, "local-tools").json()
    r = approve(stack, d["id"], last4(d), replace=True)
    assert "server's own" in r["error"]
    assert approve(stack, d["id"], last4(d), name="new-name")["ok"]


def test_outcrop_approves_by_the_whole_code_and_rejects_by_half(stack):
    open_(stack, multi=True)
    a = ask(stack.url, "a").json()
    b = ask(stack.url, "b").json()
    assert "error" in stack.control("POST", "/pair/approve", {"code": a["code"][:4], "by": "cli"})
    assert stack.control("POST", "/pair/approve", {"code": a["code"].lower(), "by": "cli"})["ok"]
    assert stack.control("POST", "/pair/reject", {"code": b["code"][:4], "by": "cli"})["requests"][0]["state"] == "approved"


# ---------------------------------------------------------------------------------------------------- concurrency

def test_concurrent_asks_never_pass_the_limit(pstack):
    open_(pstack, multi=True)
    codes = []

    def one(i):
        u, h = via(pstack, f"192.0.2.{100 + i}")
        codes.append(ask(u, f"c{i}", **h).status_code)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert codes.count(201) == 5 and codes.count(429) == 7
    assert len(pstack.control("GET", "/pair")["requests"]) == 5


def test_concurrent_collections_hand_the_token_out_once(stack):
    open_(stack)
    d = ask(stack.url, "once").json()
    approve(stack, d["id"], last4(d))
    out = []

    def one():
        out.append(collect(stack.url, d["id"], d["secret"]))
    ts = [threading.Thread(target=one) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [r.status_code for r in out].count(200) == 1
    assert sum("lls_" in r.text for r in out) == 1


def test_concurrent_approvals_make_one_token(stack):
    open_(stack)
    d = ask(stack.url, "twice").json()
    out = []

    def one():
        out.append(approve(stack, d["id"], last4(d)))
    ts = [threading.Thread(target=one) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sum(1 for o in out if o.get("ok")) == 1
    assert stack.con.execute("SELECT count(*) FROM tokens WHERE name='twice'").fetchone()[0] == 1


# --------------------------------------------------------------------------------------------- the console's view

def test_refusals_are_logged_and_counted_like_other_refused_requests(pstack):
    u, h = via(pstack, "192.0.2.77")
    assert ask(u, **h).status_code == 403
    fails = [e for e in pstack.gw.hub.recent if e["type"] == "auth.fail"]
    assert fails and fails[-1]["reason"] == "pairing: pairing_closed" and fails[-1]["ip"] == "192.0.2.77"
    pstack.flush()
    rows = db.refused_clients(pstack.con, time.time() - 60, 10)
    assert rows and rows[0]["client_ip"] == "192.0.2.77" and rows[0]["reason"] == "pairing: pairing_closed"


def test_the_list_is_published_as_it_changes(stack):
    open_(stack)
    ask(stack.url, "live")
    pub = [e for e in stack.gw.hub.recent if e["type"] == "pair"]
    assert pub and pub[-1]["open"] and pub[-1]["requests"][0]["name"] == "live"
    assert "secret" not in str(pub)


# -------------------------------------------------------------------------------------------- the pure logic

def test_the_code():
    assert len(CODE_ALPHABET) == 31 and not set("0O1IL") & set(CODE_ALPHABET)
    assert len(CODE_ALPHABET) ** 4 == 923521
    p = Pairing(b"k" * 32)
    p.open(0.0, 600, "dev", True)
    seen = set()
    for i in range(5):
        r, secret = p.ask(1.0, f"192.0.2.{i}", {"name": f"n{i}"}, subnet=None, app="x", host="h")
        assert pairing.CODE_RE.match(r.code) and r.code[:4] not in seen
        seen.add(r.code[:4])
        assert secret not in r.secret_hmac and len(r.secret_hmac) == 64
        assert Pairing.code_matches(r, r.code[4:].lower()) and not Pairing.code_matches(r, r.code[:4])
        assert Pairing.code_matches(r, r.code[:4] + "-" + r.code[4:], whole=True)
    assert norm_code(" ab-cd ") == "ABCD"


NETS = [ipaddress.ip_network("10.20.30.0/24"), ipaddress.ip_network("2001:db8:5:6::/64"),
        ipaddress.ip_network("93.184.215.0/24"), ipaddress.ip_network("2001:db8:7::/48"),
        ipaddress.ip_network("10.0.0.5/32")]


@pytest.mark.parametrize("ip,kw,want", [
    ("10.20.30.73", {}, "10.20.30.0/24"),
    ("2001:db8:5:6::abcd", {}, "2001:db8:5:6::/64"),
    ("10.20.31.73", {}, None),                         # not one of this machine's networks
    ("93.184.215.9", {}, None),                         # a public network is no LAN
    ("2001:db8:7::1", {}, None),                        # an IPv6 network wider than a /64
    ("10.0.0.5", {}, None),                             # a host route
    ("127.0.0.1", {}, None),
    ("fe80::1", {}, None),
    ("10.20.30.73", {"proxied": True}, None),          # through the proxy port
    ("10.20.30.73", {"startos": True}, None),          # inside StartOS's container
    ("10.20.30.73", {"trusted": frozenset({"10.20.30.73"})}, None),     # the proxy itself
    ("not-an-ip", {}, None),
])
def test_the_subnet_is_offered_only_for_a_real_lan_address(ip, kw, want):
    args = {"proxied": False, "startos": False, "trusted": frozenset(), **kw}
    assert lan_subnet(ip, NETS, **args) == want


def test_addresses_count_by_their_64():
    assert policy.addr_key("2001:db8::1") == policy.addr_key("2001:db8::ffff") == "2001:db8::/64"


# ------------------------------------------------------------------------------------------------ after the reviews

def test_the_expiry_counts_from_the_collection_and_is_an_hour_at_least(stack, monkeypatch):
    open_(stack, multi=True)
    d = ask(stack.url, "short").json()
    for too_soon in ("0m", "30m", "59m"):
        r = approve(stack, d["id"], last4(d), expires=too_soon)
        assert r["field"] == "expires" and "an hour" in r["error"]
    assert approve(stack, d["id"], last4(d), expires="1h")["request"]["approved"]["expires_s"] == pytest.approx(3600, abs=2)
    # collected 90 s after the approval: the hour starts then
    real = time.time
    time.sleep(1.05)
    late = real() + 90
    monkeypatch.setattr(time, "time", lambda: late)
    try:
        got = collect(stack.url, d["id"], d["secret"]).json()
    finally:
        monkeypatch.setattr(time, "time", real)
    assert got["expires_at"] == pytest.approx(late + 3600, abs=3)


def test_a_name_held_by_an_approval_in_flight_has_its_own_message(stack):
    open_(stack, multi=True)
    a = ask(stack.url, "same").json()
    b = ask(stack.url, "same").json()
    assert approve(stack, a["id"], last4(a))["ok"]
    for kw in ({}, {"replace": True}):
        r = approve(stack, b["id"], last4(b), **kw)
        assert r["field"] == "name" and "about to take the name 'same'" in r["error"]


def test_two_approvals_cannot_replace_one_token(stack):
    stack.token("dup")
    open_(stack, multi=True)
    a = ask(stack.url, "dup").json()
    b = ask(stack.url, "dup").json()
    assert approve(stack, a["id"], last4(a), replace=True)["ok"]
    r = approve(stack, b["id"], last4(b), replace=True)
    assert "about to take the name 'dup'" in r["error"]
    time.sleep(1.05)
    got = collect(stack.url, a["id"], a["secret"]).json()
    assert got["name"] == "dup" and got["replaced"] == "dup"
    # once collected, the next one may replace it in turn
    assert approve(stack, b["id"], last4(b), replace=True)["ok"]


def test_the_gateway_tells_lan_subnet_how_the_request_came(pstack, monkeypatch):
    seen = []
    real = pairing.lan_subnet

    def spy(ip, nets, **kw):
        seen.append((ip, kw))
        return real(ip, nets, **kw)
    monkeypatch.setattr(pairing, "lan_subnet", spy)
    pstack.gw._lan_nets = [ipaddress.ip_network("10.20.30.0/24")]
    open_(pstack, multi=True)
    ask(pstack.url, "direct")
    u, h = via(pstack, "10.20.30.5")
    d = ask(u, "proxied", **h).json()
    assert seen[0] == ("127.0.0.1", {"proxied": False, "trusted": pstack.gw.trusted_proxies, "startos": False})
    assert seen[1] == ("10.20.30.5", {"proxied": True, "trusted": pstack.gw.trusted_proxies, "startos": False})
    assert pstack.gw.trusted_proxies == frozenset({"127.0.0.1"})
    # through the proxy port, a LAN address is offered no subnet
    assert pstack.gw.pairing.requests[d["id"]].subnet is None
    pstack.gw.startos = True
    ask(pstack.url, "on-startos")
    assert seen[2][1]["startos"] is True


def raw_post(port, head: bytes, body: bytes) -> bytes:
    import socket
    c = socket.create_connection(("127.0.0.1", port), timeout=5)
    c.sendall(head + b"Content-Length: %d\r\n\r\n" % len(body) + body)
    out = b""
    while True:
        chunk = c.recv(65536)
        if not chunk:
            break
        out += chunk
    c.close()
    return out


def test_a_request_without_a_host_is_refused(stack):
    open_(stack)
    body = b'{"name": "no-host"}'
    out = raw_post(stack.openai_port, b"POST /v1/outcrop/pair HTTP/1.0\r\nContent-Type: application/json\r\n", body)
    assert out.startswith(b"HTTP/1.1 403") and b"host_refused" in out
    ok = raw_post(stack.openai_port, b"POST /v1/outcrop/pair HTTP/1.0\r\nHost: localhost\r\n", body)
    assert ok.startswith(b"HTTP/1.1 201")


def test_the_window_is_judged_once_the_body_is_in(stack):
    open_(stack, seconds=1)

    def slow():
        yield b'{"name": '
        time.sleep(1.6)
        yield b'"late"}'
    r = httpx.post(stack.url + PAIR, content=slow(), timeout=10)
    assert r.status_code == 403 and r.json()["error"]["code"] == "pairing_closed"
    assert stack.gw.pairing.requests == {}


def test_tunnels_and_vpns_are_no_lan(monkeypatch):
    from outcrop.common import config

    class R:
        returncode = 0
        stdout = "\n".join(f"2: {i}    inet {a} scope global {i}" for i, a in [
            ("enp3s0", "10.20.30.4/24"), ("tun0", "10.8.0.2/24"), ("tap0", "10.9.0.2/24"), ("ppp0", "10.10.0.2/32"),
            ("wg0", "10.11.0.2/24"), ("nebula1", "10.12.0.2/16"), ("tailscale0", "100.64.0.2/32"),
            ("zt0", "10.13.0.2/24"), ("docker0", "172.17.0.1/16")])
    monkeypatch.setattr(config.subprocess, "run", lambda *a, **kw: R())
    # pairing's subnet offer: the LAN alone, never a tunnel's or a VPN's network
    assert config.lan_networks() == [ipaddress.ip_network("10.20.30.0/24")]
    # the server's own addresses (its names, its certificate, the console's Origin check): every interface but the
    # containers' bridges, tailscale, ZeroTier and WireGuard, as before pairing: the console stays reachable over a tunnel
    assert config.lan_addresses() == ["10.20.30.4", "10.8.0.2", "10.9.0.2", "10.10.0.2", "10.12.0.2"]


def test_a_name_held_by_a_pairing_token_in_the_database_has_the_same_message(stack):
    # a pairing token the gateway did not make in this run (between a restart and its sweep, say) holds its name too
    tokens.create(stack.con, stack.pepper, "held", kind="pairing", expires_at=time.time() + 100)
    stack.reload()
    open_(stack, multi=True)
    d = ask(stack.url, "held").json()
    for kw in ({}, {"replace": True}):
        r = approve(stack, d["id"], last4(d), **kw)
        assert "about to take the name 'held'" in r["error"]


def test_the_replaced_token_is_refused_at_once_even_when_the_reload_fails(stack, monkeypatch):
    old = stack.token("swap")
    open_(stack)
    d = ask(stack.url, "swap").json()
    assert approve(stack, d["id"], last4(d), replace=True)["ok"]

    async def no_reload():
        return False
    monkeypatch.setattr(stack.gw, "reload", no_reload)
    time.sleep(1.05)
    got = collect(stack.url, d["id"], d["secret"]).json()
    assert got["replaced"] == "swap"
    r = httpx.post(stack.url + "/v1/chat/completions", json=chat(), headers={"Authorization": f"Bearer {old}"})
    assert r.status_code == 401


def test_a_date_expiry_stays_that_date(stack, monkeypatch):
    open_(stack)
    d = ask(stack.url, "dated").json()
    ap = approve(stack, d["id"], last4(d), expires="2030-01-31")["request"]["approved"]
    on = tokens.parse_expiry("2030-01-31")
    assert ap["expires_s"] is None and ap["expires_on"] == on
    real = time.time
    time.sleep(1.05)
    late = real() + 90
    monkeypatch.setattr(time, "time", lambda: late)
    try:
        got = collect(stack.url, d["id"], d["secret"]).json()
    finally:
        monkeypatch.setattr(time, "time", real)
    assert got["expires_at"] == on                         # not moved by the 90 s it waited
