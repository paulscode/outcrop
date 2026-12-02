"""GET /v1/outcrop/status: what the server is doing, asked by any valid token (docs/CHAT-API.md, "The server's status").

The gateway answers it itself, beside /health (gateway/app.py Gateway._status): before any body is read, never held during
a switch, with no request record and no event, and not against the token's own limits but within a limit of its own
(state.Limits.check_status).  A token sees its own requests in detail and everyone else's only as counts.

This module keeps what the answer needs between requests (the gateway's own speeds, the recent conversations, the presets)
and works out the parts that take some reasoning: where each request is, how many conversations the engine serves at once
and keeps ready.  Standard library only, except for lib/strata_presets.py (also standard library only).
"""
from __future__ import annotations

import collections
import json
import statistics
import sys

from ..common import config

sys.path.insert(0, str(config.PROJECT / "lib"))
import strata_presets as SP  # noqa: E402

FEATURES = ("status",)          # in /health too, so a client can tell the endpoint exists without asking it
RECENT_S = 300                  # conversations.recent: the last five minutes
BIG_RAM = 48 << 30              # kept_ready: from this much RAM the engine keeps its parked conversations


def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------------------------------------- kept between requests

class Speeds:
    """The gateway's own reading and writing speeds: medians over recent finished requests of the running preset, from the
    engine's timings in each answer (streams.py).  Reading counts only requests that read at least 1,000 new tokens
    (tokens read / time reading), writing only those that wrote at least 50 (tokens written / time writing).  Not the
    engine's running means: those mix in requests that read a few dozen tokens after a reused beginning, which read
    far fewer tokens a second.  Answers without the engine's timings (the Anthropic and Ollama formats) are not counted."""
    MIN_READ, MIN_WRITTEN = 1000, 50
    KEEP, MAX_AGE_S = 32, 3600

    def __init__(self):
        self.reads: collections.deque = collections.deque(maxlen=self.KEEP)     # (at, preset, tokens a second)
        self.writes: collections.deque = collections.deque(maxlen=self.KEEP)

    def add(self, preset: str | None, s, now: float) -> None:
        """One finished answer's figures (streams.Stats)."""
        if s.prompt_tokens is not None and s.reused_tokens is not None and s.prompt_ms:
            read = s.prompt_tokens - s.reused_tokens
            if read >= self.MIN_READ:
                self.reads.append((now, preset, read / (s.prompt_ms / 1000)))
        if s.output_tokens is not None and s.output_tokens >= self.MIN_WRITTEN and s.decode_tok_s:
            self.writes.append((now, preset, s.decode_tok_s))

    def figures(self, preset: str | None, now: float) -> dict:
        def median(q) -> float | None:
            xs = [v for at, p, v in q if p == preset and now - at <= self.MAX_AGE_S]
            return round(statistics.median(xs), 1) if xs else None
        return {"reads_tok_s": median(self.reads), "writes_tok_s": median(self.writes)}


class Recent:
    """The conversations that asked for a generation in the last RECENT_S seconds: (who, which), where who is the token
    (or, for a request without one, its address) and which is the request's prompt_cache_key, else its app (one
    conversation per token and app).  At most MAX are kept; the oldest go first."""
    MAX = 10_000

    def __init__(self):
        self.seen: collections.OrderedDict = collections.OrderedDict()     # (who, which) -> last asked, oldest first

    def note(self, who, which, now: float) -> None:
        k = (who, which)
        self.seen.pop(k, None)
        self.seen[k] = now
        self._trim(now)

    def _trim(self, now: float) -> None:
        while self.seen and (len(self.seen) > self.MAX or next(iter(self.seen.values())) <= now - RECENT_S):
            self.seen.popitem(last=False)

    def counts(self, token_id: str, now: float) -> dict:
        self._trim(now)
        yours = sum(1 for who, _ in self.seen if who == token_id)
        return {"yours": yours, "others": len(self.seen) - yours, "window_s": RECENT_S}


class Presets:
    """The server's presets as the console lists them: presets.json with the settings applied (lib/strata_presets.py
    effective), read again only when the file changes; the boot default from the state file outcrop-boot reads."""

    def __init__(self, path=None, default_file=None):
        self.path = path or config.PRESETS_FILE
        self.default_file = default_file or config.STATE / "default_preset"
        self._seen: dict = {}           # path -> (the file's identity when read, what was read)

    def _cached(self, path, read):
        try:
            st = path.stat()
            ident = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return read(None)
        hit = self._seen.get(path)
        if hit is None or hit[0] != ident:
            hit = self._seen[path] = (ident, read(path))
        return hit[1]

    def get(self) -> tuple[list[dict], str | None]:
        """([{name, model, context, at_once}], the boot default or None)."""
        return self._cached(self.path, self._read), self._cached(self.default_file, self._read_default)

    @staticmethod
    def _read(path) -> list[dict]:
        if path is None:
            return []
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            model_id = str((cfg.get("server") or {}).get("model_id", "qwen3.8-flash-next"))
            out = []
            for name, p in SP.effective(cfg)["presets"].items():
                # the engine answers to the model id and to this alias (strata_presets.render, llama_run)
                out.append({"name": name, "model": f"{model_id}:{name}", "context": _int(p.get("context")),
                            "at_once": _int(p.get("parallel")) or 1})
            return out
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return []

    @staticmethod
    def _read_default(path) -> str | None:
        if path is None:
            return None
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except (OSError, ValueError):
            return None


# ------------------------------------------------------------------------------------------------- from the engine

def engine_kind(health: dict, met: dict | None) -> str:
    """llama.cpp for a dense preset (lib/llama_adapter.py says so in /health and /metrics), else strata."""
    e = (met or {}).get("engine") or {}
    return "llama.cpp" if "llama.cpp" in (health.get("engine"), e.get("engine_kind")) else "strata"


def at_once(met: dict | None, tel: dict | None) -> int:
    """How many requests the engine works on at the same moment: Strata's work.slots_effective, the adapter's
    engine.slots, else 1."""
    for v in (((tel or {}).get("work") or {}).get("slots_effective"), ((met or {}).get("engine") or {}).get("slots")):
        n = _int(v)
        if n and n > 0:
            return n
    return 1


def cache_figures(met: dict | None) -> dict:
    cc = (met or {}).get("conversation_cache") or {}
    return {"slots": _int(cc.get("slots")), "parked": _int(cc.get("parked")), "budget_mib": _int(cc.get("budget_mib"))}


def kept_ready(kind: str, slots: int, met: dict | None) -> int | None:
    """How many conversations can take turns without their prompts being read again.  llama.cpp keeps one per slot.
    Strata keeps its conversation cache's slots plus the conversation in use, but on a server with little RAM it keeps
    no parked conversations (measured on a 32 GB server), and it decides that from figures a client cannot see.  So this
    is a rule of thumb, not the engine's own count: cache slots + 1 with 48 GiB of RAM or more (hardware.ram_total), else
    1.  None when the engine cannot be asked."""
    if kind == "llama.cpp":
        return slots
    if not isinstance(met, dict):
        return None
    cc = met.get("conversation_cache") or {}
    cache_slots = (_int(cc.get("slots")) or 0) if cc.get("enabled", True) else 0
    if cache_slots <= 0:
        return 1
    ram = _num((met.get("hardware") or {}).get("ram_total"))
    if ram is None:
        return None
    return cache_slots + 1 if ram >= BIG_RAM else 1


def engine_reading(met: dict | None, tel: dict | None, slots: int, now: float) -> list[dict]:
    """What the engine says of the prompts it is reading now, the oldest first: their size, what it has read (None until
    it has read its first chunk) and for how long.  With one slot that is /metrics live (the real engine fills in no
    per-request figures in /v1/telemetry); with several, the admitted requests of /v1/telemetry that have written
    nothing yet."""
    if slots <= 1:
        live = (met or {}).get("live") or {}
        if live.get("state") != "reading":
            return []
        el, at = _num(live.get("elapsed_s")), _num((met or {}).get("time"))
        return [{"prompt_tokens": _int(live.get("prompt_tokens")) or _int(live.get("prompt_total")),
                 "prompt_read": _int(live.get("prompt_read")),
                 "reading_for_s": round(max(0.0, now - at + el), 1) if el is not None and at is not None else None}]
    reqs = [r for r in ((tel or {}).get("work") or {}).get("requests") or []
            if isinstance(r, dict) and r.get("state") == "admitted" and not r.get("generated")]
    reqs.sort(key=lambda r: _num(r.get("admitted_at")) or 0.0)
    out = []
    for r in reqs:
        since = _num(r.get("admitted_at"))
        out.append({"prompt_tokens": _int(r.get("prompt_tokens")), "prompt_read": _int(r.get("prompt_read")),
                    "reading_for_s": round(max(0.0, now - since), 1) if since is not None else None})
    return out


# ------------------------------------------------------------------------------------------------- where requests are

def place(flights: list, slots: int, reading: list[dict]) -> tuple[dict, dict]:
    """Where each generating request in flight is ({rid: {phase, ahead, ...}}), and the queue's counts.

    The gateway itself sees a request held during a switch and the tokens of its answer.  Its phase "waiting" covers both
    a request in the engine's queue and one whose prompt the engine is reading, so those are told apart by order: the
    engine works on the oldest forwarded requests first, `slots` at a time, and a request writing its answer keeps its
    slot.  The engine's figures for the prompts it reads (engine_reading) go to the readers, the oldest first.  `ahead`
    is how many requests wait before a queued one; requests the engine gets without the gateway are not seen here."""
    out: dict = {}
    writing = [f for f in flights if f.phase in ("thinking", "answering")]
    waiting = sorted((f for f in flights if f.phase == "waiting"),
                     key=lambda f: (f.forwarded_at is None, f.forwarded_at or f.started_at))
    free = max(0, slots - len(writing))
    readers = [f for f in waiting[:free] if f.forwarded_at is not None]
    reading_ids = {f.rid for f in readers}
    queued = [f for f in waiting if f.rid not in reading_ids]
    for f in flights:
        if f.phase == "held":
            out[f.rid] = {"phase": "held", "ahead": 0}
        elif f.phase == "done":                     # the engine has finished; the end of the answer is on its way
            out[f.rid] = {"phase": "answering", "ahead": 0}
    for f in writing:
        out[f.rid] = {"phase": f.phase, "ahead": 0}
    for i, f in enumerate(readers):
        out[f.rid] = {"phase": "reading", "ahead": 0, **(reading[i] if i < len(reading) else {})}
    for i, f in enumerate(queued):
        out[f.rid] = {"phase": "queued", "ahead": i}
    return out, {"running": len(writing) + len(readers), "waiting": len(queued)}
