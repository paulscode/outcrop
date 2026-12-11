"""GET /v1/outcrop/status: what the server is doing, asked by any valid token (docs/CHAT-API.md, "The server's status").

The gateway answers it itself, beside /health (gateway/app.py Gateway._status): before any body is read, never held during
a switch, with no request record and no event, and not against the token's own limits but within a limit of its own
(state.Limits.check_status).  A token sees its own requests in detail and everyone else's only as counts.

This module keeps what the answer needs between requests (the gateway's own speeds, the recent conversations, the presets)
and works out the parts that take some reasoning: where each request is, how many conversations the engine serves at once
and keeps ready.  Standard library only, except for lib/strata_presets.py (also standard library only).
"""
from __future__ import annotations

import bisect
import collections
import itertools
import json
import statistics
import sys

from ..common import config

sys.path.insert(0, str(config.PROJECT / "lib"))
import profiles as PF  # noqa: E402
import strata_presets as SP  # noqa: E402

# what this server has for apps, in /health and in the status, so a client can tell without trying: GET
# /v1/outcrop/status and DELETE /v1/outcrop/token (a token revokes itself: gateway/app.py Gateway._revoke_self), and POST
# /v1/outcrop/switch (an app switches the model, when its token and the setting allow: the status's you.may_switch says
# whether).  /health's console and startos are not features: their presence in an answer is the signal
FEATURES = ("status", "self-revoke", "pairing", "ca", "switch")
RECENT_S = 300                  # conversations.recent: the last five minutes
# kept_ready: from this much RAM (hardware.ram_total) the engine keeps its parked conversations.  The measured 32 GB server
# reports about 31 GiB and keeps none; a "48 GB" one reports a little under 48 GiB, so the line is drawn at 40
BIG_RAM = 40 << 30
# kept_ready for llama.cpp: its prompt cache in RAM (--cache-ram, lib/strata_presets.py LLAMA_CACHE_RAM_MIB) keeps
# prompts that left a slot.  Measured with 8192 MiB on two M6000s (docs/FINDINGS.md): a cached prompt takes about 1 GiB
# at 4K tokens, 1.4 GiB at 11K and up to 5 GiB at 42K; one slot kept about 7 short conversations, 3 of 11K and 2 of 42K,
# four slots about 6 short ones.  So slots + 2 with that budget or more (met by every measurement but the 42K one), slots
# + 1 with at least LLAMA_ONE_MIB (one 11K prompt fits), else slots
LLAMA_TWO_MIB, LLAMA_ONE_MIB = 8192, 2048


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
    far fewer tokens a second.  Anthropic answers carry no timings and are not counted; Ollama answers count for
    writing only (eval_count and eval_duration), as they do not say how much of the prompt was reused.

    A caller is given the median of other tokens' such requests in the last hour, once there are MIN_SAMPLES of them by
    at least MIN_TOKENS tokens; else the median of its own, once it has MIN_SAMPLES, which says nothing of anyone
    else's.  For a preset that does not run now (the status's presets[].speed), the same over its last requests
    whatever their age: the figures it had when it last ran.  Requests without a token are samples like any other, but never count among the tokens: whoever may send
    them (the API open, the token-less option) could otherwise stand in for one.  Its own requests never
    take part in the others' median: with four of its own, two slow and two fast, the median of five was another
    token's request.  Each token keeps its own last PER_TOKEN samples of each preset, so a busy one cannot push the
    others' out, nor one preset's requests another's; MAX_TOKENS such lists a preset at most, the one heard from
    longest ago going first.  Each figure is rounded to two significant figures.

    What that leaves: when a single request is the one that changes a median, the change says roughly how fast that
    request was (to two figures), and a caller with several tokens can steer which request that is; it never says whose
    request it was."""
    MIN_READ, MIN_WRITTEN = 1000, 50
    PER_TOKEN, MAX_TOKENS, MAX_AGE_S, MIN_SAMPLES, MIN_TOKENS = 32, 256, 3600, 5, 3

    def __init__(self):
        # (who, preset) -> that token's last PER_TOKEN samples of that preset, (at, tokens a second); who: a token's ID,
        # "" for requests without one
        self.reads: dict[tuple, collections.deque] = {}
        self.writes: dict[tuple, collections.deque] = {}

    def add(self, preset: str | None, s, now: float, who: str = "") -> None:
        """One finished answer's figures (streams.Stats); who: its token's ID ("" for a request without one)."""
        if s.prompt_tokens is not None and s.reused_tokens is not None and s.prompt_ms:
            read = s.prompt_tokens - s.reused_tokens
            if read >= self.MIN_READ:
                self._keep(self.reads, (who, preset), (now, read / (s.prompt_ms / 1000)))
        if s.output_tokens is not None and s.output_tokens >= self.MIN_WRITTEN and s.decode_tok_s:
            self._keep(self.writes, (who, preset), (now, s.decode_tok_s))

    def _keep(self, by: dict, key: tuple, sample: tuple) -> None:
        q = by.get(key)
        if q is None:
            # MAX_TOKENS lists for each preset: the busy preset that runs never pushes out another's last figures
            mine = [k for k in by if k[1] == key[1]]
            if len(mine) >= self.MAX_TOKENS:
                del by[min(mine, key=lambda k: by[k][-1][0])]       # the one heard from longest ago
            q = by[key] = collections.deque(maxlen=self.PER_TOKEN)
        q.append(sample)

    def figures(self, preset: str | None, now: float, who: str = "", running: bool = True) -> dict:
        """The figures one caller (its token's ID) is given for `preset`: of the last hour while it runs (`running`),
        else its last ones, whatever their age."""
        def median(by: dict) -> float | None:
            def recent(q):
                return [v for at, v in q if not running or now - at <= self.MAX_AGE_S]
            others = {w: recent(q) for (w, p), q in by.items() if p == preset and w != who}
            xs = [v for vs in others.values() for v in vs]
            if len(xs) < self.MIN_SAMPLES or sum(1 for w, vs in others.items() if w and vs) < self.MIN_TOKENS:
                xs = recent(by.get((who, preset), ()))
            return float(f"{statistics.median(xs):.2g}") if len(xs) >= self.MIN_SAMPLES else None
        return {"reads_tok_s": median(self.reads), "writes_tok_s": median(self.writes)}


class Recent:
    """The conversations the engine started an answer for in the last RECENT_S seconds: (who, which), where who is the
    token (or, for a request without one, its address, an IPv6 address by its /64: policy.addr_key) and which is the
    request's prompt_cache_key, else its app (one conversation per token and app).  The gateway notes one when the
    answer starts, so a request refused or never answered is not a conversation.  At most PER_CALLER a caller, its oldest going first: a client that sends a new key
    with every request cannot crowd out everyone else's.  At most MAX in all; the oldest go first."""
    MAX, PER_CALLER = 10_000, 32

    def __init__(self):
        self.seen: collections.OrderedDict = collections.OrderedDict()     # (who, which) -> last asked, oldest first
        self.by: dict = {}                                  # who -> its own, oldest first (an OrderedDict of which)

    def note(self, who, which, now: float) -> None:
        k = (who, which)
        self.seen.pop(k, None)
        self.seen[k] = now
        own = self.by.setdefault(who, collections.OrderedDict())
        own.pop(which, None)
        own[which] = None
        while len(own) > self.PER_CALLER:
            self.seen.pop((who, own.popitem(last=False)[0]), None)
        self._trim(now)

    def _trim(self, now: float) -> None:
        while self.seen and (len(self.seen) > self.MAX or next(iter(self.seen.values())) <= now - RECENT_S):
            (who, which), _ = self.seen.popitem(last=False)
            own = self.by.get(who)
            if own is not None:
                own.pop(which, None)
                if not own:
                    del self.by[who]

    def counts(self, token_id: str, now: float) -> dict:
        self._trim(now)
        yours = len(self.by.get(token_id, ()))
        return {"yours": yours, "others": len(self.seen) - yours, "window_s": RECENT_S}

    def others_last(self, token_id: str, now: float) -> float | None:
        """When another caller than this token last had an answer started, within RECENT_S; None when none did."""
        self._trim(now)
        for (who, _), at in reversed(self.seen.items()):
            if who != token_id:
                return at
        return None


class Presets:
    """The server's presets as the console lists them: presets.json with the settings applied (lib/strata_presets.py
    effective), read again only when the file changes; the boot default from the state file outcrop-boot reads.  Each
    with what the status and the model checks need: the model it runs (its ID, the names it answers to), its short
    name, its cost of a kept conversation and its cache as configured (preset_kept_ready)."""
    CAN_RUN_S = 30              # how long whether each preset can run (its pack on disk) is kept before it is looked at again

    def __init__(self, path=None, default_file=None):
        self.path = path or config.PRESETS_FILE
        self.default_file = default_file or config.STATE / "default_preset"
        self._seen: dict = {}           # path -> (the file's identity when read, what was read)
        self._can_run: tuple = (None, float("-inf"), {})        # (what was read, when, {name: True or why not})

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

    def _file(self) -> dict:
        return self._cached(self.path, self._read)

    def get(self) -> tuple[list[dict], str | None]:
        """([{name, model, alias, names, label, summary, context, at_once, kind, cost, cache}], the boot default or
        None)."""
        return self._file()["presets"], self._cached(self.default_file, self._read_default)

    def server_id(self) -> str:
        """The server's own model ID (server.model_id): a request for it gets whatever runs."""
        return self._file()["server_id"]

    def app_switch(self) -> str:
        """The setting app_switch (lib/strata_presets.py SETTINGS): "idle" when apps with the switch scope may switch
        the model, "no" when only the console does (also when presets.json cannot be read)."""
        return SP.settings(self._file()["cfg"])["app_switch"]

    ONE_MODEL = "only the model that runs is kept (a switch from the console downloads another)"

    def can_run(self, now: float) -> dict:
        """{preset: True, or why it cannot run now}: its model is not downloaded, or (Models to keep: one) not kept.
        Looked at again every CAN_RUN_S at most (it reads the disk).  The console and `outcrop switch` download it first;
        an app's switch is refused."""
        f = self._file()
        seen, at, out = self._can_run
        if seen is not f or now - at >= self.CAN_RUN_S:
            out = {}
            cfg = f["cfg"]
            boot_only = PF.packs_mode(cfg) == "one"
            for p in f["presets"]:
                try:
                    why = PF.not_downloaded(cfg, p["name"])
                except Exception:                # an unreadable disk says nothing of it: as if it could run
                    why = None
                out[p["name"]] = True if why is None else (self.ONE_MODEL if boot_only else "not downloaded")
            self._can_run = (f, now, out)
        return out

    @staticmethod
    def _read(path) -> dict:
        empty = {"presets": [], "server_id": SP.DEFAULT_MODEL_ID, "cfg": {}}
        if path is None:
            return empty
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            sid = SP.server_model_id(cfg)
            top = cfg.get("common") or {}
            out = []
            for name, p in SP.effective(cfg)["presets"].items():
                mid = SP.model_id(cfg, p)
                llama = p.get("engine") == SP.LLAMA
                # the names it answers to while it runs (strata_presets.render, llama_run): its model's ID, the alias
                # that says the preset, and for a model other than the server's own, the server's name with the preset
                alias = f"{mid}:{name}"
                names = [mid, alias] + ([f"{sid}:{name}"] if mid != sid else [])
                at_once = _int(p.get("parallel")) or 1
                if llama:
                    cache = {"kind": "llama.cpp", "slots": at_once, "budget_mib": SP.llama_cache_mib(p)}
                else:
                    slots, mib = SP.strata_cache(p, top)
                    cache = {"kind": "strata", "slots": slots, "budget_mib": mib}
                desc = p.get("description")
                out.append({"name": name, "model": mid, "alias": alias, "server_alias": f"{sid}:{name}", "names": names, "label": SP.model_label(p),
                            "summary": desc if isinstance(desc, str) and desc else None,
                            "context": _int(p.get("context")), "at_once": at_once,
                            "kind": cache["kind"], "cost": SP.conversation_cost(p), "cache": cache})
            return {"presets": out, "server_id": sid, "cfg": cfg}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return empty

    @staticmethod
    def _read_default(path) -> str | None:
        if path is None:
            return None
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except (OSError, ValueError):
            return None


_RAM: list = []                 # this machine's RAM in bytes, read once (None when it cannot be read)


def machine_ram() -> float | None:
    """This machine's RAM (MemTotal), for the presets that do not run: the engine's own hardware.ram_total is the same
    figure, but only the running engine gives it."""
    if not _RAM:
        try:
            _RAM.append(SP.meminfo_kib()["MemTotal"] * 1024.0)
        except (OSError, ValueError, KeyError):
            _RAM.append(None)
    return _RAM[0]


def preset_kept_ready(p: dict, ram: float | None) -> int | None:
    """kept_ready's rule for preset `p` as it is configured, without what its cache did lately: what it would keep
    ready if it ran (an app can describe a preset before switching to it).  Strata: its cache's slots + 1 with BIG_RAM
    or more, else 1 (1 with the cache off, None when its command line does not say its slots); llama.cpp: its slots +
    2, + 1 or + 0 by its prompt cache's budget (kept_ready)."""
    c = p["cache"]
    if c["kind"] == "llama.cpp":
        b = c["budget_mib"]
        if b is None:
            return kept_ready("llama.cpp", c["slots"], {})
        pc = {"enabled": b != 0, "budget_mib": b if b >= 0 else None, "unlimited": b < 0}
        return kept_ready("llama.cpp", c["slots"], {"conversation_cache": pc})
    if c["budget_mib"] == 0:
        return 1
    if c["slots"] is None:
        return None
    return kept_ready("strata", p["at_once"], {"conversation_cache": {"enabled": True, "slots": c["slots"]},
                                               "hardware": {"ram_total": ram}})


def _norm(name: str) -> str:
    """A model name as the checks compare it: without spaces around it, in lower case (Ollama's names are not case
    sensitive), and an Ollama name's ":latest" left off."""
    n = name.strip().lower()
    return n[:-len(":latest")] if n.endswith(":latest") else n


def find_model(requested: str | None, presets: list[dict], running: str | None, server_id: str) -> dict | None:
    """The preset whose model a request names, when that is another model of this server than the one that runs (the
    request is then refused: docs/CHAT-API.md, "Which model answers"); None when the request gets whatever runs: it
    names the server's own ID, a name the server does not know, none, or the model that runs (any of its presets'
    names: within one model the preset is not checked), or what runs is not known.  Names are compared as _norm gives
    them; anything else not recognised goes on."""
    if not requested or running is None:
        return None
    name = _norm(requested)
    if name == _norm(server_id):
        return None
    run = next((p for p in presets if p["name"] == running), None)
    want = next((p for p in presets if name in {_norm(n) for n in p["names"]}), None)
    if run is None or want is None or want["model"] == run["model"]:
        return None
    return want


def switch_target(body: dict, presets: list[dict], default: str | None, running: str | None) -> tuple[dict | None, str]:
    """The preset an app asks to switch to (POST /v1/outcrop/switch): {"preset": name}, or {"model": a model's ID or a
    preset's alias}, a model's ID meaning its boot preset when that runs the model, else its first preset (the server's
    own ID is Flash-Next's).  (the preset, "") or (None, why not, for the app)."""
    name, model = body.get("preset"), body.get("model")
    if (name is None) == (model is None) or not isinstance(name or model, str):
        return None, 'send {"preset": NAME} (or {"model": ID}): the preset to switch to'
    if name is not None:
        p = next((p for p in presets if p["name"] == name), None)
        return (p, "") if p else (None, f"there is no preset {name[:60]!r} on this server: "
                                  + ", ".join(p["name"] for p in presets))
    want = _norm(model)
    p = next((p for p in presets if want in {_norm(n) for n in p["names"][1:]}), None)     # a preset's alias
    if p is None:
        of = [p for p in presets if _norm(p["model"]) == want]
        run = next((p for p in presets if p["name"] == running), None)
        if of and run is not None and run["model"] == of[0]["model"]:
            return run, ""                          # the model runs already, as whichever of its presets
        p = next((p for p in of if p["name"] == default), of[0] if of else None)
    return (p, "") if p else (None, f"{model[:60]!r} is not one of this server's models: "
                              + ", ".join(dict.fromkeys(p["model"] for p in presets)))


def switch_by(by, token_id: str) -> str:
    """Who started a switch, in the status's words, never a name: "you" (this token), "another app" (another token),
    or "the server" (the console, a schedule, the command line, Telegram).  A switch an app starts records its token as
    "token:<id>"."""
    by = str(by or "")
    if by.startswith("token:"):
        return "you" if by[len("token:"):] == token_id else "another app"
    return "the server"


SWITCH_PHASES = ("waiting", "plan", "hold", "drain", "stop", "start", "ready", "restore")


def short_error(error) -> str | None:
    """A failed switch's reason for the status: its first line (the engine's last log lines stay in the console)."""
    if not error:
        return None
    return str(error).strip().splitlines()[0][:200] if str(error).strip() else None


def switch_phase(phase) -> str:
    """The console's phase of a switch, the engine's own steps of loading (weights, experts ...) as "load"."""
    return phase if phase in SWITCH_PHASES else "load"


# ------------------------------------------------------------------------------------------------- from the engine

# the parts of the engine's /metrics the status reads, each an object (and /v1/telemetry's work)
MET_PARTS = ("conversation_cache", "engine", "hardware", "live")


def shaped(met: dict | None, tel: dict | None) -> tuple[dict | None, dict | None]:
    """The engine's answers with each part the status reads an object, or left out, as if the engine had not sent it: a
    part of another type gives nulls, not an error (a list for conversation_cache raised for every caller, and the engine
    was read again at every call)."""
    if isinstance(met, dict):
        met = {k: v for k, v in met.items() if k not in MET_PARTS or isinstance(v, dict)}
    if isinstance(tel, dict) and not isinstance(tel.get("work", {}), dict):
        tel = {k: v for k, v in tel.items() if k != "work"}
    return met, tel


def engine_kind(health: dict, met: dict | None) -> str:
    """llama.cpp for a dense preset (lib/llama_adapter.py says so in /health and /metrics), else strata."""
    e = (met or {}).get("engine") or {}
    return "llama.cpp" if "llama.cpp" in (health.get("engine"), e.get("engine_kind")) else "strata"


def at_once(met: dict | None, tel: dict | None) -> int | None:
    """How many requests the engine works on at the same moment: Strata's work.slots_effective (in /v1/telemetry only),
    the dense preset's adapter's engine.slots (in /metrics only).  None when the engine does not say, never a guess: it
    cannot be asked (starting, switching or down: a guess then could be another preset's), or the answer that says it
    is late, failed or malformed (a guess of 1 for a server that answers four at once)."""
    for v in (((tel or {}).get("work") or {}).get("slots_effective"), ((met or {}).get("engine") or {}).get("slots")):
        n = _int(v)
        if n and n > 0:
            return n
    return None


def cache_figures(met: dict | None, kind: str = "strata", slots: int | None = None, cost: dict | None = None) -> dict:
    """The engine's cache, its own figures, and what a conversation kept ready takes of its budget (cost: the running
    preset's, Presets) with how many are kept outside it: Strata's conversation in use (in VRAM), llama.cpp's slots
    (at_once).  per_conversation is None with the cache off or without a budget figure, and both are None when the
    engine cannot be asked or does not say how its cache is set."""
    cc = (met or {}).get("conversation_cache") or {}
    out = {"slots": _int(cc.get("slots")), "parked": _int(cc.get("parked")), "budget_mib": _int(cc.get("budget_mib")),
           "per_conversation": None, "outside_budget": None}
    if kind == "llama.cpp":
        out["outside_budget"] = slots
        if cc.get("enabled") is True and (out["budget_mib"] or cc.get("unlimited") is True):
            out["per_conversation"] = cost
    elif cc:
        out["outside_budget"] = 1
        if cc.get("enabled", True):
            out["per_conversation"] = cost
    return out


def queue(tel: dict | None, slots: int | None) -> dict:
    """The engine's own count of the requests it works on and of those waiting their turn: everyone's, also work that did
    not come through the gateway (Strata's own page, through the console).  None when it does not report them.  The
    llama.cpp adapter counts every request it holds as active, also those llama-server keeps waiting for a slot: no more
    than `slots` (at_once) of them run, the rest wait."""
    w = (tel or {}).get("work") or {}
    running, waiting = _int(w.get("active")), _int(w.get("queued"))
    if running is not None and slots is not None and running > slots:
        running, waiting = slots, (waiting or 0) + running - slots
    return {"running": running, "waiting": waiting}


class Parking:
    """What the engine's conversation cache did lately, from its own counters in /metrics at each reading the status
    endpoint takes: the most conversations it held parked at once, and whether it evicted one, over the readings of the
    last WINDOW_S seconds of the preset that runs.  None older: nobody may have asked for hours, and what the cache did
    then says nothing of now.  A counter that goes back (the engine started again) starts over."""
    WINDOW_S = 600

    def __init__(self):
        self.preset: str | None = None
        self.seen: collections.deque = collections.deque()       # (at, parked, evictions), the oldest first

    def note(self, preset: str | None, cc: dict, now: float) -> None:
        parked, evictions = _int(cc.get("parked")), _int(cc.get("evictions"))
        if parked is None or evictions is None:
            return
        if preset != self.preset or (self.seen and evictions < self.seen[-1][2]):
            self.preset = preset
            self.seen.clear()
        self.seen.append((now, parked, evictions))
        self._trim(now)

    def _trim(self, now: float) -> None:
        while self.seen and self.seen[0][0] <= now - self.WINDOW_S:
            self.seen.popleft()

    def lately(self, now: float) -> tuple[int, bool] | None:
        """(the most parked at once, whether one was evicted) over the readings of the last WINDOW_S seconds, or None
        without any.  An eviction shows as the counter going up between two of them."""
        self._trim(now)
        if not self.seen:
            return None
        return max(p for _, p, _ in self.seen), self.seen[-1][2] > self.seen[0][2]


def kept_ready(kind: str, slots: int | None, met: dict | None, parking: Parking | None = None,
               now: float = 0.0) -> int | None:
    """How many conversations can take turns without their prompts being read again: an upper bound, met with short
    conversations.  A long conversation takes more of the cache's budget (8.5 GB for 500K tokens, docs/FINDINGS.md), so
    fewer of them fit.  llama.cpp keeps one per slot, and with its prompt cache in RAM on, a few more (LLAMA_TWO_MIB):
    slots + 2 with a budget of 8 GiB or more (or none), slots + 1 with 2 GiB or more, else its slots.

    Strata keeps its conversation cache's slots plus the conversation in use, but on a server with little RAM it keeps
    no parked conversations (measured on a 32 GB server), and it decides that from figures a client cannot see.  So the
    base is a rule of thumb: cache slots + 1 with 40 GiB of RAM or more (hardware.ram_total; BIG_RAM), else 1.  What the
    cache did in the last ten minutes before `now` (Parking) comes first: if it evicted a conversation while it held
    fewer than its slots, its budget held no more than the most it had parked; if it kept conversations parked, it does
    so on this server, whatever its RAM.  Never more than the cache's slots + 1; None when the engine cannot be asked,
    its cache's figures are missing or malformed (1, the rule for an engine without a cache, would then be a guess),
    or neither its RAM nor its parking is known."""
    if kind == "llama.cpp":
        pc = met.get("conversation_cache") if isinstance(met, dict) else None
        if slots is None or not isinstance(pc, dict) or pc.get("enabled") is not True:
            return slots
        budget = _int(pc.get("budget_mib"))
        if pc.get("unlimited") is True or (budget is not None and budget >= LLAMA_TWO_MIB):
            return slots + 2
        return slots + 1 if budget is not None and budget >= LLAMA_ONE_MIB else slots
    cc = met.get("conversation_cache") if isinstance(met, dict) else None
    if not isinstance(cc, dict):
        return None
    if not cc.get("enabled", True):
        return 1                                # the cache is off: the conversation in use, and no other
    cache_slots = _int(cc.get("slots"))
    if cache_slots is None:
        return None
    if cache_slots <= 0:
        return 1
    ram = _num((met.get("hardware") or {}).get("ram_total"))
    base = None if ram is None else cache_slots + 1 if ram >= BIG_RAM else 1
    lately = parking.lately(now) if parking is not None else None
    if lately is not None:
        most, evicted = lately
        if evicted and most < cache_slots:
            return most + 1
        if most > 0:
            return min(cache_slots + 1, max(base or 0, most + 1))
    return base


# ------------------------------------------------------------------------------------------------- where requests are

# How long after the gateway passes a request on the engine may queue it, to be paired with it (pairs).  The engine
# notes queued_at once it has read the body and counted the prompt's tokens (fixtures/live_snaps.json: the size is there
# with the first queued_at, admitted 15 us later).  Measured on both test servers, the GB10 and the two-card M6000
# machine alike, through their gateways, from sending a request to the engine's queued_at: 0.012 to 0.022 s at 2,500
# prompt tokens, 0.03 s at 25,000, 0.07 to 0.08 s at 75,000, 0.11 to 0.12 s at 150,000 and 0.18 to 0.19 s at 250,000
# (a 1 MB body); both cancelled the requests the measurement gave up on, so none stayed in their lists.  The fake
# engine notes it about a millisecond after the gateway sends.  The window is a second plus a second for every 4 MiB of
# body, several times what was measured, so that a deliberately large body cannot make a request's own entry late;
# requests passed on further apart than that are paired each on its own.
PAIR_WINDOW_S = 1.0
PAIR_BODY_BYTES_PER_S = 4 << 20


def window(f) -> float:
    """How long after request f was passed on its own request may show in the engine's list."""
    return PAIR_WINDOW_S + (f.bytes_in or 0) / PAIR_BODY_BYTES_PER_S


def answered(f) -> bool:
    """The engine has started answering request f: the first token of a streamed answer, the first bytes of one that is
    not streamed (it comes whole), or its end.  From then on its own request may have left the engine's list, while the
    gateway still passes the answer on (to a client that reads slowly, for as long as it takes)."""
    if f.phase == "done":
        return True
    p = f.parser
    if p is not None and p.mode in ("sse", "ndjson"):
        return p.stats.first_token_at is not None
    return f.first_byte_at is not None


def engine_list(tel: dict | None) -> list[dict]:
    """The requests the engine holds, as it lists them (/v1/telemetry work.requests)."""
    reqs = ((tel or {}).get("work") or {}).get("requests")
    return [r for r in reqs if isinstance(r, dict)] if isinstance(reqs, list) else []


def pairs(forwarded: list, tel: dict | None) -> dict:
    """The gateway's generation requests paired with the engine's own, {rid: the engine's request}.

    The engine's requests carry ids of their own (Strata does not keep the X-Request-Id the gateway sends;
    fixtures/live_snaps.json), so they are paired by time: the gateway notes when it passes a request on (forwarded_at,
    after any hold), the engine when it queues one (queued_at), on the same clock.  A request is paired only when that is
    unambiguous:
      - the engine's list is complete, and was taken once the request's window (window()) had closed;
      - the engine has not started answering it (answered): its own request may have left the list since;
      - exactly one of the engine's requests was queued in its window, and that one lies in no other's window;
      - every request the engine queued since it was passed on lies in the window of one the gateway passed on: one
        that does not came another way (Strata's own page, through the console) or late, and could be this one;
      - no request passed on earlier is missing from the list (its window closed with nothing in it, and no answer yet)
        whose window ends before this one's does: its own came late, or is still to come, and may lie in this one's.
    What is left: a request whose own entry is listed later than its window while another is queued in it.  Worked out
    anew at every reading, so a pairing that becomes doubtful is dropped, never kept."""
    w = (tel or {}).get("work") or {}
    reqs, sampled = w.get("requests"), _num((tel or {}).get("sampled_at"))
    if not isinstance(reqs, list) or w.get("requests_omitted") or sampled is None:
        return {}
    if any(not isinstance(r, dict) or _num(r.get("queued_at")) is None for r in reqs):
        return {}                               # one the engine does not date could be any of them
    eng = sorted(((_num(r["queued_at"]), r) for r in reqs), key=lambda e: e[0])
    qs = [q for q, _ in eng]
    sent = [(f, f.forwarded_at, f.forwarded_at + window(f)) for f in forwarded if f.forwarded_at is not None]

    def inside(t: float, end: float) -> range:
        """The engine's requests queued between t and end, as indexes into eng."""
        return range(bisect.bisect_left(qs, t), bisect.bisect_right(qs, end))

    # for each of the engine's requests, how many passed on could be it: each window adds one to a run of the engine's
    # requests, kept as where runs start and end (two bisects a window) and added up once
    edges = [0] * (len(eng) + 1)
    for _, t, end in sent:
        r = inside(t, end)
        edges[r.start] += 1
        edges[r.stop] -= 1
    owners = list(itertools.accumulate(edges[:-1]))
    stray = max((qs[i] for i, n in enumerate(owners) if n == 0), default=float("-inf"))
    missing = min((end for f, t, end in sent if end <= sampled and not answered(f) and not inside(t, end)),
                  default=float("inf"))
    out = {}
    for f, t, end in sent:
        if end > sampled or answered(f) or stray >= t or end > missing:
            continue
        mine = inside(t, end)
        if len(mine) == 1 and owners[mine[0]] == 1:
            out[f.rid] = eng[mine[0]][1]
    return out


class Reading:
    """One reading of the engine (/metrics, /v1/telemetry), with what the status works out from it once, not at every
    answer: the gateway's requests paired with the engine's (pairs, for the requests in flight when it was taken), and
    each waiting request's place in the engine's queue."""

    def __init__(self, met: dict | None = None, tel: dict | None = None, flights=()):
        self.met, self.tel = met, tel
        self.live = (met or {}).get("live") or {}
        work = engine_list(tel)
        self.pairs = pairs(list(flights), tel)
        waiting = sorted((r for r in work if r.get("state") == "queued"), key=lambda r: _num(r.get("queued_at")) or 0.0)
        self.ahead = {id(r): i for i, r in enumerate(waiting)}      # how many of the waiting ones were queued before it
        self.at_work = sum(1 for r in work if r.get("state") == "admitted")


def where(f, reading: Reading | None = None, now: float = 0.0) -> dict:
    """Where one of the caller's requests is, as far as it is known: {phase, ahead, prompt_tokens, prompt_read,
    reading_for_s, written}.  The gateway itself knows a request it holds during a switch or a start, and the tokens of
    the answer it passes on.  In between the engine has it, waiting its turn or reading the prompt, and only the engine's
    figures say which and how far: they are used when the request is paired with one of the engine's (pairs, in the
    reading).  Without a pair it is "waiting", and nothing of another request is put on it."""
    out = {"phase": "waiting", "ahead": None, "prompt_tokens": None, "prompt_read": None, "reading_for_s": None,
           "written": 0}
    if f.phase == "held":
        return {**out, "phase": "held"}
    if f.phase in ("thinking", "answering") or answered(f):
        # its answer is under way, which the gateway sees for itself; nothing of the engine's is put on it any more (its
        # own request may have left the engine's list, and the pairing would be with another)
        return {**out, "phase": f.phase if f.phase == "thinking" else "answering", "ahead": 0}
    r = reading.pairs.get(f.rid) if reading is not None else None
    if r is None or r.get("state") not in ("queued", "admitted"):
        return out
    out["prompt_tokens"] = _int(r.get("prompt_tokens"))
    if r["state"] == "queued":                  # its place in the engine's own queue: the waiting ones queued before it
        return {**out, "phase": "queued", "ahead": reading.ahead.get(id(r))}
    # at work: reading the prompt, or writing an answer the gateway does not see yet (one not streamed).  The real engine
    # says what it has read only in /metrics live, of the request it works on: this one's when it is the only one at work
    # and the prompt's size is the same
    read, written, thinking = _int(r.get("prompt_read")), _int(r.get("generated")) or 0, False
    live = reading.live
    alone = reading.at_work == 1
    if alone and out["prompt_tokens"] is not None and _int(live.get("prompt_tokens")) == out["prompt_tokens"]:
        if live.get("state") == "reading" and read is None:
            read = _int(live.get("prompt_read"))
        elif live.get("state") == "generating":
            written = max(written, _int(live.get("generated")) or 0)
            thinking = "think" in str(live.get("phase") or "")
    if written:
        return {**out, "phase": "thinking" if thinking else "answering", "ahead": 0, "written": written}
    since = _num(r.get("admitted_at"))
    return {**out, "phase": "reading", "ahead": 0, "prompt_read": read,
            "reading_for_s": round(max(0.0, now - since), 1) if since is not None else None}
