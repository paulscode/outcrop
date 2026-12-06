"""Live words (internal plan §3.1): the newest words of an answer, sent by the gateway to the console as they stream
past, only for the console's own token or a token whose owner chose to show its words live; kept nowhere."""
import json
import time

import httpx
import pytest
from conftest import chat

from outcrop.common import tokens
from outcrop.gateway import streams


def sse(*objs) -> bytes:
    return b"".join(b"data: " + json.dumps(o).encode() + b"\n\n" for o in objs)


def test_the_parser_keeps_the_tails_of_thinking_and_answer_in_every_dialect():
    p = streams.Parser("openai", "chat", "text/event-stream")
    p.words = streams.Words()
    p.feed(sse({"choices": [{"delta": {"reasoning_content": "Let me think. "}}]},
               {"choices": [{"delta": {"content": "Hello"}}]}, {"choices": [{"delta": {"content": " there"}}]},
               {"choices": [{"delta": {"tool_calls": [{"function": {"name": "read_file", "arguments": "{\"pa"}}]}}]},
               {"choices": [{"delta": {"tool_calls": [{"function": {"arguments": "th\": 1}"}}]}}]}))
    w = p.words.snapshot()
    assert w["thinking"] == "Let me think. " and w["answer"] == "Hello there"
    assert w["tool"]["name"] == "read_file" and w["tool"]["chars"] == len('{"path": 1}')

    a = streams.Parser("anthropic", "messages", "text/event-stream")
    a.words = streams.Words()
    a.feed(sse({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}},
               {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi"}},
               {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "web_search"}},
               {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{\"q\":"}}))
    assert a.words.snapshot() == {"thinking": "hmm", "answer": "Hi", "tool": {"name": "web_search", "chars": 5, "args": "{\"q\":"}}

    r = streams.Parser("responses", "responses", "text/event-stream")
    r.words = streams.Words()
    r.feed(sse({"type": "response.reasoning_text.delta", "delta": "x"}, {"type": "response.output_text.delta", "delta": "y"}))
    assert (r.words.thinking, r.words.answer) == ("x", "y")

    o = streams.Parser("ollama", "ollama-chat", "application/x-ndjson")
    o.words = streams.Words()
    o.feed(b'{"message": {"thinking": "t"}}\n{"message": {"content": "c"}}\n')
    assert (o.words.thinking, o.words.answer) == ("t", "c")


def test_a_long_answer_keeps_only_its_newest_words_from_the_start_of_one():
    w = streams.Words()
    w.say("word " * 400)
    assert len(w.answer) <= streams.Words.MAX and w.answer.startswith("word")


def test_a_parser_without_words_keeps_none():
    p = streams.Parser("openai", "chat", "text/event-stream")
    p.feed(sse({"choices": [{"delta": {"content": "Hello"}}]}))
    assert p.words is None and p.stats.answer_tokens == 1


@pytest.fixture
def heard(stack):
    got = []
    real = stack.gw.hub.publish

    def publish(etype, /, **data):
        got.append((etype, data))
        real(etype, **data)
    stack.gw.hub.publish = publish
    yield got
    stack.gw.hub.publish = real


def ask(stack, token):
    r = httpx.post(stack.url + "/v1/chat/completions", json=chat(stream=True), headers={"Authorization": f"Bearer {token}"},
                   timeout=30)
    assert r.status_code == 200
    return r


def texts(heard, final=False):
    if final:                        # the gateway ends a request just after its client has the whole answer
        deadline = time.time() + 5
        while time.time() < deadline and not any(e == "request.text" and d.get("final") for e, d in heard):
            time.sleep(0.05)
    return [d for e, d in heard if e == "request.text"]


def test_only_a_token_that_shows_its_words_live_sends_them(stack, heard):
    plain = stack.token("plain")
    ask(stack, plain)
    assert texts(heard) == []                                    # an app's words stay between it and its user
    watched = stack.token("watched")
    tokens.update(stack.con, "watched", live_words=True)
    stack.reload()
    ask(stack, watched)
    got = texts(heard, final=True)
    assert got and got[-1]["final"] is True and (got[-1]["answer"] or got[-1]["thinking"])
    assert not [e for e in stack.gw.hub.recent if e["type"] == "request.text"]     # passed on, never kept
    # turned off: no more
    tokens.update(stack.con, "watched", live_words=False)
    stack.reload()
    heard.clear()
    ask(stack, watched)
    assert texts(heard) == []


def test_the_consoles_own_token_always_sends_its_words(stack, heard):
    _, plain = tokens.create(stack.con, stack.pepper, "console-chat", kind="console", scopes=["inference"])
    stack.reload()
    ask(stack, plain)
    assert texts(heard)
