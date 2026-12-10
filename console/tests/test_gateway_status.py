"""GET /v1/outcrop/status (gateway/status.py): what the server is doing, asked by any valid token.  The fake engine plays
several slots, a prompt read in chunks and the conversation cache; the gateway and the Ollama bridge are the real ones."""
import collections
import json
import socket
import statistics
import threading
import time
import types

import httpx
import pytest
from conftest import UPSTREAM_KEY, Stack, chat

from outcrop.common import config, tokens
from outcrop.gateway import bodies, status

PATH = "/v1/outcrop/status"
FIELDS = {"server", "engine", "speed", "conversations", "queue", "presets", "you", "web"}


def auth(t):
    return {"Authorization": f"Bearer {t}"}


def ask(stack, t, url=None, **headers) -> dict:
    r = httpx.get((url or stack.url) + PATH, headers={**auth(t), **headers}, timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


def until(stack, t, ok, timeout=10.0, url=None) -> dict:
    """The status, asked until ok(it) holds: the engine's figures in it are at most a second old.  Four times a second,
    within the endpoint's own limit."""
    end = time.time() + timeout
    while True:
        st = ask(stack, t, url)
        if ok(st):
            return st
        assert time.time() < end, json.dumps(st, indent=1)
        time.sleep(0.25)


def background(stack, t, body=None, url=None, path="/v1/chat/completions", **headers) -> threading.Thread:
    """A streamed request in a thread (the gateway sees its tokens); th.out gets its status, request id and body."""
    out: dict = {}

    def run():
        with httpx.stream("POST", (url or stack.url) + path, json=body or chat(stream=True), timeout=60,
                          headers={**auth(t), **headers}) as r:
            out["status"], out["rid"] = r.status_code, r.headers.get("x-request-id")
            out["body"] = b"".join(r.iter_raw())
    th = threading.Thread(target=run, daemon=True)
    th.out = out
    th.start()
    return th


def mine(st) -> list[dict]:
    return st["you"]["requests"]


# ------------------------------------------------------------------------------------------------------ the answer

def test_the_answer_has_every_field(stack):
    t = stack.token("laptop")
    st = ask(stack, t)
    assert set(st) == FIELDS
    assert st["server"] == {"version": config.VERSION, "features": ["status", "self-revoke", "pairing", "ca", "switch"]}
    e = st["engine"]
    assert set(e) == {"state", "reason", "since", "preset", "model", "running_model", "context", "images", "kind",
                      "switch", "last_switch"}
    assert e["switch"] is None and e["last_switch"] is None
    assert (e["state"], e["reason"], e["preset"], e["context"], e["images"], e["kind"]) == ("ready", "", "quality", 262144,
                                                                                            True, "strata")
    assert e["model"] == "qwen3.8-flash-next" and stack.gw.started_at - 1 <= e["since"] <= time.time()
    assert st["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    # the recorded engine: 16 cache slots, 236 GiB of RAM
    # the recorded engine: 16 cache slots, 236 GiB of RAM; quality's pack (iq3_s): 450 MiB + 20 KiB a token
    assert st["conversations"] == {"at_once": 1, "kept_ready": 17,
                                   "cache": {"slots": 16, "parked": 3, "budget_mib": 49152,
                                             "per_conversation": {"base_mib": 450, "kib_per_token": 20},
                                             "outside_budget": 1},
                                   "recent": {"yours": 0, "others": 0, "window_s": 300}}
    assert st["queue"] == {"running": 0, "waiting": 0}
    assert [p["name"] for p in st["presets"]] == ["speed", "balanced", "quality", "speed-1m", "balanced-1m", "quality-1m",
                                                  "qwen4"]
    q = st["presets"][2]
    assert q.pop("summary").startswith("IQ3_S pack")
    assert q == {"name": "quality", "model": "qwen3.8-flash-next:quality", "model_id": "qwen3.8-flash-next",
                 "label": "Flash-Next", "context": 262144, "running": True, "default": False, "at_once": 1,
                 "can_run": True, "kept_ready": 17,  # the running preset: the engine's own RAM (the fake reports a big machine)
                 "speed": {"reads_tok_s": None, "writes_tok_s": None}}
    tok = tokens.find(stack.con, "laptop")
    assert st["you"] == {"token": {"id": tok["id"], "name": "laptop", "scopes": ["inference"], "expires_at": None,
                                   "networks": [], "rpm": None, "concurrency": None}, "requests": [],
                         "may_switch": "scope", "switch_request": None}
    assert st["web"] == {"enabled": False}
    assert t not in json.dumps(st)                               # never the token itself


def test_the_token_part_says_its_own_limits(stack):
    t = stack.token("lim", scopes=["inference", "web"], cidrs=["127.0.0.0/8"], rpm=30, concurrency=2,
                    expires_at=time.time() + 3600)
    you = ask(stack, t)["you"]["token"]
    assert you["scopes"] == ["inference", "web"] and you["networks"] == ["127.0.0.0/8"]
    assert (you["rpm"], you["concurrency"]) == (30, 2) and you["expires_at"] > time.time()
    assert ask(stack, t)["web"] == {"enabled": True}
    stack.set("chat.settings", {"web_allowed": False})                   # the master switch
    assert ask(stack, t)["web"] == {"enabled": False}


def test_health_says_the_endpoint_exists_and_agrees_on_the_state(stack):
    t = stack.token()
    for url in (stack.url, stack.ollama_url):
        h = httpx.get(url + "/health").json()
        assert h["features"] == ["status", "self-revoke", "pairing", "ca", "switch"] and h["status"] == "ok" and h["loaded"] is True
        assert set(h) == {"status", "service", "model", "running_model", "max_context", "images", "image_generation", "loaded", "api_key",
                          "auth", "open_until", "gateway", "features", "pairing", "https"}
        assert ask(stack, t, url)["engine"]["state"] == "ready"


# ------------------------------------------------------------------------------------------------- who may ask

def test_any_valid_token_whatever_its_scopes_on_both_listeners(stack):
    for name, scopes in (("inf", ["inference"]), ("tel", ["telemetry"]), ("web", ["web"]), ("adm", ["admin"])):
        t = stack.token(name, scopes=scopes)
        for url in (stack.url, stack.ollama_url):
            assert ask(stack, t, url)["you"]["token"]["scopes"] == scopes
    assert httpx.post(stack.url + PATH, headers=auth(t)).status_code == 405


def test_never_without_a_usable_token(stack):
    r = httpx.get(stack.url + PATH)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    assert r.json()["error"]["code"] == "invalid_api_key"
    stack.set("auth.mode", {"mode": "open", "until": time.time() + 60, "at": time.time()})
    assert httpx.get(stack.url + "/v1/models").status_code == 200              # open mode is on
    for url in (stack.url, stack.ollama_url):
        assert httpx.get(url + PATH).status_code == 401
        assert httpx.get(url + PATH, headers=auth("sk-anything-at-all")).status_code == 401
    stack.set("auth.mode", {"mode": "enforced"})
    stack.set("ollama.tokenless", {"enabled": True, "addresses": ["127.0.0.1"]})
    assert httpx.get(stack.ollama_url + "/api/tags").status_code == 200        # the token-less option is on
    assert httpx.get(stack.ollama_url + PATH).status_code == 401


def test_expired_revoked_and_unknown_tokens_are_refused(stack):
    expiring = stack.token("exp", expires_at=time.time() + 1.0)
    revoked = stack.token("rev")
    tokens.revoke(stack.con, "rev", by="test")
    stack.reload()
    time.sleep(1.1)
    for t, why in ((expiring, "expired"), (revoked, "revoked"), ("lls_AAAAAAAA_" + "b" * 32, "unknown")):
        r = httpx.get(stack.url + PATH, headers=auth(t))
        assert r.status_code == 401 and why in r.json()["error"]["message"], (why, r.text)


def test_a_key_that_is_no_token_beside_a_valid_one_is_a_401(stack):
    """The status names the token a request was taken as: with a guessed key beside one's own token, a hit would show
    as the guessed token, a miss as one's own.  Any key that is no token makes it a 401, whichever comes
    first; two valid keys are taken as the first, as on every route."""
    mine, other = stack.token("mine"), stack.token("other")
    guess = "lls_AAAAAAAA_" + "b" * 32
    for pair in ((guess, mine), (mine, guess)):
        r = httpx.get(stack.url + PATH, headers={"Authorization": f"Bearer {pair[0]}", "x-api-key": pair[1]})
        assert r.status_code == 401 and r.json()["error"]["message"] == "unknown API key"
    assert ask(stack, mine, **{"x-api-key": other})["you"]["token"]["name"] == "mine"


def test_a_token_is_asked_about_only_where_it_may_be_used(stack):
    only_ollama = stack.token("ol", listeners=["ollama"])
    r = httpx.get(stack.url + PATH, headers=auth(only_ollama))
    assert r.status_code == 403 and "port" in r.json()["error"]["message"]
    assert ask(stack, only_ollama, stack.ollama_url)["you"]["token"]["name"] == "ol"
    far = stack.token("far", cidrs=["10.0.0.0/8"])
    r = httpx.get(stack.url + PATH, headers=auth(far))
    assert r.status_code == 403 and "127.0.0.1" in r.json()["error"]["message"]


# -------------------------------------------------------------------------------------- answered by the gateway itself

def test_answered_during_a_hold_with_no_record_and_no_event(stack):
    t = stack.token()
    before = dict(stack.gw.counts)
    hold = stack.control("POST", "/hold", {"reason": "switching to speed", "max_s": 30})
    t0 = time.time()
    r = httpx.get(stack.url + PATH, headers=auth(t), timeout=10)
    assert r.status_code == 200 and time.time() - t0 < 1.0                       # not held
    e = r.json()["engine"]
    assert (e["state"], e["reason"]) == ("switching", "switching to speed") and time.time() - e["since"] < 5
    h = httpx.get(stack.url + "/health").json()
    assert (h["status"], h["loaded"]) == ("switching", False)
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    assert until(stack, t, lambda s: s["engine"]["state"] == "ready")["engine"]["reason"] == ""
    stack.flush()
    assert stack.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0
    assert not [ev for ev in stack.gw.hub.recent if ev.get("rid") == r.headers["x-request-id"] or ev.get("path") == PATH]
    assert stack.gw.counts == before and not stack.gw.inflight


def test_it_counts_against_no_limit_of_the_token(stack):
    t = stack.token("rl", rpm=2)
    for _ in range(5):
        ask(stack, t)
    assert [httpx.get(stack.url + "/v1/models", headers=auth(t)).status_code for _ in range(3)] == [200, 200, 429]
    one = stack.token("one", concurrency=1)
    tok_id = tokens.find(stack.con, "one")["id"]
    stack.fake.set(decode_tps=20, answer_tokens=60)
    th = background(stack, one)
    st = until(stack, one, lambda s: [r["phase"] for r in mine(s)] == ["answering"])
    assert st["you"]["token"]["concurrency"] == 1
    for _ in range(3):
        ask(stack, one)
    # its one slot is still the running request's: none was given back for the questions
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(), headers=auth(one)).status_code == 429
    stack.fake.set(decode_tps=400)
    th.join(20)
    assert th.out["status"] == 200
    for _ in range(50):
        if not stack.gw.limits.active.get(tok_id):
            break
        time.sleep(0.05)
    assert stack.gw.limits.active.get(tok_id, 0) == 0
    assert httpx.post(stack.url + "/v1/chat/completions", json=chat(), headers=auth(one)).status_code == 200


def test_it_has_a_limit_of_its_own_per_token(stack):
    t, other = stack.token("eager", rpm=3), stack.token("calm")
    codes, refused = [], None
    for _ in range(30):                                     # as fast as it can: ten at once, then five a second
        r = httpx.get(stack.url + PATH, headers=auth(t))
        codes.append(r.status_code)
        if r.status_code == 429:
            refused = r
    assert codes[:10] == [200] * 10 and 429 in codes and set(codes) == {200, 429}
    assert refused.headers["retry-after"] == "1" and "status" in refused.json()["error"]["message"]
    assert ask(stack, other)["you"]["token"]["name"] == "calm"                  # per token
    time.sleep(1.1)
    assert ask(stack, t)["you"]["token"]["name"] == "eager"                     # it fills again
    # neither the answered nor the refused questions touched the token's own rate
    assert [httpx.get(stack.url + "/v1/models", headers=auth(t)).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_retry_after_is_a_whole_second_at_least(stack, monkeypatch):
    """The status's bucket can be a hair short of one ask: Retry-After is then 1, never 0 (a client told 0 asks again at
    once and is refused again; a 0 made the test above flaky)."""
    t = stack.token("eager")
    monkeypatch.setattr(stack.gw.limits, "check_status", lambda tok, now: ("asks too often", 0.0004))
    r = httpx.get(stack.url + PATH, headers=auth(t))
    assert r.status_code == 429 and r.headers["retry-after"] == "1"


def test_asking_counts_as_a_use_noted_once_a_minute(stack):
    """A token that only asks for the status still shows as in use (no row in the request log, though)."""
    t = stack.token("poller")
    tok_id = tokens.find(stack.con, "poller")["id"]
    ask(stack, t, **{"User-Agent": "claude-cli/2.1.0 (external, cli)"})
    stack.flush()
    first = tokens.find(stack.con, "poller")
    assert first["last_used_at"] and time.time() - first["last_used_at"] < 5
    assert (first["last_ip"], first["last_app"]) == ("127.0.0.1", "Claude Code")
    ask(stack, t)                                                   # within the minute: not noted again
    stack.flush()
    assert tokens.find(stack.con, "poller")["last_used_at"] == first["last_used_at"]
    stack.gw._status_used[(tok_id, "127.0.0.1")] -= 61              # a minute later
    ask(stack, t)
    stack.flush()
    again = tokens.find(stack.con, "poller")
    assert again["last_used_at"] > first["last_used_at"] and again["last_app"] == "httpx"
    assert stack.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0


def test_asking_from_another_address_is_noted_at_once(tmp_path):
    """A copy of the token asking from somewhere else, within the minute after the owner asked, still shows in the
    token's last use (it used to leave no trace at all)."""
    s = Stack(tmp_path, proxied=True)
    try:
        t = s.token("laptop")
        url = f"http://127.0.0.1:{s.proxied_port}"
        ask(s, t, url, **{"X-Forwarded-For": "192.0.2.10", "User-Agent": "claude-cli/2.1.0 (external, cli)"})
        s.flush()
        assert tokens.find(s.con, "laptop")["last_ip"] == "192.0.2.10"
        for _ in range(3):
            ask(s, t, url, **{"X-Forwarded-For": "198.51.100.7", "User-Agent": "curl/8.5.0"})
        s.flush()
        row = tokens.find(s.con, "laptop")
        assert (row["last_ip"], row["last_app"]) == ("198.51.100.7", "curl")
        assert s.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0
    finally:
        s.stop()


def test_the_engine_is_read_at_most_once_a_second_whatever_the_callers(stack):
    ts = [stack.token(f"caller-{i}") for i in range(8)]
    assert ask(stack, ts[0])["conversations"]["cache"]["slots"] == 16       # read with the gateway's own key
    hits = stack.fake.state.hits
    m0, t0 = hits["/metrics"], hits["/v1/telemetry"]
    start = time.time()

    def burst(t):
        for _ in range(8):                                                  # within the status's own limit
            ask(stack, t)
    threads = [threading.Thread(target=burst, args=(t,)) for t in ts]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    took = time.time() - start
    assert hits["/metrics"] - m0 <= int(took) + 1 and hits["/v1/telemetry"] - t0 <= int(took) + 1, (took, hits)


@pytest.mark.parametrize("engine", ["slow", "hung"])
def test_callers_share_one_reading_and_wait_two_seconds_at_most(stack, engine):
    """The engine takes 3 s to answer /metrics (busy), or does not answer at all, while /health still does: the callers
    share the one reading under way, and none waits much more than its limit (2 s) for it, however many ask (the k-th
    caller waited k readings).  Every one of them gets that reading, empty: none gets the last
    reading's figures in its place (the first caller got figures eight seconds old,
    from before the engine had changed)."""
    ts = [stack.token(f"c{i}") for i in range(6)]
    assert ask(stack, ts[0])["conversations"]["cache"]["slots"] == 16
    stack.fake.set(cache_slots=8)                           # the engine changes after that reading
    real, release = stack.fake.state.metrics, threading.Event()

    def slow():
        if engine == "slow":
            time.sleep(3.0)
        else:
            release.wait(30)
        return real()
    stack.fake.state.metrics = slow
    time.sleep(1.1)                                         # the last reading is more than a second old
    hits = stack.fake.state.hits["/metrics"]
    took: dict = {}

    def one(i, t):
        t0 = time.time()
        st = ask(stack, t)
        took[i] = (time.time() - t0, st)
    threads = [threading.Thread(target=one, args=(i, t)) for i, t in enumerate(ts)]
    for th in threads:
        th.start()
        time.sleep(0.05)
    for th in threads:
        th.join(30)
    release.set()
    stack.fake.state.metrics = real
    assert len(took) == 6 and max(s for s, _ in took.values()) < 2.6, took
    assert stack.fake.state.hits["/metrics"] - hits == 1                      # one reading for all of them
    # it did not come in time: each got it empty, none the last one's 16 slots
    assert {st["conversations"]["cache"]["slots"] for _, st in took.values()} == {None}
    time.sleep(1.1)
    assert ask(stack, ts[1])["conversations"]["cache"]["slots"] == 8           # and the next reading is a good one


def test_one_caller_asking_through_a_slow_engine(stack):
    t = stack.token("poller")
    real = stack.fake.state.metrics

    def slow():
        time.sleep(3.0)
        return real()
    stack.fake.state.metrics = slow
    time.sleep(1.1)
    took = []
    for _ in range(4):
        t0 = time.time()
        ask(stack, t)
        took.append(time.time() - t0)
        time.sleep(1.0)
    stack.fake.state.metrics = real
    assert max(took) < 2.6, took


def test_the_answer_comes_when_the_engine_cannot_be_reached(stack):
    t = stack.token()
    up = ask(stack, t)["engine"]
    stopped = time.time()
    stack.fake.stop()
    st = until(stack, t, lambda s: s["engine"]["state"] == "unavailable")
    assert set(st) == FIELDS and st["engine"]["reason"] == "the model server is not running"
    e = st["engine"]                                    # what was last known of the model, and since when it is down
    assert (e["model"], e["context"], e["images"]) == (up["model"], up["context"], up["images"]) and e["since"] >= stopped
    assert st["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    c = st["conversations"]
    assert c["at_once"] is None and c["kept_ready"] is None and c["cache"] == {"slots": None, "parked": None,
                                                                               "budget_mib": None,
                                                                               "per_conversation": None, "outside_budget": None}
    assert st["queue"] == {"running": None, "waiting": None}
    assert st["presets"] and not any(p["running"] for p in st["presets"])
    assert httpx.get(stack.url + "/health").json()["status"] == "unavailable"
    stack.fake.httpd = None
    stack.fake.stop = lambda: None


@pytest.mark.parametrize("answer, part, value", [("metrics", "conversation_cache", ["not", "a", "dict"]),
                                                 ("metrics", "engine", [4]), ("metrics", "hardware", "64 GB"),
                                                 ("metrics", "live", 3), ("telemetry", "work", ["busy"])])
def test_a_malformed_engine_answer_gives_nulls_not_errors(stack, answer, part, value):
    """A part of the engine's answers of another type than the engine sends (a list where it sends an object) is left
    out, as if the engine had not sent it: every caller gets its answer, and the engine is still read at most once a
    second (it raised, and the engine was read again at every call)."""
    t = stack.token()
    real = getattr(stack.fake.state, answer)

    def odd():
        a = real()
        a[part] = value
        return a
    setattr(stack.fake.state, answer, odd)
    time.sleep(1.1)                                         # the last reading is more than a second old
    hits = stack.fake.state.hits["/metrics"]
    try:
        answers = [httpx.get(stack.url + PATH, headers=auth(t)) for _ in range(5)]
    finally:
        setattr(stack.fake.state, answer, real)
    assert [r.status_code for r in answers] == [200] * 5 and stack.fake.state.hits["/metrics"] - hits == 1
    st = answers[0].json()
    if part == "conversation_cache":                # null, not the 1 of an engine without a cache
        assert st["conversations"]["cache"] == {"slots": None, "parked": None, "budget_mib": None,
                                                "per_conversation": None, "outside_budget": None}
        assert st["conversations"]["kept_ready"] is None
    if part == "work":                              # Strata says how many at once only there
        assert st["queue"] == {"running": None, "waiting": None} and st["conversations"]["at_once"] is None


def test_at_once_is_null_while_strata_does_not_say_it(stack):
    """A four-slot Strata whose /v1/telemetry does not answer as an object: at_once is null, not 1."""
    t = stack.token()
    stack.fake.set(slots=4)
    until(stack, t, lambda s: s["conversations"]["at_once"] == 4)
    real = stack.fake.state.telemetry
    stack.fake.state.telemetry = lambda: ["not", "an", "object"]
    try:
        time.sleep(1.1)
        c = ask(stack, t)["conversations"]
    finally:
        stack.fake.state.telemetry = real
    assert c["at_once"] is None and c["kept_ready"] == 17


def test_an_engine_reading_that_cannot_be_read_is_an_empty_one(stack, monkeypatch):
    """Whatever else goes wrong in reading the engine's answers gives an empty reading, kept for a second like any other."""
    t = stack.token()
    time.sleep(1.1)

    def broken(met, tel):
        raise ValueError("an answer of a shape nobody foresaw")
    monkeypatch.setattr(status, "shaped", broken)
    hits = stack.fake.state.hits["/metrics"]
    answers = [httpx.get(stack.url + PATH, headers=auth(t)) for _ in range(3)]
    assert [r.status_code for r in answers] == [200] * 3 and stack.fake.state.hits["/metrics"] - hits == 1
    c = answers[0].json()["conversations"]
    assert (c["at_once"], c["kept_ready"], answers[0].json()["engine"]["state"]) == (None, None, "ready")


def test_an_engine_answer_nested_too_deep_to_parse_is_an_empty_reading(stack, monkeypatch):
    """An answer nested too deep raises RecursionError when it is parsed, not a ValueError: every caller got a 500, and
    every call read the engine again.  Now it is an empty reading, kept for a second."""
    from fakestrata import server as fakeserver
    t = stack.token()
    deep = object()

    class Json:                                     # the fake engine's json module, which sends one answer as raw text
        def __getattr__(self, name):
            return getattr(json, name)

        def dumps(self, obj, *a, **kw):
            return '{"engine": ' + "[" * 100_000 + "]" * 100_000 + "}" if obj is deep else json.dumps(obj, *a, **kw)
    monkeypatch.setattr(fakeserver, "json", Json())
    real = stack.fake.state.metrics
    stack.fake.state.metrics = lambda: deep
    try:
        time.sleep(1.1)
        hits = stack.fake.state.hits["/metrics"]
        answers = [httpx.get(stack.url + PATH, headers=auth(t), timeout=10) for _ in range(4)]
        reads = stack.fake.state.hits["/metrics"] - hits
    finally:
        stack.fake.state.metrics = real
    assert [r.status_code for r in answers] == [200] * 4 and reads == 1
    assert answers[0].json()["conversations"]["cache"] == {"slots": None, "parked": None, "budget_mib": None,
                                                           "per_conversation": None, "outside_budget": None}


# ------------------------------------------------------------------------------------------- where a request is

UNKNOWN = {"ahead": None, "prompt_tokens": None, "prompt_read": None, "reading_for_s": None}


def unknowns(r) -> dict:
    return {k: r[k] for k in UNKNOWN}


def numbers(obj) -> set:
    """Every whole number in an answer."""
    if isinstance(obj, dict):
        return set().union(*map(numbers, obj.values())) if obj else set()
    if isinstance(obj, list):
        return set().union(*map(numbers, obj)) if obj else set()
    return {obj} if isinstance(obj, int) and not isinstance(obj, bool) else set()


def engine_live(stack) -> dict:
    return httpx.get(stack.fake.url + "/metrics", headers=auth(UPSTREAM_KEY)).json()["live"]


def test_held_while_the_gateway_holds_it(stack):
    t = stack.token()
    hold = stack.control("POST", "/hold", {"reason": "switching to speed", "max_s": 30})
    th = background(stack, t)
    st = until(stack, t, lambda s: [r["phase"] for r in mine(s)] == ["held"] and mine(s)[0]["held_ms"] >= 300)
    r = mine(st)[0]
    assert unknowns(r) == UNKNOWN and r["written"] == 0 and r["rid"].startswith("req_")
    assert st["queue"] == {"running": 0, "waiting": 0} and st["engine"]["state"] == "switching"
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    th.join(20)
    assert th.out["status"] == 200


def size_of(messages) -> int:
    """The prompt's size as the fake engine counts it (fakestrata/server.py H._prompt_tokens)."""
    return max(1, len(json.dumps(messages)) // 4)


def straight_to_the_engine(stack, content: str) -> threading.Thread:
    """A request posted to the engine directly, with its internal key, as Strata's own page through the console does."""
    th = threading.Thread(daemon=True, target=lambda: httpx.post(
        stack.fake.url + "/v1/chat/completions", headers=auth(UPSTREAM_KEY), timeout=60,
        json=chat(messages=[{"role": "user", "content": content}])))
    th.start()
    return th


def test_one_request_pairs_and_shows_what_the_engine_has_read(stack):
    """Alone at the engine, it pairs with the engine's request once the pairing window has closed: the prompt's size at
    once, what has been read only once a chunk is done, and for how long."""
    t = stack.token()
    stack.fake.set(prefill_tps=2000, prefill_cap=1000, first_delay_s=3.0)          # the first chunk done after 3.5 s
    msgs = [{"role": "user", "content": "x" * 24000}]                                  # ~6,000 tokens
    th = background(stack, t, chat(stream=True, messages=msgs))
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "reading")
    r = mine(st)[0]
    assert (r["ahead"], r["prompt_tokens"], r["prompt_read"]) == (0, size_of(msgs), None)
    assert 1.0 <= r["reading_for_s"] < 3.5 and st["queue"] == {"running": 1, "waiting": 0}
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["prompt_read"] is not None)
    r = mine(st)[0]
    assert r["phase"] == "reading" and r["prompt_read"] % 1000 == 0 and 1000 <= r["prompt_read"] < r["prompt_tokens"]
    assert r["reading_for_s"] >= 3.0
    stack.fake.set(prefill_tps=200000)
    th.join(20)
    assert th.out["status"] == 200


@pytest.mark.parametrize("kind", ["openai-stream", "openai-whole", "anthropic-stream", "responses-stream", "ollama-chat"])
def test_a_request_alone_pairs_whatever_its_api(stack, kind):
    """Whichever API it came by, a request alone at the engine pairs within a couple of seconds and shows what has been
    read, from the engine's live view."""
    t = stack.token()
    stack.fake.set(prefill_tps=1000, prefill_cap=1000, decode_tps=50, answer_tokens=30)
    msgs = [{"role": "user", "content": "x" * 24000}]                  # ~6,000 tokens: six seconds' reading
    url, path, body = stack.url, "/v1/chat/completions", chat(stream=True, messages=msgs)
    if kind == "openai-whole":
        body = chat(stream=False, messages=msgs)
    elif kind == "anthropic-stream":
        path, body = "/v1/messages", {"model": "m", "max_tokens": 30, "stream": True, "messages": msgs}
    elif kind == "responses-stream":
        path, body = "/v1/responses", {"model": "m", "stream": True, "input": msgs}
    elif kind == "ollama-chat":
        url, path, body = stack.ollama_url, "/api/chat", {"model": "qwen3.8-flash-next", "messages": msgs, "stream": True}
    t0 = time.time()
    th = background(stack, t, body, url=url, path=path)
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["prompt_tokens"] is not None)
    r = mine(st)[0]
    assert r["phase"] == "reading" and r["prompt_tokens"] > 5000 and time.time() - t0 < 3.5
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["prompt_read"] is not None)
    assert 1000 <= mine(st)[0]["prompt_read"] <= r["prompt_tokens"]
    stack.fake.set(prefill_tps=200000, decode_tps=2000)
    th.join(30)
    assert th.out["status"] == 200


def test_a_request_held_pairs_from_when_it_is_passed_on(stack):
    """Held during a switch, then passed on: its window starts when the gateway passes it on, not when it came."""
    t = stack.token()
    stack.fake.set(prefill_tps=1000, prefill_cap=1000, decode_tps=50, answer_tokens=30)
    hold = stack.control("POST", "/hold", {"reason": "switching", "max_s": 30})
    th = background(stack, t, chat(stream=True, messages=[{"role": "user", "content": "x" * 24000}]))
    until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "held")
    time.sleep(1.5)                                             # longer than a window from when it came
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    t0 = time.time()
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["prompt_tokens"] is not None)
    assert mine(st)[0]["phase"] == "reading" and time.time() - t0 < 3.5
    stack.fake.set(prefill_tps=200000, decode_tps=2000)
    th.join(30)
    assert th.out["status"] == 200


def test_queued_with_its_place_in_the_engines_queue(stack):
    """Passed on more than a second apart, each request pairs with its own: the engine's queue says how many wait before
    it."""
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(decode_tps=20, answer_tokens=200)                    # ten seconds an answer
    first = background(stack, other)
    until(stack, other, lambda s: [r["phase"] for r in mine(s)] == ["answering"])
    time.sleep(1.2)
    second = background(stack, other)
    time.sleep(1.2)
    third = background(stack, me)
    st = until(stack, me, lambda s: mine(s) and mine(s)[0]["phase"] == "queued")
    r = mine(st)[0]
    assert (r["ahead"], r["prompt_tokens"], r["prompt_read"], r["reading_for_s"]) == (1, size_of(chat()["messages"]),
                                                                                      None, None)
    assert st["queue"] == {"running": 1, "waiting": 2}
    theirs = until(stack, other, lambda s: [x["phase"] for x in mine(s)] == ["answering", "queued"])
    assert [x["ahead"] for x in mine(theirs)] == [0, 0]
    stack.fake.set(decode_tps=2000)
    for th in (first, second, third):
        th.join(20)
        assert th.out["status"] == 200


def test_two_passed_on_close_together_do_not_pair(stack):
    """Each lies in the other's window: neither is given the engine's figures."""
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(decode_tps=20, answer_tokens=200)
    busy = background(stack, other)                         # the engine is busy: the next two wait their turn
    until(stack, other, lambda s: [r["phase"] for r in mine(s)] == ["answering"])
    time.sleep(1.2)
    mine_ = background(stack, me)
    theirs = background(stack, other)                       # a moment later
    until(stack, me, lambda s: len(mine(s)) == 1 and s["queue"] == {"running": 1, "waiting": 2})
    time.sleep(2.2)                                         # both windows have closed in the engine's next reading
    r = mine(ask(stack, me))[0]
    assert r["phase"] == "waiting" and unknowns(r) == UNKNOWN
    assert [(x["phase"], x["ahead"]) for x in mine(ask(stack, other))] == [("answering", 0), ("waiting", None)]
    stack.fake.set(decode_tps=2000)
    for th in (busy, mine_, theirs):
        th.join(20)
        assert th.out["status"] == 200


def test_a_request_posted_straight_to_the_engine_soon_after_makes_it_ambiguous(stack):
    """Strata's own page posts to the engine within the window of a request through the gateway: either of the two
    could be that request's, so neither is shown with the engine's figures."""
    t = stack.token()
    stack.fake.set(decode_tps=20, answer_tokens=200)
    first = straight_to_the_engine(stack, "busy")              # the engine is busy: the next two wait their turn
    for _ in range(100):
        if engine_live(stack)["state"] != "idle":
            break
        time.sleep(0.05)
    time.sleep(1.2)
    th = background(stack, t)
    time.sleep(0.2)
    second = straight_to_the_engine(stack, "z" * 8000)          # ~2,000 tokens, in the request's window
    until(stack, t, lambda s: len(mine(s)) == 1 and s["queue"] == {"running": 1, "waiting": 2})
    time.sleep(2.2)
    st = ask(stack, t)
    r = mine(st)[0]
    assert r["phase"] == "waiting" and unknowns(r) == UNKNOWN
    assert size_of([{"role": "user", "content": "z" * 8000}]) not in numbers(st)
    stack.fake.set(decode_tps=2000)
    for x in (first, th, second):
        x.join(30)


def test_a_pairing_that_becomes_doubtful_is_dropped(stack):
    """Paired, then the engine queues a request no request through the gateway explains (it could be this one's, late):
    the pairing goes."""
    t = stack.token()
    stack.fake.set(decode_tps=20, answer_tokens=200)
    first = straight_to_the_engine(stack, "busy")
    for _ in range(100):
        if engine_live(stack)["state"] != "idle":
            break
        time.sleep(0.05)
    time.sleep(1.2)
    th = background(stack, t)
    until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "queued")
    later = straight_to_the_engine(stack, "w" * 4000)
    st = until(stack, t, lambda s: s["queue"] == {"running": 1, "waiting": 2})
    r = mine(st)[0]
    assert r["phase"] == "waiting" and unknowns(r) == UNKNOWN
    stack.fake.set(decode_tps=2000)
    for x in (first, th, later):
        x.join(30)


def test_work_that_did_not_come_through_the_gateway_is_never_put_on_a_request(stack):
    """Strata's own page, through the console, posts to the engine directly, before the request through the gateway:
    that one is queued behind it with its own figures, and none of the other's."""
    t = stack.token()
    stack.fake.set(prefill_tps=2000, first_delay_s=1.0, decode_tps=20, answer_tokens=120)
    outside = straight_to_the_engine(stack, "y" * 20000)
    for _ in range(100):
        live = engine_live(stack)
        if live["state"] == "reading":
            break
        time.sleep(0.05)
    assert live["state"] == "reading" and live["prompt_tokens"] > 5000
    th = background(stack, t)
    st = until(stack, t, lambda s: len(mine(s)) == 1 and s["queue"] == {"running": 1, "waiting": 1}
               and mine(s)[0]["phase"] == "queued")
    r = mine(st)[0]
    assert (r["ahead"], r["prompt_tokens"]) == (0, size_of(chat()["messages"]))
    assert live["prompt_tokens"] not in numbers(st)
    stack.fake.set(prefill_tps=200000, decode_tps=2000)
    th.join(30)
    outside.join(30)
    assert th.out["status"] == 200


def slow_reader(stack, token: str, body: dict) -> socket.socket:
    """A client that sends its request and then reads nothing (a tiny receive buffer): the gateway keeps the request in
    flight while it cannot pass the answer on, long after the engine has finished with it."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", stack.openai_port))
    b = json.dumps(body).encode()
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nAuthorization: "
              b"Bearer " + token.encode() + b"\r\nContent-Length: " + str(len(b)).encode() + b"\r\n\r\n" + b)
    return s


def watch(stack, t, seconds: float) -> list[dict]:
    """The caller's requests as the status shows them, four times a second for a while."""
    seen, end = [], time.time() + seconds
    while time.time() < end:
        seen += mine(ask(stack, t))
        time.sleep(0.25)
    return seen


@pytest.mark.parametrize("stream", [False, True])
def test_an_answer_that_outlives_its_engine_request_gets_none_of_another(stack, stream):
    """The engine has finished the request, the gateway still passes its long answer on to a client that reads slowly,
    and Strata's own page has a request queued in its window: the request must not be shown as that one (a whole
    answer and a streamed one)."""
    t = stack.token("slow")
    stack.fake.set(answer_tokens=25_000 if stream else 320_000, decode_tps=1e7, prefill_tps=2000, prefill_cap=1000)
    s = slow_reader(stack, t, chat(stream=stream))
    time.sleep(0.3)
    page = [{"role": "user", "content": "z" * 20000}]
    other = straight_to_the_engine(stack, page[0]["content"])
    seen = watch(stack, t, 5.0)
    s.close()
    stack.fake.set(prefill_tps=200000)
    other.join(30)
    assert seen and all(r["prompt_tokens"] != size_of(page) and r["prompt_read"] is None for r in seen), seen
    assert seen[-1]["phase"] == "answering"


def test_a_request_listed_late_is_not_taken_for_a_later_one(stack):
    """A busy engine lists each request 1.8 s after it is passed on: another token's, passed on first, is listed in the
    caller's window while the caller's own is still to come.  The caller gets nothing of it."""
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(queue_delay_s=1.8, prefill_tps=500, decode_tps=20, answer_tokens=60)
    theirs = [{"role": "user", "content": "Q" * 9380}]
    th_other = background(stack, other, chat(stream=True, messages=theirs))
    time.sleep(0.9)
    th_me = background(stack, me)
    seen = watch(stack, me, 5.0)
    stack.fake.set(queue_delay_s=0, prefill_tps=200000, decode_tps=2000)
    th_other.join(60)
    th_me.join(60)
    assert seen and all(r["prompt_tokens"] != size_of(theirs) for r in seen), seen


def test_a_large_body_gets_a_longer_window(stack):
    """A 1 MB body (a full context's worth) gets a window of a second and a quarter.  Its own request, listed 1.1 s after
    it was passed on, still shares the window with one Strata's page sent meanwhile: neither is taken for it."""
    t = stack.token()
    msgs = [{"role": "user", "content": "b" * 1_000_000}]                       # ~250,000 tokens
    stack.fake.set(count_tps=size_of(msgs) / 1.1, prefill_tps=200000, decode_tps=20, answer_tokens=200)
    th = background(stack, t, chat(stream=True, messages=msgs))
    time.sleep(0.3)
    page = [{"role": "user", "content": "p" * 20000}]
    other = straight_to_the_engine(stack, page[0]["content"])
    seen = watch(stack, t, 3.5)
    stack.fake.set(count_tps=0, decode_tps=2000)
    th.join(60)
    other.join(60)
    assert seen and all(r["prompt_tokens"] is None for r in seen), seen


def test_only_generations_are_listed(stack):
    """A count of tokens waits in a hold too, but it is not in the engine's queue (the model list is not held: the
    gateway answers it)."""
    t = stack.token()
    hold = stack.control("POST", "/hold", {"reason": "a moment", "max_s": 30})
    count = background(stack, t, {"model": "m", "messages": [{"role": "user", "content": "hi"}]},
                       path="/v1/messages/count_tokens")
    th = background(stack, t)
    st = until(stack, t, lambda s: len(stack.gw.inflight) == 2 and len(mine(s)) == 1)
    assert [r["phase"] for r in mine(st)] == ["held"] and st["queue"] == {"running": 0, "waiting": 0}
    assert httpx.get(stack.url + "/v1/models", headers=auth(t), timeout=5).status_code == 200
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    for x in (count, th):
        x.join(20)
    assert count.out["status"] == 200 and th.out["status"] == 200


def test_thinking_then_answering_with_the_tokens_written(stack):
    t = stack.token()
    stack.fake.set(decode_tps=20, think_tokens=40, answer_tokens=60)
    th = background(stack, t)
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "thinking" and mine(s)[0]["written"] >= 2)
    r = mine(st)[0]
    assert r["ahead"] == 0 and r["prompt_read"] is None and r["reading_for_s"] is None
    until(stack, t, lambda s: s["queue"] == {"running": 1, "waiting": 0})              # the engine's count, a second late
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "answering")
    assert mine(st)[0]["written"] >= 40
    stack.fake.set(decode_tps=2000)
    th.join(20)


def test_several_at_once_with_the_engines_slots(stack):
    t = stack.token()
    stack.fake.set(slots=4, decode_tps=20, answer_tokens=120)
    assert until(stack, t, lambda s: s["conversations"]["at_once"] == 4)["conversations"]["kept_ready"] == 17
    threads = [background(stack, t) for _ in range(3)]
    until(stack, t, lambda s: [r["phase"] for r in mine(s)] == ["answering"] * 3 and s["queue"] == {"running": 3, "waiting": 0})
    stack.fake.set(decode_tps=2000)
    for th in threads:
        th.join(20)


def test_two_slots_pair_each_request_with_its_own(stack):
    """Two at work at once (the dense preset can): a third request passed on later pairs with its own, behind them."""
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(slots=2, decode_tps=20, answer_tokens=200)
    others = [background(stack, other)]
    time.sleep(1.2)
    others.append(background(stack, other))
    until(stack, other, lambda s: [r["phase"] for r in mine(s)] == ["answering", "answering"])
    time.sleep(1.2)
    th = background(stack, me)
    st = until(stack, me, lambda s: mine(s) and mine(s)[0]["phase"] == "queued")
    r = mine(st)[0]
    assert (r["ahead"], r["prompt_tokens"]) == (0, size_of(chat()["messages"]))
    assert st["queue"] == {"running": 2, "waiting": 1} and st["conversations"]["at_once"] == 2
    stack.fake.set(decode_tps=2000)
    for x in (*others, th):
        x.join(20)
        assert x.out["status"] == 200


def test_two_prompts_read_at_once_show_neither_what_it_has_read(stack):
    """The engine says what has been read only in /metrics live, and of one request: with two at work it cannot be told
    whose, so neither shows it (their size and how long they have been read still show)."""
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(slots=2, prefill_tps=2000, prefill_cap=1000)
    theirs = [{"role": "user", "content": "a" * 64000}]                 # ~16,000 tokens: eight seconds' reading
    ours = [{"role": "user", "content": "b" * 32000}]                   # ~8,000
    first = background(stack, other, chat(stream=True, messages=theirs))
    time.sleep(1.2)
    second = background(stack, me, chat(stream=True, messages=ours))
    st = until(stack, me, lambda s: mine(s) and mine(s)[0]["phase"] == "reading")
    r = mine(st)[0]
    assert (r["prompt_tokens"], r["prompt_read"]) == (size_of(ours), None) and r["reading_for_s"] is not None
    live = engine_live(stack)
    assert live["state"] == "reading" and live["prompt_tokens"] == size_of(theirs) and live["prompt_read"] >= 1000
    assert [(x["phase"], x["prompt_read"]) for x in mine(ask(stack, other))] == [("reading", None)]
    stack.fake.set(prefill_tps=200000)
    for x in (first, second):
        x.join(30)
        assert x.out["status"] == 200


# ------------------------------------------------------------------------------------------ conversations

def test_conversation_is_the_clients_prompt_cache_key_when_it_is_usable(stack):
    t = stack.token()
    hold = stack.control("POST", "/hold", {"reason": "a moment", "max_s": 30})     # all of them in flight at once
    cases = [("session-5af7…", "session-5af7…"), ("k" * 121, None), ("two\nlines", None), (12345, None),
             ("right-to-left\u202ekey", None), ("", None)]
    threads = [background(stack, t, chat(stream=True, prompt_cache_key=key)) for key, _ in cases]
    threads.append(background(stack, t, {"model": "m", "max_tokens": 5, "stream": True, "prompt_cache_key": "anthropic",
                                          "messages": [{"role": "user", "content": "hi"}]}, path="/v1/messages"))
    threads.append(background(stack, t, {"model": "m", "stream": True, "prompt_cache_key": "responses", "input": "hi"},
                              path="/v1/responses"))
    st = until(stack, t, lambda s: len(mine(s)) == len(threads))
    got = collections.Counter(r["conversation"] for r in mine(st))         # they arrive in any order
    assert got == collections.Counter([want for _, want in cases] + [None, "responses"])
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    for th in threads:
        th.join(20)


def test_recent_conversations_yours_and_others(stack):
    me, other = stack.token("me"), stack.token("other")
    for key in ("a", "b", "a", None):
        httpx.post(stack.url + "/v1/chat/completions", json=chat(**({"prompt_cache_key": key} if key else {})),
                   headers=auth(me))
    httpx.post(stack.url + "/v1/messages", headers={**auth(me), "User-Agent": "claude-cli/2.1.0 (external, cli)"},
               json={"model": "m", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]})
    httpx.post(stack.url + "/v1/chat/completions", json=chat(prompt_cache_key="a"), headers=auth(other))
    httpx.get(stack.url + "/v1/models", headers=auth(other))                     # not a generation
    assert ask(stack, me)["conversations"]["recent"] == {"yours": 4, "others": 1, "window_s": 300}
    assert ask(stack, other)["conversations"]["recent"] == {"yours": 1, "others": 4, "window_s": 300}


def test_a_conversation_counts_once_the_engine_answers_it(stack):
    """Not when it is asked: a request the engine refuses never counts, nor one still waiting, and the one answered counts
    from when its answer started (five refused requests counted as five conversations)."""
    me, other = stack.token("me"), stack.token("other")
    for i in range(5):
        stack.fake.set(fail_next=400)
        r = httpx.post(stack.url + "/v1/chat/completions", json=chat(prompt_cache_key=f"bad{i}"), headers=auth(other))
        assert r.status_code == 400
    hold = stack.control("POST", "/hold", {"reason": "a moment", "max_s": 30})
    th = background(stack, other, chat(stream=True, prompt_cache_key="good"))
    until(stack, other, lambda s: [r["phase"] for r in mine(s)] == ["held"])
    assert ask(stack, me)["conversations"]["recent"] == {"yours": 0, "others": 0, "window_s": 300}
    released = time.time()
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    th.join(20)
    assert th.out["status"] == 200
    assert ask(stack, me)["conversations"]["recent"] == {"yours": 0, "others": 1, "window_s": 300}
    assert next(iter(stack.gw.recent.seen.values())) > released                  # noted when its answer started


def test_one_token_cannot_crowd_out_the_others_recent_conversations(stack):
    """A token that sends a new prompt_cache_key with every request keeps its last 32 conversations, and everyone else's
    stay (one token's flood took the others' to none)."""
    victim, flood = stack.token("victim"), stack.token("flood")
    for key in ("v-main", "v-sub"):
        httpx.post(stack.url + "/v1/chat/completions", json=chat(prompt_cache_key=key), headers=auth(victim))
    for i in range(40):
        httpx.post(stack.url + "/v1/chat/completions", json=chat(prompt_cache_key=f"f{i}", max_tokens=1),
                   headers=auth(flood))
    assert ask(stack, victim)["conversations"]["recent"] == {"yours": 2, "others": 32, "window_s": 300}
    assert ask(stack, flood)["conversations"]["recent"] == {"yours": 32, "others": 2, "window_s": 300}


def test_one_ipv6_64_without_a_token_is_one_caller(tmp_path):
    """Without a token the caller is the address, and an IPv6 address's /64 is one: a device answering from forty of its
    own /64's addresses, a new key each time, keeps 32 conversations like anyone else (it counted forty callers)."""
    s = Stack(tmp_path, proxied=True)
    try:
        me = s.token("me")
        s.set("auth.mode", {"mode": "open", "until": time.time() + 600, "at": time.time()})
        url = f"http://127.0.0.1:{s.proxied_port}"
        for i in range(40):
            r = httpx.post(url + "/v1/chat/completions", json=chat(prompt_cache_key=f"k{i}", max_tokens=1),
                           headers={"X-Forwarded-For": f"2001:db8:1:2::{i + 1:x}"}, timeout=30)
            assert r.status_code == 200, r.text
        r = httpx.post(url + "/v1/chat/completions", json=chat(max_tokens=1), headers={"X-Forwarded-For": "192.0.2.9"})
        assert r.status_code == 200
        assert ask(s, me, url)["conversations"]["recent"] == {"yours": 0, "others": 33, "window_s": 300}
        s.recorded(r.headers["x-request-id"])     # the request log keeps the same client with each row, for the Access page
        s.flush()
        keys = dict(s.con.execute("SELECT client_ip LIKE '2001:%', group_concat(DISTINCT client_key) FROM requests "
                                  "WHERE path = '/v1/chat/completions' GROUP BY 1").fetchall())
        assert keys == {1: "2001:db8:1:2::/64", 0: "192.0.2.9"}
    finally:
        s.stop()


def test_kept_ready_follows_the_memory_and_the_cache(stack):
    t = stack.token()
    stack.fake.set(cache=True)                  # its own (empty) cache, not the recording's three parked conversations
    for cfg, want in (({"ram_total_gib": 31.3}, 1), ({"ram_total_gib": 47.1, "cache_slots": 4}, 5),     # 32 and 48 GB
                      ({"ram_total_gib": 64}, 5), ({"cache_slots": 16}, 17), ({"cache_slots": 0}, 1)):
        stack.fake.set(**cfg)
        st = until(stack, t, lambda s, want=want: s["conversations"]["kept_ready"] == want)
        assert st["conversations"]["cache"]["slots"] == stack.fake.state.cfg["cache_slots"]


def test_kept_ready_says_what_the_cache_did_when_a_budget_holds_fewer(stack):
    """Conversations of ~100 tokens, a budget for two of them: three ready (two parked and the one in use), not the
    four slots + 1 of the rule."""
    t = stack.token()
    stack.fake.set(cache=True, cache_slots=4, cache_budget_mib=4, ram_total_gib=64)
    until(stack, t, lambda s: s["conversations"]["kept_ready"] == 5)          # nothing seen yet: the rule
    for c in "abcd":
        httpx.post(stack.url + "/v1/chat/completions", json=chat(messages=[{"role": "user", "content": c * 400}]),
                   headers=auth(t))
    st = until(stack, t, lambda s: s["conversations"]["kept_ready"] == 3)
    assert st["conversations"]["cache"]["parked"] == 2 and engine_evictions(stack) == 1


def test_kept_ready_says_what_the_cache_did_on_little_ram(stack):
    """The rule says 1 with less than 40 GiB; an engine that does keep conversations parked there is believed."""
    t = stack.token()
    stack.fake.set(cache=True, cache_slots=4, ram_total_gib=32)
    until(stack, t, lambda s: s["conversations"]["kept_ready"] == 1)
    for c in "abc":
        httpx.post(stack.url + "/v1/chat/completions", json=chat(messages=[{"role": "user", "content": c * 400}]),
                   headers=auth(t))
    until(stack, t, lambda s: s["conversations"]["cache"]["parked"] == 2 and s["conversations"]["kept_ready"] == 3)


def engine_evictions(stack) -> int:
    return httpx.get(stack.fake.url + "/metrics", headers=auth(UPSTREAM_KEY)).json()["conversation_cache"]["evictions"]


def test_parked_conversations_as_the_engine_counts_them(stack):
    t = stack.token()
    stack.fake.set(cache=True, cache_slots=2)
    for c in "abc":
        httpx.post(stack.url + "/v1/chat/completions", json=chat(messages=[{"role": "user", "content": c * 100}]),
                   headers=auth(t))
    assert until(stack, t, lambda s: s["conversations"]["cache"]["parked"] == 2)["conversations"]["kept_ready"] == 3


# --------------------------------------------------------------------------------------------- everyone else

def test_another_tokens_request_shows_only_as_counts(tmp_path):
    s = Stack(tmp_path, proxied=True)
    try:
        me = s.token("me")
        other = s.token("zebra-owner")
        s.fake.set(decode_tps=20, answer_tokens=120)
        th = background(s, other, chat(stream=True, prompt_cache_key="zebra-conversation-key",
                                       messages=[{"role": "user", "content": "the zebra secret prompt"}]),
                        url=f"http://127.0.0.1:{s.proxied_port}", **{"X-Forwarded-For": "192.0.2.77",
                                                                       "User-Agent": "ZebraApp/7.7"})
        # its conversation counts once its answer has started
        st = until(s, me, lambda x: x["queue"] == {"running": 1, "waiting": 0} and th.out.get("rid")
                   and x["conversations"]["recent"]["others"] == 1)
        assert st["you"]["requests"] == [] and st["conversations"]["recent"] == {"yours": 0, "others": 1, "window_s": 300}
        text = httpx.get(s.url + PATH, headers=auth(me)).text
        other_id = tokens.find(s.con, "zebra-owner")["id"]
        for secret in ("zebra", "Zebra", "192.0.2.77", other_id, th.out["rid"], "secret prompt"):
            assert secret not in text, secret
        theirs = ask(s, other)["you"]["requests"]                         # the owner sees it
        assert [r["conversation"] for r in theirs] == ["zebra-conversation-key"]
        s.fake.set(decode_tps=2000)
        th.join(20)
    finally:
        s.stop()


# --------------------------------------------------------------------------------------------- presets, speeds

def test_presets_as_the_console_lists_them(stack, tmp_path):
    t = stack.token()
    cfg = json.loads(config.PRESETS_FILE.read_text())
    f, d = tmp_path / "presets.json", tmp_path / "default_preset"
    f.write_text(json.dumps(cfg))
    d.write_text("speed\n")
    stack.gw.presets = status.Presets(f, d)
    ps = {p["name"]: p for p in ask(stack, t)["presets"]}
    assert list(ps) == list(cfg["presets"])
    assert [n for n, p in ps.items() if p["running"]] == ["quality"] and [n for n, p in ps.items() if p["default"]] == ["speed"]
    assert ps["quality-1m"]["context"] == 1048576 and ps["speed"]["model"] == "qwen3.8-flash-next:speed"
    assert ps["speed"]["model_id"] == "qwen3.8-flash-next"
    # read again when the file changes, with the settings applied as the console shows them
    cfg["settings"] = {"context": "131072"}
    cfg["presets"]["balanced"]["parallel"] = 2
    f.write_text(json.dumps(cfg))
    d.write_text("balanced\n")
    ps = {p["name"]: p for p in ask(stack, t)["presets"]}
    assert ps["quality"]["context"] == 131072 and ps["quality-1m"]["context"] == 1048576
    assert ps["balanced"]["at_once"] == 2 and ps["balanced"]["default"] is True
    f.write_text("{not json")
    assert ask(stack, t)["presets"] == []


def samples(by: dict) -> int:
    """How many requests' speeds the gateway keeps (status.Speeds), all tokens together."""
    return sum(len(q) for q in by.values())


def test_speeds_are_the_gateways_own_from_requests_big_enough(stack):
    """Medians of the requests that read or wrote enough, shown once five of them have finished: from fewer, any token
    could tell another's request."""
    t = stack.token()
    stack.fake.set(prefill_tps=8000)
    httpx.post(stack.url + "/v1/chat/completions", json=chat(stream=True), headers=auth(t))       # small: not counted
    stack.fake.set(answer_tokens=60)
    big = [chat(stream=True, messages=[{"role": "user", "content": c * 8000}]) for c in "abcde"]  # ~2,000 tokens read
    for body in big[:4]:
        httpx.post(stack.url + "/v1/chat/completions", json=body, headers=auth(t))
    time.sleep(0.5)
    assert samples(stack.gw.speeds.reads) == samples(stack.gw.speeds.writes) == 4
    assert ask(stack, t)["speed"] == {"reads_tok_s": None, "writes_tok_s": None}                  # four: not yet
    httpx.post(stack.url + "/v1/chat/completions", json=big[4], headers=auth(t))
    sp = until(stack, t, lambda s: s["speed"]["reads_tok_s"] is not None)["speed"]
    assert 7900 <= sp["reads_tok_s"] <= 8100 and sp["writes_tok_s"] > 0
    stack.fake.set(cache=True)
    for _ in range(3):           # the same prompt again: a reused beginning, a token or two read; not counted
        httpx.post(stack.url + "/v1/chat/completions", json=big[0], headers=auth(t))
    time.sleep(0.5)
    assert samples(stack.gw.speeds.reads) == 6                 # the first of them still read it all (nothing reused yet)


def test_speeds_need_five_requests_of_the_last_hour():
    sp, s = status.Speeds(), types.SimpleNamespace(prompt_tokens=3000, reused_tokens=0, prompt_ms=1000.0,
                                                    output_tokens=100, decode_tok_s=40.0)
    for i in range(4):
        sp.add("speed", s, 1000.0 + i)
    assert sp.figures("speed", 1010.0) == {"reads_tok_s": None, "writes_tok_s": None}
    sp.add("speed", s, 1004.0)
    assert sp.figures("speed", 1010.0) == {"reads_tok_s": 3000.0, "writes_tok_s": 40.0}
    assert sp.figures("quality", 1010.0) == {"reads_tok_s": None, "writes_tok_s": None}         # another preset's
    assert sp.figures("speed", 1000.0 + 3600.5) == {"reads_tok_s": None, "writes_tok_s": None}  # one is over an hour old


def answer(read_tok_s: float, write_tok_s: float):
    """One finished answer's figures as streams.Stats gives them: 2,000 tokens read, 100 written."""
    return types.SimpleNamespace(prompt_tokens=2000, reused_tokens=0, prompt_ms=2000 / read_tok_s * 1000, output_tokens=100,
                                 decode_tok_s=write_tok_s)


def test_no_token_reads_another_requests_speed_with_requests_of_its_own():
    """A token makes four requests of its own, two slow and two fast, and the median of
    five is then the fifth, another token's request.  A caller is given the median of other tokens' requests only, from
    three tokens or more (a second token of one's own would not do), else the median of its own."""
    none = {"reads_tok_s": None, "writes_tok_s": None}
    sp, now = status.Speeds(), 1000.0
    for read, write in ((20.0, 2.0), (25.0, 3.0), (5000.0, 400.0), (6000.0, 500.0)):
        sp.add("speed", answer(read, write), now, "asker")
    sp.add("speed", answer(173.4, 41.7), now, "victim")
    assert sp.figures("speed", now, "asker") == none == sp.figures("speed", now, "victim")
    sp.add("speed", answer(30.0, 4.0), now, "asker")                    # its fifth: the median of its own five
    assert sp.figures("speed", now, "asker") == {"reads_tok_s": 30.0, "writes_tok_s": 4.0}
    for read in (10.0, 9000.0, 12.0, 8000.0):                          # a second token of its own, the same way
        sp.add("speed", answer(read, 40.0), now, "helper")
    assert sp.figures("speed", now, "asker")["reads_tok_s"] == 30.0     # five of others', but from two tokens: its own
    sp.add("speed", answer(190.0, 40.0), now, "third")
    others = float(f"{statistics.median([173.4, 10.0, 9000.0, 12.0, 8000.0, 190.0]):.2g}")      # two figures: 180
    assert sp.figures("speed", now, "asker") == {"reads_tok_s": others, "writes_tok_s": 40.0}  # six of others', three tokens
    for _ in range(4):                                                  # and its own requests move nothing in it
        sp.add("speed", answer(1.0, 1.0), now, "asker")
    assert sp.figures("speed", now, "asker")["reads_tok_s"] == others


def test_requests_without_a_token_never_count_among_the_tokens():
    """Whoever may send requests without a token (the API open, the token-less option) could stand in for a third token:
    with a second token of one's own that made the median one other request's, exactly."""
    sp, now = status.Speeds(), 1000.0
    sp.add("speed", answer(183.7, 36.9), now, "victim")
    for read in (10.0, 12.0):
        sp.add("speed", answer(read, 2.0), now, "helper")
    for read in (9000.0, 8000.0):
        sp.add("speed", answer(read, 900.0), now, "")                  # without a token
    assert sp.figures("speed", now, "asker") == {"reads_tok_s": None, "writes_tok_s": None}
    sp.add("speed", answer(200.0, 40.0), now, "third")                 # a third token: shown, to two figures
    assert sp.figures("speed", now, "asker") == {"reads_tok_s": 190.0, "writes_tok_s": 38.0}


def test_each_token_keeps_its_own_samples():
    """The last 32 samples were kept for everyone together: one busy token pushed every other one's out within the hour.
    Each token now keeps its own 32."""
    sp, now = status.Speeds(), 1000.0
    for i in range(5):
        sp.add("speed", answer(180.0, 36.0), now + i, "quiet")
    for i in range(40):
        sp.add("speed", answer(200.0, 40.0), now + 10 + i, "busy")
    assert sp.figures("speed", now + 60, "quiet") == {"reads_tok_s": 180.0, "writes_tok_s": 36.0}
    assert len(sp.reads[("busy", "speed")]) == sp.PER_TOKEN
    for who in ("a", "b", "c"):
        sp.add("speed", answer(150.0, 30.0), now + 60, who)
    assert sp.figures("speed", now + 60, "observer")["reads_tok_s"] == 200.0     # 36 others', from four tokens
    for i in range(sp.MAX_TOKENS):                                     # at most MAX_TOKENS, the least recent goes first
        sp.add("speed", answer(100.0, 20.0), now + 100 + i, f"t{i}")
    assert len(sp.reads) == sp.MAX_TOKENS and ("quiet", "speed") not in sp.reads and ("t0", "speed") in sp.reads


def test_speeds_have_two_significant_figures():
    sp, now = status.Speeds(), 1000.0
    for read, write in ((1234.0, 41.7), (1250.0, 43.2), (1301.0, 44.0), (1310.0, 45.5), (1999.0, 46.0)):
        sp.add("speed", answer(read, write), now, "t")
    assert sp.figures("speed", now, "t") == {"reads_tok_s": 1300.0, "writes_tok_s": 44.0}


def test_ollama_answers_count_for_writing_only_and_anthropic_ones_not_at_all(stack):
    """As the docs say: an Ollama answer carries eval_count and eval_duration but no count of reused tokens; an Anthropic
    answer carries no timings."""
    t = stack.token()
    stack.fake.set(answer_tokens=60)
    msgs = [{"role": "user", "content": "o" * 8000}]                                             # ~2,000 tokens read
    r = httpx.post(stack.ollama_url + "/api/chat", json={"model": "qwen3.8-flash-next", "messages": msgs, "stream": True},
                   headers=auth(t), timeout=30)
    assert r.status_code == 200
    r = httpx.post(stack.url + "/v1/messages", json={"model": "m", "max_tokens": 100, "stream": True, "messages": msgs},
                   headers=auth(t), timeout=30)
    assert r.status_code == 200
    time.sleep(0.5)
    assert (samples(stack.gw.speeds.reads), samples(stack.gw.speeds.writes)) == (0, 1)


# ------------------------------------------------------------------------------------------------- the pieces

LLAMA_CC = {"enabled": True, "slots": None, "parked": None, "budget_mib": 8192, "unlimited": False}


@pytest.mark.parametrize("kind, slots, met, want", [
    ("llama.cpp", 4, None, 4),
    # llama.cpp's prompt cache in RAM (lib/llama_adapter.py prompt_cache): measured with 8192 MiB
    ("llama.cpp", 1, {"conversation_cache": LLAMA_CC}, 3),
    ("llama.cpp", 4, {"conversation_cache": LLAMA_CC}, 6),
    ("llama.cpp", 1, {"conversation_cache": {**LLAMA_CC, "budget_mib": 16384}}, 3),
    ("llama.cpp", 1, {"conversation_cache": {**LLAMA_CC, "budget_mib": 4096}}, 2),
    ("llama.cpp", 1, {"conversation_cache": {**LLAMA_CC, "budget_mib": 2047}}, 1),
    ("llama.cpp", 1, {"conversation_cache": {**LLAMA_CC, "budget_mib": None, "unlimited": True}}, 3),
    ("llama.cpp", 1, {"conversation_cache": {**LLAMA_CC, "enabled": False, "budget_mib": 0}}, 1),       # off
    ("llama.cpp", 2, {"conversation_cache": {}}, 2),                    # an older adapter: nothing said, its slots
    ("llama.cpp", 2, {"conversation_cache": {**LLAMA_CC, "budget_mib": "8192"}}, 2),      # malformed: no more said
    ("llama.cpp", None, {"conversation_cache": LLAMA_CC}, None),        # its slots not known: nothing known
    ("strata", 1, None, None),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 32 << 30}}, 1),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 31 << 30}}, 1),   # 32 GB
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 47 << 30}}, 17),  # 48 GB
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 40 << 30}}, 17),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": (40 << 30) - 1}}, 1),
    ("strata", 2, {"conversation_cache": {"enabled": False, "slots": 16}, "hardware": {"ram_total": 64 << 30}}, 1),
    ("strata", 1, {"conversation_cache": {"enabled": False}, "hardware": {"ram_total": 64 << 30}}, 1),     # no cache
    ("strata", 1, {"conversation_cache": {}, "hardware": {"ram_total": 64 << 30}}, None),     # its figures missing
    ("strata", 1, {"hardware": {"ram_total": 64 << 30}}, None),
    ("strata", 1, {"conversation_cache": {"slots": 4}, "hardware": {}}, None),
])
def test_kept_ready_rule(kind, slots, met, want):
    assert status.kept_ready(kind, slots, met) == want


def fl(rid="a", phase="waiting", fwd=None, body=0, first_byte=None, parser=None):
    """A request in flight at the gateway, as status.py reads one."""
    return types.SimpleNamespace(rid=rid, phase=phase, forwarded_at=fwd, bytes_in=body, first_byte_at=first_byte,
                                 parser=parser)


def streamed(first_token=None):
    """The parser of a streamed answer, which has or has not seen its first token."""
    return types.SimpleNamespace(mode="sse", stats=types.SimpleNamespace(first_token_at=first_token))


def er(queued_at, state="queued", **kw) -> dict:
    """One of the engine's requests, as /v1/telemetry lists it."""
    return {"queued_at": queued_at, "state": state, "prompt_tokens": 100, "prompt_read": None, **kw}


def tel(*reqs, sampled=100.0, omitted=0) -> dict:
    return {"sampled_at": sampled, "work": {"requests": list(reqs), "requests_omitted": omitted}}


def seen(f, r, *work, live=None) -> status.Reading:
    """A reading of the engine listing `work`, in which request f is paired with r."""
    reading = status.Reading({"live": live or {}}, tel(*work))
    reading.pairs = {} if r is None else {f.rid: r}
    return reading


def test_where_without_a_pair_says_only_what_the_gateway_knows():
    def phase(f):
        w = status.where(f)
        return w["phase"], w["ahead"], w["prompt_tokens"]
    assert phase(fl(phase="held")) == ("held", None, None)
    assert phase(fl()) == ("waiting", None, None)                                     # not at the engine yet
    assert phase(fl(fwd=1.0)) == ("waiting", None, None)                              # queued or read: unknown
    assert phase(fl(phase="thinking", fwd=1.0)) == ("thinking", 0, None)
    assert phase(fl(phase="answering", fwd=1.0)) == ("answering", 0, None)
    assert phase(fl(phase="done", fwd=1.0)) == ("answering", 0, None)


def test_pairs_only_when_unambiguous():
    a, b, c = fl("a", fwd=10.0), fl("b", fwd=10.5), fl("c", fwd=20.0)
    ra, rb, rc = er(10.01), er(10.6), er(20.01)
    assert status.pairs([a, c], tel(ra, rc)) == {"a": ra, "c": rc}                    # each alone in its window
    assert status.pairs([a, b], tel(ra, rb)) == {}                                    # in each other's window
    assert status.pairs([a], tel(ra, er(10.9))) == {}                                 # two in its window
    assert status.pairs([c], tel(rc, sampled=20.5)) == {}                             # read before the window closed
    assert status.pairs([a], tel(ra, er(15.0))) == {}                                 # queued since, explained by none
    assert status.pairs([c], tel(er(19.5, "admitted"), rc)) == {"c": rc}              # before it: cannot be it
    assert status.pairs([a], tel(ra, omitted=2)) == {}                                # the engine left some out
    assert status.pairs([a], tel(ra, {"state": "queued"})) == {}                      # one it does not date
    assert status.pairs([a], {"work": {"requests": [ra]}}) == {}                      # nor when it read them
    assert status.pairs([fl("x")], tel(ra)) == {}                                     # not passed on yet


def test_a_request_whose_answer_has_started_is_never_paired():
    """Its own request may have left the engine's list while the gateway still passes the answer on to a client that
    reads slowly; another one queued in its window must not become its."""
    x = er(10.4, "admitted", admitted_at=25.0, prompt_tokens=4321)
    for f in (fl("g", "done", 10.0),                                             # the end is on its way
              fl("g", "answering", 10.0, parser=streamed(12.0)),                 # streamed: its first token came
              fl("g", "waiting", 10.0, first_byte=24.0)):                        # whole: its bytes are coming
        assert status.pairs([f], tel(x, sampled=30.0)) == {}
        w = status.where(f, seen(f, x, x, live={"state": "reading", "prompt_tokens": 4321, "prompt_read": 4096}), 30.0)
        assert w["phase"] == "answering" and unknowns(w) == {**UNKNOWN, "ahead": 0}
    assert status.pairs([fl("g", "waiting", 10.0, parser=streamed())], tel(x, sampled=30.0)) == {"g": x}   # no token yet


def test_a_request_missing_from_the_list_blocks_the_ones_after_it():
    """A busy engine lists every request 1.8 s after it is passed on: b's (passed on at 0) is queued at 1.8, in a's
    window (passed on at 0.9), while a's own is still to come.  b is missing from its own window: a is not paired."""
    a, b = fl("a", fwd=0.9), fl("b", fwd=0.0)
    eb = er(1.8, "admitted", admitted_at=1.8, prompt_tokens=2345)
    assert status.pairs([a, b], tel(eb, sampled=2.2)) == {}
    assert status.pairs([a, b], tel(eb, er(2.7), sampled=3.0)) == {}                # nor once its own has come, late
    # what counts is where the windows end: one passed on earlier with a larger body is blocked too ...
    m = fl("m", fwd=0.5)                                                            # missing: nothing in 0.5 to 1.5
    f = fl("f", fwd=0.0, body=4 << 20)                                              # its window ends at 2.0, after m's
    assert status.pairs([f, m], tel(er(0.01), sampled=2.5)) == {}
    # ... and one whose window ends before the missing one's is not: that one's own cannot come in it any more
    assert status.pairs([fl("f", fwd=0.0), m], tel(er(0.01), sampled=2.0)) == {"f": er(0.01)}
    # one that has started answering is not missing: its own may simply have finished
    done = fl("b", "answering", 0.0, parser=streamed(0.5))
    assert status.pairs([a, done], tel(er(1.2), sampled=2.2)) == {"a": er(1.2)}


def test_the_window_grows_with_the_body():
    """A second, and a second for every 4 MiB: a large body's own request, listed late, still shares its window with a
    request queued meanwhile, so neither is taken for it."""
    big = fl("a", fwd=0.0, body=4 << 20)                                            # a 2 s window
    assert status.window(big) == 2.0 and status.window(fl(body=0)) == 1.0
    assert status.pairs([big], tel(er(0.3), er(1.6), sampled=3.0)) == {}             # another's at 0.3, its own at 1.6
    assert status.pairs([big], tel(er(1.6), sampled=3.0)) == {"a": er(1.6)}


def test_pairing_stays_cheap_with_many_requests():
    """Each reading pairs all requests in flight: 500 of them must not hold the gateway up, whether passed on far apart
    (each paired) or within a quarter of a second (a hold released at once: none paired)."""
    for gap, want in ((2.0, 500), (0.0005, 0)):
        flights = [fl(str(i), fwd=10.0 + gap * i) for i in range(500)]
        reqs = [er(10.001 + gap * i) for i in range(500)]
        t0 = time.monotonic()
        got = status.pairs(flights, tel(*reqs, sampled=10_000.0))
        assert len(got) == want and time.monotonic() - t0 < 1.0
        if gap < 1:
            # five thousand passed on within a quarter of a second, each window over all of them: counting who could be
            # each of the engine's requests took 0.46 s a reading going through every window's, and
            # takes two bisects a window now (0.01 s)
            # (the readings are made before the clock starts, and the bound leaves room for a slow shared CI runner while
            # still refusing the old way)
            many = [fl(str(i), fwd=10.0 + gap / 10 * i) for i in range(5000)]
            telemetry = tel(*(er(10.001 + gap / 10 * i) for i in range(5000)), sampled=10_000.0)
            t0 = time.monotonic()
            assert status.pairs(many, telemetry) == {}
            assert time.monotonic() - t0 < 0.25
        reading = status.Reading(None, tel(*reqs, sampled=10_000.0), flights)
        t0 = time.monotonic()
        for f in flights:                                    # one token with all of them in flight
            status.where(f, reading, 10_000.0)
        assert time.monotonic() - t0 < 0.2


def test_the_pairing_is_worked_out_once_per_reading(stack, monkeypatch):
    """Not at every answer: callers asking within a second share the reading and what was worked out from it."""
    calls = []
    real = status.pairs
    monkeypatch.setattr(status, "pairs", lambda *a: calls.append(1) or real(*a))
    ts = [stack.token(f"c{i}") for i in range(4)]
    for t in ts:
        ask(stack, t)
    assert len(calls) == 1


def test_where_with_a_pair_takes_the_engines_figures():
    f = fl(fwd=10.0)
    busy, before, mine_ = er(8.0, "admitted", admitted_at=8.0), er(9.0), er(10.0)
    w = status.where(f, seen(f, mine_, busy, before, mine_), 20.0)
    assert (w["phase"], w["ahead"], w["prompt_tokens"], w["prompt_read"], w["reading_for_s"]) == ("queued", 1, 100, None,
                                                                                                   None)
    reading = er(10.0, "admitted", admitted_at=12.0)
    live = {"state": "reading", "prompt_tokens": 100, "prompt_read": 8192}
    w = status.where(f, seen(f, reading, reading, live=live), 20.0)
    assert (w["phase"], w["ahead"], w["prompt_read"], w["reading_for_s"]) == ("reading", 0, 8192, 8.0)
    # the live view is another request's when its size differs, or when two are at work
    assert status.where(f, seen(f, reading, reading, live={**live, "prompt_tokens": 99}), 20.0)["prompt_read"] is None
    assert status.where(f, seen(f, reading, reading, busy, live=live), 20.0)["prompt_read"] is None
    filled = er(10.0, "admitted", prompt_read=4096)                 # an engine that says it per request
    assert status.where(f, seen(f, filled, busy, filled), 20.0)["prompt_read"] == 4096
    # an answer not streamed is being written, though the gateway sees no token
    gen = {"state": "generating", "phase": "thinking", "prompt_tokens": 100, "generated": 7}
    w = status.where(f, seen(f, reading, reading, live=gen), 20.0)
    assert (w["phase"], w["written"], w["prompt_read"]) == ("thinking", 7, None)
    writing = {**reading, "generated": 3}
    assert status.where(f, seen(f, writing, writing), 20.0)["phase"] == "answering"
    # the gateway's own knowledge comes first; a state the gateway does not know leaves it waiting
    answering = fl(phase="answering", fwd=10.0)
    assert status.where(answering, seen(answering, reading, reading, live=live), 20.0)["phase"] == "answering"
    assert status.where(f, seen(f, er(10.0, "finishing")), 20.0)["phase"] == "waiting"


def test_the_queue_is_the_engines_own_count():
    assert status.queue({"work": {"active": 2, "queued": 3}}, 2) == {"running": 2, "waiting": 3}
    assert status.queue({"work": {"queued": 0, "active": 1, "live": {}}}, 1) == {"running": 1, "waiting": 0}   # llama.cpp
    assert status.queue({"work": {"active": 3, "queued": 1}}, None) == {"running": 3, "waiting": 1}    # at_once unknown
    assert status.queue(None, 1) == {"running": None, "waiting": None}
    assert status.queue({"work": {"active": "2", "queued": True}}, 1) == {"running": None, "waiting": None}


def test_at_once_is_null_when_it_is_not_known():
    """The engine's own figure when it gives one, and otherwise null, never a guess: the answer that says it is missing
    (the dense preset's adapter says it in /metrics only, Strata in /v1/telemetry only), or the engine
    cannot be asked at all."""
    import llama_adapter as LA  # lib/, on the path with status.py's strata_presets
    st = LA.State({"slots": 4, "model_name": "qwen3.8-27b"})
    assert status.at_once({"engine": st.engine()}, st.telemetry()) == 4
    assert status.at_once(None, st.telemetry()) is None                        # its /metrics did not answer
    assert status.at_once(None, {"work": {"slots_effective": 2}}) == 2           # Strata says it in both
    assert status.at_once({"engine": {}}, {"work": {}}) is None and status.at_once({}, None) is None
    assert status.at_once(None, None) is None


def test_a_dense_presets_requests_beyond_its_slots_wait():
    """The llama.cpp adapter counts every request it holds as active, also those llama-server keeps waiting for its one
    slot: one runs, the others wait (the adapter's own figures, lib/llama_adapter.py)."""
    import llama_adapter as LA  # lib/, on the path with status.py's strata_presets
    st = LA.State({"slots": 1, "model_name": "qwen3.8-27b"})
    for _ in range(3):
        st.begin("/v1/chat/completions")
    tel, met = st.telemetry(), {"engine": st.engine()}
    assert tel["work"]["active"] == 3 and status.at_once(met, tel) == 1
    assert status.queue(tel, status.at_once(met, tel)) == {"running": 1, "waiting": 2}
    st2 = LA.State({"slots": 2, "model_name": "qwen3.8-27b"})
    for _ in range(3):
        st2.begin("/v1/chat/completions")
    assert status.queue(st2.telemetry(), status.at_once({"engine": st2.engine()}, st2.telemetry())) == {"running": 2,
                                                                                                         "waiting": 1}


def test_parking_remembers_what_the_cache_did_lately():
    p = status.Parking()
    assert p.lately(1000.0) is None
    p.note("speed", {"parked": 1, "evictions": 4}, 1000.0)
    p.note("speed", {"parked": 3, "evictions": 4}, 1100.0)
    assert p.lately(1100.0) == (3, False)
    p.note("speed", {"parked": 2, "evictions": 5}, 1200.0)
    assert p.lately(1200.0) == (3, True)
    assert p.lately(1750.0) == (2, False)                               # ten minutes on: only the readings since
    assert p.lately(1800.0) is None and not p.seen                       # none in the last ten minutes: nothing known
    p.note("speed", {"parked": 2, "evictions": 5}, 1900.0)
    assert p.lately(1900.0) == (2, False)
    p.note("speed", {"parked": 0, "evictions": 0}, 1950.0)             # the counters went back: the engine started again
    assert p.lately(1950.0) == (0, False)
    p.note("quality", {"parked": 1, "evictions": 0}, 1960.0)           # another preset: the last one's doings go
    p.note("quality", {"slots": 16}, 1970.0)                           # no counters: nothing noted
    assert p.lately(1970.0) == (1, False) and len(p.seen) == 1


def test_what_the_cache_did_hours_ago_says_nothing_of_now():
    """A small server's cache parked four conversations three hours ago, and nobody asked since: now it parks none, and
    kept_ready is the rule's one, not five."""
    small = {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 31 << 30}}
    p = status.Parking()
    p.note("speed", {"parked": 4, "evictions": 0}, 0.0)
    assert status.kept_ready("strata", 1, small, p, 60.0) == 5
    p.note("speed", {"parked": 0, "evictions": 0}, 3 * 3600.0)
    assert p.lately(3 * 3600.0) == (0, False) and status.kept_ready("strata", 1, small, p, 3 * 3600.0) == 1
    # an eviction is seen only between two readings of the last ten minutes, not against one from hours before
    p.note("speed", {"parked": 0, "evictions": 7}, 4 * 3600.0)
    assert p.lately(4 * 3600.0) == (0, False)


def test_kept_ready_prefers_what_the_cache_did_and_never_exceeds_its_slots():
    big = {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 64 << 30}}
    small = {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 32 << 30}}

    def seen(*readings):
        p = status.Parking()
        for i, (parked, evictions) in enumerate(readings):
            p.note(None, {"parked": parked, "evictions": evictions}, float(i))
        return p
    now = 10.0
    assert status.kept_ready("strata", 1, big, seen((0, 2), (3, 3)), now) == 4         # evicted with 3 of 16 parked
    assert status.kept_ready("strata", 1, small, seen((5, 0)), now) == 6               # parks on a small server
    assert status.kept_ready("strata", 1, big, seen((5, 0)), now) == 17                # the rule's upper bound stands
    assert status.kept_ready("strata", 1, small, seen((16, 0), (16, 9)), now) == 17    # evicting with every slot full
    assert status.kept_ready("strata", 1, big, seen((0, 0)), now) == 17                # nothing parked, nothing evicted
    assert status.kept_ready("strata", 1, {**big, "hardware": {}}, status.Parking(), now) is None
    assert status.kept_ready("llama.cpp", 2, big, seen((5, 9)), now) == 2              # Strata's figures: not its own
    assert status.kept_ready("llama.cpp", 2, {"conversation_cache": LLAMA_CC}, seen((5, 9)), now) == 4
    assert status.kept_ready("strata", 1, small, seen((5, 0)), 3600.0) == 1             # an hour on: the rule again


@pytest.mark.parametrize("key, want", [("abc", "abc"), ("é-ü-漢", "é-ü-漢"), ("x" * 120, "x" * 120), ("x" * 121, None),
                                       ("", None), ("a\tb", None), ("a\x1bb", None), ("a\u200bb", None), (5, None),
                                       (None, None), (["a"], None)])
def test_a_cache_key_is_used_only_when_it_is_short_printable_text(key, want):
    assert bodies.cache_key(key) == want
    assert bodies.inspect(json.dumps({"model": "m", "prompt_cache_key": key}).encode(), False, False).cache_key == want


def test_recent_forgets_after_five_minutes_and_is_bounded():
    r = status.Recent()
    r.note("t1", ("key", "a"), 1000.0)
    r.note("t1", ("key", "a"), 1100.0)
    r.note("t2", ("app", "curl"), 1100.0)
    assert r.counts("t1", 1200.0) == {"yours": 1, "others": 1, "window_s": 300}
    assert r.counts("t1", 1401.0) == {"yours": 0, "others": 0, "window_s": 300}
    assert r.by == {}                                           # nothing left of the callers either
    for i in range(status.Recent.MAX + 50):                    # many callers (addresses without a token), one each
        r.note(("address", f"2001:db8::{i:x}"), ("app", "curl"), 2000.0)
    assert len(r.seen) == status.Recent.MAX == len(r.by)


def test_recent_keeps_at_most_32_a_caller():
    r = status.Recent()
    r.note("t1", ("key", "mine"), 1000.0)
    for i in range(1000):
        r.note("t2", ("key", str(i)), 1001.0 + i / 1000)
    assert r.counts("t1", 1002.0) == {"yours": 1, "others": 32, "window_s": 300}
    assert list(r.by["t2"]) == [("key", str(i)) for i in range(968, 1000)]        # its last 32
    r.note("t2", ("key", "968"), 1003.0)                       # asked again: the newest of its own, none dropped
    assert r.counts("t2", 1003.0)["yours"] == 32 and list(r.by["t2"])[-1] == ("key", "968")


def test_a_missing_presets_file_is_an_empty_list(tmp_path):
    assert status.Presets(tmp_path / "none.json", tmp_path / "none").get() == ([], None)
