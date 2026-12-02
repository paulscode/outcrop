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


def queue(tel: dict | None) -> dict:
    """The engine's own count of the requests it works on and of those waiting their turn: everyone's, also work that did
    not come through the gateway (Strata's own page, through the console).  None when it does not report them."""
    w = (tel or {}).get("work") or {}
    return {"running": _int(w.get("active")), "waiting": _int(w.get("queued"))}


class Parking:
    """What the engine's conversation cache did lately, from its own counters in /metrics at each reading the status
    endpoint takes: the most conversations it held parked at once, and whether it evicted one, over the last WINDOW_S
    seconds of the preset that runs.  A counter that goes back (the engine started again) starts the window over."""
    WINDOW_S = 600

    def __init__(self):
        self.preset: str | None = None
        self.seen: collections.deque = collections.deque()       # (at, parked, evictions), the last one before the window first

    def note(self, preset: str | None, cc: dict, now: float) -> None:
        parked, evictions = _int(cc.get("parked")), _int(cc.get("evictions"))
        if parked is None or evictions is None:
            return
        if preset != self.preset or (self.seen and evictions < self.seen[-1][2]):
            self.preset = preset
            self.seen.clear()
        self.seen.append((now, parked, evictions))
        while len(self.seen) > 1 and self.seen[1][0] <= now - self.WINDOW_S:
            self.seen.popleft()

    def lately(self) -> tuple[int, bool] | None:
        """(the most parked at once, whether one was evicted), or None before the first reading."""
        if not self.seen:
            return None
        return max(p for _, p, _ in self.seen), self.seen[-1][2] > self.seen[0][2]


def kept_ready(kind: str, slots: int, met: dict | None, parking: Parking | None = None) -> int | None:
    """How many conversations can take turns without their prompts being read again: an upper bound, met with short
    conversations.  A long conversation takes more of the cache's budget (8.5 GB for 500K tokens, docs/FINDINGS.md), so
    fewer of them fit.  llama.cpp keeps one per slot.

    Strata keeps its conversation cache's slots plus the conversation in use, but on a server with little RAM it keeps
    no parked conversations (measured on a 32 GB server), and it decides that from figures a client cannot see.  So the
    base is a rule of thumb: cache slots + 1 with 48 GiB of RAM or more (hardware.ram_total), else 1.  What the cache did
    lately (Parking) comes first: if it evicted a conversation while it held fewer than its slots, its budget held no
    more than it had parked; if it kept conversations parked, it does so on this server, whatever its RAM.  Never more
    than the cache's slots + 1; None when the engine cannot be asked, or neither its RAM nor its parking is known."""
    if kind == "llama.cpp":
        return slots
    if not isinstance(met, dict):
        return None
    cc = met.get("conversation_cache") or {}
    cache_slots = (_int(cc.get("slots")) or 0) if cc.get("enabled", True) else 0
    if cache_slots <= 0:
        return 1
    ram = _num((met.get("hardware") or {}).get("ram_total"))
    base = None if ram is None else cache_slots + 1 if ram >= BIG_RAM else 1
    lately = parking.lately() if parking is not None else None
    if lately is not None:
        most, evicted = lately
        if evicted and most < cache_slots:
            return most + 1
        if most > 0:
            return min(cache_slots + 1, max(base or 0, most + 1))
    return base


# ------------------------------------------------------------------------------------------------- where requests are

def where(f) -> dict:
    """Where one of the caller's requests is, as far as it is known for certain.  The gateway knows a request it holds
    during a switch or a start, and the tokens of the answer it passes on.  In between the engine has it, waiting its
    turn or reading the prompt, and which one, and how far, only the engine knows: its list of requests cannot be matched
    to the gateway's (Strata gives each request an id of its own, fixtures/live_snaps.json, not the X-Request-Id the
    gateway sends, so the request log pairs them by time).  Telling them apart by order goes wrong as soon as the engine
    has work the gateway did not pass on (Strata's own page, through the console), or works on several at once, so such
    a request is "waiting", and nothing of another request is put on it: `ahead` and its prompt's figures stay unknown."""
    if f.phase == "held":
        return {"phase": "held", "ahead": None}
    if f.phase in ("thinking", "answering"):
        return {"phase": f.phase, "ahead": 0}
    if f.phase == "done":                       # the engine has finished; the end of the answer is on its way
        return {"phase": "answering", "ahead": 0}
    return {"phase": "waiting", "ahead": None}
