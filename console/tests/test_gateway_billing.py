"""Claude Code's per-session billing line is dropped from an Anthropic request's system prompt (gateway/bodies.py
drop_billing_line), and from nothing else."""
import json

import httpx
import pytest

from conftest import chat
from outcrop.gateway import bodies

BILL = "x-anthropic-billing-header: cc_version=2.1.37.e3f; cc_entrypoint=cli; cch=0a1b2;"
OTHER = "x-anthropic-billing-header: cc_version=2.1.38.77c; cc_entrypoint=sdk-ts; cch=9f8e7;"
SYS = "You are Claude Code, Anthropic's official CLI for Claude."


def auth(t):
    return {"Authorization": f"Bearer {t}"}


def messages(system, **kw):
    return {"model": "m", "max_tokens": 16, "system": system, "messages": [{"role": "user", "content": "hi"}], **kw}


def sent(req: dict, anthropic: bool = True) -> dict:
    """What the gateway passes on for this body."""
    return json.loads(bodies.inspect(json.dumps(req).encode(), False, False, anthropic).body)


def block(text, **kw):
    return {"type": "text", "text": text, **kw}


# ---------------------------------------------------------------------------------------------------------- the rule

def test_dropped_as_the_first_block():
    s = bodies.inspect(json.dumps(messages([block(BILL), block(SYS)])).encode(), False, False, True)
    assert s.removed_billing and json.loads(s.body)["system"] == [block(SYS)]
    # surrounding whitespace in the block, and a line without the optional pairs after the first
    assert sent(messages([block(f"  {BILL}\n"), block(SYS)]))["system"] == [block(SYS)]
    assert sent(messages([block("x-anthropic-billing-header: cc_version=1;"), block(SYS)]))["system"] == [block(SYS)]


def test_dropped_as_the_first_line_of_a_string():
    assert sent(messages(f"{BILL}\n{SYS}\nMore."))["system"] == f"{SYS}\nMore."
    assert sent(messages(f"{BILL}\r\n{SYS}"))["system"] == SYS


def test_later_blocks_keep_their_cache_control():
    cc = {"type": "ephemeral"}
    req = messages([block(BILL), block(SYS), block("the rest", cache_control=cc)],
                   messages=[{"role": "user", "content": [block("hi", cache_control=cc)]}])
    out = sent(req)
    assert out["system"] == [block(SYS), block("the rest", cache_control=cc)]
    assert out["messages"] == req["messages"]


@pytest.mark.parametrize("system", [
    [block(SYS), block(BILL)],                                    # not first
    [block(SYS), block(BILL), block(SYS)],
    [block(f"{BILL}\n{SYS}"), block(SYS)],                        # the block has more text
    [block(f"{SYS} {BILL}"), block(SYS)],
    [block(BILL)],                                                # nothing after it
    [block("x-anthropic-billing-header: cc_version=2.1.37;\ncc_entrypoint=cli;"), block(SYS)],   # two lines
    [block(BILL, cache_control={"type": "ephemeral"}), block(SYS)],   # a field besides type and text
    [{"type": "note", "text": BILL}, block(SYS)],
    [BILL, block(SYS)],                                           # not a block
    f"{SYS}\n{BILL}",                                             # not the first line
    f"{BILL} {SYS}",                                              # more on its line
    BILL,                                                         # no line after it
    f"{BILL}\n  \n",
    f"\n{BILL}\n{SYS}",
])
def test_kept_anywhere_else(system):
    assert sent(messages(system))["system"] == system


@pytest.mark.parametrize("line", [
    "x-anthropic-billing-header:",                                # no pairs
    "x-anthropic-billing-header: cc_version=2.1.37",              # a pair without its ;
    "x-anthropic-billing-header: cc_version=2.1.37; and more",    # text that is no pair
    "x-anthropic-billing-header: cc version=1;",                  # a space in a key
    "x-anthropic-billing-header: cc_version=2 1;",                # a space in a value
    "x-anthropic-billing-header: =1;",                            # no key
    "X-Anthropic-Billing-Header: cc_version=2.1.37;",             # another case
    "x-anthropic-billing-headers: cc_version=2.1.37;",
    "anthropic-billing-header: cc_version=2.1.37;",
    "note: x-anthropic-billing-header: cc_version=2.1.37;",
])
def test_near_misses_are_kept(line):
    assert sent(messages([block(line), block(SYS)]))["system"] == [block(line), block(SYS)]
    assert sent(messages(f"{line}\n{SYS}"))["system"] == f"{line}\n{SYS}"


def test_only_for_anthropic_bodies_and_only_the_system_prompt():
    req = messages([block(BILL), block(SYS)])
    s = bodies.inspect(json.dumps(req).encode(), False, False, False)
    assert not s.removed_billing and json.loads(s.body) == req
    msgs = [{"role": "user", "content": [block(BILL), block("hi")]}, {"role": "user", "content": f"{BILL}\nhi"}]
    req = messages(SYS, messages=msgs)
    raw = json.dumps(req).encode()
    s = bodies.inspect(raw, False, False, True)
    assert s.body is raw and not s.removed_billing


# --------------------------------------------------------------------------------------------- through the gateway

def last_seen(stack, path):
    return [x for x in stack.fake.state.seen if x["path"].split("?")[0] == path][-1]


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/messages/count_tokens", "/v1/v1/messages"])
def test_the_engine_never_sees_it(stack, path):
    t = stack.token()
    for system, want in (([block(BILL), block(SYS)], [block(SYS)]), (f"{BILL}\n{SYS}", SYS)):
        r = httpx.post(stack.url + path, json=messages(system), headers=auth(t))
        assert r.status_code == (404 if path.startswith("/v1/v1/") else 200), r.text   # the fake has no /v1/v1
        assert last_seen(stack, path)["system"] == want


def test_two_sessions_give_the_engine_the_same_prompt(stack):
    t = stack.token()
    seen = []
    for line in (BILL, OTHER):
        for stream in (False, True):
            r = httpx.post(stack.url + "/v1/messages", headers=auth(t),
                           json=messages([block(line), block(SYS, cache_control={"type": "ephemeral"})], stream=stream))
            assert r.status_code == 200
            seen.append(last_seen(stack, "/v1/messages")["body_sha256"])
    assert seen[0] == seen[2] and seen[1] == seen[3] and seen[0] != seen[1]     # differ only in stream


def test_kept_on_the_openai_and_ollama_routes(stack):
    t = stack.token()
    system = [block(BILL), block(SYS)]
    r = httpx.post(stack.url + "/v1/chat/completions", json=chat(system=system), headers=auth(t))
    assert r.status_code == 200 and last_seen(stack, "/v1/chat/completions")["system"] == system
    msgs = [{"role": "system", "content": f"{BILL}\n{SYS}"}, {"role": "user", "content": "hi"}]
    r = httpx.post(stack.ollama_url + "/api/chat", json={"model": "m", "messages": msgs, "stream": False},
                   headers=auth(t))
    assert r.status_code == 200
    assert last_seen(stack, "/v1/chat/completions")["messages"][0]["content"] == f"{BILL}\n{SYS}"
