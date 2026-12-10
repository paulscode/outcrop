"""The server's models (docs/CHAT-API.md, "Which model answers"): each model's own ID, a request naming another model of
the server refused with a 409 in its route's dialect, the gateway's own /v1/models, and what the status says of the
presets, the switches and a kept conversation's cost.  The fake engine plays the running preset and its model."""
import json
import threading
import time
import types

import httpx
import pytest
from conftest import chat

from outcrop.common import db
from outcrop.gateway import status

PF, SP = status.PF, status.SP
DENSE = "qwen3.8-27b"
SERVER = "qwen3.8-flash-next"


def auth(t):
    return {"Authorization": f"Bearer {t}"}


def presets_file(tmp_path, settings=None):
    cfg = PF.compose("m6000x2-64g")
    cfg.pop("profile", None)
    if settings:
        cfg["settings"] = settings
    path = tmp_path / "presets-dense.json"
    path.write_text(json.dumps(cfg))
    return path


@pytest.fixture
def two(stack, tmp_path):
    """The stack with the two-card 64 GB profile's presets (speed, balanced, quality, dense), speed running."""
    (tmp_path / "default_preset").write_text("speed\n")
    stack.gw.presets = status.Presets(path=presets_file(tmp_path), default_file=tmp_path / "default_preset")
    run(stack, "speed", SERVER)
    return stack


def until(ok, timeout=10.0):
    end = time.time() + timeout
    while not ok():
        assert time.time() < end, "timed out"
        time.sleep(0.05)


def run(stack, preset, model):
    """The engine stops, and starts again with `preset` (of `model`): the gateway sees both at its probes."""
    httpx.post(stack.fake.url + "/_fake/config", json={"loaded": False})
    until(lambda: not stack.gw.hold.loaded)
    httpx.post(stack.fake.url + "/_fake/config", json={"loaded": True, "preset": preset, "model": model})
    until(lambda: stack.gw.hold.ready.is_set() and stack.gw.preset == preset)


def status_of(stack, t):
    r = httpx.get(stack.url + "/v1/outcrop/status", headers=auth(t), timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


# ----------------------------------------------------------------------------------------------------- the library

def test_every_model_has_its_own_id_and_the_server_keeps_its_name():
    cfg = PF.compose("m6000x2-64g")
    p = SP.effective(cfg)["presets"]
    assert SP.server_model_id(cfg) == SERVER
    assert [SP.model_id(cfg, p[n]) for n in ("speed", "balanced", "quality", "dense")] == [SERVER] * 3 + [DENSE]
    assert SP.model_label(p["dense"]) == "Dense" and SP.model_label(p["speed"]) == "Flash-Next"


def test_every_pack_a_profile_offers_has_a_conversation_cost():
    packs = set()
    for name in PF.names():
        prof = PF.compose(name)
        packs |= set(prof["profile"].get("packs") or [])
        for p in prof["presets"].values():
            assert SP.conversation_cost(p) is not None, (name, p.get("pack"))
    assert packs <= set(PF.CONVERSATION_COST)
    assert SP.conversation_cost({"pack": "q2_0"}) == {"base_mib": 450, "kib_per_token": 20}
    assert SP.conversation_cost({"pack": "dense-q8"}) == {"base_mib": 600, "kib_per_token": 140}
    # a preset's own figure wins (the GB10's, measured with an older method); a broken one does not count
    gb10 = PF.compose("gb10-128g")["presets"]["quality"]
    assert SP.conversation_cost(gb10) == {"base_mib": 400, "kib_per_token": 17}
    assert SP.conversation_cost({"pack": "q2_0", "conversation_cost": {"base_mib": "x"}})["base_mib"] == 450
    assert SP.conversation_cost({"pack": "fp64"}) is None


def test_each_presets_cache_as_configured():
    cfg = PF.compose("m6000x2-64g")
    eff = SP.effective(cfg)["presets"]
    assert SP.strata_cache(eff["speed"], cfg["common"]) == (2, 8192)        # speed's own budget over the profile's
    assert SP.strata_cache(eff["quality"], cfg["common"]) == (2, 4096)
    assert SP.strata_cache({}, {}) == (None, None)
    assert SP.llama_cache_mib(eff["dense"]) == 8192
    assert SP.llama_cache_mib({"args": ["--cache-ram 0"]}) == 0


# ------------------------------------------------------------------------------------------------- pure functions

def presets_read(tmp_path, settings=None):
    return status.Presets(path=presets_file(tmp_path, settings), default_file=tmp_path / "none").get()[0]


def test_which_names_are_refused(tmp_path):
    ps = presets_read(tmp_path)
    find = status.find_model
    # the server's own name, unknown names and none: whatever runs, whatever that is
    for running in ("speed", "dense"):
        for name in (SERVER, f"{SERVER}:latest", "gpt-4", "", None, "qwen3.8-27b-instruct"):
            assert find(name, ps, running, SERVER) is None, (name, running)
    # the model that runs, by any of its presets' names (within one model the preset is not checked)
    for name in (f"{SERVER}:speed", f"{SERVER}:balanced", f"{SERVER}:quality-1m", f"{SERVER}:quality"):
        assert find(name, ps, "speed", SERVER) is None
    for name in (DENSE, f"{DENSE}:dense", f"{SERVER}:dense", f"{DENSE}:latest"):
        assert find(name, ps, "dense", SERVER) is None
    # another model of this server
    for name in (DENSE, f"{DENSE}:dense", f"{SERVER}:dense", f"{DENSE}:latest", "Qwen3.8-27B", " qwen3.8-27b ",
                 "QWEN3.8-27B:LATEST", f"{DENSE}:Latest", "Qwen3.8-27B:Dense"):
        assert find(name, ps, "speed", SERVER)["name"] == "dense", name
    for name in ("QWEN3.8-FLASH-NEXT", " qwen3.8-flash-next:LATEST ", "['qwen3.8-27b']", "qwen3.8-27b-q8", "27b"):
        assert find(name, ps, "speed", SERVER) is None, name
    assert find(f"{SERVER}:speed", ps, "dense", SERVER)["name"] == "speed"
    assert find(f"{SERVER}:quality", ps, "dense", SERVER)["name"] == "quality"
    # what runs is not known: whatever runs
    assert find(DENSE, ps, None, SERVER) is None and find(DENSE, ps, "gone", SERVER) is None


def test_the_presets_as_the_status_gives_them(tmp_path):
    ps = {p["name"]: p for p in presets_read(tmp_path)}
    d = ps["dense"]
    assert (d["model"], d["alias"], d["label"], d["at_once"], d["kind"]) == (DENSE, f"{DENSE}:dense", "Dense", 1, "llama.cpp")
    assert d["names"] == [DENSE, f"{DENSE}:dense", f"{SERVER}:dense"] and d["summary"].startswith("Qwen3.8-27B")
    assert ps["speed"]["names"] == [SERVER, f"{SERVER}:speed"]
    big, small = 64 << 30, 31 << 30
    assert status.preset_kept_ready(d, small) == 3                       # slots + 2 with 8 GiB of prompt cache
    assert [status.preset_kept_ready(ps["speed"], r) for r in (big, small, None)] == [3, 1, None]
    four = {p["name"]: p for p in presets_read(tmp_path, {"dense_slots": "4"})}["dense"]
    assert (four["at_once"], four["context"], status.preset_kept_ready(four, big)) == (4, 32768, 6)
    off = dict(d, cache=dict(d["cache"], budget_mib=0))
    assert status.preset_kept_ready(off, big) == 1
    assert status.preset_kept_ready(dict(ps["speed"], cache={"kind": "strata", "slots": 2, "budget_mib": 0}), big) == 1
    assert status.preset_kept_ready(dict(ps["speed"], cache={"kind": "strata", "slots": None, "budget_mib": None}),
                                    big) is None


def test_whether_a_preset_can_run(tmp_path, monkeypatch):
    path = presets_file(tmp_path)
    pr = status.Presets(path=path, default_file=tmp_path / "none")
    assert set(pr.can_run(0.0).values()) == {True}                       # no packs at all (tests, a fake engine)
    missing = {"dense"}
    monkeypatch.setattr(PF, "not_downloaded", lambda cfg, name: "nope" if name in missing else None)
    assert pr.can_run(1.0)["dense"] is True                              # kept for CAN_RUN_S
    assert pr.can_run(100.0) == {"speed": True, "balanced": True, "quality": True, "qwen4": True, "dense": "not downloaded"}
    cfg = json.loads(path.read_text())
    cfg["settings"] = {"packs": "boot"}
    path.write_text(json.dumps(cfg) + " ")                               # another size: read again
    assert pr.can_run(101.0)["dense"] == "only the boot preset's model is kept"


def test_the_cost_of_a_kept_conversation():
    q2 = {"base_mib": 450, "kib_per_token": 20}
    on = {"conversation_cache": {"enabled": True, "slots": 2, "parked": 1, "budget_mib": 4096}}
    f = status.cache_figures
    assert f(on, "strata", 1, q2) == {"slots": 2, "parked": 1, "budget_mib": 4096, "per_conversation": q2,
                                      "outside_budget": 1}
    off = {"conversation_cache": {"enabled": False, "slots": 2, "budget_mib": 4096}}
    assert (f(off, "strata", 1, q2)["per_conversation"], f(off, "strata", 1, q2)["outside_budget"]) == (None, 1)
    assert f(on, "strata", 1, None)["per_conversation"] is None          # a pack with no figure
    for met in (None, {}, {"engine": {}}):                               # the engine down, or an older one: nothing
        assert (f(met, "strata", None, q2)["per_conversation"], f(met, "strata", None, q2)["outside_budget"]) == (None, None)
    dq = {"base_mib": 600, "kib_per_token": 110}
    llama = {"conversation_cache": {"enabled": True, "slots": None, "parked": None, "budget_mib": 8192, "unlimited": False}}
    assert f(llama, "llama.cpp", 4, dq)["per_conversation"] == dq and f(llama, "llama.cpp", 4, dq)["outside_budget"] == 4
    nolimit = {"conversation_cache": {"enabled": True, "budget_mib": None, "unlimited": True}}
    assert f(nolimit, "llama.cpp", 1, dq)["per_conversation"] == dq
    zero = {"conversation_cache": {"enabled": False, "budget_mib": 0, "unlimited": False}}
    assert (f(zero, "llama.cpp", 1, dq)["per_conversation"], f(zero, "llama.cpp", 1, dq)["outside_budget"]) == (None, 1)
    older = {"conversation_cache": {}}                                   # an adapter config without the budget
    assert (f(older, "llama.cpp", 1, dq)["per_conversation"], f(older, "llama.cpp", 1, dq)["outside_budget"]) == (None, 1)
    assert f(None, "llama.cpp", None, dq)["outside_budget"] is None


def test_a_presets_speeds_stay_once_it_no_longer_runs():
    sp, now = status.Speeds(), 1000.0
    s = types.SimpleNamespace(prompt_tokens=3000, reused_tokens=0, prompt_ms=1000.0, output_tokens=100, decode_tok_s=50.0)
    for i in range(5):
        sp.add("speed", s, now + i, "a")
    later = now + 7200                                                   # two hours on, another preset ran meanwhile
    assert sp.figures("speed", later, "a") == {"reads_tok_s": None, "writes_tok_s": None}
    assert sp.figures("speed", later, "a", running=False) == {"reads_tok_s": 3000.0, "writes_tok_s": 50.0}
    assert sp.figures("dense", later, "a", running=False) == {"reads_tok_s": None, "writes_tok_s": None}
    # one preset's requests never push out another's
    for i in range(40):
        sp.add("dense", s, later + i, "a")
    assert sp.figures("speed", later, "a", running=False)["reads_tok_s"] == 3000.0
    # nor many tokens on the preset that runs: each preset keeps MAX_TOKENS lists
    for i in range(sp.MAX_TOKENS + 5):
        sp.add("dense", s, later + 100 + i, f"t{i}")
    assert sp.figures("speed", later, "a", running=False)["reads_tok_s"] == 3000.0
    assert sum(1 for k in sp.reads if k[1] == "dense") == sp.MAX_TOKENS


def test_who_switched_in_words():
    assert [status.switch_by(b, "Ab12") for b in ("token:Ab12", "token:Zz99", "admin", "cli", "schedule", None)] == [
        "you", "another app", "the server", "the server", "the server", "the server"]
    assert [status.switch_phase(p) for p in ("waiting", "drain", "experts", "weights", "ready", None)] == [
        "waiting", "drain", "load", "load", "ready", "load"]


# ------------------------------------------------------------------------------------------------- through the gateway

def post(stack, t, model, path="/v1/chat/completions", url=None, body=None):
    if body is None:
        body = chat(model=model) if path != "/v1/messages" else {
            "model": model, "max_tokens": 20, "messages": [{"role": "user", "content": "hi"}]}
        if path == "/api/chat":
            body = {"model": model, "messages": [{"role": "user", "content": "hi"}], "stream": False}
        if path == "/v1/responses":
            body = {"model": model, "input": "hi"}
        if model is None:
            body.pop("model")
    return httpx.post((url or stack.url) + path, json=body, headers=auth(t), timeout=30)


def test_a_request_for_another_model_is_refused_in_its_dialect(two):
    t = two.token()
    r = post(two, t, DENSE)
    assert r.status_code == 409
    e = r.json()
    assert e["error"]["code"] == "model_not_loaded" and e["error"]["type"] == "invalid_request_error"
    assert e["error"]["message"].startswith(f"{DENSE} is not running: this server runs speed ({SERVER})")
    assert e["outcrop"] == {"running": "speed", "requested": "dense"}
    r = post(two, t, f"{DENSE}:dense", "/v1/responses")
    assert r.status_code == 409 and r.json()["outcrop"]["requested"] == "dense"
    r = post(two, t, DENSE, "/v1/messages")
    assert r.status_code == 409 and r.json()["type"] == "error"
    assert r.json()["error"]["type"] == "invalid_request_error" and "is not running" in r.json()["error"]["message"]
    r = post(two, t, f"{DENSE}:latest", "/api/chat", url=two.ollama_url)
    assert r.status_code == 409 and set(r.json()) == {"error"} and "is not running" in r.json()["error"]
    r = post(two, t, DENSE, "/v1/messages/count_tokens")
    assert r.status_code == 409
    # never reached the engine, and in the request log as refused
    rid = post(two, t, DENSE).headers["x-request-id"]
    two.recorded(rid)
    row = two.con.execute("SELECT status, outcome, model FROM requests WHERE rid=?", (rid,)).fetchone()
    assert tuple(row) == (409, "refused", DENSE)


def test_the_servers_name_and_unknown_names_get_whatever_runs(two):
    t = two.token()
    for model in (SERVER, "gpt-4", None, f"{SERVER}:balanced", f"{SERVER}:speed"):
        assert post(two, t, model).status_code == 200, model
    assert post(two, t, "qwen3.8-flash-next:latest", "/api/chat", url=two.ollama_url).status_code == 200
    assert post(two, t, SERVER, "/v1/messages").status_code == 200
    run(two, "dense", DENSE)
    for model in (SERVER, "gpt-4", DENSE, f"{DENSE}:dense", f"{SERVER}:dense"):
        assert post(two, t, model).status_code == 200, model
    r = post(two, t, f"{SERVER}:speed")
    assert r.status_code == 409 and r.json()["outcrop"] == {"running": "dense", "requested": "speed"}
    assert f"this server runs dense ({DENSE})" in r.json()["error"]["message"]


def test_a_held_request_is_checked_against_the_model_that_runs_when_it_is_let_go(two):
    t = two.token()
    hid = two.control("POST", "/hold", {"reason": "switching to dense", "max_s": 30})["hold_id"]
    out = {}

    def send(model):
        out[model] = post(two, t, model)
    ths = [threading.Thread(target=send, args=(m,)) for m in (DENSE, f"{SERVER}:speed", SERVER)]
    for th in ths:
        th.start()
    until(lambda: two.gw.held == 3)
    # the engine changes under the hold, and the hold is let go before the gateway's probe has seen it
    httpx.post(two.fake.url + "/_fake/config", json={"preset": "dense", "model": DENSE})
    two.control("POST", "/release", {"hold_id": hid})
    for th in ths:
        th.join(30)
    assert out[DENSE].status_code == 200 and out[SERVER].status_code == 200
    assert out[f"{SERVER}:speed"].status_code == 409 and two.gw.preset == "dense"


def test_the_model_list_is_the_gateways_own(two):
    t = two.token()
    r = httpx.get(two.url + "/v1/models", headers=auth(t))
    assert r.status_code == 200
    m = r.json()
    assert m["object"] == "list" and [d["id"] for d in m["data"]] == [SERVER, f"{SERVER}:speed"]
    assert all(d["outcrop"] == {"running": True, "preset": "speed"} for d in m["data"])
    assert m["data"][0]["meta"] == {"n_ctx": 262144}                    # the engine's own entry, as before
    avail = {a["preset"]: a for a in m["outcrop"]["available"]}
    assert set(avail) == {"balanced", "quality", "qwen4", "dense"}
    assert avail["qwen4"] == {"id": "qwen4-35b-a3b", "alias": "qwen4-35b-a3b:qwen4", "preset": "qwen4", "running": False,
                              "context": 262144, "at_once": 1, "can_run": True}
    assert avail["dense"] == {"id": DENSE, "alias": f"{DENSE}:dense", "preset": "dense", "running": False,
                              "context": 262144, "at_once": 1, "can_run": True}
    assert avail["balanced"]["id"] == SERVER
    # never held: answered at once during a switch
    hid = two.control("POST", "/hold", {"reason": "switching", "max_s": 30})["hold_id"]
    t0 = time.time()
    assert httpx.get(two.url + "/models", headers=auth(t)).status_code == 200 and time.time() - t0 < 1.0
    assert httpx.get(two.ollama_url + "/v1/models", headers=auth(t)).status_code == 200
    two.control("POST", "/release", {"hold_id": hid})
    run(two, "dense", DENSE)
    m = httpx.get(two.url + "/v1/models", headers=auth(t)).json()
    assert [d["id"] for d in m["data"]] == [SERVER, DENSE, f"{DENSE}:dense", f"{SERVER}:dense"]
    assert m["data"][0]["alias_of"] == DENSE                             # the server's name: the model that runs
    assert {a["preset"] for a in m["outcrop"]["available"]} == {"speed", "balanced", "quality", "qwen4"}
    # the engine down: only the server's own name, which a request may still use (it waits for the engine)
    httpx.post(two.fake.url + "/_fake/config", json={"loaded": False})
    until(lambda: not two.gw.hold.loaded)
    m = httpx.get(two.url + "/v1/models", headers=auth(t)).json()
    assert [d["id"] for d in m["data"]] == [SERVER] and m["data"][0]["outcrop"] == {"running": False, "preset": None}
    assert len(m["outcrop"]["available"]) == 5
    assert httpx.get(two.url + "/v1/models").status_code == 401                # a token, as before


def test_the_status_describes_every_preset(two):
    t = two.token()
    st = status_of(two, t)
    ps = {p["name"]: p for p in st["presets"]}
    assert set(ps["dense"]) == {"name", "model", "model_id", "label", "summary", "context", "running", "default",
                                "at_once", "can_run", "kept_ready", "speed"}
    d = ps["dense"]
    # model: the server's name and the preset, exactly as on master (Fieldbook's setup matches it against the server's
    # name to find the smallest context); model_id: the model's own ID
    assert (d["model"], d["model_id"], d["label"], d["running"], d["can_run"], d["kept_ready"]) == (
        f"{SERVER}:dense", DENSE, "Dense", False, True, 3)
    assert d["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    s = ps["speed"]
    assert (s["model"], s["model_id"], s["running"], s["default"], s["kept_ready"]) == (f"{SERVER}:speed", SERVER,
                                                                                       True, True, 3)
    assert st["conversations"]["cache"]["per_conversation"] == {"base_mib": 450, "kib_per_token": 20}
    assert st["you"]["may_switch"] == "scope"
    run(two, "dense", DENSE)
    st = status_of(two, t)
    assert (st["engine"]["model"], st["engine"]["running_model"], st["engine"]["preset"]) == (SERVER, DENSE, "dense")
    # the fake engine reports a Strata cache: the dense pack's figure is given with it
    assert st["conversations"]["cache"]["per_conversation"] == {"base_mib": 600, "kib_per_token": 140}


def test_the_switch_in_progress_and_the_last_one(two):
    t, other = two.token("me"), two.token("other")
    me = next(r["id"] for r in two.con.execute("SELECT id FROM tokens WHERE name='me'"))
    assert status_of(two, t)["engine"]["switch"] is None
    two.control("POST", "/switch", {"to": "dense", "from": "speed", "started_at": 1000.0, "estimate_s": 27.5,
                                    "phase": "experts", "by": f"token:{me}"})
    sw = status_of(two, t)["engine"]["switch"]
    assert sw == {"to": "dense", "from": "speed", "started_at": 1000.0, "estimate_s": 27.5, "phase": "load", "by": "you"}
    assert status_of(two, other)["engine"]["switch"]["by"] == "another app"
    two.control("POST", "/switch", {"to": "dense", "from": "speed", "started_at": 1000.0, "phase": "drain",
                                    "by": "admin"})
    sw = status_of(two, t)["engine"]["switch"]
    assert (sw["phase"], sw["by"], sw["estimate_s"]) == ("drain", "the server", None)
    two.gw.switch["noted_at"] -= two.gw.SWITCH_LAPSE_S + 1              # the console said nothing for too long
    assert status_of(two, t)["engine"]["switch"] is None
    two.control("POST", "/switch", {"to": "dense", "phase": "start", "by": "cli"})
    two.control("POST", "/switch", {"done": True})
    assert status_of(two, t)["engine"]["switch"] is None
    # the last switch that ended, from the switches table (read again when the database changes)
    with db.tx(two.con):
        two.con.execute("INSERT INTO switches(started_at, ended_at, from_preset, to_preset, by, phases, ok, error, warm) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (2000.0, 2030.0, "speed", "dense", "admin", "[]", 1, None, None))
    two.reload()
    assert status_of(two, t)["engine"]["last_switch"] == {"to": "dense", "at": 2030.0, "by": "the server", "ok": True,
                                                                    "error": None}
    with db.tx(two.con):
        two.con.execute("INSERT INTO switches(started_at, ended_at, from_preset, to_preset, by, phases, ok, error, warm) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (3000.0, 3040.0, "dense", "speed", f"token:{me}", "[]", 0, "x", None))
    two.reload()
    assert status_of(two, t)["engine"]["last_switch"] == {"to": "speed", "at": 3040.0, "by": "you", "ok": False,
                                                                    "error": "x"}
    assert status_of(two, other)["engine"]["last_switch"]["by"] == "another app"


def test_the_fake_controller_tells_the_gateway_where_its_switch_is(stack):
    from outcrop.console.control import FakeController
    told = []
    ctl = FakeController(stack.fake.url, gateway=lambda m, p, b=None: told.append((p, b)) or {})
    ctl.time_scale = 0.01
    ctl.switch("speed", cancel_inflight=False, by="admin", source="test", on=lambda ev: None)
    phases = [b["phase"] for p, b in told if p == "/switch" and not b.get("done")]
    assert phases[0] == "hold" and phases[-1] == "ready" and "experts" in phases
    first = next(b for p, b in told if p == "/switch")
    assert (first["to"], first["from"], first["by"], first["estimate_s"]) == ("speed", "quality", "admin", 66.0)
    assert told[-1] == ("/switch", {"done": True})
    assert httpx.get(stack.fake.url + "/health").json()["model"] == SERVER


def test_health_names_the_server_whatever_runs(two):
    """Apps pin /health's model (Fieldbook's setup does): it stays the server's own name across a switch, and a request
    for it is never refused; the running model's ID is beside it."""
    t = two.token()
    for preset, model in (("speed", SERVER), ("dense", DENSE), ("speed", SERVER)):
        run(two, preset, model)
        h = httpx.get(two.url + "/health").json()
        assert (h["model"], h["running_model"]) == (SERVER, model)
        assert post(two, t, h["model"]).status_code == 200
        assert status_of(two, t)["engine"]["model"] == SERVER


ROUTES = [  # (port, path, body for a model)
    ("api", "/v1/chat/completions", lambda m: chat(model=m)),
    ("api", "/v1/chat/completions", lambda m: chat(stream=True, model=m)),
    ("api", "/v1/responses", lambda m: {"model": m, "input": "hi"}),
    ("api", "/v1/messages", lambda m: {"model": m, "max_tokens": 20, "messages": [{"role": "user", "content": "hi"}]}),
    ("api", "/v1/v1/messages", lambda m: {"model": m, "max_tokens": 20, "messages": [{"role": "user", "content": "hi"}]}),
    ("api", "/v1/messages/count_tokens", lambda m: {"model": m, "messages": [{"role": "user", "content": "hi"}]}),
    ("api", "/v1/v1/messages/count_tokens", lambda m: {"model": m, "messages": [{"role": "user", "content": "hi"}]}),
    ("ollama", "/api/chat", lambda m: {"model": m, "messages": [{"role": "user", "content": "hi"}], "stream": False}),
    ("ollama", "/api/generate", lambda m: {"model": m, "prompt": "hi", "stream": False}),
    ("ollama", "/v1/chat/completions", lambda m: chat(model=m)),
    ("ollama", "/v1/messages", lambda m: {"model": m, "max_tokens": 20, "messages": [{"role": "user", "content": "hi"}]}),
    ("ollama", "/v1/responses", lambda m: {"model": m, "input": "hi"}),
]


def test_every_route_refuses_the_other_model_and_lets_the_rest_through(two):
    t = two.token()
    for port, path, body in ROUTES:
        url = two.url if port == "api" else two.ollama_url
        for model in (DENSE, "Qwen3.8-27B:latest"):
            r = httpx.post(url + path, json=body(model), headers=auth(t), timeout=30)
            assert r.status_code == 409, (port, path, model, r.text[:200])
        for model in (SERVER, f"{SERVER}:latest", f"{SERVER}:balanced", "gpt-4"):
            r = httpx.post(url + path, json=body(model), headers=auth(t), timeout=30)
            # passed on: the fake engine does not serve /v1/v1/… itself (Strata does), and says so
            assert r.status_code == (404 if path.startswith("/v1/v1/") else 200), (port, path, model, r.text[:200])


def test_what_runs_unknown_lets_everything_through(two, monkeypatch):
    t = two.token()
    # the preset may have changed and the engine's list does not say: not refused on a guess
    async def nothing():
        return None
    monkeypatch.setattr(two.gw, "_learn_preset", nothing)
    two.gw._preset_stale = True
    assert post(two, t, DENSE).status_code == 200
    time.sleep(1.5)                                     # the probe tried, and failed: still not known
    assert two.gw._preset_stale is True
    assert post(two, t, DENSE).status_code == 200
    monkeypatch.undo()
    until(lambda: not two.gw._preset_stale)             # the probe learns it again
    assert post(two, t, DENSE).status_code == 409
    # the engine not loaded (it lets the request decide once the hold gives up): not refused either
    httpx.post(two.fake.url + "/_fake/config", json={"loaded": False})
    until(lambda: not two.gw.hold.loaded)
    assert post(two, t, DENSE).status_code != 409


def test_the_probe_learns_a_preset_changed_under_a_hold(two):
    hid = two.control("POST", "/hold", {"reason": "switching to dense", "max_s": 30})["hold_id"]
    httpx.post(two.fake.url + "/_fake/config", json={"preset": "dense", "model": DENSE})
    two.control("POST", "/release", {"hold_id": hid})
    until(lambda: two.gw.preset == "dense" and not two.gw._preset_stale, timeout=10)


def test_a_request_without_a_token_is_told_nothing_of_the_presets(two):
    two.set("auth.mode", {"mode": "open", "until": time.time() + 120, "at": time.time()})
    m = httpx.get(two.url + "/v1/models").json()
    assert set(m) == {"object", "data"} and [d["id"] for d in m["data"]] == [SERVER, f"{SERVER}:speed"]
    assert all("outcrop" not in d for d in m["data"])
    r = httpx.post(two.url + "/v1/chat/completions", json=chat(model=DENSE), timeout=30)
    assert r.status_code == 409 and "outcrop" not in r.json()
    assert r.json()["error"]["message"] == f"{DENSE} is not running on this server"
    t = two.token()
    m = httpx.get(two.url + "/v1/models", headers=auth(t)).json()      # a token still sees them
    assert "available" in m["outcrop"]


def test_the_ollama_tags_name_the_server_first_whatever_runs(two):
    t = two.token()
    run(two, "dense", DENSE)
    names = [m["name"] for m in httpx.get(two.ollama_url + "/api/tags", headers=auth(t)).json()["models"]]
    assert names[0] == f"{SERVER}:latest" and f"{DENSE}:latest" in names
    ps = [m["name"] for m in httpx.get(two.ollama_url + "/api/ps", headers=auth(t)).json()["models"]]
    assert ps[0] == f"{SERVER}:latest"
    run(two, "speed", SERVER)
    got = {n: post(two, t, n, "/api/chat", url=two.ollama_url).status_code for n in names}
    assert got[f"{SERVER}:latest"] == 200 and got[f"{DENSE}:latest"] == 409
    names = [m["name"] for m in httpx.get(two.ollama_url + "/api/tags", headers=auth(t)).json()["models"]]
    assert names == [f"{SERVER}:latest", f"{SERVER}:speed"]
