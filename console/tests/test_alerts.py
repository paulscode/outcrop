"""Alerts fire and clear (scripted GPU temperature and service failure), and a Telegram failure shows without blocking."""
import dataclasses
import json
import secrets
import time
import types

import httpx
import pytest

from outcrop.common import db, policy, tokens
from outcrop.console import alerts as A


class FakeLive:
    def __init__(self):
        self.published = []

    def publish(self, topic, data, keep=True):
        self.published.append((topic, data))


@pytest.fixture
def eng(tmp_path, monkeypatch):
    con = db.connect(tmp_path / "a.db")
    ctx = types.SimpleNamespace(con=lambda: con)
    sent = []
    monkeypatch.setattr(A, "TG_FILE", tmp_path / "telegram.json")
    A.tg_save({"token": "123:abc", "chat_id": 42, "enabled": True})
    monkeypatch.setattr(A, "tg_send", lambda text, d=None, timeout=10.0: (sent.append(text) or (True, "sent")))
    e = A.Alerts(ctx, FakeLive())
    e.sent = sent
    e.con = con
    return e


def sample(t, temp, throttle=None, procs=None):
    return {"t": t, "gpu": {"temp": temp, "throttle": throttle or [], "procs": procs or [{"name": "strata-0211", "mem": 23000}]}}


def open_alerts(e):
    return [dict(r) for r in e.con.execute("SELECT * FROM alerts WHERE closed_at IS NULL")]


def test_gpu_temperature_fires_once_and_clears(eng):
    t0 = time.time()
    for i in range(0, 50, 5):
        eng.observe_sample(sample(t0 + i, 86))
    assert not open_alerts(eng)                                     # under a minute: nothing yet
    for i in range(50, 120, 5):
        eng.observe_sample(sample(t0 + i, 86))
    al = open_alerts(eng)
    assert len(al) == 1 and al[0]["rule"] == "gpu_hot" and "86 °C" in al[0]["summary"]
    assert len(eng.sent) == 1 and eng.sent[0].startswith("⚠") and "https://" in eng.sent[0]
    eng.observe_sample(sample(t0 + 130, 70))
    assert not open_alerts(eng)
    assert len(eng.sent) == 2 and eng.sent[1].startswith("✓")
    assert db.events(eng.con, 5, kinds=["alert.gpu_hot*"])


def test_throttling_alone_fires(eng):
    t0 = time.time()
    for i in range(0, 70, 5):
        eng.observe_sample(sample(t0 + i, 79, throttle=["thermal"]))
    assert open_alerts(eng)[0]["rule"] == "gpu_hot"


def test_service_failure_and_recovery(eng):
    up = {"outcrop-engine@quality.service": {"active": "active", "restarts": 0, "result": "success"},
          "outcrop-gateway.service": {"active": "active", "restarts": 0, "enabled": "enabled"}}
    crashed = {**up, "outcrop-engine@quality.service": {"active": "activating", "restarts": 1, "result": "exit-code"}}
    eng.observe_units(up, crashed)
    al = open_alerts(eng)
    assert len(al) == 1 and "crashed and is restarting" in al[0]["summary"] and eng.sent[-1].startswith("✗")
    eng.observe_units(crashed, crashed)                              # no repeat while it stays open
    assert len(eng.sent) == 1
    back = {**up, "outcrop-engine@quality.service": {"active": "active", "restarts": 1}}
    eng.observe_units(crashed, back)
    assert open_alerts(eng)                                          # running again, but not for long yet
    eng.stable_since["outcrop-engine@quality.service"] -= 200            # three minutes without a restart
    eng.observe_units(back, back)
    assert not open_alerts(eng) and eng.sent[-1].startswith("✓")


def test_a_crash_loop_is_one_alert(eng):
    u = "outcrop-ollama-bridge.service"
    n0 = len(eng.sent)
    for i in range(5):                                               # crashes every poll or two, comes back each time
        eng.observe_units({u: {"active": "active", "restarts": i}}, {u: {"active": "active", "restarts": i + 1}})
        eng.observe_units({u: {"active": "active", "restarts": i + 1}}, {u: {"active": "active", "restarts": i + 1}})
    assert len(open_alerts(eng)) == 1 and len(eng.sent) - n0 == 1


def test_a_unit_that_is_gone_clears(eng):
    up = {"outcrop-engine@speed.service": {"active": "failed", "restarts": 0, "result": "exit-code"}}
    eng.observe_units({}, up)
    assert open_alerts(eng)
    now = {"outcrop-engine@quality.service": {"active": "active", "restarts": 0}, "outcrop-console.service": {"active": "active"}}
    eng.observe_units(up, now)                                                                  # switched away
    assert open_alerts(eng)                                  # one poll could be a hiccup
    eng.observe_units(now, now)
    eng.observe_units(now, now)
    assert not open_alerts(eng)
    # an empty or partial poll (systemctl did not answer) changes nothing
    eng.observe_units({}, {"outcrop-engine@speed.service": {"active": "failed", "restarts": 0, "result": "exit-code"},
                           "outcrop-console.service": {"active": "active"}})
    n = len(open_alerts(eng))
    eng.observe_units({}, {})
    assert len(open_alerts(eng)) == n


def test_restart_seen_only_as_a_count_still_clears(eng):
    a = {"outcrop-ollama-bridge.service": {"active": "active", "restarts": 0}}
    b = {"outcrop-ollama-bridge.service": {"active": "active", "restarts": 1}}      # the restarting state was missed
    eng.observe_units(a, b)
    assert open_alerts(eng)
    eng.observe_units(b, b)                                            # the next poll: active, no new restart
    eng.stable_since["outcrop-ollama-bridge.service"] -= 200
    eng.observe_units(b, b)
    assert not open_alerts(eng)


def test_gateway_down(eng):
    up = {"outcrop-gateway.service": {"active": "active", "enabled": "enabled"}}
    down = {"outcrop-gateway.service": {"active": "inactive", "enabled": "enabled"}}
    eng.observe_units(up, down)
    assert not open_alerts(eng)                                        # a restart that takes a moment: no alert
    eng.gw_down_since -= 11
    eng.observe_units(down, down)
    assert "the API is down" in open_alerts(eng)[0]["summary"]
    eng.observe_units(down, up)
    assert not open_alerts(eng)


def test_telegram_failure_shows_and_does_not_block(eng, monkeypatch):
    monkeypatch.setattr(A, "tg_send", lambda text, d=None, timeout=10.0: (False, "Unauthorized"))
    eng.observe_units({"outcrop-gateway.service": {"active": "active", "enabled": "enabled"}},
                      {"outcrop-gateway.service": {"active": "failed", "enabled": "enabled"}})
    eng.open("disk", "disk", "the disk is 95% full")                # a second alert still goes in
    assert len(open_alerts(eng)) >= 2
    pub = A.tg_public()
    assert pub["last_error"] == "Unauthorized" and pub["configured"]
    sent = [json.loads(r["sent"]) for r in eng.con.execute("SELECT sent FROM alerts")]
    assert all(s.get("telegram") == "Unauthorized" for s in sent)
    assert eng.summary()["telegram"]["last_error"] == "Unauthorized"


def test_rules_can_be_turned_off(eng):
    db.set_setting(eng.con, "alerts.rules", {"gpu_hot": {"telegram": False}})
    t0 = time.time()
    for i in range(0, 80, 5):
        eng.observe_sample(sample(t0 + i, 90))
    assert open_alerts(eng) and not eng.sent                         # in the console, not on Telegram


def test_contention(eng):
    t0 = time.time()
    other = [{"name": "strata-0211", "mem": 23000}, {"name": "gnome-remote-de", "mem": 300}]
    for i in range(0, 40, 5):
        eng.observe_sample(sample(t0 + i, 60, procs=other))
    al = open_alerts(eng)
    assert al and al[0]["rule"] == "gpu_contention" and "gnome-remote-de" in al[0]["summary"]


def test_token_never_in_messages(eng):
    eng.open("api_open", "x", "the API is open without tokens until 22:00", notify_only=True)
    assert all("123:abc" not in m for m in eng.sent)


def test_bursts_are_one_off_with_a_cooldown(eng):
    for _ in range(12):
        eng.observe_signin_fail("192.168.1.77")
    rows = [dict(r) for r in eng.con.execute("SELECT * FROM alerts WHERE rule='auth_burst'")]
    assert len(rows) == 1 and rows[0]["closed_at"] is not None           # sent once, nothing left open
    assert len(eng.sent) == 1 and "failed console sign-ins" in eng.sent[0]


def refusals(stack, after: int = 0) -> list[dict]:
    """The gateway's refusals (auth.fail events, as the console gets them in live.py) after event number `after`."""
    return [e for e in stack.gw.hub.recent if e["type"] == "auth.fail" and e["seq"] > after]


def alerted(eng, evs) -> list[str]:
    """The bad-token alerts these refusals set off, from a clean start (no earlier refusal, no alert to wait out)."""
    eng.auth_fails.clear()
    eng.beside.clear()
    eng.last_burst.clear()
    before = len(eng.sent)
    for ev in evs:
        eng.observe_auth_fail(ev)
    return eng.sent[before:]


def access_list(stack) -> list[tuple]:
    """The Access page's clients without a valid token, from the request log, with the query /api/access makes."""
    stack.flush()
    return [tuple(r) for r in stack.con.execute(f"SELECT client_ip, auth_reason FROM requests WHERE {db.ACCESS_LIST} "
                                                "AND route_class != 'public' GROUP BY client_ip, auth_reason")]


def unknown_key() -> str:
    return "lls_" + secrets.token_hex(4) + "_" + secrets.token_hex(16)


def test_a_valid_token_over_its_own_rate_limit_is_not_a_bad_token(stack, eng):
    """A client over its own token's rate limit gets 429s (an app polling the status endpoint from several windows at
    once: the reviews' demonstration): however many, none of them is a bad token, nor a client without one.  Twenty
    requests with a key the gateway does not know are both."""
    def get(key, path="/v1/models"):
        return httpx.get(stack.url + path, headers={"Authorization": f"Bearer {key}"}).status_code

    busy, poller = stack.token("busy", rpm=1), stack.token("poller")
    assert [get(busy) for _ in range(25)] == [200] + [429] * 24
    polls = [get(poller, "/v1/outcrop/status") for _ in range(30)]          # its own limit: five a second, ten at once
    assert polls.count(429) >= 10
    evs = refusals(stack)
    assert len(evs) == 24 + polls.count(429) and {(e["reason"], e["bad_credential"]) for e in evs} == {(policy.OWN_LIMIT, False)}
    assert alerted(eng, evs) == [] and access_list(stack) == []
    seen = evs[-1]["seq"]
    assert {get(unknown_key()) for _ in range(20)} == {401}
    [sent] = alerted(eng, refusals(stack, seen))
    assert "20 refused requests in 5 minutes" in sent


def test_two_valid_tokens_sent_to_revoke_one_are_not_a_bad_key(stack, eng):
    """The self-revoke's 400 for two different valid tokens says nothing against either key: like a token's own rate
    limit, it neither sets off the alert nor shows on the Access page (the reviews)."""
    a, b = stack.token("a"), stack.token("b")
    for _ in range(22):
        r = httpx.delete(stack.url + "/v1/outcrop/token", headers={"Authorization": f"Bearer {a}", "x-api-key": b})
        assert r.status_code == 400
    evs = refusals(stack)
    assert {(e["reason"], e["token"], e["bad_credential"]) for e in evs} == {(policy.TWO_KEYS, "a", False)}
    assert alerted(eng, evs) == [] and access_list(stack) == []


def test_unknown_keys_alert_and_show(stack, eng):
    codes = [httpx.get(stack.url + "/v1/models", headers={"Authorization": f"Bearer {unknown_key()}"}).status_code
             for _ in range(22)]
    assert set(codes) == {401}
    evs = refusals(stack)
    assert all(e["bad_credential"] and e["token"] is None for e in evs) and len(alerted(eng, evs)) == 1
    assert {why.split(" lls_")[0] for _, why in access_list(stack)} == {"unknown key"}


@pytest.mark.parametrize("where", ["network", "listener", "scope"])
def test_a_token_used_where_it_may_not_be_counts(stack, eng, where):
    """A token used from outside its networks (a phone's token, stolen and used from another address), on a port it may not
    use, or for a scope it lacks: each request is refused, and a burst of them sets off the alert and shows on the Access
    page, as a bad key's would (657dc78 had hid them: the final review)."""
    kw = {"network": {"cidrs": ["10.0.0.0/8"]}, "listener": {"listeners": ["ollama"]}, "scope": {"scopes": ["telemetry"]}}
    t = stack.token("phone", **kw[where])
    codes = [httpx.post(stack.url + "/v1/chat/completions", json={"model": "m", "messages": []},
                        headers={"Authorization": f"Bearer {t}"}).status_code for _ in range(22)]
    assert set(codes) == {403}
    evs = refusals(stack)
    assert {(e["reason"], e["token"], e["bad_credential"]) for e in evs} == {(where, "phone", False)}
    assert len(alerted(eng, evs)) == 1 and access_list(stack) == [("127.0.0.1", where)]


@pytest.mark.parametrize("bad, first, token, want, why", [
    ("guess", True, "tel", 403, "scope"), ("revoked", False, "tel", 403, "scope"),
    ("guess", True, "busy", 429, "limit"), ("guess", False, "busy", 429, "limit"),
    ("guess", True, "mine", 200, "token"), ("guess", False, "mine", 200, "token")])
def test_a_bad_key_counts_whatever_else_the_request_carried(stack, eng, bad, first, token, want, why):
    """Each request carries a key that is no token (guessed, or revoked), before or after a valid token that is refused
    for a reason of its own (no scope, its rate limit) or let in.  The bad key still counts: on the event
    (bad_credential), in the reason the request log keeps, in an alert, and on the Access page.  Refused, the requests
    set off the refused-requests alert; let in, they ran, and twenty different keys set off one of their own."""
    keys = {"tel": stack.token("tel-only", scopes=["telemetry"]), "busy": stack.token("busy", rpm=1),
            "mine": stack.token("mine")}
    old = stack.token("old-laptop")
    tokens.revoke(stack.con, "old-laptop", by="test")
    stack.reload()
    if token == "busy":
        assert httpx.get(stack.url + "/v1/models", headers={"Authorization": f"Bearer {keys['busy']}"}).status_code == 200
    rids = []
    for _ in range(22):
        k = unknown_key() if bad == "guess" else old
        pair = (k, keys[token]) if first else (keys[token], k)
        r = httpx.get(stack.url + "/v1/models", headers={"Authorization": f"Bearer {pair[0]}", "x-api-key": pair[1]})
        assert r.status_code == want
        rids.append(r.headers["x-request-id"])
    evs = refusals(stack)
    named = {f"{why}; revoked" if bad == "revoked" else f"{why}; unknown key"}
    assert len(evs) == 22 and all(e["bad_credential"] for e in evs) and {e["reason"].split(" lls_")[0] for e in evs} == named
    [sent] = alerted(eng, evs)
    assert ("requests carried an unknown key beside a valid token in the last hour" if want == 200 else
            "20 refused requests in 5 minutes") in sent
    for rid in rids:
        stack.recorded(rid)
    logged = {r[0].split(" lls_")[0] for r in stack.con.execute(
        "SELECT auth_reason FROM requests WHERE rid IN (%s)" % ",".join("?" * len(rids)), rids)}
    assert logged == named
    assert all(e.get("allowed") for e in evs) == (want == 200)
    assert {r.split(" lls_")[0] for _, r in access_list(stack)} == named


def test_one_foreign_key_beside_a_valid_token_alerts_nobody(stack, eng):
    """Claude Code with an Anthropic key in the shell sends it (x-api-key) beside its Outcrop token (Authorization): every
    request is let in.  The same key every time is one key, not a guess a request: no alert.  The Access page lists the
    address, with the token, so the administrator can see which app sends what."""
    t = stack.token("claude-code")
    foreign = "sk-ant-api03-" + secrets.token_urlsafe(48)
    rids = []
    for _ in range(40):
        r = httpx.get(stack.url + "/v1/models", headers={"x-api-key": foreign, "Authorization": f"Bearer {t}"})
        assert r.status_code == 200
        rids.append(r.headers["x-request-id"])
    evs = refusals(stack)
    assert len(evs) == 40 and all(e["allowed"] for e in evs) and len({e["bad_key"] for e in evs}) == 1
    assert alerted(eng, evs) == []
    for rid in rids:
        stack.recorded(rid)
    stack.flush()
    [row] = db.refused_clients(stack.con, time.time() - 3600, 50)
    assert (row["n"], row["denied"], row["token"], row["reason"].split(" sk-")[0]) == (40, 0, "claude-code",
                                                                                        "token; unknown key")


def test_the_console_shows_no_request_let_in_as_refused(eng):
    """The gateway tells the console of a request let in beside a bad key (allowed): the alert counts it, the live views
    do not show it as a refused request."""
    from outcrop.console import live as L
    lv = L.Live(types.SimpleNamespace())
    lv.alerts, shown = eng, []
    lv.publish = lambda topic, data, keep=True: shown.append(topic)
    ev = {"type": "auth.fail", "ip": "192.0.2.5", "reason": "token; unknown key lls_…", "token": "mine",
          "bad_credential": True}
    for i in range(20):                                     # twenty different keys
        lv._gateway_event({**ev, "allowed": True, "bad_key": f"{i:016x}"})
    assert shown == [] and len(eng.sent) == 1
    lv._gateway_event({**ev, "reason": "unknown key lls_…", "token": None})
    assert shown == ["auth"]


def test_requests_without_a_token_over_the_open_modes_limit_count(stack, eng):
    stack.gw.net = dataclasses.replace(stack.gw.net, open_rpm=2)
    stack.set("auth.mode", {"mode": "open", "until": time.time() + 60, "at": time.time()})
    codes = [httpx.get(stack.url + "/v1/models").status_code for _ in range(22)]
    assert codes == [200] * 2 + [429] * 20
    evs = refusals(stack)
    assert {(e["reason"], e["token"]) for e in evs} == {(policy.OWN_LIMIT, None)}
    assert len(alerted(eng, evs)) == 1 and sorted(access_list(stack)) == [("127.0.0.1", "limit"), ("127.0.0.1", "open")]


def test_hardware_change_is_offered_once_and_a_move_told_once(eng, monkeypatch):
    import profiles as PF
    h = {"profile": "m6000-32g", "fits": "m6000-64g", "ram_gib": 63, "change": "more", "download_gb": 57,
         "message": "This server now has 63 GiB of RAM: hardware profile m6000-64g fits it."}
    monkeypatch.setattr(PF, "hardware", lambda *a, **k: dict(h))
    monkeypatch.setattr(PF, "last_move", lambda: None)
    monkeypatch.delenv("OUTCROP_PLATFORM", raising=False)
    eng._hardware()
    eng._hardware()                                     # once while it stays open
    rows = open_alerts(eng)
    assert [r["key"] for r in rows] == ["hardware:fits"]
    assert "outcrop profile apply m6000-64g" in rows[0]["summary"] and len(eng.sent) == 1
    monkeypatch.setenv("OUTCROP_PLATFORM", "startos")
    h.update(change="none", fits="m6000-64g", profile="m6000-64g")
    eng._hardware()
    assert open_alerts(eng) == [] and "fits this machine again" in eng.sent[-1]
    # a move made at a start: told once, however often the console restarts
    move = {"from": "m6000-128g", "to": "m6000-32g", "boot_from": "quality", "boot": "speed", "ram_gib": 31,
            "at": "2026-11-25T10:00:00"}
    monkeypatch.setattr(PF, "last_move", lambda: dict(move))
    n = len(eng.sent)
    eng._hardware()
    eng._hardware()
    assert len(eng.sent) == n + 1 and "moved from hardware profile m6000-128g to m6000-32g" in eng.sent[-1]
    assert "boot preset is now speed" in eng.sent[-1] and open_alerts(eng) == []


def test_the_dense_engine_is_not_another_process(eng):
    """llama-server (the dense preset's engine) is Outcrop's own: no contention alert for it, one for a stranger."""
    t0 = time.time()
    for i in range(0, 120, 5):
        eng.observe_sample(sample(t0 + i, 60, procs=[{"name": "llama-server", "mem": 23000}]))
    assert not [a for a in open_alerts(eng) if a["rule"] == "gpu_contention"]
    for i in range(120, 300, 5):
        eng.observe_sample(sample(t0 + i, 60, procs=[{"name": "llama-server", "mem": 23000}, {"name": "pid 4242", "mem": 900}]))
    assert [a for a in open_alerts(eng) if a["rule"] == "gpu_contention"]
