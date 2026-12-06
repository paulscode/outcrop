"""The console's side of live words (internal plan §3.1): the gateway's request.text goes to the `words` topic alone (never
to `requests`, never into the request records), the last answer's words stay 10 minutes (D2), and an option turned off
takes them away."""
import time

from outcrop.console import live as L


def make():
    lv = L.Live.__new__(L.Live)
    lv.words_live, lv.words_last = {}, None
    lv.inflight, lv.recent_requests, lv.alerts = {}, [], None
    lv.sent = []
    lv.publish = lambda topic, data, keep=True: lv.sent.append((topic, data))
    return lv


def test_words_go_to_their_own_topic_only():
    lv = make()
    lv._gateway_event({"type": "request.start", "rid": "r1", "app": "Claude Code"})
    lv.sent.clear()
    lv._gateway_event({"type": "request.text", "rid": "r1", "thinking": "", "answer": "Hello", "tool": None})
    assert lv.sent == [("words", lv.words_live["r1"])] and lv.sent[0][1]["answer"] == "Hello"
    assert not any(t == "requests" for t, _ in lv.sent)
    lv._gateway_event({"type": "request.end", "rid": "r1", "ended_at": time.time(), "app": "Claude Code"})
    assert [t for t, _ in lv.sent] == ["words", "words", "requests"]       # the end's words note, then the end itself
    st = lv.words_state()
    assert st["live"] == [] and st["last"]["answer"] == "Hello" and st["last"]["app"] == "Claude Code"


def test_the_last_answer_rests_ten_minutes_and_gone_takes_it_away():
    lv = make()
    lv._on_words({"rid": "r2", "answer": "old", "thinking": ""})
    lv._words_ended("r2", {"ended_at": time.time() - L.WORDS_REST_S - 1})
    assert lv.words_state()["last"] is None
    lv._on_words({"rid": "r3", "answer": "x", "thinking": ""})
    lv._on_words({"rid": "r3", "gone": True})
    assert lv.words_state() == {"live": [], "last": None} and lv.sent[-1][1] == {"rid": "r3", "gone": True}
