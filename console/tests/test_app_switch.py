"""An app switches the server's model (docs/CHAT-API.md, "An app switches the model"): the switch scope, the setting
app_switch, POST /v1/outcrop/switch and its refusals (the polite rule), you.may_switch in the status, and the console
taking a request from the switch_requests table.  The fake engine plays the running preset."""
import json
import threading
import time
import types

import httpx
import pytest
from conftest import chat
from test_model_choice import DENSE, SERVER, auth, post, presets_file, run, status_of, until

from outcrop.common import db, tokens
from outcrop.gateway import pairing, status

PF, SP = status.PF, status.SP


def allow(stack, tmp_path, on=True):
    """The two-card presets, with apps allowed to switch (app_switch idle) or not."""
    path = presets_file(tmp_path, {"app_switch": "idle"} if on else None)
    stack.gw.presets = status.Presets(path=path, default_file=tmp_path / "default_preset")
    return path


@pytest.fixture
def two(stack, tmp_path):
    (tmp_path / "default_preset").write_text("speed\n")
    allow(stack, tmp_path)
    run(stack, "speed", SERVER)
    return stack


def ask(stack, t, body=None, url=None):
    return httpx.post((url or stack.url) + "/v1/outcrop/switch", json={"preset": "dense"} if body is None else body,
                      headers=auth(t), timeout=10)


def tid(stack, name):
    return stack.con.execute("SELECT id FROM tokens WHERE name=?", (name,)).fetchone()[0]


def refused(r, status_, reason):
    assert r.status_code == status_, r.text
    j = r.json()
    assert j["outcrop"]["reason"] == reason, j
    assert isinstance(j["error"]["message"], str) and j["error"]["message"]
    return j


# ------------------------------------------------------------------------------------------------- the library

def test_the_switch_scope_and_the_setting():
    assert "switch" in tokens.SCOPES and tokens.norm_scopes("inference,switch") == ["inference", "switch"]
    assert pairing.WANTS == ("inference", "web", "switch")
    assert SP.settings({})["app_switch"] == "no" and SP.settings({"settings": {"app_switch": "idle"}})["app_switch"] == "idle"
    assert SP.settings({"settings": {"app_switch": "always"}})["app_switch"] == "no"
    assert SP.restarts("app_switch") is False and SP.restarts("dense_slots") is True


def test_which_preset_an_app_asks_for(tmp_path):
    ps = status.Presets(path=presets_file(tmp_path), default_file=tmp_path / "none").get()[0]
    t = status.switch_target
    assert t({"preset": "dense"}, ps, "speed", "speed")[0]["name"] == "dense"
    assert t({"model": DENSE}, ps, "speed", "speed")[0]["name"] == "dense"
    assert t({"model": "Qwen3.8-27B:latest"}, ps, "speed", "speed")[0]["name"] == "dense"
    assert t({"model": f"{SERVER}:dense"}, ps, "speed", "speed")[0]["name"] == "dense"
    assert t({"model": f"{SERVER}:quality"}, ps, "speed", "dense")[0]["name"] == "quality"
    # a model's ID: its boot preset when that runs it, else its first; the running preset when it runs already
    assert t({"model": SERVER}, ps, "balanced", "dense")[0]["name"] == "balanced"
    assert t({"model": SERVER}, ps, "dense", "dense")[0]["name"] == "speed"
    assert t({"model": SERVER}, ps, "speed", "quality")[0]["name"] == "quality"
    for body in ({}, {"preset": "dense", "model": DENSE}, {"preset": 3}, {"preset": "fast"}, {"model": "gpt-4"},
                 {"preset": None}):
        p, why = t(body, ps, "speed", "speed")
        assert p is None and why, body


def test_others_last():
    r = status.Recent()
    assert r.others_last("me", 1000.0) is None
    r.note("other", ("app", "x"), 1000.0)
    r.note("me", ("app", "y"), 1010.0)
    assert r.others_last("me", 1020.0) == 1000.0 and r.others_last("other", 1020.0) == 1010.0
    assert r.others_last("me", 1000.0 + status.RECENT_S + 1) is None


# ------------------------------------------------------------------------------------------------- through the gateway

def test_an_app_without_the_scope_is_refused_as_before(two):
    t = two.token("plain")                                  # what every token was before: inference
    st = status_of(two, t)
    assert st["you"]["may_switch"] == "scope" and st["you"]["switch_request"] is None
    j = refused(ask(two, t), 403, "scope")
    assert j["error"]["code"] == "switch_not_allowed" and "switch scope" in j["error"]["message"]
    assert two.con.execute("SELECT count(*) FROM switch_requests").fetchone()[0] == 0
    # the rest works as before
    assert post(two, t, SERVER).status_code == 200


def test_the_setting_off_refuses_every_app(stack, tmp_path):
    (tmp_path / "default_preset").write_text("speed\n")
    allow(stack, tmp_path, on=False)
    run(stack, "speed", SERVER)
    t = stack.token("sw", scopes=["inference", "switch"])
    assert status_of(stack, t)["you"]["may_switch"] == "disabled"
    j = refused(ask(stack, t), 403, "disabled")
    assert "Apps may switch the model" in j["error"]["message"]
    # an admin token too: the endpoint is the apps' way, and the setting closes it
    a = stack.token("adm", scopes=["admin"])
    refused(ask(stack, a), 403, "disabled")


def test_an_app_asks_and_the_request_waits_for_the_console(two):
    t, other = two.token("sw", scopes=["inference", "switch"]), two.token("other")
    me = tid(two, "sw")
    assert status_of(two, t)["you"]["may_switch"] is True
    r = ask(two, t)
    assert r.status_code == 202, r.text
    j = r.json()
    assert (j["switch"]["to"], j["switch"]["from"], j["request"]["state"]) == ("dense", "speed", "waiting")
    row = two.con.execute("SELECT * FROM switch_requests").fetchone()
    assert (row["preset"], row["from_preset"], row["token_id"], row["state"]) == ("dense", "speed", me, "waiting")
    assert row["id"] == j["request"]["id"]
    ev = two.con.execute("SELECT * FROM events WHERE kind='switch.ask'").fetchone()
    assert ev["actor"] == f"token:{me}" and "sw" not in ev["summary"].split()   # its ID, never its name
    # the status: a switch waiting for the console, by you; by another app for everyone else
    st = status_of(two, t)
    assert st["engine"]["switch"]["phase"] == "waiting" and st["engine"]["switch"]["by"] == "you"
    assert st["engine"]["switch"]["to"] == "dense" and st["you"]["may_switch"] == "switching"
    assert st["you"]["switch_request"] == {"id": j["request"]["id"], "to": "dense", "at": row["at"],
                                           "state": "waiting", "reason": None}
    so = status_of(two, other)
    assert so["engine"]["switch"]["by"] == "another app" and so["you"]["switch_request"] is None
    # nothing else starts meanwhile
    t2 = two.token("sw2", scopes=["inference", "switch"])
    refused(ask(two, t2, {"preset": "quality"}), 409, "switching")
    refused(ask(two, t), 409, "switching")
    # going back to the preset it leaves is no "same": that one is about to stop
    refused(ask(two, t2, {"preset": "speed"}), 409, "switching")
    # the console never took it: given up after SWITCH_PENDING_S
    two.gw.switch_asks[me]["at"] -= 31
    st = status_of(two, t)
    assert st["engine"]["switch"] is None and st["you"]["switch_request"]["state"] == "expired"
    assert st["you"]["switch_request"]["reason"] == "console"


def test_what_an_app_may_not_ask(two, monkeypatch):
    t = two.token("sw", scopes=["inference", "switch"])
    refused(ask(two, t, {"preset": "fast"}), 400, "unknown")
    refused(ask(two, t, {"model": "gpt-4"}), 400, "unknown")
    refused(ask(two, t, {}), 400, "unknown")
    r = httpx.post(two.url + "/v1/outcrop/switch", content=b"[1]", headers=auth(t))
    refused(r, 400, "invalid")
    r = httpx.post(two.url + "/v1/outcrop/switch", content=b"x" * 2000, headers=auth(t))
    refused(r, 413, "invalid")
    refused(ask(two, t, {"preset": "speed"}), 409, "same")
    two.gw.presets._can_run = (None, float("-inf"), {})
    monkeypatch.setattr(PF, "not_downloaded", lambda cfg, name: "missing" if name == "dense" else None)
    refused(ask(two, t), 409, "not_downloaded")
    assert two.con.execute("SELECT count(*) FROM switch_requests").fetchone()[0] == 0


def test_the_api_port_only(two):
    t = two.token("sw", scopes=["inference", "switch"])
    assert ask(two, t, url=two.ollama_url).status_code == 404
    assert httpx.get(two.url + "/v1/outcrop/switch", headers=auth(t)).status_code == 405
    assert httpx.post(two.url + "/v1/outcrop/switch", json={"preset": "dense"}).status_code == 401
    # a key that is no token beside a valid one: refused, as for the status
    r = httpx.post(two.url + "/v1/outcrop/switch", json={"preset": "dense"},
                   headers={"Authorization": f"Bearer {t}", "x-api-key": "lls_AAAAAAAA_" + "b" * 32})
    assert r.status_code == 401
    # open mode lets no request without a token switch
    two.set("auth.mode", {"mode": "open", "until": time.time() + 120, "at": time.time()})
    assert httpx.post(two.url + "/v1/outcrop/switch", json={"preset": "dense"}).status_code == 401


def test_busy_while_an_answer_runs(two):
    t, other = two.token("sw", scopes=["inference", "switch"]), two.token("other")
    httpx.post(two.fake.url + "/_fake/config", json={"first_delay_s": 2.0})
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("r", post(two, t, SERVER)))   # its own answer counts too
    th.start()
    until(lambda: any(f.route.kind == "chat" for f in two.gw.inflight.values()))
    assert status_of(two, other)["you"]["may_switch"] == "scope"
    assert status_of(two, t)["you"]["may_switch"] == "busy"
    j = refused(ask(two, t), 409, "busy")
    assert j["error"]["code"] == "switch_refused"
    th.join(30)
    httpx.post(two.fake.url + "/_fake/config", json={"first_delay_s": 0.0})
    assert out["r"].status_code == 200
    assert status_of(two, t)["you"]["may_switch"] is True        # its own conversation is no one else's


def test_someone_else_lately(two):
    t, other = two.token("sw", scopes=["inference", "switch"]), two.token("other")
    t0 = time.time()
    assert post(two, other, SERVER).status_code == 200
    until(lambda: status_of(two, t)["conversations"]["recent"]["others"] == 1)
    assert status_of(two, t)["you"]["may_switch"] == "others_recent"
    j = refused(ask(two, t), 409, "others_recent")
    last = j["outcrop"]["others_last_at"]
    assert t0 - 1 <= last <= time.time() + 1 and j["outcrop"]["retry_at"] == pytest.approx(last + 300, abs=0.2)
    assert "someone else used this server" in j["error"]["message"]
    # the other app itself is not someone else to itself (it lacks the scope, though)
    assert status_of(two, other)["you"]["may_switch"] == "scope"


def test_switching_already(two):
    t = two.token("sw", scopes=["inference", "switch"])
    two.control("POST", "/switch", {"to": "quality", "from": "speed", "phase": "drain", "by": "admin"})
    assert status_of(two, t)["you"]["may_switch"] == "switching"
    refused(ask(two, t), 409, "switching")
    two.control("POST", "/switch", {"done": True})
    hid = two.control("POST", "/hold", {"reason": "maintenance", "max_s": 30})["hold_id"]
    refused(ask(two, t), 409, "switching")
    two.control("POST", "/release", {"hold_id": hid})
    until(lambda: two.gw.hold.ready.is_set())
    httpx.post(two.fake.url + "/_fake/config", json={"loaded": False})
    until(lambda: not two.gw.hold.loaded)
    refused(ask(two, t), 409, "not_ready")


def test_rate_limits(two):
    t = two.token("sw", scopes=["inference", "switch"])
    assert ask(two, t).status_code == 202
    me = tid(two, "sw")
    # taken and started by the console (as SwitchRequests does), and over: one a minute still
    with db.tx(two.con):
        two.con.execute("UPDATE switch_requests SET state='started'")
    two.reload()
    r = ask(two, t, {"preset": "quality"})
    refused(r, 429, "rate")
    assert 1 <= int(r.headers["retry-after"]) <= 60
    # a refused one does not count
    with db.tx(two.con):
        two.con.execute("UPDATE switch_requests SET state='refused', reason='busy'")
    two.reload()
    assert status_of(two, t)["you"]["switch_request"]["state"] == "refused"
    assert ask(two, t, {"preset": "quality"}).status_code == 202
    two.gw.switch_asks.pop(me)
    # at most SWITCH_TRIES_PER_MIN asks a minute, whatever their answer
    two.gw._switch_tries[me] = [time.time()] * 10
    r = ask(two, t)
    refused(r, 429, "rate")


def test_an_admin_token_may_switch(two):
    a = two.token("adm", scopes=["admin"])
    assert status_of(two, a)["you"]["may_switch"] is True
    assert ask(two, a, {"model": DENSE}).status_code == 202


def test_the_console_checks_again(two):
    t = two.token("sw", scopes=["inference", "switch"])
    me = tid(two, "sw")
    j = ask(two, t).json()
    rq = j["request"]["id"]
    # its own request waiting is no reason to refuse it
    assert two.control("POST", "/switch/check", {"token_id": me, "preset": "dense", "request_id": rq}) == {"ok": True}
    v = two.control("POST", "/switch/check", {"token_id": me, "preset": "dense"})
    assert v["ok"] is False and v["reason"] == "switching"
    assert two.control("POST", "/switch/check", {"token_id": "nobody00", "preset": "dense"})["reason"] == "scope"
    assert two.control("POST", "/switch/check", {"token_id": me, "preset": "speed", "request_id": rq})["reason"] == "same"
    assert two.control("POST", "/switch/check", {"token_id": me, "preset": "x", "request_id": rq})["reason"] == "unknown"
    tokens.revoke(two.con, me, by="test")
    two.reload()
    assert two.control("POST", "/switch/check", {"token_id": me, "preset": "dense", "request_id": rq})["reason"] == "scope"


class _H:
    """What SwitchRequests needs of the console: its database, the gateway's control socket, the controller and the
    switch runner (here a stand-in that records what it was asked to start)."""

    def __init__(self, stack, busy=False):
        self.started = []
        self.ctx = types.SimpleNamespace(con=lambda: stack.con, gateway_sync=lambda m, p, b=None: stack.control(m, p, b))
        self.ctl = types.SimpleNamespace(fake=True)

        def start(name, **kw):
            if busy:
                raise RuntimeError("a switch to quality is already in progress")
            self.started.append((name, kw))
            return {}
        self.switches = types.SimpleNamespace(start=start)


def test_the_console_takes_a_request(two):
    from outcrop.console.schedules import SwitchRequests
    t = two.token("sw", scopes=["inference", "switch"])
    me = tid(two, "sw")
    rq = ask(two, t).json()["request"]["id"]
    h = _H(two)
    assert SwitchRequests(h).tick() == [(rq, "taken", None)]
    (name, kw), = h.started
    assert name == "dense" and {k: v for k, v in kw.items() if k not in ("recheck", "report")} == {
        "when": "now", "cancel_inflight": False, "by": f"token:{me}", "source": "app", "never_cancel": True}
    row = two.con.execute("SELECT state, taken_at FROM switch_requests WHERE id=?", (rq,)).fetchone()
    assert row["state"] == "taken" and row["taken_at"]
    two.reload()
    assert status_of(two, t)["you"]["switch_request"]["state"] == "taken"
    # once new requests are held, the switch asks again: nothing runs, nobody else came, so it goes ahead
    hid = two.control("POST", "/hold", {"reason": "switching to dense", "max_s": 30})["hold_id"]
    assert kw["recheck"]() is None
    two.control("POST", "/release", {"hold_id": hid})
    kw["report"]("started", None)
    assert two.con.execute("SELECT state FROM switch_requests WHERE id=?", (rq,)).fetchone()[0] == "started"
    ev = two.con.execute("SELECT * FROM events WHERE kind='switch.app'").fetchone()
    assert ev["level"] == "info" and f"token {me}" in ev["summary"]
    assert SwitchRequests(h).tick() == []                       # taken once
    two.reload()
    assert status_of(two, t)["you"]["switch_request"]["state"] == "started"
    # a switch that went ahead and did not finish says so (CHAT-API.md: failed), once; nothing is written after that
    kw["report"]("failed", "failed")
    assert two.con.execute("SELECT state FROM switch_requests WHERE id=?", (rq,)).fetchone()[0] == "failed"
    kw["report"]("refused", "busy")
    assert two.con.execute("SELECT state FROM switch_requests WHERE id=?", (rq,)).fetchone()[0] == "failed"
    two.reload()
    assert status_of(two, t)["you"]["switch_request"]["state"] == "failed"


def test_the_console_refuses_what_changed_meanwhile(two):
    from outcrop.console.schedules import SwitchRequests
    t, other = two.token("sw", scopes=["inference", "switch"]), two.token("other")
    rq = ask(two, t).json()["request"]["id"]
    assert post(two, other, SERVER).status_code == 200         # someone else, in the second before the console took it
    until(lambda: two.gw.recent.others_last(tid(two, "sw"), time.time()) is not None)
    h = _H(two)
    assert SwitchRequests(h).tick() == [(rq, "refused", "others_recent")] and h.started == []
    two.reload()
    st = status_of(two, t)
    assert st["you"]["switch_request"]["state"] == "refused" and st["you"]["switch_request"]["reason"] == "others_recent"
    assert st["engine"]["switch"] is None
    ev = two.con.execute("SELECT * FROM events WHERE kind='switch.app'").fetchone()
    assert ev["level"] == "info" and "refused" in ev["summary"]


def test_the_console_gives_up_an_old_request_and_one_it_cannot_start(two):
    from outcrop.console.schedules import SwitchRequests
    t = two.token("sw", scopes=["inference", "switch"])
    rq = ask(two, t).json()["request"]["id"]
    with db.tx(two.con):
        two.con.execute("UPDATE switch_requests SET at = at - 60")
    assert SwitchRequests(_H(two)).tick() == [(rq, "expired", "console")]
    two.gw.switch_asks.clear()
    two.gw._switch_tries.clear()
    rq = ask(two, t).json()["request"]["id"]
    assert SwitchRequests(_H(two, busy=True)).tick() == [(rq, "refused", "switching")]
    # the gateway does not answer
    two.gw.switch_asks.clear()
    two.gw._switch_tries.clear()
    rq = ask(two, t).json()["request"]["id"]
    h = _H(two)
    h.ctx.gateway_sync = lambda m, p, b=None: None
    assert SwitchRequests(h).tick() == [(rq, "refused", "gateway")]


def test_an_apps_switch_never_cancels_a_running_answer(monkeypatch):
    LC = SP_LC()
    calls = []
    monkeypatch.setattr(LC, "DRAIN_MAX_S", 0)
    monkeypatch.setattr(LC.time, "sleep", lambda s: None)

    def gateway(method, path, body=None):
        calls.append((method, path))
        if path == "/hold":
            return {"hold_id": "h1"}
        if path == "/state":
            return {"inflight": [{"rid": "r1", "kind": "chat", "phase": "writing"}]}
        return {}
    monkeypatch.setattr(LC, "gateway", gateway)
    st = {"inflight": [{"rid": "r1", "kind": "chat", "phase": "writing"}]}
    with pytest.raises(LC.SwitchCancelled, match="never stops one"):
        LC._hold_and_drain("dense", st, False, False, lambda *a, **k: None, lambda ev: None, lambda: False,
                           lambda: None, True)
    assert ("POST", "/cancel") not in calls
    calls.clear()
    # a switch from the console (never_cancel off) cancels it after DRAIN_MAX_S, as before
    n = {"i": 0}

    def gateway2(method, path, body=None):
        calls.append((method, path))
        if path == "/state":
            n["i"] += 1
            return {"inflight": [{"rid": "r1", "kind": "chat", "phase": "writing"}] if n["i"] < 3 else []}
        return {"hold_id": "h1"} if path == "/hold" else {}
    monkeypatch.setattr(LC, "gateway", gateway2)
    LC._hold_and_drain("dense", st, False, False, lambda *a, **k: None, lambda ev: None, lambda: False, lambda: None)
    assert ("POST", "/cancel") in calls


def SP_LC():
    import outcrop_control
    return outcrop_control


def test_pairing_may_ask_for_the_scope_and_the_approver_may_leave_it_out(stack):
    from test_gateway_pairing import approve, collect, last4, open_
    from test_gateway_pairing import ask as pair_ask
    open_(stack, multi=True)
    d = pair_ask(stack.url, "a", wants=["switch", "inference"]).json()
    assert d["wants"] == ["inference", "switch"]
    listed = stack.control("GET", "/pair")["requests"]
    assert listed[0]["wants"] == ["inference", "switch"]                # the approver sees it
    assert approve(stack, d["id"], last4(d), scopes=["inference"])["ok"]  # and leaves it out
    time.sleep(1.05)
    assert collect(stack.url, d["id"], d["secret"]).json()["scopes"] == ["inference"]
    d2 = pair_ask(stack.url, "b", wants=["inference", "web", "switch"]).json()
    assert approve(stack, d2["id"], last4(d2), scopes=["inference", "switch"])["ok"]
    time.sleep(1.05)
    assert collect(stack.url, d2["id"], d2["secret"]).json()["scopes"] == ["inference", "switch"]
    # what today's Fieldbook asks for is unchanged
    d3 = pair_ask(stack.url, "c", wants=["inference"]).json()
    assert d3["wants"] == ["inference"]


def test_status_and_models_of_an_older_token_are_unchanged(two):
    """Fieldbook today: an inference token reads /health, the status's engine.model and presets[].model."""
    t = two.token("fieldbook")
    h = httpx.get(two.url + "/health").json()
    assert h["model"] == SERVER
    st = status_of(two, t)
    assert st["engine"]["model"] == SERVER
    assert [p["model"] for p in st["presets"]] == [f"{SERVER}:{n}" for n in ("speed", "balanced", "quality", "qwen4", "dense")]
    assert st["engine"]["switch"] is None and st["you"]["may_switch"] == "scope"
    assert json.loads(json.dumps(st))["you"]["switch_request"] is None
    assert post(two, t, SERVER).status_code == 200 and post(two, t, None, body=chat()).status_code == 200


def test_startos_configure_reads_and_sets_the_boot_preset_and_the_setting(tmp_path):
    """docker/settings.py, which StartOS's Configure runs: Model at start and Apps may switch the model."""
    import os
    import subprocess
    import sys
    from conftest import ROOT
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "OUTCROP_HOME": str(home), "OUTCROP_PLATFORM": "startos", "OUTCROP_STATE": str(home / "state")}
    env.pop("OUTCROP_PRESETS", None)

    def run_(*args, stdin=None):
        r = subprocess.run([sys.executable, str(ROOT / "docker" / "settings.py"), *args], env=env, input=stdin,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)
    # before the first start: the defaults, no presets
    assert run_("get")["boot_preset"] == "" and run_("get")["app_switch"] == "no" and run_("presets") == {}
    cfg = PF.compose("m6000x2-64g")
    (home / "presets.json").write_text(json.dumps(cfg))
    got = run_("get")
    assert got["boot_preset"] == cfg["profile"]["default_preset"] and got["app_switch"] == "no"
    assert run_("presets")["dense"] == "dense (Dense)" and run_("presets")["speed"] == "speed (Flash-Next)"
    out = run_("set", stdin=json.dumps({**got, "app_switch": "idle", "boot_preset": "dense"}))
    assert sorted(out["changed"]) == ["app_switch", "boot_preset"]
    assert (home / "state" / "default_preset").read_text().strip() == "dense"
    import sqlite3
    ev = sqlite3.connect(home / "state" / "outcrop.db").execute(
        "SELECT kind, actor, source, summary FROM events WHERE kind IN ('settings.engine', 'preset.default') ORDER BY id").fetchall()
    assert ("settings.engine", "startos", "Configure", "setting app_switch changed to idle") in ev
    assert any(k == "preset.default" and "dense" in sm for k, _, _, sm in ev)
    got = run_("get")
    assert (got["app_switch"], got["boot_preset"]) == ("idle", "dense")
    assert run_("set", stdin=json.dumps(got))["changed"] == []
    # an unknown preset changes nothing
    assert run_("set", stdin=json.dumps({**got, "boot_preset": "fast"}))["changed"] == []


# ------------------------------------------------------------------------------------------------- review fixes

def test_someone_arriving_before_the_hold_stops_an_apps_switch(two):
    """The gap between the console's check and the hold: the switch asks again once it holds new requests, and gives
    up at once when anyone's request came meanwhile (held, or let through just before the hold)."""
    from outcrop.console.schedules import SwitchRequests
    t, other = two.token("sw", scopes=["inference", "switch"]), two.token("other")
    rq = ask(two, t).json()["request"]["id"]
    h = _H(two)
    assert SwitchRequests(h).tick() == [(rq, "taken", None)]
    kw = h.started[0][1]
    hid = two.control("POST", "/hold", {"reason": "switching to dense", "max_s": 30})["hold_id"]
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("r", post(two, other, SERVER)))
    th.start()
    until(lambda: any(f.route.kind == "chat" for f in two.gw.inflight.values()))
    no = kw["recheck"]()
    assert no["ok"] is False and no["reason"] == "busy"
    kw["report"]("refused", no["reason"])
    two.control("POST", "/release", {"hold_id": hid})
    th.join(30)
    assert out["r"].status_code == 200                          # answered, by the model that ran
    two.reload()
    sr = status_of(two, t)["you"]["switch_request"]
    assert (sr["state"], sr["reason"]) == ("refused", "busy")
    # a refusal does not count against the one a minute
    two.gw._switch_tries.clear()
    assert ask(two, t, {"preset": "quality"}).status_code == 409                    # others_recent now
    assert two.gw.switch_asks[tid(two, "sw")]["state"] == "refused"


def test_the_setting_off_or_the_scope_gone_before_the_console_takes_it(stack, tmp_path):
    from outcrop.console.schedules import SwitchRequests
    (tmp_path / "default_preset").write_text("speed\n")
    path = allow(stack, tmp_path)
    run(stack, "speed", SERVER)
    t = stack.token("sw", scopes=["inference", "switch"])
    rq = ask(stack, t).json()["request"]["id"]
    cfg = json.loads(path.read_text())
    cfg["settings"] = {"app_switch": "no"}
    path.write_text(json.dumps(cfg) + " ")
    assert SwitchRequests(_H(stack)).tick() == [(rq, "refused", "disabled")]
    path.write_text(json.dumps({**cfg, "settings": {"app_switch": "idle"}}))
    stack.gw.switch_asks.clear()
    rq = ask(stack, t).json()["request"]["id"]
    tokens.update(stack.con, "sw", scopes=["inference"], by="test")
    stack.reload()
    assert SwitchRequests(_H(stack)).tick() == [(rq, "refused", "scope")]


def test_the_https_twin_and_a_tokens_own_limits(tmp_path):
    from conftest import Stack
    s = Stack(tmp_path, proxied=True)
    try:
        (tmp_path / "default_preset").write_text("speed\n")
        allow(s, tmp_path)
        run(s, "speed", SERVER)
        t = s.token("sw", scopes=["inference", "switch"])
        twin = f"http://127.0.0.1:{s.proxied_port}"
        assert ask(s, t, url=twin).status_code == 202                       # the port behind StartOS's HTTPS proxy
        only_ollama = s.token("o", scopes=["inference", "switch"], listeners=["ollama"])
        r = ask(s, only_ollama)
        assert r.status_code == 403 and "port" in r.json()["error"]["message"]
        far = s.token("far", scopes=["inference", "switch"], cidrs=["10.9.0.0/16"])
        r = ask(s, far)
        assert r.status_code == 403 and "not allowed from" in r.json()["error"]["message"]
        assert s.con.execute("SELECT count(*) FROM switch_requests").fetchone()[0] == 1
    finally:
        s.stop()


def test_a_pending_ask_survives_a_reload_that_read_an_older_row(two):
    t = two.token("sw", scopes=["inference", "switch"])
    me = tid(two, "sw")
    assert ask(two, t).status_code == 202
    with db.tx(two.con):
        two.con.execute("UPDATE switch_requests SET state='refused', reason='busy'")
    # a new ask placed in memory, its row not written yet, when a reload reads the older row
    two.gw.switch_asks[me] = {"id": None, "to": "quality", "from": "speed", "at": time.time(), "state": "waiting",
                              "reason": None}
    two.reload()
    assert two.gw.switch_asks[me]["to"] == "quality" and two.gw.switch_asks[me]["id"] is None


def test_the_estimate_counts_switches_from_another_preset_only(two):
    """A restart of the preset (a setting's, from_preset = to_preset: seconds) is no switch to it; the 202's estimate is
    the median of the last five that came from another preset."""
    t = two.token("sw", scopes=["inference", "switch"])
    rows = [(1000.0, 1027.0, "speed", "dense"), (2000.0, 2026.0, "speed", "dense"), (3000.0, 3008.0, "dense", "dense"),
            (4000.0, 4007.5, "dense", "dense"), (5000.0, 5007.7, "dense", "dense")]
    with db.tx(two.con):
        for a, b, f, to in rows:
            two.con.execute("INSERT INTO switches(started_at, ended_at, from_preset, to_preset, by, phases, ok, error, "
                            "warm) VALUES(?,?,?,?,?,?,?,?,?)", (a, b, f, to, "admin", "[]", 1, None, None))
    r = ask(two, t)
    assert r.status_code == 202, r.text
    assert r.json()["switch"]["estimate_s"] == 27.0


def test_the_last_switch_says_why_it_failed(two):
    t = two.token()
    with db.tx(two.con):
        two.con.execute("INSERT INTO switches(started_at, ended_at, from_preset, to_preset, by, phases, ok, error, warm) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (3000.0, 3040.0, "speed", "dense", "admin", "[]", 0,
                                                      "dense stopped while starting (failed); speed runs again\nlog", None))
    two.reload()
    ls = status_of(two, t)["engine"]["last_switch"]
    assert ls["ok"] is False and ls["error"] == "dense stopped while starting (failed); speed runs again"
    assert status.switch_phase("restore") == "restore"


# ---------------------------------------------------------------------------- the switch itself (lib/outcrop_control)

class FakeUnits:
    """systemd and the engine for LC._switch: presets in `fails` never load (their unit fails at once, as when the start
    limit is hit); presets in `crashes` exit while starting as many times as given (None: always), each time waiting
    RESTART_S in auto-restart before the service manager starts them again, as Restart=on-failure does."""
    START_S, RESTART_S = 20.0, 20.0

    def __init__(self, LC, running, fails=(), inflight_after_hold=(), crashes=None):
        self.LC, self.running, self.fails = LC, list(running), set(fails)
        self.calls, self.now, self.recorded = [], 1000.0, []
        self.inflight_after_hold, self.held = list(inflight_after_hold), False
        self.crashes = dict(crashes or {})
        self.starting: dict = {}            # name -> (started at, crashes left)
        self.nrestarts: dict = {}           # name -> automatic restarts so far (never reset, as the supervisor's)

    def _crash_state(self, name):
        """(ActiveState, SubState) of a crashing unit now, advancing it: it crashes START_S after each start, and is
        started again RESTART_S later."""
        at, left = self.starting[name]
        while True:
            if left is not None and left <= 0:                  # this try succeeds
                if self.now - at >= self.START_S:
                    del self.starting[name]
                    self.running.append(name)
                    return "active", "running"
                return "activating", "start"
            if self.now - at < self.START_S:
                return "activating", "start"
            if self.now - at < self.START_S + self.RESTART_S:
                return "activating", "auto-restart"
            at, left = at + self.START_S + self.RESTART_S, None if left is None else left - 1
            self.nrestarts[name] = self.nrestarts.get(name, 0) + 1
            self.starting[name] = (at, left)

    def props(self, unit):
        name = self._name(unit)
        st = ("failed", "failed") if name in self.fails else (
            self._crash_state(name) if name in self.starting else
            ("active", "running") if name in self.running else ("inactive", "dead"))
        return {"ActiveState": st[0], "SubState": st[1], "NRestarts": str(self.nrestarts.get(name, 0))}

    def install(self, monkeypatch):
        LC = self.LC
        cfg = PF.compose("m6000x2-64g")
        clock = types.SimpleNamespace(time=lambda: self.now, sleep=self.sleep)
        monkeypatch.setattr(LC, "time", clock)
        monkeypatch.setattr(LC.SP, "load", lambda: cfg)
        monkeypatch.setattr(LC.SP, "render", lambda *a, **k: None)
        monkeypatch.setattr(LC.SP, "mem_available_gib", lambda: 100.0)
        monkeypatch.setattr(LC.PF, "not_downloaded", lambda cfg, name: None)
        for fn, v in (("engine_pid", None), ("page_cache_share", 0.0), ("estimate_s", None)):
            monkeypatch.setattr(LC, fn, lambda *a, v=v, **k: v)
        monkeypatch.setattr(LC, "pack_files", lambda name: [])
        monkeypatch.setattr(LC, "journal_since", lambda unit, since: [])
        monkeypatch.setattr(LC, "running", lambda: [(n, "running") for n in self.running])
        monkeypatch.setattr(LC, "current", lambda: self.running[0] if self.running else None)
        monkeypatch.setattr(LC, "systemctl", self.systemctl)
        monkeypatch.setattr(LC, "health", lambda: {"loaded": bool(self.running)})
        monkeypatch.setattr(LC, "unit_props", self.props)
        monkeypatch.setattr(LC, "unit_state", lambda unit: self.props(unit)["ActiveState"])
        monkeypatch.setattr(LC, "gateway", self.gateway)
        monkeypatch.setattr(LC, "_record_switch", lambda rec, source: self.recorded.append(dict(rec)))

    def sleep(self, s):
        self.now += max(s, 0.5)

    @staticmethod
    def _name(unit):
        return unit[len("outcrop-engine@"):-len(".service")]

    def systemctl(self, verb, *args, check=True, timeout=None):
        unit = next((a for a in args if a.startswith("outcrop-engine@")), None)
        self.calls.append((verb, self._name(unit) if unit else None))
        if verb == "stop" and unit:
            self.starting.pop(self._name(unit), None)
            if self._name(unit) in self.running:
                self.running.remove(self._name(unit))
        if verb == "start" and unit and self._name(unit) in self.crashes:
            self.starting[self._name(unit)] = (self.now, self.crashes[self._name(unit)])
        elif verb == "start" and unit and self._name(unit) not in self.fails:
            self.running.append(self._name(unit))

    def gateway(self, method, path, body=None):
        self.calls.append((method, path))
        if path == "/hold":
            self.held = True
            return {"hold_id": "h1"}
        if path == "/state":
            return {"inflight": self.inflight_after_hold if self.held else []}
        return {}


def test_a_request_let_through_just_before_the_hold_is_waited_for(monkeypatch):
    """The drain reads what runs once the hold is in place: a request forwarded between the first look and the hold is
    let finish, not killed by the stop."""
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"], inflight_after_hold=[{"rid": "r1", "kind": "chat", "phase": "writing"}])
    u.install(monkeypatch)
    seen = []

    def gw(method, path, body=None):
        out = FakeUnits.gateway(u, method, path, body)
        if path == "/state" and u.held:
            seen.append(1)
            if len(seen) > 3:
                u.inflight_after_hold = []                  # it finished
        return out
    monkeypatch.setattr(LC, "gateway", gw)
    events = []
    LC._switch("balanced", by="admin", on=events.append)
    phases = [e["phase"] for e in events if e.get("type") == "phase"]
    assert "drain" in phases and phases.index("drain") < phases.index("stop")
    assert ("POST", "/cancel") not in u.calls and u.running == ["balanced"]


def test_an_apps_switch_asks_again_once_held_and_gives_up(monkeypatch):
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"])
    u.install(monkeypatch)
    with pytest.raises(LC.SwitchRefused) as e:
        LC._switch("dense", by="token:Ab12Cd34", never_cancel=True,
                   recheck=lambda: {"ok": False, "reason": "others_recent", "message": "someone else"})
    assert e.value.reason == "others_recent"
    assert ("stop", "speed") not in u.calls and u.running == ["speed"]
    assert ("POST", "/release") in u.calls                     # the hold let go at once
    assert u.recorded[-1]["ok"] is False and u.recorded[-1]["error"] == "someone else"
    # committed only when it goes ahead
    events = []
    LC._switch("dense", by="token:Ab12Cd34", never_cancel=True, recheck=lambda: None, on=events.append)
    assert {"type": "committed"} in events and u.running == ["dense"]


def test_an_apps_switch_that_would_not_fit_is_refused(monkeypatch):
    LC = SP_LC()
    u = FakeUnits(LC, ["dense"])
    u.install(monkeypatch)
    monkeypatch.setattr(LC.SP, "mem_available_gib", lambda: 3.0)
    with pytest.raises(LC.SwitchRefused) as e:
        LC._switch("speed", by="token:Ab12Cd34", never_cancel=True, recheck=lambda: None)
    assert e.value.reason == "low_ram" and ("POST", "/hold") not in u.calls and u.running == ["dense"]


def test_an_apps_switch_on_a_32_gb_server_goes_ahead(monkeypatch):
    """About 27 GiB free (a 32 GB server under StartOS): below speed's full arena (42 GiB) the preset still runs,
    keeping the most used experts in RAM, so an app's switch is not refused for it."""
    LC = SP_LC()
    u = FakeUnits(LC, ["dense"])
    u.install(monkeypatch)
    monkeypatch.setattr(LC.SP, "mem_available_gib", lambda: 27.0)
    LC._switch("speed", by="token:Ab12Cd34", never_cancel=True, recheck=lambda: None)
    assert u.running == ["speed"]


def test_a_failed_switch_starts_the_preset_that_ran_again(monkeypatch):
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"], fails={"dense"})
    u.install(monkeypatch)
    events = []
    with pytest.raises(LC.SwitchError, match="speed runs again"):
        LC._switch("dense", by="admin", on=events.append)
    assert u.running == ["speed"] and ("stop", "dense") in u.calls
    assert "restore" in [e["phase"] for e in events if e.get("type") == "phase"]
    rec = u.recorded[-1]
    assert rec["ok"] is False and rec["restored"] is True
    # the first line, which the status shows, is the reason and nothing else (no "Last lines:" heading on it)
    assert rec["error"].splitlines()[0] == "dense stopped while starting (failed); speed runs again"
    assert status.short_error(rec["error"]) == "dense stopped while starting (failed); speed runs again"
    # neither starts: said so
    u2 = FakeUnits(LC, ["speed"], fails={"dense", "speed"})
    u2.install(monkeypatch)
    with pytest.raises(LC.SwitchError, match="did not start again either"):
        LC._switch("dense", by="admin")
    assert u2.recorded[-1]["restored"] is False


def test_an_engine_that_keeps_failing_to_start_is_given_up_after_its_second_try(monkeypatch):
    """Restart=on-failure would try five times (about 150 s of held requests on a real server): the switch gives up once
    the start and the service manager's first restart have both failed, stops the unit, and starts speed again."""
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"], crashes={"dense": None})
    u.install(monkeypatch)
    events = []
    t0 = u.now
    with pytest.raises(LC.SwitchError, match="speed runs again"):
        LC._switch("dense", by="admin", on=events.append)
    given_up = [e for e in events if e.get("type") == "phase" and e.get("phase") == "restore"]
    assert given_up and u.nrestarts["dense"] == 1                 # one automatic restart, not StartLimitBurst's four
    assert u.now - t0 < 2 * (u.START_S + u.RESTART_S) + 10
    assert u.running == ["speed"] and "dense" not in u.starting and ("stop", "dense") in u.calls
    rec = u.recorded[-1]
    assert rec["ok"] is False and rec["restored"] is True
    assert rec["error"].splitlines()[0] == "dense stopped while starting (it failed 2 times); speed runs again"


def test_an_engine_that_fails_once_and_then_starts_is_kept(monkeypatch):
    """A transient failure (a card not yet released, say): the service manager's restart starts it, and the switch
    succeeds."""
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"], crashes={"dense": 1})
    u.install(monkeypatch)
    rec = LC._switch("dense", by="admin")
    assert rec["ok"] is True and u.running == ["dense"] and u.nrestarts["dense"] == 1


def test_without_a_preset_to_restore_the_service_managers_retries_run(monkeypatch):
    """A restart of the same preset, or a start from a stopped server, has nothing to fall back on: the switch waits
    for the unit's own failed state as before, so an engine that starts on its third try is a success."""
    LC = SP_LC()
    u = FakeUnits(LC, ["dense"], crashes={"dense": 2})
    u.install(monkeypatch)
    rec = LC._switch("dense", by="admin", restart=True)
    assert rec["ok"] is True and u.running == ["dense"] and u.nrestarts["dense"] == 2
    u2 = FakeUnits(LC, [], crashes={"dense": 2})
    u2.install(monkeypatch)
    rec = LC._switch("dense", by="admin")
    assert rec["ok"] is True and u2.running == ["dense"] and u2.nrestarts["dense"] == 2


def test_a_restore_that_fails_too_is_given_up_and_stopped(monkeypatch):
    """Neither engine starts: the restore gives speed up after its second try as well, and stops it, so no automatic
    restart is left pending behind the failed switch."""
    LC = SP_LC()
    u = FakeUnits(LC, ["speed"], crashes={"dense": None, "speed": None})
    u.install(monkeypatch)
    t0 = u.now
    with pytest.raises(LC.SwitchError, match="speed did not start again either"):
        LC._switch("dense", by="admin")
    assert u.recorded[-1]["restored"] is False
    restore_at = max(i for i, c in enumerate(u.calls) if c == ("start", "speed"))
    assert ("stop", "speed") in u.calls[restore_at:]
    assert u.starting == {} and u.running == []
    assert u.nrestarts == {"dense": 1, "speed": 1}
    assert u.now - t0 < 4 * (u.START_S + u.RESTART_S) + 20       # not the restore's whole timeout


def test_an_unknown_restart_count_counts_nothing(monkeypatch):
    """The supervisor never resets its count: a baseline it did not give must not turn every past restart into a
    failed start."""
    LC = SP_LC()
    monkeypatch.setattr(LC, "unit_props", lambda unit: {})
    assert LC.restarts("u") is None
    monkeypatch.setattr(LC, "unit_props", lambda unit: {"NRestarts": "9", "SubState": "auto-restart"})
    assert LC.failed_starts("u", None) == 0 and LC.failed_starts("u", 9) == 1


def test_the_failed_start_count(monkeypatch):
    LC = SP_LC()
    seen = {}
    monkeypatch.setattr(LC, "unit_props", lambda unit: seen)
    for props, before, n in (({}, 0, 0), ({"NRestarts": "3", "SubState": "start"}, 3, 0),
                             ({"NRestarts": "3", "SubState": "auto-restart"}, 3, 1),
                             ({"NRestarts": "4", "SubState": "start"}, 3, 1),
                             ({"NRestarts": "4", "SubState": "auto-restart"}, 3, 2),
                             ({"NRestarts": "4", "ActiveState": "failed"}, 4, 1),
                             ({"NRestarts": "x"}, 0, 0), ({"NRestarts": "2"}, 5, 0)):
        seen.clear()
        seen.update(props)
        assert LC.failed_starts("u", before) == n, props
    seen.update({"NRestarts": "7"})
    assert LC.restarts("u") == 7


def test_the_switch_runner_reports_an_apps_switch_without_an_alert(two):
    """SwitchRunner with the fake controller: a refusal once held is reported, opens no alert; a switch that goes ahead
    is reported started."""
    from outcrop.console.app import SwitchRunner
    from outcrop.console.control import FakeController
    alerts = []
    ctx = types.SimpleNamespace(gateway_sync=lambda m, p, b=None: two.control(m, p, b))
    live = types.SimpleNamespace(publish=lambda *a, **k: None)
    al = types.SimpleNamespace(open=lambda *a, **k: alerts.append(a), close=lambda *a, **k: None)
    ctl = FakeController(two.fake.url, gateway=ctx.gateway_sync)
    ctl.time_scale = 0.01
    ctl._current = "speed"
    sr = SwitchRunner(ctx, live, ctl, al)          # the presets of the tests' presets.json (m6000-256g)
    got = []
    sr.start("balanced", when="now", cancel_inflight=False, by="token:x", source="app", never_cancel=True,
             recheck=lambda: {"ok": False, "reason": "busy", "message": "an answer runs"},
             report=lambda st, why: got.append((st, why)))
    until(lambda: sr.cur.get("ended_at"))
    assert got == [("refused", "busy")] and alerts == [] and ctl._current == "speed"
    got.clear()
    sr.start("balanced", when="now", cancel_inflight=False, by="token:x", source="app", never_cancel=True,
             recheck=lambda: None, report=lambda st, why: got.append((st, why)))
    until(lambda: sr.cur.get("ended_at"), timeout=30)
    assert got == [("started", None)] and ctl._current == "balanced" and alerts == []


def test_the_switch_runner_reports_a_failure_after_started_and_a_cancel_as_refused(two):
    """An app's switch that went ahead and did not finish is reported failed after started (CHAT-API.md); one cancelled
    in the console before anything stopped is refused (cancelled), not failed, and opens no alert."""
    from outcrop.console.app import SwitchRunner
    alerts = []
    ctx = types.SimpleNamespace(gateway_sync=lambda m, p, b=None: two.control(m, p, b))
    live = types.SimpleNamespace(publish=lambda *a, **k: None)
    al = types.SimpleNamespace(open=lambda *a, **k: alerts.append(a), close=lambda *a, **k: None)
    LC = __import__("outcrop.console.control", fromlist=["LC"]).LC

    class Ctl:
        mode = "fail"

        def current(self):
            return "speed"

        def switch(self, name, on=None, should_cancel=None, **kw):
            if self.mode == "fail":
                on({"type": "committed"})
                raise LC.SwitchError("balanced did not start; speed runs again")
            until(should_cancel)                                # as LC.switch: it ends once the console cancels
            raise LC.SwitchCancelled("cancelled before the running preset was stopped")

    ctl = Ctl()
    sr = SwitchRunner(ctx, live, ctl, al)
    got = []
    sr.start("balanced", when="now", cancel_inflight=False, by="token:x", source="app", never_cancel=True,
             recheck=lambda: None, report=lambda st, why: got.append((st, why)))
    until(lambda: sr.cur.get("ended_at"))
    assert got == [("started", None), ("failed", "failed")] and len(alerts) == 1
    got.clear()
    alerts.clear()
    ctl.mode = "cancel"
    sr.start("balanced", when="now", cancel_inflight=False, by="token:x", source="app", never_cancel=True,
             recheck=lambda: None, report=lambda st, why: got.append((st, why)))
    sr.cur["cancel"].set()
    until(lambda: sr.cur.get("ended_at"))
    assert got == [("refused", "cancelled")] and alerts == [] and sr.cur["status"] == "cancelled"
