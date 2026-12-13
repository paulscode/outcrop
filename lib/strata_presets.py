"""Presets for the Strata server on this machine: load presets.json and render a preset into a Strata run config.

A preset names a model pack and the settings tuned for it (context, KV cache, drafting, engine switches).  `render()` turns it
into the JSON config that Strata's serve/server.py reads (`--config`), at $OUTCROP_HOME/cfg/<preset>.json.

Paths: $OUTCROP_HOME (default ~/.outcrop) holds presets.json (made from a hardware profile in profiles/), sources, models,
packs, configs and logs.
"""
import json
import os
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
OUTCROP_HOME = Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop")
PRESETS_FILE = Path(os.environ.get("OUTCROP_PRESETS") or OUTCROP_HOME / "presets.json")
# Where the engine lives: setup/install.sh builds it under $OUTCROP_HOME; the StartOS image keeps it under /opt and says so in
# its environment (Dockerfile).  Unset, these are the Ubuntu paths.
STRATA = Path(os.environ.get("OUTCROP_STRATA") or OUTCROP_HOME / "src" / "Strata")
ENGINE_DIR = Path(os.environ.get("OUTCROP_ENGINE_DIR") or OUTCROP_HOME / "bin")
CUDA_LIB = os.environ.get("OUTCROP_CUDA_LIB") or "/usr/local/cuda-12.9/lib64"

# The GSQ-RCO pack files.  Shard 1 holds the model; shard 2 is the 28.8 GB n-gram table every pack shares.
SHARD = "Qwen3.8-Flash-Next-GSQ-RCO-{Q}-{n:05d}-of-00002.gguf"
LLAMA = "llama-server"          # a preset's "engine" for a dense model: llama.cpp's server, behind lib/llama_adapter.py
DSV41 = "strata-dsv41"          # a preset's "engine" for DeepSeek-V4.1: Strata's DeepSeek engine, behind Strata's own server
# llama-server's prompt cache in RAM (--cache-ram, MiB): prompts that leave a slot are kept there and restored in about a
# second when their conversation comes back.  8192 is llama.cpp's own default, set here so the figure is known, not
# assumed (the status's kept_ready counts on it; docs/FINDINGS.md); a preset's args may set another (0 turns it off).
LLAMA_CACHE_RAM_MIB = 8192
# Free RAM (GiB) the engine needs to pin every routed expert in RAM ("full" arena); below it the engine keeps the most used experts
# in RAM and reads the rest from the model file ("resident").  From the M6000 exploration's 64 GB measurements, with margin.
FULL_ARENA_GIB = {"q2_0": 42, "iq2_xs": 44, "iq3_xxs": 50, "iq3_s": 57}
# The attention cache in pinned RAM per million tokens of context (Strata keeps all of it there, and the part
# --kv-resident names in VRAM too): 12.38 GiB at int8, from the engine's log for a 1M-token preset (2026-11-25).
KV_GIB_PER_MTOKEN = {"int8": 12.4}
# The fewest GiB of experts in RAM a preset is started with (the low-RAM budget's own floor is 4)
MIN_EXPERTS_GIB = 4
# DeepSeek-V4.1 (strata-dsv41) on unified memory: its trunk (6.6 GB), caches, the picture tower and room for experts;
# the rest it reads from the files in place (slower, not refused)
DSV41_MIN_GIB = 24


def load() -> dict:
    try:
        with open(PRESETS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise SystemExit(f"no {PRESETS_FILE} yet: run ./setup.sh in the Outcrop folder, or `outcrop profile apply NAME` "
                         "(`outcrop profile detect` suggests one)") from None


STATE = Path(os.environ.get("OUTCROP_STATE") or OUTCROP_HOME / "state")     # as console/outcrop/common/config.py
BYPASS_FILE = STATE / "bypass.json"
UPSTREAM_KEY_FILE = STATE / "upstream_key"


def bypass() -> dict | None:
    """`outcrop gateway bypass` in force: Strata itself serves the LAN, with the emergency keys in this file."""
    try:
        b = json.loads(BYPASS_FILE.read_text(encoding="utf-8"))
        return b if isinstance(b, dict) and b.get("keys") else None
    except (OSError, ValueError):
        return None


def gateway_mode(cfg: dict) -> bool:
    """The API gateway (outcrop-gateway) answers the LAN, and Strata listens on loopback behind it."""
    return bool(cfg.get("gateway", {}).get("enabled")) and bypass() is None


def upstream_key() -> str:
    """The internal key Strata requires behind the gateway; only the gateway and the console send it."""
    try:
        k = UPSTREAM_KEY_FILE.read_text(encoding="utf-8").strip()
        if k:
            return k
    except OSError:
        pass
    import secrets
    STATE.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE, 0o700)
    k = "strata-internal-" + secrets.token_urlsafe(32)
    fd = os.open(UPSTREAM_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(k + "\n")
    return k


def bind(cfg: dict) -> tuple[str, int]:
    """Where Strata listens: loopback behind the gateway, or the LAN address and port 8080 without it (or in a bypass)."""
    s, g = cfg.get("server", {}), cfg.get("gateway", {})
    if s.get("private"):                 # bench/ab.py's own server on a private port
        return str(s.get("host", "127.0.0.1")), int(s.get("port", 8095))
    if bypass() is not None:
        return str(g.get("bypass_listen", "0.0.0.0")), int(g.get("port", 8080))
    return str(s.get("host", "0.0.0.0")), int(s.get("port", 8080))


def api_key(cfg: dict):
    """The key(s) Strata requires.  Behind the gateway: the internal key.  In a bypass: the emergency keys.  Without the
    gateway: $OUTCROP_HOME/state/api_key if that file exists (keeps the secret out of the git repo), else presets.json's
    server.api_key; "none" means no key is required."""
    if cfg.get("server", {}).get("private"):
        return cfg["server"].get("api_key") or "none"
    b = bypass()
    if b is not None:
        return [str(k) for k in b["keys"]]
    if gateway_mode(cfg):
        return [upstream_key()]
    f = STATE / "api_key"
    try:
        k = f.read_text(encoding="utf-8").strip()
        if k:
            return k
    except OSError:
        pass
    return cfg.get("server", {}).get("api_key") or "none"


def names(cfg: dict | None = None) -> list[str]:
    return list((cfg or load())["presets"])


MEMINFO = "/proc/meminfo"


def meminfo_kib(path: str | None = None) -> dict[str, int]:
    out = {}
    for line in open(path or MEMINFO):
        k, _, v = line.partition(":")
        if v.strip():
            out[k] = int(v.split()[0])
    return out


def startos_memory_high_kib(total_kib: int) -> int:
    """Where StartOS starts reclaiming its services' memory: all of them share one cgroup (services.slice) with
    MemoryMax = RAM - 1 GiB and MemoryHigh = 90% of that (start-core's system::limit_container_memory, StartOS 0.4.2).
    The limit sits above the container, so the container cannot read it; it is computed from the same formula."""
    max_kib = max(total_kib - (1 << 20), 512 << 10)
    return max_kib - max_kib // 10


def mem_available_gib(path: str | None = None) -> int:
    """The RAM the engine can still take, in GiB.  On StartOS no more than up to the services' reclaim line, counting
    everything in use as the services' (a little cautious: the host's own share is in it too)."""
    mi = meminfo_kib(path)
    avail = mi.get("MemAvailable", 0)
    if os.environ.get("OUTCROP_PLATFORM") == "startos":
        used = mi.get("MemTotal", 0) - avail
        avail = min(avail, max(0, startos_memory_high_kib(mi.get("MemTotal", 0)) - used))
    return avail // (1 << 20)


# What the engine needs in RAM beside its experts on StartOS, in GiB.  Measured on a 32 GB StartOS server (lab log,
# 2026-11-22), where 25 GiB were free below StartOS's line: with 15 and 18 GiB of experts kept in RAM the engine started
# and ran; with 19, 22 and the engine's own sizing it went past the line while loading and stalled for good.  The
# conversation cache did not change that (it is empty at start, and the engine's RAM guard keeps it within
# --memory-limit-mib later), so it is not counted.  8 GiB leaves 16 on that server: two below the most that worked.
STARTOS_VISION_GIB = 1
STARTOS_RESERVE_GIB = 8


def startos_budget(p: dict, top: dict, free: int) -> tuple[int, int]:
    """(GiB of experts to keep in RAM, the cgroup limit in MiB for the engine's memory guard) on StartOS.

    In low-RAM mode the engine sizes its RAM copy of the experts from MemAvailable, which in the StartOS container is the
    host's and knows nothing of the line StartOS reclaims its services' memory from (startos_memory_high_kib): past that
    line every process in the service is throttled, the engine's start stalls and the service cannot even stop.  An
    explicit --resident-budget-gib keeps it below: what Outcrop may take, less the vision encoder and a reserve."""
    vision = STARTOS_VISION_GIB if p.get("vision", top.get("vision", "cpu")) != "off" else 0
    budget = max(4, free - vision - STARTOS_RESERVE_GIB)
    if p.get("resident_budget_gib") is not None:          # a preset's own choice (measured), never above what fits
        budget = max(1, min(int(p["resident_budget_gib"]), budget))
    limit_mib = startos_memory_high_kib(meminfo_kib().get("MemTotal", 0)) // 1024
    return budget, limit_mib


# Settings: a few choices that apply to every preset, kept in presets.json's "settings" section (applying a profile keeps
# it).  Changed with `outcrop setting`, the console's Settings page or StartOS's Configure, which all show `about`: what a
# setting trades, in plain words.  The values are strings, so all three places can offer them as a list of choices.
SETTINGS = {
    "exact_answers": {
        "title": "Exact answers",
        "values": {"off": "Off: faster (recommended)", "on": "On: slower, every answer computed in full"},
        "default": "off",
        "about": "To save time, the engine leaves out the smallest contributions to each word when they would have to be "
                 "fetched from RAM or the disk. In our tests this changed how answers were worded, more often than not, "
                 "but not how many were right. On computes every word in full, exactly as the model would, and answers "
                 "come more slowly when the machine reads from its disk: measured 3 to 6% slower with 32 GB of RAM, and "
                 "about 1% with plenty of RAM.",
    },
    "context": {
        "title": "Longest conversation",
        "values": {"profile": "As the hardware profile sets it (recommended)",
                   "131072": "131,072 tokens (about 100,000 words)",
                   "262144": "262,144 tokens (about 200,000 words)"},
        "default": "profile",
        "about": "How much one conversation can hold: the chat so far, or a document and the questions about it. "
                 "The memory for it is set aside in advance, so a shorter limit leaves more RAM for the model itself, which makes a machine with little RAM faster: with 32 GB, 131,072 tokens made the "
                 "balanced preset 3 to 5% faster. The presets for a million tokens keep their own length.",
    },
    "dense_slots": {
        "title": "Dense model: conversations at once",
        "values": {"1": "One at a time, with drafts: the fastest answers (recommended)",
                   "4": "Four at once, without drafts: more answers in total"},
        "default": "1",
        "about": "Only for the dense preset of a two-card server (Qwen3.8-27B). One conversation at a time uses drafts, "
                 "which about double its speed (22 to 35 tokens a second). Four at once answer about 33 tokens a second "
                 "together, 9 each, each with up to 32,768 tokens of context: drafts slow down with several at once, "
                 "so they are off.",
    },
    "packs": {
        "title": "Models to keep",
        "values": {"lazy": "Each model as it is first chosen, then kept (recommended)",
                   "one": "Only the model that runs: the least disk, a download at every switch",
                   "all": "Every model of the hardware profile, downloaded in advance"},
        "default": "lazy",
        "restart": False,
        "about": "Each preset runs a model: 80 to 110 GB for Flash-Next's, about 33 GB for Qwen4's, about 242 GB for "
                 "DeepSeek's. As they are chosen (the default), the first start downloads the boot preset's model, and "
                 "switching to another preset downloads its model first (the model that runs keeps answering meanwhile, "
                 "and the switch is made when the download ends); every model downloaded stays, so switching back is "
                 "quick. When the disk is full the download is refused, naming the kept models you could remove. Only the "
                 "model that runs keeps a single model: a switch downloads the new one and deletes the old one (when the "
                 "disk cannot hold both, the server answers nothing until the download ends), and the preset switched to "
                 "becomes the one started at boot. Every model downloads them all: on StartOS in the background after the "
                 "boot preset starts, as far as the disk holds them, and again when an update or new hardware adds a "
                 "preset; on Ubuntu when ./setup.sh runs.",
    },
    # not the engine's: who may switch the server's model besides the console (docs/CHAT-API.md, "An app switches the
    # model"); the gateway reads it at once, nothing restarts
    "app_switch": {
        "title": "Apps may switch the model",
        "values": {"no": "No: only the console switches it (recommended)",
                   "idle": "When nobody else is using it: apps allowed to switch may"},
        "default": "no",
        "restart": False,
        "about": "The server runs one model at a time, for everyone. An app whose token has the switch scope (pairing "
                 "can ask for it) may switch the model when this is on, and only when no answer is running and no other "
                 "app has used the server in the last 5 minutes: it never stops anyone's answer, and the next start runs "
                 "the boot preset again. Off, only the console, the command line and schedules switch it.",
    },
}


def restarts(key: str) -> bool:
    """Whether setting `key` changes what the engine runs (it applies when the preset restarts), or applies at once."""
    return SETTINGS[key].get("restart", True)


def settings(cfg: dict) -> dict[str, str]:
    """This machine's settings, each at its default when unset (or set to a value it does not offer)."""
    s = dict(cfg.get("settings") or {})
    if s.get("packs") == "boot":                   # Models to keep's old value: only the boot preset's model (one now)
        s["packs"] = "one"
    return {k: (str(s[k]) if str(s.get(k)) in d["values"] else d["default"]) for k, d in SETTINGS.items()}


def with_settings(p: dict, s: dict[str, str]) -> dict:
    """Preset `p` as the settings `s` change it (a copy)."""
    p = {**p, "env": dict(p.get("env") or {})}
    if p.get("engine") == LLAMA:
        if s.get("context", "profile") != "profile":
            # never past what the preset's card holds ("max_context": Qwen4 on one 24 GB card, 131,072; 262,144 does
            # not start)
            p["context"] = min(int(s["context"]), int(p.get("max_context") or s["context"]))
        import profiles as PF
        if s.get("dense_slots") == "4" and (PF.DENSE_PACKS.get(p.get("pack")) or {}).get("slots_setting"):
            p["parallel"], p["drafts"] = 4, 0
            p["context"] = min(int(p["context"]), 32768)        # a slot's own context
        return p
    if p.get("engine") == DSV41:          # DeepSeek: the context only (exact answers is the Flash-Next engine's)
        if s.get("context", "profile") != "profile":
            # never past what was measured (max_context: 131,072 on the GB10)
            p["context"] = min(int(s["context"]), int(p.get("max_context") or s["context"]))
        return p
    if s.get("exact_answers") == "on":
        p["env"]["STRATA_ROUTE_TAIL_SKIP"] = "0"     # upstream's route tail skip off (drops misses at rank 7 and beyond)
    if s.get("context", "profile") != "profile" and not p.get("rope"):   # not the 1M presets, which stretch the model's own
        p["context"] = int(s["context"])
    return p


def set_setting(key: str, value: str) -> dict[str, str]:
    """Change one setting in presets.json; returns the settings now.  Raises KeyError or ValueError for a setting or a
    value that does not exist."""
    key = key.replace("-", "_")
    if key not in SETTINGS:
        raise KeyError(f"there is no setting {key!r}: {', '.join(SETTINGS)}")
    value = str(value).replace(",", "").lower()
    if value not in SETTINGS[key]["values"]:
        raise ValueError(f"{key} is one of: {', '.join(SETTINGS[key]['values'])}")
    cfg = load()
    cfg["settings"] = {**(cfg.get("settings") or {}), key: value}
    # in place, as profiles.apply writes it: the console's sandbox sees this file through a bind mount of the file itself
    with open(PRESETS_FILE, "a+", encoding="utf-8") as f:
        f.seek(0)
        f.truncate()
        f.write(json.dumps(cfg, indent=2) + "\n")
    return settings(cfg)


def effective(cfg: dict) -> dict:
    """presets.json with the settings applied to every preset: what the engine runs (and what the console shows)."""
    s = settings(cfg)
    return {**cfg, "presets": {n: with_settings(p, s) for n, p in (cfg.get("presets") or {}).items()}}


DEFAULT_MODEL_ID = "qwen3.8-flash-next"


def server_model_id(cfg: dict) -> str:
    """The server's own model ID (server.model_id): every preset answers to it, whichever model it runs."""
    return str((cfg.get("server") or {}).get("model_id", DEFAULT_MODEL_ID))


def model_id(cfg: dict, p: dict) -> str:
    """The ID of the model preset `p` runs: a model pack's own (profiles.MODEL_PACKS model_id), else the server's."""
    import profiles as PF
    return str((PF.MODEL_PACKS.get(p.get("pack")) or {}).get("model_id") or server_model_id(cfg))


def model_label(p: dict) -> str:
    """The short name of the model preset `p` runs ("Dense", "DeepSeek", "Flash-Next")."""
    import profiles as PF
    return str((PF.MODEL_PACKS.get(p.get("pack")) or {}).get("label") or PF.FLASH_NEXT_LABEL)


def conversation_cost(p: dict) -> dict | None:
    """What one conversation kept ready takes of preset `p`'s cache budget, {base_mib, kib_per_token}: the preset's own
    "conversation_cost", else its pack's (profiles.CONVERSATION_COST); None when neither has a usable one."""
    import profiles as PF
    for c in (p.get("conversation_cost"), PF.CONVERSATION_COST.get(p.get("pack"))):
        if (isinstance(c, dict) and all(isinstance(c.get(k), (int, float)) and not isinstance(c.get(k), bool)
                                        and c[k] >= 0 for k in ("base_mib", "kib_per_token"))):
            return {"base_mib": c["base_mib"], "kib_per_token": c["kib_per_token"]}
    return None


def flag_value(args: list[str], flag: str) -> str | None:
    """The value of the last `flag` in `args` (as "--flag value" or "--flag=value"), or None."""
    v = None
    for i, a in enumerate(args):
        k, eq, rest = a.partition("=")
        if k == flag:
            v = rest if eq else (args[i + 1] if i + 1 < len(args) else None)
    return v


def strata_cache(p: dict, top: dict) -> tuple[int | None, int | None]:
    """(conversation cache slots, its budget in MiB) as preset `p`'s command line sets them, each None when it does not
    say (Strata's own default then applies, which the status does not guess)."""
    args = joined_args(top.get("args", []), p.get("args", []))
    out = []
    for flag in ("--conversation-cache-slots", "--conversation-cache-mib"):
        try:
            v = flag_value(args, flag)
            out.append(int(v) if v is not None else None)
        except ValueError:
            out.append(None)
    return out[0], out[1]


def llama_cache_mib(p: dict) -> int | None:
    """llama-server's prompt cache budget for dense preset `p` (cache_ram_mib, as llama_run sets it)."""
    words = [str(x) for a in p.get("args", []) for x in (a.split() if isinstance(a, str) else [a])]
    return cache_ram_mib(["--cache-ram", str(LLAMA_CACHE_RAM_MIB)] + words)


# engine flags a preset's own args set in place of the profile's (common.args), so each is on the command line once
OWN_FLAGS = ("--conversation-cache-mib", "--conversation-cache-slots")


def joined_args(common: list, own: list) -> list[str]:
    """The profile's engine args, then the preset's, one word each; a flag of OWN_FLAGS (and its value) the preset sets
    leaves the profile's out (Strata would take the later one too, but the command line then says both)."""
    def words(lst: list) -> list[str]:
        return [str(x) for a in lst for x in (a.split() if isinstance(a, str) else [a])]
    c, o = words(common), words(own)
    mine = {x for x in o if x in OWN_FLAGS}
    out, i = [], 0
    while i < len(c):
        if c[i] in mine:
            i += 2
            continue
        out.append(c[i])
        i += 1
    return out + o


def expand(x: str) -> str:
    return x.replace("{outcrop_home}", str(OUTCROP_HOME)).replace("{strata}", str(STRATA))


def min_start_gib(p: dict) -> float:
    """The least free RAM (GiB) preset `p` (as the settings change it) starts with: what the engine's own start refuses
    below (engine_args: the experts' minimum and StartOS's reserve, beside the other conversations' attention caches).
    Below FULL_ARENA_GIB a Flash-Next preset still runs, keeping the most used experts in RAM; a dense model needs its
    prompt cache (--cache-ram) and its picture encoder."""
    if p.get("engine") == LLAMA:
        return 8 + 4
    if p.get("engine") == DSV41:
        # the engine sizes itself from what is free at its start (all of it, less its own 6 GiB headroom): its trunk,
        # caches and the experts' least share, measured on the GB10 (docs/FINDINGS.md)
        return DSV41_MIN_GIB
    ctx = int(p.get("context") or 0)
    try:
        slots = int(p.get("parallel") or 1)
    except (TypeError, ValueError):
        slots = 1
    extra = 0.0
    if slots > 1 and ctx > 8192:
        extra = (slots - 1) * ctx * KV_GIB_PER_MTOKEN.get(p.get("kv", "int8"), 2 * KV_GIB_PER_MTOKEN["int8"]) / (1 << 20)
    return MIN_EXPERTS_GIB + STARTOS_RESERVE_GIB + extra


def engine_args(p: dict, top: dict, strict: bool = True) -> tuple[list[str], dict, list[str]]:
    """The engine's command line, environment and notes for preset `p`.  `strict` (a start): a preset whose conversation
    slots leave too little RAM is refused; not strict (the console's editor, while the engine holds RAM of its own),
    that is a note."""
    pack = p["pack"]
    Q = pack.upper()
    q8 = p.get("q8_dense", top.get("q8_dense", True))
    mdir = OUTCROP_HOME / "models" / (f"{Q}-q8dense" if q8 else Q)
    ctx = int(p["context"])
    notes = []
    args = ["--pack", str(OUTCROP_HOME / "data" / "packs" / pack),
            "--native", str(mdir / SHARD.format(Q=Q, n=1)),
            "--ple-gguf", str(mdir / SHARD.format(Q=Q, n=2)),
            "--expert-profile", str(STRATA / "data" / "expert-profile.bin"),
            "--expert-cache", str(p.get("expert_cache", "auto")),
            "--prefill", str(p.get("prefill", "auto")),
            "--max-context", str(ctx)]
    if p.get("mtp", True):
        args += ["--spec", str(p.get("spec", 4)), "--spec-min-p", str(p.get("spec_min_p", 0.5)),
                 "--mtp", str(OUTCROP_HOME / "data" / "mtp" / "rt")]
        if p.get("draft_vocab", "en") != "all":
            args += ["--mtp-draft-vocab", str(STRATA / "data" / f"draft_vocab_{p.get('draft_vocab', 'en')}.bin")]
    if ctx > 8192:
        args += ["--kv", p.get("kv", "int8")]
    kvr = p.get("kv_resident", 32768 if ctx >= 65536 else None)
    if kvr:
        args += ["--kv-resident", str(kvr)]
    rope = p.get("rope")
    if rope:
        args += ["--rope-scaling", rope["scaling"], "--rope-scale", str(rope["scale"])]
    # RAM mode: every expert pinned in RAM when there is room, else the most used ones (the engine reads the rest from the file).
    # A GPU with unified memory ("mmap", the GB10) does neither: its cache and the RAM are the same memory, so the experts
    # are read from the model file in place and the cache holds them all (Strata's measured setting on that part).
    need = FULL_ARENA_GIB.get(pack, 60)
    free = mem_available_gib()
    # Several conversations at once ("parallel": Strata's --batch): each slot keeps its whole attention cache in pinned
    # RAM, the first one inside the reserve below, the others beside the experts.  Counted here before the RAM mode is
    # chosen: on StartOS the experts' budget shrinks to fit; on Ubuntu the engine sizes its RAM copy itself, so only the
    # mode follows.  Refused, on both, when what is left is too little to start (4 slots of 262K tokens on 32 GB stalled
    # a StartOS server for good, 2026-11-25).
    try:
        slots = int(p.get("parallel") or 1)
    except (TypeError, ValueError):
        raise ValueError(f"parallel must be a whole number, not {p.get('parallel')!r}") from None
    if slots > 1 and ctx > 8192:
        per_slot = ctx * KV_GIB_PER_MTOKEN.get(p.get("kv", "int8"), 2 * KV_GIB_PER_MTOKEN["int8"]) / (1 << 20)
        extra = (slots - 1) * per_slot
        if free - extra < MIN_EXPERTS_GIB + STARTOS_RESERVE_GIB:
            msg = (f"{slots} conversations of {ctx:,} tokens need about {slots * per_slot:.0f} GiB of RAM for their "
                   f"attention caches, and {free} GiB is available: too little left for the model. Use fewer "
                   f"(\"parallel\") or a shorter context (32,768 tokens takes about "
                   f"{32768 * KV_GIB_PER_MTOKEN['int8'] / (1 << 20):.1f} GiB a conversation)")
            if strict:
                raise ValueError(msg)
            notes.append(msg + " - counted again when it starts, with the RAM free then")
        free -= round(extra)
        notes.append(f"{slots} conversations at once: {extra:.1f} GiB of RAM kept for the others' attention caches")
    mode = p.get("ram_mode", top.get("ram_mode", "auto"))
    if mode == "mmap":
        args += ["--mmap-experts"]
        if os.environ.get("OUTCROP_PLATFORM") == "startos":
            # the file's pages count against StartOS's line like any other memory: the engine's guard keeps what it
            # adds on its own (the conversation cache) below it
            args += ["--memory-limit-mib", str(startos_memory_high_kib(meminfo_kib().get("MemTotal", 0)) // 1024)]
        resident = False
    elif mode == "resident" or (mode == "auto" and free < need):
        if os.environ.get("OUTCROP_PLATFORM") == "startos":
            budget, limit_mib = startos_budget(p, top, free)
            args += ["--resident-budget-gib", str(budget), "--memory-limit-mib", str(limit_mib)]
            notes.append(f"low-RAM mode: {free} GiB available below StartOS's memory line, {need} GiB needed to pin "
                         f"every expert; {budget} GiB of experts kept in RAM")
        else:
            args += ["--resident-experts"]
            notes.append(f"low-RAM mode: {free} GiB available, {need} GiB needed to pin every expert")
        resident = True
    else:
        resident = False
    env = {**top.get("env", {}), **p.get("env", {})}
    if resident:
        # In low-RAM mode the prompt planner's short chunks cost 13% on a 16K prompt and saved almost no disk reads
        # (measured with 32 GB of RAM). A preset can set it back.
        env = {"STRATA_PREFILL_HOST_PLAN": "0", **env}
    env = {k: v for k, v in env.items() if v is not None and k not in p.get("drop_env", [])}
    args += [expand(x) for x in joined_args(top.get("args", []), p.get("args", []))]
    return args, {k: expand(str(v)) for k, v in env.items()}, notes


# What a preset may hand the engine.  Checked here, where the engine's config is made, and not only in the console's
# editor: presets.json is writable from inside the console's sandbox, so a console that was taken over must not be able
# to run a program of its choosing, or load a library into the engine (LD_PRELOAD, CUDA_INJECTION64_PATH ...).
ENGINE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SAFE_ENV = re.compile(r"(STRATA_[A-Z0-9_]{1,60}|CUDA_VISIBLE_DEVICES|CUDA_DEVICE_ORDER|CUDA_MODULE_LOADING|OMP_NUM_THREADS|"
                      r"OMP_PROC_BIND|OMP_PLACES|OMP_WAIT_POLICY|MKL_NUM_THREADS|OPENBLAS_NUM_THREADS)")
SAFE_ARG = re.compile(r"(--?[a-z0-9][a-z0-9-]{0,48}(=[A-Za-z0-9._:,+-]{0,256})?|[A-Za-z0-9._:,+-]{1,256})")
SAFE_VALUE = re.compile(r"[A-Za-z0-9._:,+=-]{0,256}")       # an environment value: no paths, no spaces


UUID_RE = re.compile(r"GPU-[0-9a-fA-F-]{8,64}")


def gpu_index_by_uuid() -> dict[str, int]:
    """nvidia-smi's number for each card's UUID ({} when nvidia-smi cannot be run)."""
    import subprocess
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader"], capture_output=True,
                             text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = [ln.split(", ") for ln in out.splitlines() if ln.count(", ") == 1]
    return {u.strip(): int(i) for i, u in pairs if i.strip().isdigit()}


def card_numbers(common: dict) -> list[int]:
    """The cards a two-card profile runs on, as nvidia-smi numbers them now: from their UUIDs ("gpu_uuids", kept when
    the profile was applied), since a card added in a lower slot renumbers the others; else "gpu" as written.  Raises
    ValueError when one of those cards is not in the machine."""
    uuids, gpus = common.get("gpu_uuids"), common.get("gpu")
    if not uuids:
        return list(gpus or [])
    if gpus is not None and len(gpus) != len(uuids):
        raise ValueError(f"common.gpu names {len(gpus)} card(s) and common.gpu_uuids {len(uuids)}: the UUIDs choose the "
                         "cards (numbers shift); remove gpu_uuids to choose them by number, or give one preset its own "
                         "\"gpu\"")
    now = gpu_index_by_uuid()
    if not now:                                       # nvidia-smi cannot be run (a test, a fake engine): as written
        return list(gpus or [])
    missing = [u for u in uuids if u not in now]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(uuids)} cards this hardware profile runs on are not in this "
                         "machine now: apply the profile that fits (Update hardware settings on StartOS, `outcrop "
                         "profile` on Ubuntu)")
    return [now[u] for u in uuids]


def gpu_problem(g) -> str | None:
    """What is wrong with a "gpu" value (a preset's, or the profile's in "common"), or None: absent, or a list of 1 to 4
    different card numbers as nvidia-smi numbers them."""
    if g is None or (isinstance(g, list) and 1 <= len(g) <= 4 and len(set(g)) == len(g)
                     and all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 7 for x in g)):
        return None
    return "gpu is a list of 1 to 4 different GPU numbers, as nvidia-smi numbers them ([0, 1])"


def unsafe(cfg: dict, name: str) -> list[str]:
    """Why preset `name` must not run (empty: it may).  The rules of the console's editor that guard what the engine runs
    and where it listens (the editor checks more, for helpful messages)."""
    p, top = cfg["presets"][name], cfg.get("common", {})
    why = []
    import profiles as PF
    if p.get("engine") == LLAMA:
        if p.get("pack") not in PF.DENSE_PACKS:
            why.append(f"pack {p.get('pack')!r} is not a dense model: one of {', '.join(sorted(PF.DENSE_PACKS))}")
        if p.get("split", "tensor") not in ("tensor", "layer"):
            why.append("split is \"tensor\" or \"layer\"")
        for k in ("drafts", "parallel", "context"):
            v = p.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                why.append(f"{k} must be a whole number")
    elif p.get("engine") == DSV41:
        if p.get("pack") not in PF.DS_PACKS:
            why.append(f"pack {p.get('pack')!r} is not a DeepSeek model: one of {', '.join(sorted(PF.DS_PACKS))}")
        for k in ("parallel", "context"):
            v = p.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                why.append(f"{k} must be a whole number")
    elif p.get("pack") not in FULL_ARENA_GIB:
        why.append(f"pack {p.get('pack')!r} is not one of {', '.join(sorted(FULL_ARENA_GIB))}")
    if not re.fullmatch(r"[a-z0-9_]{1,16}", str(p.get("kv", "int8"))):
        why.append(f"kv {p.get('kv')!r} is not allowed")
    rope = p.get("rope")
    if rope is not None and (not isinstance(rope, dict) or rope.get("scaling") not in ("yarn", "linear")
                             or not isinstance(rope.get("scale"), (int, float))):
        why.append("rope is {\"scaling\": \"yarn\"|\"linear\", \"scale\": a number}")
    server = cfg.get("server") or {}
    if (cfg.get("gateway") or {}).get("enabled"):
        if server.get("private"):
            why.append("server.private is for bench/ab.py's own server, not with the gateway enabled")
        if str(server.get("host", "127.0.0.1")) not in ("127.0.0.1", "::1", "localhost"):
            why.append("with the gateway enabled, Strata must listen on 127.0.0.1 only")
    for k, v in {**top.get("env", {}), **p.get("env", {})}.items():
        if v is not None and not SAFE_VALUE.fullmatch(str(v)):
            why.append(f"the value of {k} is not allowed (letters, digits and . _ : , + = - only)")
    if gpu_problem(p.get("gpu", top.get("gpu"))):
        why.append(gpu_problem(p.get("gpu", top.get("gpu"))))
    u = top.get("gpu_uuids")
    if u is not None and not (isinstance(u, list) and len(u) <= 4 and all(isinstance(x, str) and UUID_RE.fullmatch(x) for x in u)):
        why.append("gpu_uuids is a list of up to 4 card UUIDs, as nvidia-smi prints them (GPU-...)")
    eng = p.get("engine", cfg.get("engine", "strata"))
    if not isinstance(eng, str) or not ENGINE_NAME.fullmatch(eng):
        why.append(f"engine {eng!r} is not a file name in {ENGINE_DIR}")
    for k in {**top.get("env", {}), **p.get("env", {})}:
        if not SAFE_ENV.fullmatch(str(k)):
            why.append(f"the variable {k!r} is not allowed")
    for a in top.get("args", []) + p.get("args", []):
        for tok in (a.split() if isinstance(a, str) else [str(a)]):
            if not SAFE_ARG.fullmatch(tok):
                why.append(f"the engine argument {tok!r} is not allowed")
    return why


def render(name: str, cfg: dict | None = None, strict: bool = True) -> tuple[Path, list[str]]:
    """Write $OUTCROP_HOME/cfg/<name>.json for preset `name`; returns its path and notes for the operator.  `strict`
    as engine_args: a switch's planning step renders while the running engine still holds its RAM, so it is not strict;
    outcrop-serve renders again when the engine starts, with the RAM free then, and is."""
    cfg = cfg or load()
    if name not in cfg["presets"]:
        raise KeyError(f"unknown preset {name!r}: choose one of {', '.join(cfg['presets'])}")
    bad = unsafe(cfg, name)
    if bad:
        raise ValueError(f"preset {name!r} refused: " + "; ".join(bad))
    p = with_settings(cfg["presets"][name], settings(cfg))
    if p.get("engine") == LLAMA:
        return render_llama(name, p, cfg)
    if p.get("engine") == DSV41:
        return render_dsv41(name, p, cfg)
    server = cfg.get("server", {})
    args, env, notes = engine_args(p, cfg.get("common", {}), strict=strict)
    changed = [f"{SETTINGS[k]['title'].lower()}: {v}" for k, v in settings(cfg).items()
               if v != SETTINGS[k]["default"] and restarts(k)]
    if changed:
        notes.append("settings: " + ", ".join(changed))
    engine = ENGINE_DIR / p.get("engine", cfg.get("engine", "strata"))
    mid = model_id(cfg, p)
    run = {
        "exe": str(engine), "args": args, "cwd": str(STRATA),
        "tokenizer": str(OUTCROP_HOME / "data" / "packs" / p["pack"] / "tokenizer"),
        "model_name": mid,
        # every Flash-Next preset answers to the stable id above; the alias says which preset runs (the engine's GET
        # /v1/models lists both, and the gateway learns the preset from it)
        "aliases": [f"{mid}:{name}"],
        "arch": "qwen4exp",
        "log": str(OUTCROP_HOME / "logs" / f"engine-{name}.log"),
        "lib_dirs": [CUDA_LIB], "cuda": int(cfg.get("cuda", 12)),
        "host": bind(cfg)[0], "port": bind(cfg)[1],
        "api_key": api_key(cfg),
        "engine_ready_s": 1800,
        "open_browser": False,
    }
    gpus = p.get("gpu") or card_numbers(cfg.get("common", {}))
    if gpus:
        # the cards to run on, numbered as nvidia-smi numbers them: two or more are Strata's layer split
        # (docs/MULTI_GPU.md); Strata sets CUDA_VISIBLE_DEVICES from it, so the profile's one-card pin goes.  A preset's
        # own "gpu" wins over the profile's ("common"), so one preset can run on one card of a two-card machine.
        run["gpu"] = list(gpus)
        env.pop("CUDA_VISIBLE_DEVICES", None)
    if env:
        run["env"] = env
    for k in ("parallel", "sampling", "reasoning_effort", "max_tokens", "allowed_hosts", "cors_origins", "trusted_origins",
              "pool_cores", "threads", "idle_unload_s"):
        v = p.get(k, server.get(k))
        if v is not None:
            run[k] = v
    vision = p.get("vision", cfg.get("common", {}).get("vision", "cpu"))
    mmproj = OUTCROP_HOME / "models" / "vision" / "mmproj-Qwen3.8-Flash-Next-BF16.gguf"
    if vision != "off" and mmproj.exists() and (ENGINE_DIR / "strata-vision").exists():
        run["args"] = run["args"] + ["--vision"]
        v = cfg.get("common", {}).get("vision_cfg", {})
        run["vision"] = {"exe": str(ENGINE_DIR / "strata-vision"), "mmproj": str(mmproj),
                         "model": args[args.index("--native") + 1], "gpu": vision == "gpu",
                         "max_tokens": int(v.get("max_tokens", 300)), "threads": min(int(v.get("threads", 16)), os.cpu_count() or 16)}
        if "elastic" in v:
            # Strata starts a GPU encoder with the first picture by default; false loads it with the engine and keeps it
            run["vision"]["elastic"] = v["elastic"] is True
    elif vision != "off":
        notes.append("pictures off: the vision encoder or its model file is missing")
    out = OUTCROP_HOME / "cfg" / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    tmp = out.with_suffix(".tmp")
    # it holds Strata's internal key: readable by its owner only
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(run, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(out)
    return out, notes


def write_run(name: str, run: dict) -> Path:
    """$OUTCROP_HOME/cfg/<name>.json, readable by its owner only (it holds Strata's internal key)."""
    out = OUTCROP_HOME / "cfg" / f"{name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    tmp = out.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(run, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(out)
    return out


def render_llama(name: str, p: dict, cfg: dict) -> tuple[Path, list[str]]:
    """A dense model's config for lib/llama_adapter.py (llama_run), written for the engine's start."""
    exe = ENGINE_DIR / LLAMA
    if not exe.exists():
        raise ValueError(f"preset {name!r} needs {exe}, which is not installed (setup/build-llama-server.sh builds it)")
    run, notes = llama_run(name, p, cfg)
    return write_run(name, run), notes


def dsv41_run(name: str, p: dict, cfg: dict) -> tuple[dict, list[str]]:
    """DeepSeek-V4.1's config for Strata's own server (serve/server.py), which starts strata-dsv41 when the arch is
    deepseek41: its pack (setup/prep-packs.sh), the context, pictures with the engine's own tower, DSpark drafts.
    Measured on the GB10 (docs/FINDINGS.md, 2026-12-10): Strata's setup's settings for a unified-memory
    machine (the drafts' confidence floor 0.65, a 16K-token prompt chunk) less its DS4_ASYNC_T=4, which was measured on
    the Strix Halo and is ~5% slower here; five experts a word (the engine's own choice, "faster": six is ~8% slower).
    `p` is the preset as the settings change it (with_settings).  Writes nothing (the preset editor shows it)."""
    import profiles as PF
    pack_dir = OUTCROP_HOME / "data" / "packs" / p["pack"]
    host, port = bind(cfg)
    ctx = int(p.get("context") or 131072)
    mid, sid = model_id(cfg, p), server_model_id(cfg)
    vision = p.get("vision", (cfg.get("common") or {}).get("vision", "on"))   # off: no pictures (the profile's or its own)
    args = ["--pack", str(pack_dir), "--max-context", str(ctx), "--eos", "1",
            "--vision", "off" if vision == "off" else "on", "--dspark", "auto", "--dspark-conf", "0.65",
            "--prefill-chunk", "16384"]
    for a in p.get("args", []):
        args += a.split() if isinstance(a, str) else [str(a)]
    notes = [f"{PF.DS_PACKS[p['pack']]['title']} {PF.DS_PACKS[p['pack']]['quantization']}, {ctx:,} tokens, "
             f"pictures {'off' if vision == 'off' else 'on'}"]
    run = {
        "exe": str(ENGINE_DIR / DSV41), "args": args, "cwd": str(STRATA),
        "tokenizer": str(pack_dir / "tokenizer"),
        "model_name": mid, "aliases": [f"{mid}:{name}"] + ([f"{sid}:{name}"] if sid != mid else []),
        "arch": "deepseek41",
        "log": str(OUTCROP_HOME / "logs" / f"engine-{name}.log"),
        "lib_dirs": [CUDA_LIB, str(ENGINE_DIR)], "cuda": int(cfg.get("cuda", 12)),
        "host": host, "port": port, "api_key": api_key(cfg),
        # the first start reads the trunk and the most-used experts from ~240 GB of files
        "engine_ready_s": 3600, "open_browser": False,
    }
    env = {k: str(v) for k, v in (p.get("env") or {}).items()}
    if env:
        run["env"] = env
    server = cfg.get("server", {})
    for k in ("parallel", "sampling", "reasoning_effort", "max_tokens", "allowed_hosts", "cors_origins", "trusted_origins",
              "idle_unload_s"):
        v = p.get(k, server.get(k))
        if v is not None:
            run[k] = v
    return run, notes


def render_dsv41(name: str, p: dict, cfg: dict) -> tuple[Path, list[str]]:
    """DeepSeek-V4.1's run config, written for the engine's start."""
    exe = ENGINE_DIR / DSV41
    if not exe.exists():
        raise ValueError(f"preset {name!r} needs {exe}, which is not installed (Strata's engine built with BUILD_DSV41=1)")
    run, notes = dsv41_run(name, p, cfg)
    return write_run(name, run), notes


def cache_ram_mib(args: list[str]) -> int | None:
    """llama-server's prompt cache budget as `args` set it: the last --cache-ram (or -cram) wins, as in llama.cpp's own
    parsing; -1 is no limit, 0 off.  None when no value can be read (the status then counts on no prompt cache)."""
    v = None
    for i, a in enumerate(args):
        k, eq, rest = a.partition("=")
        if k in ("--cache-ram", "-cram"):
            v = rest if eq else (args[i + 1] if i + 1 < len(args) else None)
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def llama_run(name: str, p: dict, cfg: dict) -> tuple[dict, list[str]]:
    """A llama.cpp model's config for lib/llama_adapter.py (the dense model, Qwen4): llama.cpp's server on a private port
    behind the adapter, which serves the API on Strata's address with Strata's internal key, and the telemetry the
    console reads.  Measured on Quadro M6000s (docs/FINDINGS.md): on two cards the tensor split (both cards on every
    layer) over NCCL with peer-to-peer off (the cards' direct path was broken on the test machine); flash attention; MTP
    drafts, from a draft layer of their own (the dense model) or the model's own head (Qwen4).  A preset's "gpu" names
    the cards it runs on, and "split" how a model shares them: "tensor" (the default: both cards on every layer, the
    dense model) or "layer" (each card its half of the layers: Qwen4 on two cards, measured as fast as one card and
    reading faster than the tensor split, with room for its 262K context).
    `p` is the preset as the settings change it (with_settings).  Writes nothing (the preset editor shows it)."""
    import profiles as PF
    pack = PF.DENSE_PACKS[p["pack"]]
    d = OUTCROP_HOME / "models" / pack["dir"]
    model = d / pack["model"]
    draft = d / pack["draft"] if pack.get("draft") else None     # None: the MTP head in the model's own file
    mmproj = d / pack["mmproj"] if pack.get("mmproj") else None
    host, port = bind(cfg)
    gpus = p.get("gpu") or card_numbers(cfg.get("common", {}))
    slots = int(p.get("parallel") or 1)
    drafts = int(p.get("drafts", 3) or 0)
    ctx = int(p["context"])
    # the dense model's own ID (qwen3.8-27b); its preset alias, and the server's name with the preset, which it answered
    # to before it had its own ID (the gateway still gives any request for the server's own name to the model that runs)
    mid, sid = model_id(cfg, p), server_model_id(cfg)
    aliases = [f"{mid}:{name}"] + ([f"{sid}:{name}"] if sid != mid else [])
    notes = []
    exe = ENGINE_DIR / LLAMA
    args = ["-m", str(model), "-ngl", "99", "-fa", "on", "-np", str(slots), "-c", str(ctx * slots),
            "--alias", mid, "--metrics", "--slots", "--no-webui", "--jinja"]
    if len(gpus) > 1:
        args += ["-sm", p.get("split") or "tensor"]       # Qwen4: by layer, as fast as one card, its full context
    elif gpus:
        args += ["-sm", "none", "-mg", "0"]
    if drafts:
        args += ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(drafts)]
        args += ["-md", str(draft), "-ngld", "99"] if draft else []
    if mmproj is not None and p.get("vision", "cpu") != "off":
        # pictures, read on the CPU (as Flash-Next's encoder is): the cards are full with the model and its drafts
        args += ["--mmproj", str(mmproj), "--no-mmproj-offload"]
    else:
        args += ["--no-mmproj"]
    args += ["--cache-ram", str(LLAMA_CACHE_RAM_MIB)]
    args += [str(a) for a in pack.get("args", [])]           # the model's own (its sampling): a preset's come after
    for a in p.get("args", []):
        args += a.split() if isinstance(a, str) else [str(a)]
    cache_ram = cache_ram_mib(args)
    env = {"NCCL_P2P_DISABLE": "1", **{k: str(v) for k, v in (p.get("env") or {}).items()
                                      if k not in p.get("drop_env", [])}}
    if gpus:
        visible = ",".join(str(g) for g in gpus)
        pin = str((cfg.get("common", {}).get("env") or {}).get("CUDA_VISIBLE_DEVICES") or "")
        if p.get("gpu") and pin.startswith("GPU-"):
            # a one-card profile on a machine with other cards pins its card by UUID (profiles.apply): a preset's own
            # cards ("gpu": [0], Qwen4) count within that pin, not nvidia-smi's numbering (a display card at index 0)
            pinned = [u.strip() for u in pin.split(",") if u.strip()]
            visible = ",".join(pinned[g] for g in gpus if 0 <= g < len(pinned)) or pin
        env.update({"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": visible})
    notes.append(f"{pack.get('title', 'dense model')} ({pack['model']}) on {len(gpus) or 1} card(s), {slots} conversation(s) of "
                 f"{ctx:,} tokens, {'drafts of ' + str(drafts) if drafts else 'no drafts'}")
    run = {
        "kind": "llama", "exe": str(exe), "args": args, "env": env, "lib_dirs": [CUDA_LIB, str(ENGINE_DIR)],
        "host": host, "port": port, "upstream_port": port + 10, "api_key": api_key(cfg),
        "model_name": mid, "aliases": aliases, "preset": name,
        "log": str(OUTCROP_HOME / "logs" / f"engine-{name}.log"),
        "model_file": str(model), "draft_file": str(draft) if drafts and draft else None,
        "gpu": list(gpus), "slots": slots, "context": ctx, "drafts": drafts,
        "images": "--mmproj" in args, "quantization": pack.get("quantization"),
        "cache_ram_mib": cache_ram, "engine_ready_s": 1800,
    }
    return run, notes


if __name__ == "__main__":
    import sys
    for n in sys.argv[1:] or names():
        path, notes = render(n)
        print(path, *notes, sep="\n  ")
