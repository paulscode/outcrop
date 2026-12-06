"""How fast a server reads prompts, and the prompt being read: the reading figures of the Overview (internal plan §3.0).
A server learns its reading speed from its own requests; until then its profile's measured figure stands in; the
prompt's size comes from /v1/telemetry, which has it from the first second (/metrics only after its first chunk)."""
import time

from outcrop.common import db
from outcrop.console import control
from outcrop.console.live import Live


def add(con, preset, prompt, reused, speed, at):
    con.execute("INSERT INTO requests(rid, started_at, listener, auth, method, path, route_class, preset, prompt_tokens, "
                "reused_tokens, prefill_tok_s) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (f"r{at}", at, "openai", "token", "POST", "/v1/chat/completions", "inference", preset, prompt, reused, speed))


def test_the_reading_speed_is_learned_from_requests_that_read_enough(tmp_path):
    control._reading_cache.clear()
    con = db.connect(tmp_path / "c.db")
    now = time.time()
    add(con, "speed", 30000, 29000, 50.0, now - 50)          # read 1,000 new tokens only: teaches nothing
    add(con, "speed", 9000, 0, 310.0, now - 40)
    add(con, "balanced", 9000, 0, 150.0, now - 35)           # another preset's
    add(con, "speed", 20000, 4000, 320.0, now - 30)
    assert control.learned_reading(con, "speed", now) == [320.0, 310.0]
    # fewer than three: the profile's figure stands in, then the bench's, then nothing
    assert control.reading_speed(con, "speed", {}, {"reading_tok_s": 195}, {}) == (195.0, "profile")
    assert control.reading_speed(con, "speed", {"reading_tok_s": 99}, {"reading_tok_s": 195}, {}) == (99.0, "profile")
    assert control.reading_speed(con, "speed", {}, {}, {"doc4k": {"prompt": 181.0}}) == (181.0, "bench")
    assert control.reading_speed(con, "speed", {}, {}, {}) == (None, None)
    add(con, "speed", 8000, 0, 330.0, now - 20)
    control._reading_cache.clear()
    assert control.reading_speed(con, "speed", {}, {"reading_tok_s": 195}, {}) == (320.0, "learned")


def test_the_prompt_being_read_is_sized_from_telemetry():
    lv = Live.__new__(Live)
    lv.engine = {"live": {"state": "reading"}}
    lv.telemetry = {"work": {"requests": [{"state": "admitted", "prompt_tokens": 900, "generated": 12},   # being answered
                                          {"state": "admitted", "prompt_tokens": 27169, "generated": None},
                                          {"state": "admitted", "prompt_tokens": 500, "generated": None}]}}
    assert lv._prompt_size() == 27169 and lv._reading()
    lv.engine = {"live": {"state": "idle"}}
    assert lv._reading()                       # the engine's /metrics not read yet: telemetry says one waits
    lv.telemetry = {"work": {"requests": []}}
    assert not lv._reading() and lv._prompt_size() is None


def test_every_profile_has_a_reading_speed():
    import profiles as PF
    for name in ("m6000-32g", "m6000-64g", "m6000-128g", "m6000x2-32g", "m6000x2-64g", "m6000x2-128g", "gb10-128g"):
        assert PF.compose(name)["profile"]["reading_tok_s"] > 0, name
