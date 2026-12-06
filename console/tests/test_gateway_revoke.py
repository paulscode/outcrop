"""DELETE /v1/outcrop/token: a token revokes itself (gateway/app.py Gateway._revoke_self), through the same tokens.revoke as
`outcrop token revoke` and the console, and the gateway forgets it at once: its requests in flight end, and any later
request with it gets a 401."""
import json
import socket
import sqlite3
import threading
import time

import httpx
from conftest import chat

from outcrop.common import db, tokens

PATH = "/v1/outcrop/token"


def auth(t):
    return {"Authorization": f"Bearer {t}"}


def revoke(stack, t, url=None, **headers) -> httpx.Response:
    return httpx.delete((url or stack.url) + PATH, headers={**auth(t), **headers}, timeout=10)


def works(stack, t, url=None) -> bool:
    return httpx.get((url or stack.url) + "/v1/models", headers=auth(t), timeout=10).status_code == 200


def background(stack, t) -> threading.Thread:
    """A streamed chat in a thread; th.out gets its status, request id and body."""
    out: dict = {}

    def run():
        with httpx.stream("POST", stack.url + "/v1/chat/completions", json=chat(stream=True), headers=auth(t),
                          timeout=60) as r:
            out["status"], out["rid"] = r.status_code, r.headers.get("x-request-id")
            out["body"] = b"".join(r.iter_raw())
    th = threading.Thread(target=run, daemon=True)
    th.out = out
    th.start()
    return th


def answering(stack, *names, timeout=10.0) -> None:
    """Wait until a request of each token is being answered."""
    end = time.time() + timeout
    while not all(any(f["token"] == n and f["first_token_at"] for f in stack.control("GET", "/state")["inflight"])
                  for n in names):
        assert time.time() < end, stack.control("GET", "/state")["inflight"]
        time.sleep(0.05)


# ------------------------------------------------------------------------------------------------------ revoking

def test_a_token_revokes_itself_and_is_refused_at_once(stack):
    t = stack.token("laptop")
    assert works(stack, t)
    r = revoke(stack, t)
    assert r.status_code == 200 and r.json() == {"revoked": True, "name": "laptop"}
    assert r.headers["cache-control"] == "no-store" and r.headers["x-request-id"].startswith("req_")
    # at once, on both ports: the gateway does not wait for its database poll (which never sees its own writes)
    for url in (stack.url, stack.ollama_url):
        r = httpx.get(url + "/v1/models", headers=auth(t))
        assert r.status_code == 401 and "revoked" in r.json()["error"]["message"]
    again = revoke(stack, t)
    assert again.status_code == 401 and again.headers["www-authenticate"].startswith("Bearer")
    assert "revoked" in again.json()["error"]["message"]
    assert httpx.get(stack.url + "/v1/outcrop/status", headers=auth(t)).status_code == 401


def test_it_is_the_revocation_outcrop_token_revoke_makes(stack):
    """The console and `outcrop` see what they would after `outcrop token revoke`: the token revoked, by itself, and an
    audit entry that says so and from where.  Its last use is noted (no row in the request log)."""
    t = stack.token("laptop")
    tid = tokens.find(stack.con, "laptop")["id"]
    assert revoke(stack, t, **{"X-Outcrop-App": "fieldbook/0.0.0-test"}).status_code == 200
    row = tokens.find(stack.con, "laptop", include_revoked=True)
    assert row["id"] == tid and row["revoked_at"] and time.time() - row["revoked_at"] < 5
    assert (row["revoked_by"], row["revoke_reason"]) == ("token:laptop", "it revoked itself")
    [ev] = db.events(stack.con, 10, kinds=["token.revoke"])
    assert ev["summary"] == "token 'laptop' revoked (it revoked itself)"
    assert (ev["actor"], ev["source"], ev["level"], ev["details"]) == ("token:laptop", "127.0.0.1", "warn", {"token_id": tid})
    stack.flush()
    row = tokens.find(stack.con, "laptop", include_revoked=True)
    assert (row["last_ip"], row["last_app"]) == ("127.0.0.1", "Fieldbook") and row["last_used_at"] >= row["revoked_at"] - 1
    assert stack.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0
    assert tokens.create(stack.con, stack.pepper, "laptop")[0]["name"] == "laptop"     # the name is free again


def test_another_token_is_unaffected(stack):
    t, other = stack.token("laptop"), stack.token("phone")
    assert revoke(stack, t).status_code == 200
    assert works(stack, other) and tokens.find(stack.con, "phone")["revoked_at"] is None
    st = httpx.get(stack.url + "/v1/outcrop/status", headers=auth(other)).json()
    assert st["you"]["token"]["name"] == "phone"
    assert revoke(stack, other).json() == {"revoked": True, "name": "phone"}


def test_its_requests_in_flight_end_and_no_one_elses(stack):
    t, other = stack.token("laptop"), stack.token("phone")
    stack.fake.set(slots=2, decode_tps=20, answer_tokens=80)                # both answered at once
    mine, theirs = background(stack, t), background(stack, other)
    answering(stack, "laptop", "phone")
    assert revoke(stack, t).status_code == 200
    mine.join(5)
    assert not mine.is_alive() and mine.out["status"] == 200        # it had started: it ends with an error in the stream
    assert b"cancelled by the gateway: this request's API key revoked itself" in mine.out["body"]
    assert not mine.out["body"].rstrip().endswith(b"data: [DONE]")
    stack.fake.set(decode_tps=400)
    theirs.join(20)
    assert theirs.out["status"] == 200 and theirs.out["body"].rstrip().endswith(b"data: [DONE]")
    stack.recorded(mine.out["rid"])
    stack.recorded(theirs.out["rid"])
    outcomes = {r["rid"]: r["outcome"] for r in stack.con.execute("SELECT rid, outcome FROM requests")}
    assert (outcomes[mine.out["rid"]], outcomes[theirs.out["rid"]]) == ("cancelled", "ok")


def test_a_request_still_sending_its_body_is_refused(stack):
    """A request let in before the token revoked itself, whose body was still arriving (so not yet in flight to be
    cancelled), is refused once the body is in."""
    t = stack.token("laptop")
    body = json.dumps(chat()).encode()
    s = socket.create_connection(("127.0.0.1", stack.openai_port))
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + t.encode() +
              b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body[:10])
    time.sleep(0.3)
    assert revoke(stack, t).status_code == 200
    s.sendall(body[10:])
    s.settimeout(5)
    out = b""
    while b"revoked" not in out:
        chunk = s.recv(65536)
        if not chunk:
            break
        out += chunk
    s.close()
    assert out.startswith(b"HTTP/1.1 401") and b"this API key was revoked" in out
    assert not [x for x in stack.fake.state.seen if x["path"] == "/v1/chat/completions"]


# ------------------------------------------------------------------------------------------------- an old secret

def test_an_old_secret_in_its_grace_revokes_only_itself(stack):
    """A token rotated with a grace (it moved to a new computer, say): `fieldbook uninstall` on the old computer calls
    this with the old secret.  That secret ends; the token and its new secret go on (the whole token was revoked, the
    new secret with it).  The new secret revokes the token."""
    old = stack.token("laptop")
    tid = tokens.find(stack.con, "laptop")["id"]
    _, new = tokens.rotate(stack.con, stack.pepper, "laptop", grace_s=24 * 3600)
    stack.reload()
    assert works(stack, old) and works(stack, new)
    r = revoke(stack, old)
    assert r.status_code == 200 and r.json() == {"revoked": True, "name": "laptop", "secret_only": True}
    r = httpx.get(stack.url + "/v1/models", headers=auth(old))
    assert r.status_code == 401 and "rotated" in r.json()["error"]["message"]
    assert works(stack, new) and tokens.find(stack.con, "laptop")["revoked_at"] is None
    [ev] = db.events(stack.con, 10, kinds=["token.secret"])
    assert ev["summary"] == ("token 'laptop': an old secret, replaced when it was rotated, revoked itself; the token's "
                             "current secret still works")
    assert (ev["actor"], ev["source"], ev["details"]) == ("token:laptop", "127.0.0.1", {"token_id": tid})
    assert db.events(stack.con, 10, kinds=["token.revoke"]) == []
    assert revoke(stack, old).status_code == 401                       # a second time: it no longer works
    assert revoke(stack, new).json() == {"revoked": True, "name": "laptop"}
    assert not works(stack, new)


def test_an_old_secret_rotated_away_a_moment_ago_revokes_only_itself(stack, monkeypatch):
    """Rotated with no grace by the console a moment before, and not read back yet: the old secret is gone already, the
    call gets the record and ends it in the gateway at once; the token goes on with its new secret."""
    async def no_poll():
        return None
    monkeypatch.setattr(stack.gw, "_poll_once", no_poll)               # the gateway has not noticed the rotation
    old = stack.token("laptop")
    other = db.connect(stack.db_path)
    _, new = tokens.rotate(other, stack.pepper, "laptop", grace_s=0)
    other.close()
    r = revoke(stack, old)
    assert r.status_code == 200 and r.json() == {"revoked": True, "name": "laptop", "secret_only": True}
    assert not works(stack, old) and works(stack, new)
    assert tokens.find(stack.con, "laptop")["revoked_at"] is None and db.events(stack.con, 10, kinds=["token.secret"])


def test_an_old_secrets_requests_in_flight_end_and_the_new_ones_go_on(stack):
    old = stack.token("laptop")
    _, new = tokens.rotate(stack.con, stack.pepper, "laptop", grace_s=3600)
    stack.reload()
    stack.fake.set(slots=2, decode_tps=20, answer_tokens=80)
    on_old, on_new = background(stack, old), background(stack, new)
    for _ in range(200):
        if sum(1 for f in stack.control("GET", "/state")["inflight"] if f["first_token_at"]) == 2:
            break
        time.sleep(0.05)
    assert revoke(stack, old).json()["secret_only"] is True
    on_old.join(5)
    assert b"cancelled by the gateway: this request's API key, an old one, revoked itself" in on_old.out["body"]
    stack.fake.set(decode_tps=400)
    on_new.join(20)
    assert on_new.out["status"] == 200 and on_new.out["body"].rstrip().endswith(b"data: [DONE]")


# --------------------------------------------------------------------------------------------------- who may do it

def test_any_valid_token_whatever_its_scopes_on_both_listeners(stack):
    for scope in ("inference", "telemetry", "web", "admin"):
        for url, port in ((stack.url, "openai"), (stack.ollama_url, "ollama")):
            t = stack.token(f"{scope}-{port}", scopes=[scope])
            assert revoke(stack, t, url).json() == {"revoked": True, "name": f"{scope}-{port}"}
            assert httpx.get(url + "/v1/outcrop/status", headers=auth(t)).status_code == 401
    t = stack.token("x")
    assert httpx.get(stack.url + PATH, headers=auth(t)).status_code == 405
    assert httpx.post(stack.url + PATH, headers=auth(t)).status_code == 405
    assert works(stack, t)


def test_never_without_a_usable_token(stack):
    r = httpx.delete(stack.url + PATH)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    assert r.json()["error"]["code"] == "invalid_api_key"
    t = stack.token("laptop")
    stack.set("auth.mode", {"mode": "open", "until": time.time() + 60, "at": time.time()})
    assert httpx.get(stack.url + "/v1/models").status_code == 200              # the API is open
    for url in (stack.url, stack.ollama_url):
        assert httpx.delete(url + PATH).status_code == 401
        assert httpx.delete(url + PATH, headers=auth("sk-anything-at-all")).status_code == 401
    stack.set("auth.mode", {"mode": "enforced"})
    stack.set("ollama.tokenless", {"enabled": True, "addresses": ["127.0.0.1"]})
    assert httpx.get(stack.ollama_url + "/api/tags").status_code == 200        # the token-less option is on
    assert httpx.delete(stack.ollama_url + PATH).status_code == 401
    assert works(stack, t) and tokens.find(stack.con, "laptop")["revoked_at"] is None


def test_only_where_the_token_may_be_used(stack):
    only_ollama, far = stack.token("ol", listeners=["ollama"]), stack.token("far", cidrs=["10.0.0.0/8"])
    r = revoke(stack, only_ollama)
    assert r.status_code == 403 and "port" in r.json()["error"]["message"]
    r = revoke(stack, far)
    assert r.status_code == 403 and "127.0.0.1" in r.json()["error"]["message"]
    assert [tokens.find(stack.con, n)["revoked_at"] for n in ("ol", "far")] == [None, None]
    assert revoke(stack, only_ollama, stack.ollama_url).status_code == 200


def test_two_valid_tokens_in_one_request_revoke_neither(stack):
    """Authorization and x-api-key with two different valid tokens: which one is calling is not clear, so neither is
    revoked.  The same token twice: that token.  Two secrets of one rotated token: a 400 too, since which one acts must
    not depend on the headers' order (the current one revokes the token; an old one ends only itself).  A token beside
    a value that is no token: a
    401, as on the status endpoint, so that a guess beside one's own token cannot tell whether it hit."""
    a, b, c = stack.token("a"), stack.token("b"), stack.token("c")
    r = httpx.delete(stack.url + PATH, headers={"Authorization": f"Bearer {a}", "x-api-key": b})
    assert r.status_code == 400 and "two different API keys" in r.json()["error"]["message"]
    assert works(stack, a) and works(stack, b)
    assert httpx.delete(stack.url + PATH, headers={"Authorization": f"Bearer {a}", "x-api-key": a}).json()["name"] == "a"
    for pair in (("sk-no-token-at-all", b), (b, "sk-no-token-at-all")):
        r = httpx.delete(stack.url + PATH, headers={"Authorization": f"Bearer {pair[0]}", "x-api-key": pair[1]})
        assert r.status_code == 401 and works(stack, b)
    _, c2 = tokens.rotate(stack.con, stack.pepper, "c", grace_s=60)
    stack.reload()
    r = httpx.delete(stack.url + PATH, headers={"Authorization": f"Bearer {c2}", "x-api-key": c})   # the current one first
    assert r.status_code == 400 and works(stack, c) and works(stack, c2)


def test_a_browser_page_on_an_allowed_origin_may_revoke_its_token(stack):
    """The gateway answers the CORS preflight itself: for an origin listed for CORS it allows DELETE on this path, on both
    ports, and on no other (it allowed GET and POST only, so a browser app could never send it)."""
    stack.set("cors.origins", ["https://app.example"])
    pre = {"Origin": "https://app.example", "Access-Control-Request-Method": "DELETE",
           "Access-Control-Request-Headers": "authorization"}
    for url in (stack.url, stack.ollama_url):
        r = httpx.options(url + PATH, headers=pre)
        assert r.status_code == 204 and r.headers["access-control-allow-methods"] == "GET, POST, DELETE, OPTIONS"
    assert "DELETE" not in httpx.options(stack.url + "/v1/responses/resp_1", headers=pre).headers["access-control-allow-methods"]
    assert httpx.options(stack.url + PATH, headers={**pre, "Origin": "https://elsewhere.example"}).status_code == 403
    t = stack.token("web-app")
    r = httpx.delete(stack.url + PATH, headers={**auth(t), "Origin": "https://app.example"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "https://app.example"


# ----------------------------------------------------------------------------------------------- answered at once

def test_answered_during_a_hold_with_no_flight_and_no_limit_of_the_token(stack):
    """Never held, and none of the token's limits is used or needed: not its requests a minute or at once (its one
    request runs), not the status endpoint's own (spent).  No row in the request log, nothing in flight for it."""
    one = stack.token("one", rpm=1, concurrency=1)
    stack.fake.set(decode_tps=20, answer_tokens=80)
    th = background(stack, one)
    answering(stack, "one")
    codes = [httpx.get(stack.url + "/v1/outcrop/status", headers=auth(one)).status_code for _ in range(15)]
    assert 429 in codes                                                     # the status's own limit is spent
    hold = stack.control("POST", "/hold", {"reason": "switching to speed", "max_s": 30})
    before = dict(stack.gw.counts)
    t0 = time.time()
    r = revoke(stack, one)
    assert r.status_code == 200 and time.time() - t0 < 1.0
    th.join(5)
    assert b"revoked itself" in th.out["body"]
    stack.control("POST", "/release", {"hold_id": hold["hold_id"]})
    for _ in range(50):
        if not stack.control("GET", "/state")["inflight"]:
            break
        time.sleep(0.05)
    assert stack.control("GET", "/state")["inflight"] == [] and stack.gw.counts["requests"] == before["requests"]
    stack.flush()
    assert stack.con.execute("SELECT count(*) FROM requests WHERE path=?", (PATH,)).fetchone()[0] == 0


def test_health_and_the_status_list_the_feature(stack):
    t = stack.token()
    for url in (stack.url, stack.ollama_url):
        assert httpx.get(url + "/health").json()["features"] == ["status", "self-revoke", "pairing", "ca", "switch"]
    st = httpx.get(stack.url + "/v1/outcrop/status", headers=auth(t)).json()
    assert st["server"]["features"] == ["status", "self-revoke", "pairing", "ca", "switch"]


# ------------------------------------------------------------------------------------------------------ failures

def test_revoked_meanwhile_by_the_console_is_a_401(stack, monkeypatch):
    """Revoked by the console or `outcrop` a moment before, before the gateway read it: a 401, as a moment later."""
    async def no_poll():
        return None
    monkeypatch.setattr(stack.gw, "_poll_once", no_poll)            # the gateway has not noticed yet
    t = stack.token("laptop")
    other = db.connect(stack.db_path)                               # as the console would
    tokens.revoke(other, "laptop", by="dev", reason="lost")
    other.close()
    r = revoke(stack, t)
    assert r.status_code == 401 and "revoked" in r.json()["error"]["message"]
    assert not works(stack, t)                                      # and now the gateway knows
    assert [e["actor"] for e in db.events(stack.con, 10, kinds=["token.revoke"])] == ["dev"]


def test_a_database_that_cannot_be_written_is_a_503_and_the_token_still_works(stack, monkeypatch):
    t = stack.token("laptop")
    real = tokens.revoke

    def locked(*a, **kw):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(tokens, "revoke", locked)
    r = revoke(stack, t)
    assert r.status_code == 503 and r.headers["retry-after"] == "5"
    assert "could not be revoked" in r.json()["error"]["message"]
    assert works(stack, t) and tokens.find(stack.con, "laptop")["revoked_at"] is None
    monkeypatch.setattr(tokens, "revoke", real)
    assert revoke(stack, t).status_code == 200 and not works(stack, t)


def test_refused_at_once_even_when_the_reload_fails(stack, monkeypatch):
    """The gateway marks the token revoked, or the old secret ended, in what it holds as soon as its write is done
    (TokenCache.mark_revoked, mark_ended): a request after it is refused even when the reload that would read the
    database back fails: this test fails without them."""
    t = stack.token("laptop")
    old = stack.token("phone")
    _, new = tokens.rotate(stack.con, stack.pepper, "phone", grace_s=3600)
    stack.reload()

    async def failing_reload():
        return False                                # as when the database cannot be read
    monkeypatch.setattr(stack.gw, "reload", failing_reload)
    assert revoke(stack, t).status_code == 200
    r = httpx.get(stack.url + "/v1/models", headers=auth(t))
    assert r.status_code == 401 and "revoked" in r.json()["error"]["message"]
    assert revoke(stack, old).json()["secret_only"] is True
    r = httpx.get(stack.url + "/v1/models", headers=auth(old))
    assert r.status_code == 401 and "rotated" in r.json()["error"]["message"]
    assert works(stack, new)


def test_the_current_and_an_old_key_of_one_token_together_revoke_nothing(stack):
    """Both keys of one rotated token in one request (the old one in a variable left over on the computer the token
    moved from): which would be revoked must not depend on the headers' order, so neither is (a 400, as for two
    tokens)."""
    old = stack.token("laptop")
    _, new = tokens.rotate(stack.con, stack.pepper, "laptop", grace_s=24 * 3600)
    stack.reload()
    for a, b in ((new, old), (old, new)):
        r = revoke(stack, a, **{"x-api-key": b})
        assert r.status_code == 400, r.text
    assert works(stack, old) and works(stack, new) and tokens.find(stack.con, "laptop")["revoked_at"] is None
