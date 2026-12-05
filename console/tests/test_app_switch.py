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
    assert SwitchRequests(h).tick() == [(rq, "started", None)]
    assert h.started == [("dense", {"when": "now", "cancel_inflight": False, "by": f"token:{me}", "source": "app",
                                    "never_cancel": True})]
    row = two.con.execute("SELECT state, taken_at FROM switch_requests WHERE id=?", (rq,)).fetchone()
    assert row["state"] == "started" and row["taken_at"]
    ev = two.con.execute("SELECT * FROM events WHERE kind='switch.app'").fetchone()
    assert ev["level"] == "info" and f"token {me}" in ev["summary"]
    assert SwitchRequests(h).tick() == []                       # taken once
    two.reload()
    assert status_of(two, t)["you"]["switch_request"]["state"] == "started"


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
    assert ev["level"] == "warn" and "refused" in ev["summary"]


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
    assert [p["model"] for p in st["presets"]] == [f"{SERVER}:{n}" for n in ("speed", "balanced", "quality", "dense")]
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
    got = run_("get")
    assert (got["app_switch"], got["boot_preset"]) == ("idle", "dense")
    assert run_("set", stdin=json.dumps(got))["changed"] == []
    # an unknown preset changes nothing
    assert run_("set", stdin=json.dumps({**got, "boot_preset": "fast"}))["changed"] == []
