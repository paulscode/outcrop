"""The fake engine (fakestrata/server.py) itself: the parts the tests and the dev stack lean on."""
import json
import threading
import time

import httpx
import pytest

from fakestrata.server import FIX, WORK_KEYS, FakeStrata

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


def last_chunk(chunks) -> dict:
    """The final chunk: usage and the engine's timings."""
    return next(c for c in reversed(chunks) if "usage" in c)


def cached(chunks) -> int:
    c = last_chunk(chunks)
    assert c["timings"]["cache_n"] == c["usage"]["prompt_tokens_details"]["cached_tokens"]
    assert c["timings"]["prompt_n"] == c["usage"]["prompt_tokens"] - c["timings"]["cache_n"]
    return c["timings"]["cache_n"]


def in_background(fake, path="/v1/chat/completions", **body) -> threading.Thread:
    body = {"model": "m", "messages": [{"role": "user", "content": "hi"}], **body}
    th = threading.Thread(target=lambda: httpx.post(fake.url + path, json=body, timeout=60), daemon=True)
    th.start()
    return th


def until(get, ok, timeout=10.0):
    end = time.time() + timeout
    while True:
        v = get()
        if ok(v):
            return v
        assert time.time() < end, v
        time.sleep(0.02)


def live(fake) -> dict:
    return httpx.get(fake.url + "/metrics").json()["live"]


def work(fake) -> dict:
    return httpx.get(fake.url + "/v1/telemetry").json()["work"]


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


# ------------------------------------------------------------------------------------------- the work, as reported

def test_by_default_it_reports_the_recorded_engine(fake):
    fx = json.loads((FIX / "metrics.json").read_text())
    m = httpx.get(fake.url + "/metrics").json()
    for k in ("conversation_cache_slots", "conversation_cache_mib", "conversation_cache_min_free_mib", "prefill_cap"):
        assert m["engine"][k] == fx["engine"][k]
    assert m["conversation_cache"] == fx["conversation_cache"] and m["hardware"]["ram_total"] == fx["hardware"]["ram_total"]
    assert m["live"]["state"] == "idle" and m["live"]["prompt_read"] is None and m["live"]["queued"] == 0
    w = work(fake)
    assert (w["slots_requested"], w["slots_effective"], w["active"], w["queued"], w["requests"]) == (1, 1, 0, 0, [])


def test_slots_are_worked_on_at_once_and_the_rest_wait_their_turn(fake):
    fake.set(slots=2, decode_tps=20, answer_tokens=20)                  # a second an answer
    threads = []
    for _ in range(3):
        threads.append(in_background(fake))
        time.sleep(0.1)
    w = until(lambda: work(fake), lambda w: w["active"] == 2 and w["queued"] == 1)
    assert w["slots_effective"] == 2 and [r["state"] for r in w["requests"]] == ["admitted", "admitted", "queued"]
    assert all(set(r) == set(WORK_KEYS) for r in w["requests"])
    a, b, q = w["requests"]
    assert {a["slot"], b["slot"]} == {0, 1} and a["admitted_at"] and b["admitted_at"] and a["generated"] is not None
    assert q["slot"] is None and q["admitted_at"] is None and q["queued_at"] > b["queued_at"] and q["prompt_tokens"]
    assert live(fake)["queued"] == 1
    for th in threads:
        th.join(30)
    until(lambda: work(fake), lambda w: w["active"] == 0 and w["requests"] == [])


def test_a_prompt_is_read_in_chunks_and_what_is_read_shows_only_when_a_chunk_is_done(fake):
    fake.set(prefill_cap=1000, first_delay_s=0.6, decode_tps=50, answer_tokens=25, think_tokens=10)
    th = in_background(fake, messages=[{"role": "user", "content": "x" * 16000}], stream=True)   # about 4,000 tokens
    first = until(lambda: live(fake), lambda v: v["state"] == "reading")
    total = first["prompt_tokens"]
    assert total > 4000 and first["prompt_read"] is None and first["prompt_total"] is None
    assert first["phase"] == "reading the prompt" and first["prefill_tok_s_mean"] is None and first["elapsed_s"] >= 0
    assert work(fake)["requests"][0]["prompt_tokens"] == total
    read, v, end = set(), first, time.time() + 20
    while v["state"] == "reading" and time.time() < end:
        if v["prompt_read"] is not None:
            read.add(v["prompt_read"])
            assert v["prompt_total"] == total and v["prefill_tok_s_mean"] > 0
            # only there: the engine's list leaves it null, as the recorded engine does (fixtures/live_snaps.json)
            assert all(r["prompt_read"] is None for r in work(fake)["requests"])
        v = live(fake)
    assert read and all(n % 1000 == 0 or n == total for n in read), read             # whole chunks, then the rest
    v = until(lambda: live(fake), lambda v: v["state"] != "generating" or v["generated"] > 12)
    if v["state"] == "generating":
        assert v["phase"] == "answering" and v["tok_s_mean"] > 0 and v["prompt_read"] is None
    th.join(30)


def test_cache_and_memory_figures_are_settable(fake):
    fake.set(cache_slots=4, cache_budget_mib=8192, ram_total_gib=32, prefill_cap=2048)
    m = httpx.get(fake.url + "/metrics").json()
    e, cc = m["engine"], m["conversation_cache"]
    assert (e["conversation_cache_slots"], e["conversation_cache_mib"], e["prefill_cap"]) == (4, 8192, 2048)
    assert e["conversation_cache_min_free_mib"] == 2560
    assert (cc["slots"], cc["budget_mib"]) == (4, 8192)
    assert m["hardware"]["ram_total"] == 32 << 30 and httpx.get(fake.url + "/v1/telemetry").json()["ram"]["total"] == 32 << 30


def test_requests_are_counted_by_path(fake):
    for _ in range(3):
        httpx.get(fake.url + "/metrics")
    httpx.get(fake.url + "/v1/telemetry?x=1")
    assert fake.state.hits["/metrics"] == 3 and fake.state.hits["/v1/telemetry"] == 1


def test_an_answer_ends_with_the_timings_the_recorded_engine_sends(fake):
    recorded = json.loads(next(ln[6:] for ln in reversed((FIX / "long_stream.txt").read_text().splitlines())
                               if '"timings"' in ln))["timings"]
    t = last_chunk(stream_chat(fake, [{"role": "user", "content": "hi"}]))["timings"]
    assert set(t) == set(recorded) and t["predicted_ms"] > 0 and t["predicted_n"] == 12


# ------------------------------------------------------------------------------------------------ prefix reuse

def test_no_reuse_by_default(fake):
    msgs = [{"role": "user", "content": "q" * 4000}]
    assert cached(stream_chat(fake, msgs)) == 0 and cached(stream_chat(fake, msgs)) == 0
    r = httpx.post(fake.url + "/v1/messages", json={"model": "m", "max_tokens": 5, "messages": msgs}).json()
    assert set(r["usage"]) == {"input_tokens", "output_tokens"}


def test_a_conversation_is_read_only_from_where_it_changed(fake):
    fake.set(cache=True, cache_slots=2, prefill_tps=20000)
    turn1 = [{"role": "system", "content": "s" * 8000}, {"role": "user", "content": "first question"}]
    one = stream_chat(fake, turn1)
    assert cached(one) == 0
    turn2 = turn1 + [{"role": "assistant", "content": "an answer"}, {"role": "user", "content": "second question"}]
    two = stream_chat(fake, turn2)
    assert cached(two) > 1990                                           # the system message and the first question
    assert last_chunk(two)["timings"]["prompt_ms"] < last_chunk(one)["timings"]["prompt_ms"] / 5
    r = httpx.post(fake.url + "/v1/messages", json={"model": "m", "max_tokens": 5, "messages": turn2 + [
        {"role": "assistant", "content": "more"}, {"role": "user", "content": "third question"}]}).json()
    u = r["usage"]
    assert u["cache_read_input_tokens"] > cached(two) and u["input_tokens"] > 0
    cc = httpx.get(fake.url + "/metrics").json()["conversation_cache"]
    assert cc["enabled"] is True and cc["parked"] == 0                  # one conversation, in use
    for name in ("b", "c"):
        stream_chat(fake, [{"role": "user", "content": name * 400}])
    assert httpx.get(fake.url + "/metrics").json()["conversation_cache"]["parked"] == 2
    stream_chat(fake, [{"role": "user", "content": "d" * 400}])             # cache_slots + 1 are kept: the first goes
    assert httpx.get(fake.url + "/metrics").json()["conversation_cache"]["parked"] == 2
    assert cached(stream_chat(fake, turn2)) == 0


@pytest.mark.parametrize("before, after", [(True, False), (False, True)])
def test_a_change_of_thinking_reuses_nothing(fake, before, after):
    """Measured on the real engine both ways; the clients of this server rely on it."""
    fake.set(cache=True)
    msgs = [{"role": "user", "content": "q" * 4000}]
    stream_chat(fake, msgs, chat_template_kwargs={"enable_thinking": before})
    assert cached(stream_chat(fake, msgs, chat_template_kwargs={"enable_thinking": after})) == 0
    assert cached(stream_chat(fake, msgs, chat_template_kwargs={"enable_thinking": after})) > 990


def test_the_cache_counts_its_parks_restores_and_evictions_within_its_budget(fake):
    fake.set(cache=True, cache_slots=4, cache_budget_mib=4)     # about two parked conversations of ~100 tokens
    one = [{"role": "user", "content": "a" * 400}]

    def cache():
        return httpx.get(fake.url + "/metrics").json()["conversation_cache"]
    stream_chat(fake, one)
    assert {k: cache()[k] for k in ("parked", "parks", "restores", "evictions", "bytes")} == \
        {"parked": 0, "parks": 0, "restores": 0, "evictions": 0, "bytes": 0}
    stream_chat(fake, [{"role": "user", "content": "b" * 400}])            # parks the first
    assert cached(stream_chat(fake, one)) > 100                            # brings it back, parks the second
    for c in "cd":                                                         # the third parked one is over the budget
        stream_chat(fake, [{"role": "user", "content": c * 400}])
    cc = cache()
    assert (cc["parked"], cc["parks"], cc["restores"], cc["evictions"]) == (2, 4, 1, 1)
    assert 2 * 100 * 17_000 < cc["bytes"] <= 4 << 20 and cc["slots"] == 4


def test_a_request_is_listed_once_its_prompt_is_counted(fake):
    """As the real engine: queued_at is when the request was read and its prompt counted (off by default)."""
    fake.set(queue_delay_s=0.3, count_tps=10000, decode_tps=20, answer_tokens=40)
    t0 = time.time()
    th = in_background(fake, messages=[{"role": "user", "content": "c" * 20000}])           # ~5,000 tokens: 0.5 s more
    assert until(lambda: work(fake), lambda w: w["requests"] != [])["requests"][0]["queued_at"] - t0 > 0.75
    fake.set(decode_tps=2000)
    th.join(30)
