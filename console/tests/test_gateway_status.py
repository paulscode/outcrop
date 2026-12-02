"""GET /v1/outcrop/status (gateway/status.py): what the server is doing, asked by any valid token.  The fake engine plays
several slots, a prompt read in chunks and the conversation cache; the gateway and the Ollama bridge are the real ones."""
import collections
import json
import threading
import time
import types

import httpx
import pytest
from conftest import Stack, chat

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
    assert st["server"] == {"version": config.VERSION, "features": ["status"]}
    e = st["engine"]
    assert set(e) == {"state", "reason", "since", "preset", "model", "context", "images", "kind"}
    assert (e["state"], e["reason"], e["preset"], e["context"], e["images"], e["kind"]) == ("ready", "", "quality", 262144,
                                                                                            True, "strata")
    assert e["model"] == "qwen3.8-flash-next" and stack.gw.started_at - 1 <= e["since"] <= time.time()
    assert st["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    # the recorded engine: 16 cache slots, 236 GiB of RAM
    assert st["conversations"] == {"at_once": 1, "kept_ready": 17, "cache": {"slots": 16, "parked": 3, "budget_mib": 49152},
                                   "recent": {"yours": 0, "others": 0, "window_s": 300}}
    assert st["queue"] == {"running": 0, "waiting": 0}
    assert [p["name"] for p in st["presets"]] == ["speed", "balanced", "quality", "speed-1m", "balanced-1m", "quality-1m"]
    assert st["presets"][2] == {"name": "quality", "model": "qwen3.8-flash-next:quality", "context": 262144,
                                "running": True, "default": False, "at_once": 1}
    tok = tokens.find(stack.con, "laptop")
    assert st["you"] == {"token": {"id": tok["id"], "name": "laptop", "scopes": ["inference"], "expires_at": None,
                                   "networks": [], "rpm": None, "concurrency": None}, "requests": []}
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
        assert h["features"] == ["status"] and h["status"] == "ok" and h["loaded"] is True
        assert set(h) == {"status", "service", "model", "max_context", "images", "image_generation", "loaded", "api_key",
                          "auth", "open_until", "gateway", "features"}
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
    stack.fake.set(decode_tps=20, answer_tokens=30)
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
    stack.gw._status_used[tok_id] -= 61                             # a minute later
    ask(stack, t)
    stack.flush()
    again = tokens.find(stack.con, "poller")
    assert again["last_used_at"] > first["last_used_at"] and again["last_app"] == "httpx"
    assert stack.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0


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


def test_the_answer_comes_when_the_engine_cannot_be_reached(stack):
    t = stack.token()
    stack.fake.stop()
    st = until(stack, t, lambda s: s["engine"]["state"] == "unavailable")
    assert set(st) == FIELDS and st["engine"]["reason"] == "the model server is not running"
    assert st["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    c = st["conversations"]
    assert c["at_once"] == 1 and c["kept_ready"] is None and c["cache"] == {"slots": None, "parked": None, "budget_mib": None}
    assert st["presets"] and not any(p["running"] for p in st["presets"])
    assert httpx.get(stack.url + "/health").json()["status"] == "unavailable"
    stack.fake.httpd = None
    stack.fake.stop = lambda: None


# ------------------------------------------------------------------------------------------- where a request is

def test_held_while_the_gateway_holds_it(stack):
    t = stack.token()
    hold = stack.control("POST", "/hold", {"reason": "switching to speed", "max_s": 30})
    th = background(stack, t)
    st = until(stack, t, lambda s: [r["phase"] for r in mine(s)] == ["held"] and mine(s)[0]["held_ms"] >= 300)
    r = mine(st)[0]
    assert r["ahead"] == 0 and r["prompt_tokens"] is None and r["written"] == 0 and r["rid"].startswith("req_")
    assert st["queue"] == {"running": 0, "waiting": 0} and st["engine"]["state"] == "switching"
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    th.join(20)
    assert th.out["status"] == 200


def test_queued_behind_others_with_how_many_are_ahead(stack):
    me, other = stack.token("me"), stack.token("other")
    stack.fake.set(decode_tps=20, answer_tokens=40)                     # two seconds an answer
    first = background(stack, other)
    until(stack, other, lambda s: [r["phase"] for r in mine(s)] == ["answering"])
    assert ask(stack, me)["queue"] == {"running": 1, "waiting": 0}
    second = background(stack, other)
    until(stack, me, lambda s: s["queue"] == {"running": 1, "waiting": 1})
    third = background(stack, me)
    st = until(stack, me, lambda s: len(mine(s)) == 1)
    assert st["queue"] == {"running": 1, "waiting": 2}
    r = mine(st)[0]
    assert (r["phase"], r["ahead"], r["prompt_tokens"], r["prompt_read"], r["written"]) == ("queued", 1, None, None, 0)
    assert ask(stack, other)["queue"] == {"running": 1, "waiting": 2}
    assert [(x["phase"], x["ahead"]) for x in mine(ask(stack, other))] == [("answering", 0), ("queued", 0)]
    stack.fake.set(decode_tps=2000)
    for th in (first, second, third):
        th.join(20)
        assert th.out["status"] == 200


def test_reading_shows_what_the_engine_has_read_once_a_chunk_is_done(stack):
    t = stack.token()
    stack.fake.set(prefill_tps=2000, prefill_cap=1000, first_delay_s=2.0)    # the first chunk done after 2.5 s
    th = background(stack, t, chat(stream=True, messages=[{"role": "user", "content": "x" * 24000}]))   # ~6,000 tokens
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "reading" and mine(s)[0]["prompt_tokens"])
    r = mine(st)[0]
    assert r["prompt_tokens"] > 6000 and r["prompt_read"] is None and r["reading_for_s"] < 2.0 and r["ahead"] == 0
    assert st["queue"] == {"running": 1, "waiting": 0}
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["prompt_read"] is not None)
    r = mine(st)[0]
    assert r["phase"] == "reading" and r["prompt_read"] % 1000 == 0 and 1000 <= r["prompt_read"] < r["prompt_tokens"]
    assert r["reading_for_s"] >= 2.0
    stack.fake.set(prefill_tps=200000)
    th.join(20)
    assert th.out["status"] == 200


def test_thinking_then_answering_with_the_tokens_written(stack):
    t = stack.token()
    stack.fake.set(decode_tps=20, think_tokens=20, answer_tokens=30)
    th = background(stack, t)
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "thinking" and mine(s)[0]["written"] >= 2)
    assert mine(st)[0]["prompt_tokens"] is None and st["queue"] == {"running": 1, "waiting": 0}
    st = until(stack, t, lambda s: mine(s) and mine(s)[0]["phase"] == "answering")
    assert mine(st)[0]["written"] >= 20
    stack.fake.set(decode_tps=2000)
    th.join(20)


def test_several_at_once_with_the_engines_slots(stack):
    t = stack.token()
    stack.fake.set(slots=4, decode_tps=20, answer_tokens=40)
    assert until(stack, t, lambda s: s["conversations"]["at_once"] == 4)["conversations"]["kept_ready"] == 17
    threads = [background(stack, t) for _ in range(3)]
    st = until(stack, t, lambda s: [r["phase"] for r in mine(s)] == ["answering"] * 3)
    assert st["queue"] == {"running": 3, "waiting": 0}
    stack.fake.set(decode_tps=2000)
    for th in threads:
        th.join(20)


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


def test_kept_ready_follows_the_memory_and_the_cache(stack):
    t = stack.token()
    for cfg, want in (({"ram_total_gib": 32}, 1), ({"ram_total_gib": 64, "cache_slots": 4}, 5),
                      ({"cache_slots": 16}, 17), ({"cache_slots": 0}, 1)):
        stack.fake.set(**cfg)
        st = until(stack, t, lambda s, want=want: s["conversations"]["kept_ready"] == want)
        assert st["conversations"]["cache"]["slots"] == stack.fake.state.cfg["cache_slots"]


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
        s.fake.set(decode_tps=20, answer_tokens=40)
        th = background(s, other, chat(stream=True, prompt_cache_key="zebra-conversation-key",
                                       messages=[{"role": "user", "content": "the zebra secret prompt"}]),
                        url=f"http://127.0.0.1:{s.proxied_port}", **{"X-Forwarded-For": "192.0.2.77",
                                                                       "User-Agent": "ZebraApp/7.7"})
        st = until(s, me, lambda x: x["queue"] == {"running": 1, "waiting": 0} and th.out.get("rid"))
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


def test_speeds_are_the_gateways_own_from_requests_big_enough(stack):
    t = stack.token()
    stack.fake.set(prefill_tps=8000)
    httpx.post(stack.url + "/v1/chat/completions", json=chat(stream=True), headers=auth(t))       # small: not counted
    time.sleep(0.5)
    assert ask(stack, t)["speed"] == {"reads_tok_s": None, "writes_tok_s": None}
    stack.fake.set(answer_tokens=60)
    big = chat(stream=True, messages=[{"role": "user", "content": "x" * 8000}])                   # ~2,000 tokens read
    httpx.post(stack.url + "/v1/chat/completions", json=big, headers=auth(t))
    sp = until(stack, t, lambda s: s["speed"]["reads_tok_s"] is not None)["speed"]
    assert 7900 <= sp["reads_tok_s"] <= 8100 and sp["writes_tok_s"] > 0
    stack.fake.set(cache=True)
    for _ in range(3):           # the same prompt again: a reused beginning, a token or two read; not counted
        httpx.post(stack.url + "/v1/chat/completions", json=big, headers=auth(t))
    time.sleep(0.5)
    assert len(stack.gw.speeds.reads) == 2                     # the first of them still read it all (nothing reused yet)


# ------------------------------------------------------------------------------------------------- the pieces

@pytest.mark.parametrize("kind, slots, met, want", [
    ("llama.cpp", 4, None, 4),
    ("strata", 1, None, None),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 32 << 30}}, 1),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": 48 << 30}}, 17),
    ("strata", 1, {"conversation_cache": {"enabled": True, "slots": 16}, "hardware": {"ram_total": (48 << 30) - 1}}, 1),
    ("strata", 2, {"conversation_cache": {"enabled": False, "slots": 16}, "hardware": {"ram_total": 64 << 30}}, 1),
    ("strata", 1, {"conversation_cache": {}, "hardware": {"ram_total": 64 << 30}}, 1),
    ("strata", 1, {"conversation_cache": {"slots": 4}, "hardware": {}}, None),
])
def test_kept_ready_rule(kind, slots, met, want):
    assert status.kept_ready(kind, slots, met) == want


def test_place_splits_waiting_by_order():
    def fl(rid, phase, fwd):
        return types.SimpleNamespace(rid=rid, phase=phase, forwarded_at=fwd, started_at=fwd or 50.0)
    flights = [fl("w4", "waiting", 4.0), fl("a1", "answering", 1.0), fl("w2", "waiting", 2.0), fl("h", "held", None),
               fl("w3", "waiting", 3.0), fl("d", "done", 0.5), fl("n", "waiting", None)]
    where, queue = status.place(flights, 2, [{"prompt_tokens": 900, "prompt_read": None, "reading_for_s": 1.5}])
    assert where["w2"] == {"phase": "reading", "ahead": 0, "prompt_tokens": 900, "prompt_read": None, "reading_for_s": 1.5}
    assert [(where[r]["phase"], where[r]["ahead"]) for r in ("w3", "w4", "n")] == [("queued", 0), ("queued", 1), ("queued", 2)]
    assert where["a1"]["phase"] == "answering" and where["d"]["phase"] == "answering" and where["h"]["phase"] == "held"
    assert queue == {"running": 2, "waiting": 3}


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
    for i in range(status.Recent.MAX + 50):
        r.note("t3", ("key", str(i)), 2000.0)
    assert len(r.seen) == status.Recent.MAX


def test_a_missing_presets_file_is_an_empty_list(tmp_path):
    assert status.Presets(tmp_path / "none.json", tmp_path / "none").get() == ([], None)
