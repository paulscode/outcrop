"""The fake engine (fakestrata/server.py) itself: the parts the tests and the dev stack lean on."""
import json

import httpx
import pytest

from fakestrata.server import FakeStrata

TOOLS = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]


@pytest.fixture
def fake():
    f = FakeStrata().start()
    try:
        yield f
    finally:
        f.stop()


def stream_chat(fake, messages, **kw) -> list[dict]:
    """The chunks of a streamed chat answer."""
    body = {"model": "m", "stream": True, "messages": messages, **kw}
    with httpx.stream("POST", fake.url + "/v1/chat/completions", json=body, timeout=20) as r:
        assert r.status_code == 200
        data = [ln[6:] for ln in r.iter_lines() if ln.startswith("data: ") and ln != "data: [DONE]"]
    return [json.loads(x) for x in data]


def calls_in(chunks) -> list[dict]:
    return [tc["function"] for c in chunks for ch in c.get("choices") or []
            for tc in (ch.get("delta") or {}).get("tool_calls") or []]


def text_in(chunks) -> str:
    return "".join((ch.get("delta") or {}).get("content") or "" for c in chunks for ch in c.get("choices") or [])


# ----------------------------------------------------------------------------------------------- calls on cue

def test_calls_on_cue_come_from_the_persons_message_after_an_agents_own(fake):
    """An agent harness adds user messages of its own after the person's (the folder, reminders): the cue is still the
    person's message, for every round of the turn, and an answer ends the turn."""
    cue = {"role": "user", "content": 'look it up [[call web_search {"query": "basalt"}]]'}
    harness = {"role": "user", "content": "<system-reminder>the folder is /work</system-reminder>"}
    got = calls_in(stream_chat(fake, [cue, harness], tools=TOOLS))
    assert got == [{"name": "web_search", "arguments": '{"query": "basalt"}'}]
    call = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": got[0]}]}
    result = {"role": "tool", "tool_call_id": "c1", "content": "three results about basalt"}
    chunks = stream_chat(fake, [cue, harness, call, result, harness], tools=TOOLS)
    assert not calls_in(chunks) and "three results about basalt" in text_in(chunks)
    answer = {"role": "assistant", "content": "Answer from the tools [1]."}
    chunks = stream_chat(fake, [cue, harness, call, result, answer, {"role": "user", "content": "thanks"}, harness],
                         tools=TOOLS)
    assert not calls_in(chunks) and text_in(chunks)
