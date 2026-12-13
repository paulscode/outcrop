"""Hardware profiles: which presets a machine gets, from its GPU and its RAM.

A profile is a file in profiles/: a presets.json template plus a "profile" block that says which machines it is for,
which model packs it needs, and which preset starts at boot. A profile can extend another ("extends"): objects merge
key by key, anything else (lists, numbers, strings) is replaced, and null removes a key. Profiles marked "abstract"
are only for extending.

`outcrop profile ...` and ./setup.sh use this module. Applying a profile writes $OUTCROP_HOME/presets.json, the file the
engine, the gateway and the console read.
"""
from __future__ import annotations

import copy
import datetime as dt
import difflib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
PROFILE_DIR = Path(os.environ.get("OUTCROP_PROFILES") or PROJECT / "profiles")
OUTCROP_HOME = Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop")
PRESETS_FILE = Path(os.environ.get("OUTCROP_PRESETS") or OUTCROP_HOME / "presets.json")

# Disk space, in GB, measured on the reference system: each pack's download, its Q8-dense copy and its prepared pack
# files, and what every install needs (the shared n-gram table, the MTP draft layer, the picture encoder, sources,
# the engine and the CUDA installer).
PACK_GB = {"q2_0": 76, "iq2_xs": 80, "iq3_xxs": 94, "iq3_s": 109, "dense-q8": 31, "qwen4-iq4": 33, "dsv41-iq2": 242}
# without the Q8-dense copy, which only the Maxwell profiles make: the download and the pack files (measured on a StartOS
# server, 2026-11-22: the copy is as big as shard 1 again; IQ3_S's shard 1 from its 84 GB download less the shared table)
PACK_GB_NO_Q8 = {"q2_0": 40, "iq2_xs": 42, "iq3_xxs": 48, "iq3_s": 57, "dense-q8": 31, "qwen4-iq4": 33, "dsv41-iq2": 242}
# The models llama.cpp's server runs (engine llama-server, behind lib/llama_adapter.py; "dense" packs, after the first of
# them): plain files in models/<dir>, nothing to prepare, and none of Flash-Next's shared files
# (setup/download-models.sh).  model_id: the model ID it answers to (the Flash-Next packs answer to presets.json's
# server.model_id); label: its short name in the status (docs/CHAT-API.md); title: its name in the console; files: all
# of its files (downloaded and checked); model, draft and mmproj: which of them llama-server loads as what (draft None:
# the MTP head is in the model's own file); args: llama-server options the model always wants (its sampling);
# slots_setting: the setting "Dense model: conversations at once" applies to it (measured for Qwen3.8-27B only).
#   dense-q8: Qwen3.8-27B at Q8_0 from ggml-org, with its MTP draft layer (the two-card profiles' `dense` preset)
#   qwen4-iq4: Qwen4-35B-A3B at unsloth's UD-IQ4_XS (shard 2 is its 11.5 GB engram, which stays in RAM or on disk,
#         never on the card), its MTP head in shard 1; on one card (internal_docs/qwen4-lab.md, docs/FINDINGS.md).
#         IQ4_XS writes as fast as UD-Q4_K_S with the Maxwell patches (38.8 against 39.3 tok/s) and is 2.2 GB smaller,
#         which goes to the context.  Its reasoning effort is the template's (high) unless a request sets
#         chat_template_kwargs.reasoning_effort (low answered 24 of 24 checked tasks in 22 s each, high 23 in 36): a
#         server-wide default would break enable_thinking=false, which the template refuses beside any effort but off
DENSE_PACKS = {
    "dense-q8": {"dir": "dense", "quantization": "Q8_0", "model_id": "qwen3.8-27b", "label": "Dense",
                 "title": "Qwen3.8-27B", "slots_setting": True,
                 "files": ["Qwen3.8-27B-Q8_0.gguf", "mtp-Qwen3.8-27B-Q8_0.gguf", "mmproj-Qwen3.8-27B-Q8_0.gguf"],
                 "model": "Qwen3.8-27B-Q8_0.gguf", "draft": "mtp-Qwen3.8-27B-Q8_0.gguf",
                 "mmproj": "mmproj-Qwen3.8-27B-Q8_0.gguf"},
    "qwen4-iq4": {"dir": "qwen4", "quantization": "IQ4_XS", "model_id": "qwen4-35b-a3b", "label": "Qwen4",
                  "title": "Qwen4-35B-A3B",
                  "files": ["Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf", "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf",
                            "mmproj-Qwen4-35B-A3B-F16.gguf"],
                  "model": "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf", "draft": None,
                  "mmproj": "mmproj-Qwen4-35B-A3B-F16.gguf",
                  "args": ["--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0"]},
}
# The models Strata's DeepSeek engine runs (engine strata-dsv41, through Strata's own server with the run config's arch
# deepseek41): its files in models/<dir> (setup/download-models.sh), and a pack Strata's pack tool makes of them in
# data/packs/<pack> (setup/prep-packs.sh: the files are referenced in place, a few MB written, with Strata's expert profile).
# The keys as DENSE_PACKS's.
#   dsv41-iq2: DeepSeek-V4.1-Flash (763B, ~15B active a word) at ISTA-DASLab's GSQ-RCO IQ2_XXS (2.00 bpw, 132 GB of
#         experts), its 110.6 GB Engram table read from the disk, the DSpark drafter and the picture tower; on the GB10
#         (docs/FINDINGS.md)
DS_PACKS = {
    "dsv41-iq2": {"dir": "dsv41", "quantization": "IQ2_XXS", "model_id": "deepseek-v4.1-flash", "label": "DeepSeek",
                  "title": "DeepSeek-V4.1-Flash",
                  "files": [*(f"DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XXS-{i:05d}-of-00006.gguf" for i in range(1, 6)),
                            "DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf", "DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf",
                            "dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf", "mmproj-BF16.gguf"]},
}
# every model with files of its own (not Flash-Next's packs): its ID, label, title and files
MODEL_PACKS = {**DENSE_PACKS, **DS_PACKS}
FLASH_NEXT_LABEL = "Flash-Next"
# What one conversation kept ready takes of the engine's cache budget, a few turns in, by model pack: about base_mib +
# kib_per_token x tokens / 1024 MiB (the status's conversations.cache.per_conversation, docs/CHAT-API.md; how they were
# measured: docs/FINDINGS.md, "What a kept conversation takes").  A preset may give its own ("conversation_cost").  In
# the code, not only in the profiles, so a presets.json written before them has the figures too.
#   q2_0: two M6000s, Strata's "parked" log lines at 4K to 99K tokens: about 330 MB + 20.5 kB a token at the first park,
#         each later turn adding 120-200 MB; rounded up to cover a few turns.
#   iq3_xxs: measured equal to q2_0 on two M6000s (first parks at 4K and 11K within 1%); iq3_s: assumed equal (the same
#         attention layout; the experts' quantization is not in a snapshot), not measured.
#   dense-q8: llama.cpp's prompt cache on two M6000s, conversations built in turns as agents do: 923 MiB at 4K tokens,
#         1,879 at 11K, 6,235 at 42K, 11,918 at 101K (beyond an 8 GiB cache: not kept at all); 600 + 140 is over every
#         one of them, so the status errs towards fewer conversations kept, never more.
#   qwen4-iq4: llama-server's anonymous RSS on one M6000, conversations built in turns of 4,500 words, each pushed out
#         of the slot by the next (98c7da3 no longer logs the cache's sizes): 466 MiB at 4.9K tokens, 744 at 9.7K, 1,417
#         at 34K, 2,392 at 68K, counting what grew while each was built as well as when it left; 500 + 30 is over all four
#         (its DeltaNet layers keep a fixed state, and only one layer in four an attention cache)
#   dsv41-iq2: DeepSeek's compressed attention keeps little (the engine's caches 0.12 GB at 131,072 tokens on the GB10),
#         and the engine keeps conversations as files of its own (about 19 MB each at 4,500 to 46,000 tokens, slots in its
#         log folder), not in a budget the status reads (its /metrics has no conversation_cache); the figure for the record
CONVERSATION_COST = {"q2_0": {"base_mib": 450, "kib_per_token": 20},
                     "iq3_xxs": {"base_mib": 450, "kib_per_token": 20},
                     "iq3_s": {"base_mib": 450, "kib_per_token": 20},
                     "dense-q8": {"base_mib": 600, "kib_per_token": 140},
                     "qwen4-iq4": {"base_mib": 500, "kib_per_token": 30},
                     "dsv41-iq2": {"base_mib": 20, "kib_per_token": 1}}
BASE_GB = 42


def merge(a, b):
    """b over a: objects merge key by key, null deletes, anything else replaces."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return copy.deepcopy(b)
    out = copy.deepcopy(a)
    for k, v in b.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = merge(out.get(k), v) if isinstance(v, dict) else copy.deepcopy(v)
    return out


PROFILE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def raw(name: str) -> dict:
    # only a profile file of PROFILE_DIR by its plain name: presets.json names it, and that file may be edited by hand
    # (a path there would make any JSON file a "profile", and its packs a list of folders to delete)
    if not isinstance(name, str) or not PROFILE_NAME.match(name):
        raise KeyError(f"{name!r} is not a profile name (outcrop profile list shows them)")
    p = PROFILE_DIR / f"{name}.json"
    if not p.is_file():
        raise KeyError(f"no profile {name!r} in {PROFILE_DIR} (outcrop profile list shows them)")
    return json.loads(p.read_text(encoding="utf-8"))


def compose(name: str, _seen: tuple = ()) -> dict:
    """The profile with everything it extends merged in."""
    if name in _seen:
        raise ValueError(f"profiles extend each other in a loop: {' -> '.join((*_seen, name))}")
    me = raw(name)
    if not isinstance(me, dict) or not isinstance(me.get("profile"), dict):
        raise ValueError(f"profile {name!r} has no \"profile\" block (docs/PROFILES.md)")
    parent = me["profile"].get("extends")
    if not parent:
        return me
    out = merge(compose(parent, (*_seen, name)), me)
    out["profile"] = me["profile"]                  # the profile block is the profile's own, never inherited
    return out


def usable(name: str) -> dict:
    """The composed profile, if it can be applied: not an abstract one (those are only for extending)."""
    prof = compose(name)
    if prof.get("profile", {}).get("abstract"):
        raise ValueError(f"{name} is only for other profiles to extend; choose one of {', '.join(names())}")
    return prof


def names(include_abstract: bool = False) -> list[str]:
    out = []
    for p in sorted(PROFILE_DIR.glob("*.json")):
        try:
            prof = json.loads(p.read_text(encoding="utf-8")).get("profile") or {}
            lo = (prof.get("match", {}).get("ram_gib") or [0])[0]
        except Exception:                                # a broken file: compose() reports it to whoever asks
            prof, lo = {}, 0
        if include_abstract or not prof.get("abstract"):
            out.append((lo, p.stem))
    return [n for _, n in sorted(out)]           # smallest RAM first


def disk_gb(prof: dict) -> int:
    sizes = PACK_GB if prof.get("common", {}).get("q8_dense", True) else PACK_GB_NO_Q8
    return BASE_GB + sum(sizes.get(p, 100) for p in prof["profile"].get("packs", []))


# ------------------------------------------------------------------------------------------------- the machine

def _run(*cmd) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def facts() -> dict:
    """What matters for choosing a profile, read from this machine."""
    f: dict = {"gpus": [], "ram_gib": 0, "cpus": os.cpu_count() or 0, "os": {}, "driver": None, "arch": platform.machine()}
    for line in _run("nvidia-smi", "--query-gpu=name,memory.total,driver_version,pcie.link.gen.max,pcie.link.width.current,"
                     "index,uuid", "--format=csv,noheader,nounits").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 7:
            try:
                vram, memory = int(float(parts[1] or 0)), "discrete"
            except ValueError:
                # "[N/A]": a GPU with no memory of its own, such as the GB10 (DGX Spark), whose memory is the CPU's
                vram, memory = 0, "unified"
            f["gpus"].append({"name": parts[0], "vram_mib": vram, "memory": memory,
                              "pcie": f"Gen{parts[3]} x{parts[4]}", "index": parts[5], "uuid": parts[6]})
            f["driver"] = parts[2]
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                f["ram_gib"] = round(int(line.split()[1]) / (1 << 20))
    except OSError:
        pass
    try:
        for line in open("/etc/os-release"):
            k, _, v = line.strip().partition("=")
            if k in ("ID", "ID_LIKE", "VERSION_ID", "PRETTY_NAME", "UBUNTU_CODENAME"):
                f["os"][k] = v.strip('"')
    except OSError:
        pass
    d = OUTCROP_HOME / "models"                    # (on Ubuntu it may be a link to another disk)
    while not d.exists() and d != d.parent:
        d = d.parent
    f["disk"] = {"path": str(OUTCROP_HOME), "free_gb": shutil.disk_usage(d).free // 10**9}
    return f


def matched_gpu(prof: dict, f: dict) -> dict | None:
    m = prof["profile"].get("match", {})
    return (next((g for g in f["gpus"] if g["name"] in m.get("gpus", [])), None)
            or next((g for g in f["gpus"] if g["name"] in m.get("similar_gpus", [])), None))


def gpu_count(prof: dict) -> int:
    """How many cards a profile runs on (match.gpu_count; 1 when it does not say)."""
    return int(prof["profile"].get("match", {}).get("gpu_count", 1))


def matched_gpus(prof: dict, f: dict) -> list[dict]:
    """This machine's cards the profile was made for (or of the same family), with enough VRAM, in nvidia-smi's order."""
    m = prof["profile"].get("match", {})
    names_ = set(m.get("gpus", [])) | set(m.get("similar_gpus", []))
    return [g for g in f["gpus"] if g["name"] in names_ and g["vram_mib"] >= m.get("vram_mib_min", 0)
            and g.get("memory", "discrete") == m.get("memory", "discrete")]


def fit(prof: dict, f: dict) -> tuple[str | None, list[str]]:
    """How well a profile fits this machine: "exact" (a GPU it was made for and RAM in its range), "similar" (a GPU
    of the same family), or None, with the reasons."""
    m = prof["profile"].get("match", {})
    why = []
    gpu = next((g for g in f["gpus"] if g["name"] in m.get("gpus", [])), None)
    kind = "exact" if gpu else None
    if not gpu:
        gpu = next((g for g in f["gpus"] if g["name"] in m.get("similar_gpus", [])), None)
        kind = "similar" if gpu else None
    if not gpu:
        names_ = ", ".join(g["name"] for g in f["gpus"]) or "no NVIDIA GPU found"
        return None, [f"made for {', '.join(m.get('gpus', []))}; this machine has {names_}"]
    if m.get("arch") and f.get("arch") not in m["arch"]:
        return None, [f"for {', '.join(m['arch'])} CPUs; this machine is {f.get('arch') or 'unknown'}"]
    if m.get("memory", "discrete") != gpu.get("memory", "discrete"):
        return None, [f"for a GPU with {m.get('memory', 'discrete')} memory; {gpu['name']} has "
                      f"{gpu.get('memory', 'discrete')} memory"]
    if gpu["vram_mib"] < m.get("vram_mib_min", 0):
        return None, [f"needs {m['vram_mib_min']} MiB of VRAM; {gpu['name']} has {gpu['vram_mib']}"]
    n = gpu_count(prof)
    if n > 1 and len(matched_gpus(prof, f)) < n:
        return None, [f"for {n} of these cards; this machine has {len(matched_gpus(prof, f))}"]
    if n > 1 and kind == "exact":
        other = [g["name"] for g in matched_gpus(prof, f)[:n] if g["name"] not in m.get("gpus", [])]
        if other:                                    # a mixed pair (an M6000 and an M40): of the family, not tested
            kind, gpu = "similar", next(g for g in matched_gpus(prof, f)[:n] if g["name"] in other)
    lo, hi = m.get("ram_gib", [0, 10**6])
    if not lo <= f["ram_gib"] < hi:
        return None, [f"for {lo} to {hi} GiB of RAM; this machine has {f['ram_gib']}"]
    if kind == "similar":
        why.append(f"{gpu['name']} is the same GPU family as {', '.join(m['gpus'])}, but this profile was not tested on it")
    return kind, why


def suggest(f: dict | None = None, max_cards: int | None = None) -> tuple[str | None, str, list[str]]:
    """The best profile for this machine: (name, "exact"/"similar"/"none", reasons); with `max_cards`, of the profiles
    that run on no more cards than that."""
    f = f or facts()
    if not f["gpus"]:
        return None, "none", ["no NVIDIA GPU found: is the NVIDIA driver installed? (`nvidia-smi` should list the card)"]
    found: dict[str, list] = {"exact": [], "similar": []}
    reasons = []
    for n in names():
        try:
            prof = compose(n)
            kind, why = fit(prof, f)
        except (KeyError, ValueError) as e:              # a broken profile file: say so, and go on
            reasons.append(f"{n}: cannot be read ({str(e).strip(chr(39))})")
            continue
        if kind and (max_cards is None or gpu_count(prof) <= max_cards):
            found[kind].append((gpu_count(prof), n, why))
        else:
            reasons += [f"{n}: {w}" for w in why]
    # the profile that uses the most of this machine's cards (a second card is used, even when it is only of the same
    # family: an M6000 and an M40), then an exact fit before a similar one; max() keeps the first of equals (RAM order)
    pool = [(cards, kind == "exact", n, why, kind) for kind in ("exact", "similar") for cards, n, why in found[kind]]
    if pool:
        _, _, n, why, kind = max(pool, key=lambda x: (x[0], x[1]))
        return n, kind, why
    return None, "none", reasons


# ------------------------------------------------------------------------------------------------- applying

def render(name: str, current: dict | None = None, f: dict | None = None) -> dict:
    """The presets.json a profile gives. The network sections (server, gateway, console) and the settings of an existing
    file are kept: they are this machine's choices, not the profile's. On a machine with more than one NVIDIA GPU (`f`, from facts()),
    the engine and the console are pointed at the card the profile matched, by its UUID."""
    prof = usable(name)
    out = {k: v for k, v in prof.items() if k != "profile"}
    n = gpu_count(prof)
    if f and n > 1:
        # a profile for several cards: Strata's layer split across the first n of them.  Their UUIDs are kept beside
        # the numbers (nvidia-smi's, as Strata reads them): a card added in a lower slot renumbers the others, and the
        # numbers are worked out again from the UUIDs at every start (strata_presets.render)
        cards = matched_gpus(prof, f)[:n]
        if len(cards) < n:
            raise ValueError(f"profile {name} runs on {n} cards and {len(cards)} can be seen (is the NVIDIA driver "
                             "working? `nvidia-smi` should list them)")
        out.setdefault("common", {})["gpu"] = [int(g["index"]) for g in cards]
        out["common"]["gpu_uuids"] = [g["uuid"] for g in cards]
    elif f and len(f.get("gpus", [])) > 1:
        g = matched_gpu(prof, f)
        if g and g.get("uuid"):
            out.setdefault("common", {}).setdefault("env", {})["CUDA_VISIBLE_DEVICES"] = g["uuid"]
    if current:
        for k in ("server", "gateway", "console", "settings"):
            if k in current:
                out[k] = current[k]
    p = prof["profile"]
    # presets_offered: every preset the profile had when this was made, so a preset the user later deletes (the raw
    # editor) is not offered again as new (offered())
    out = {"profile": {"name": p["name"], "title": p.get("title", ""), "default_preset": p.get("default_preset"),
                       "applied": dt.date.today().isoformat(), "presets_offered": sorted(prof.get("presets") or {})},
           **out}
    return out


def current() -> dict | None:
    try:
        return json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def diff(name: str) -> str:
    cur = current()
    new = render(name, cur, facts())
    a = json.dumps({k: v for k, v in (cur or {}).items() if k != "profile"}, indent=2).splitlines(True)
    b = json.dumps({k: v for k, v in new.items() if k != "profile"}, indent=2).splitlines(True)
    return "".join(difflib.unified_diff(a, b, f"{PRESETS_FILE} (now)", f"{PRESETS_FILE} (profile {name})"))


def apply(name: str) -> tuple[Path, Path | None]:
    """Write presets.json from profile `name`, keeping a copy of the old file. Returns (file, backup or None)."""
    cur = current()
    new = render(name, cur, facts())
    PRESETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if PRESETS_FILE.exists():
        backup = PRESETS_FILE.with_name(f"presets.json.{dt.datetime.now():%Y%m%d-%H%M%S}.bak")
        shutil.copy2(PRESETS_FILE, backup)
    # in place, not by renaming a new file over it: the console's sandbox sees this file through a bind mount of the
    # file itself, which would keep showing the old, deleted one
    with open(PRESETS_FILE, "a+", encoding="utf-8") as f:
        f.seek(0)
        f.truncate()
        f.write(json.dumps(new, indent=2) + "\n")
    os.chmod(PRESETS_FILE, 0o600)
    return PRESETS_FILE, backup


# ------------------------------------------------------------------------------------------------- the packs on disk
# A pack's own files: its download (models/Q2_0: shard 1, and a link to the shared n-gram shard), its Q8-dense copy and
# its prepared pack (data/packs/q2_0).  The n-gram table, the picture encoder and the MTP draft layer are shared by all.
STATE = Path(os.environ.get("OUTCROP_STATE") or OUTCROP_HOME / "state")     # as strata_presets and the console
HARDWARE_FILE = STATE / "hardware.json"
PACKS_NOTICE = STATE / "packs-notice.txt"         # first_packs()'s message, until StartOS's start has told it


def pack_paths(pack: str) -> list[Path]:
    if pack in MODEL_PACKS:
        d = OUTCROP_HOME / "models" / MODEL_PACKS[pack]["dir"]
        own = [OUTCROP_HOME / "data" / "packs" / pack, OUTCROP_HOME / "data" / "packs" / f"{pack}.tmp"] if pack in DS_PACKS else []
        return [d / f"{f}{x}" for f in MODEL_PACKS[pack]["files"] for x in ("", ".ok", ".aria2")] + own
    q = pack.upper()
    return [OUTCROP_HOME / "models" / q, OUTCROP_HOME / "models" / f"{q}-q8dense",
            OUTCROP_HOME / "models" / f"{q}-q8dense.tmp", OUTCROP_HOME / "data" / "packs" / pack]


def pack_ready(pack: str) -> bool:
    """Downloaded, checked and prepared (setup/download-models.sh, then setup/prep-packs.sh)."""
    if pack in MODEL_PACKS:
        d = OUTCROP_HOME / "models" / MODEL_PACKS[pack]["dir"]
        return (all((d / f"{f}.ok").is_file() for f in MODEL_PACKS[pack]["files"])
                and (pack not in DS_PACKS or (OUTCROP_HOME / "data" / "packs" / pack / "expert-profile.bin").is_file()))
    q = pack.upper()
    return ((OUTCROP_HOME / "models" / q / f"Qwen3.8-Flash-Next-GSQ-RCO-{q}-00001-of-00002.gguf.ok").is_file()
            and (OUTCROP_HOME / "data" / "packs" / pack / "native_experts.txt").is_file())


def boot_preset(cfg: dict) -> str | None:
    """The preset started at boot: the state file (as outcrop_control.default_preset), else the profile's default."""
    presets = cfg.get("presets") or {}
    try:
        v = (STATE / "default_preset").read_text(encoding="utf-8").strip()
        if v in presets:
            return v
    except OSError:
        pass
    d = (cfg.get("profile") or {}).get("default_preset")
    return d if d in presets else next(iter(presets), None)


def profile_packs(cfg: dict) -> list[str]:
    """The packs of the profile presets.json was made from (as setup/install.sh and docker/models.sh read them), else
    the packs its presets use."""
    try:
        packs = list(compose(cfg["profile"]["name"])["profile"]["packs"])
    except (KeyError, ValueError, TypeError):
        packs = sorted({p["pack"] for p in (cfg.get("presets") or {}).values() if p.get("pack")})
    return [p for p in packs if p in PACK_GB]              # only packs Outcrop knows (their files are deleted by name)


# "Models to keep" (the setting packs): which models stay on the disk, and when they are downloaded.
#   one   only the model that runs: a switch to another downloads it and deletes this one, and makes it the boot preset
#         (the only one whose model is there); the least disk, a download at every switch.  ("boot", its old name.)
#   lazy  (the default) the boot preset's model first; another as it is first switched to, then kept: switching back
#         downloads nothing.  A download that does not fit is refused, naming the kept models that could be removed.
#   all   every model of the profile, the boot preset's first and the others after it answers (at the install, after an
#         update that adds a preset, after a hardware change), as far as the disk holds them.
PACK_MODES = ("one", "lazy", "all")


def packs_mode(cfg: dict) -> str:
    """This machine's "Models to keep": one, lazy or all ("boot", the old name of one; unset, lazy)."""
    v = str((cfg.get("settings") or {}).get("packs") or "lazy")
    return "one" if v == "boot" else v if v in PACK_MODES else "lazy"


def boot_pack(cfg: dict) -> str | None:
    b = boot_preset(cfg)
    return ((cfg.get("presets") or {}).get(b) or {}).get("pack")


def wanted_packs(cfg: dict) -> list[str]:
    """The packs this machine downloads by itself: the boot preset's (one, lazy), or every pack of its profile (all)."""
    packs = profile_packs(cfg)
    if packs_mode(cfg) == "all":
        # the models of the presets this machine has: a preset the profile gained in an update (deepseek's 242 GB)
        # downloads once Update hardware settings has added it, not before; nor again after the user removed it
        used = {p.get("pack") for p in (cfg.get("presets") or {}).values()}
        return [p for p in packs if p in used] or packs[:1]
    pack = boot_pack(cfg)
    return [pack] if pack else packs[:1]


def downloading_pack() -> str | None:
    """The pack a switch is downloading (outcrop_control's state/download.json), or None."""
    try:
        p = json.loads((STATE / "download.json").read_text(encoding="utf-8")).get("pack")
        return str(p) if p else None
    except (OSError, ValueError, AttributeError):
        return None


def packs_in_order(cfg: dict) -> tuple[list[str], list[str]]:
    """(the boot preset's pack, the other packs to download): the first before the engine starts, the others after it
    answers (docker/models.sh), so a big pack another preset runs (DeepSeek's 242 GB) does not hold up the server.  The
    others (all) only as far as the disk holds them, in the profile's order: one that does not fit is left out."""
    packs = wanted_packs(cfg)
    pack = boot_pack(cfg)
    first = [pack] if pack in packs else packs[:1]
    rest, free = [], disk_free_gb() - DISK_SPARE_GB
    busy = downloading_pack()                     # (a switch's download has it: one process a pack)
    for p in packs:
        if p == busy and p not in first:
            continue
        if p in first or pack_ready(p):
            if p not in first:
                rest.append(p)                    # (ready: a check that it is complete costs seconds)
            continue
        need = pack_need_gb(cfg, p)
        if need <= free:
            rest.append(p)
            free -= need
    return first, rest


DISK_SPARE_GB = 10        # left free beside the models: the logs, the database and the conversations grow
SHARED_GB = 35            # Flash-Next's shared files (the n-gram table, the MTP draft layer, the picture encoder)


def pack_gb(cfg: dict, pack: str) -> int:
    """A pack's size on the disk, in GiB (PACK_GB; without the Q8 copy where the profile makes none)."""
    try:
        q8 = compose(cfg["profile"]["name"]).get("common", {}).get("q8_dense", True)
    except (KeyError, ValueError, TypeError):
        q8 = True
    return (PACK_GB if q8 else PACK_GB_NO_Q8).get(pack, 100)


def pack_need_gb(cfg: dict, pack: str) -> int:
    """What downloading `pack` takes of the disk now: its size, less what of it is there already, and Flash-Next's
    shared files when no Flash-Next pack has brought them."""
    need = max(0, pack_gb(cfg, pack) - _on_disk_gb([pack]))
    if pack not in MODEL_PACKS and not any((OUTCROP_HOME / "models" / "ngram").glob("*.ok")):
        need += SHARED_GB
    return need


def packs_on_disk(cfg: dict) -> list[str]:
    """The packs this machine has (complete), of its profile and any left from another profile."""
    return [p for p in dict.fromkeys([*profile_packs(cfg), *PACK_GB]) if pack_ready(p)]


def partial_packs(cfg: dict) -> list[str]:
    """Packs with files on the disk that are not complete: a download cancelled or stopped part way (aria2 allocates a
    file's full size at its start), never the one downloading now."""
    busy = downloading_pack()
    return [p for p in dict.fromkeys([*profile_packs(cfg), *PACK_GB])
            if p != busy and not pack_ready(p) and any(x.exists() for x in pack_paths(p))]


def removable_packs(cfg: dict, running: str | None = None) -> list[dict]:
    """The packs that may be removed to make room: on the disk (or partly: partial), not the running preset's nor the
    boot preset's, nor the one downloading.  [{"pack", "gb", "presets": the presets that run it, "partial"}], the
    biggest first."""
    run_pack = ((cfg.get("presets") or {}).get(running) or {}).get("pack") if running else None
    keep = {run_pack, boot_pack(cfg), downloading_pack()}
    out = []
    for p in packs_on_disk(cfg):
        if p in keep:
            continue
        users = [n for n, pr in (cfg.get("presets") or {}).items() if pr.get("pack") == p]
        out.append({"pack": p, "gb": pack_gb(cfg, p), "presets": users, "partial": False})
    for p in partial_packs(cfg):
        if p in keep:
            continue
        users = [n for n, pr in (cfg.get("presets") or {}).items() if pr.get("pack") == p]
        out.append({"pack": p, "gb": _on_disk_gb([p]), "presets": users, "partial": True})
    return sorted(out, key=lambda r: -r["gb"])


def remove_pack(pack: str) -> bool:
    """Delete a pack's files (never the shared ones).  True when there was something to delete."""
    if pack not in PACK_GB:
        raise ValueError(f"{pack!r} is not a model pack Outcrop knows")
    roots = [(OUTCROP_HOME / "models").resolve(), (OUTCROP_HOME / "data" / "packs").resolve()]
    paths = [p for p in pack_paths(pack) if p.exists() or p.is_symlink()]
    for p in paths:
        # never outside the models and packs folders (a link is deleted itself, not followed)
        where = p.parent.resolve() / p.name
        if not any(where.is_relative_to(r) and where != r for r in roots):
            raise ValueError(f"{p} is outside Outcrop's model folders: not deleted")
    # what makes it ready first (the .ok marks, the prepared pack): a delete that fails part way leaves a pack that is
    # not ready (resumed or removed later), never a half-deleted one that looks whole
    packs_dir = OUTCROP_HOME / "data" / "packs"
    for m in (packs_dir / pack / "native_experts.txt", packs_dir / pack / "expert-profile.bin",
              OUTCROP_HOME / "models" / pack.upper() / f"Qwen3.8-Flash-Next-GSQ-RCO-{pack.upper()}-00001-of-00002.gguf.ok"):
        if m.is_file() and not m.is_symlink():
            m.unlink()                             # the marks pack_ready reads, before anything else
    paths.sort(key=lambda p: 0 if p.name.endswith(".ok") or packs_dir in p.parents else 1)
    for p in paths:
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    return bool(paths)


def download_plan(cfg: dict, preset: str, running: str | None = None) -> dict:
    """What a switch to `preset`, whose pack is not on the disk, does about the download:
    {"preset", "pack", "need_gb", "free_gb", "mode", "fits": the disk holds it beside what is kept,
     "delete_first": the packs deleted before the download (one: when the disk cannot hold both, the running one too,
     so the server answers nothing until the download ends), "removable": what could be removed (lazy, all), "message"}."""
    pack = ((cfg.get("presets") or {}).get(preset) or {}).get("pack")
    mode = packs_mode(cfg)
    need, free = pack_need_gb(cfg, pack), disk_free_gb() - DISK_SPARE_GB
    out = {"preset": preset, "pack": pack, "need_gb": need, "free_gb": max(0, free), "mode": mode, "fits": need <= free,
           "delete_first": [], "removable": [], "message": ""}
    if mode == "one":
        others = [p for p in packs_on_disk(cfg) if p != pack]
        # and what other downloads left part way (aria2 allocates a file whole at its start, so they may hold most of a
        # disk sized for one model): one model is kept, so they go too
        # (never the boot preset's: at a first start it may be the one outcrop-models is downloading)
        partial = [p for p in dict.fromkeys([*profile_packs(cfg), *PACK_GB])
                   if p not in (pack, boot_pack(cfg)) and p not in others and not pack_ready(p)
                   and any(x.exists() for x in pack_paths(p))]
        run_pack = ((cfg.get("presets") or {}).get(running) or {}).get("pack") if running else None
        if need <= free:
            # downloaded beside the running one (and the boot preset's, when nothing runs), which stay until the switch
            # has been made: deleted after it
            out["delete_first"] = [p for p in others if p not in (run_pack, boot_pack(cfg))] + partial
        else:
            out["delete_first"] = others + partial
            freed = sum(pack_gb(cfg, p) for p in others) + _on_disk_gb(partial)
            out["fits"] = need <= free + freed
        if not out["fits"]:
            out["message"] = (f"{preset}'s model needs about {need} GB and the disk has {max(0, free)} GB free even without "
                              "the other models: free some space, or use a bigger disk")
        elif run_pack in out["delete_first"]:
            out["message"] = (f"the disk cannot hold {preset}'s model ({need} GB) beside the one that runs: Outcrop stops "
                              f"{running}, deletes its model and downloads {preset}'s; the server answers nothing until "
                              "the download ends")
        return out
    if need > free:
        out["removable"] = removable_packs(cfg, running)
        rm = ", ".join(f"{r['pack']} ({r['gb']} GB: {', '.join(r['presets']) or 'no preset'})" for r in out["removable"])
        out["message"] = (f"{preset}'s model needs about {need} GB and the disk has {max(0, free)} GB free"
                          + (f": remove a model that is kept ({rm}) first" if rm else ": free some space first"))
    return out


def disk_need_gb(cfg: dict, packs: list[str] | None = None) -> int:
    """The disk the packs take (all of the profile's, by default), with what every install needs."""
    try:
        q8 = compose(cfg["profile"]["name"]).get("common", {}).get("q8_dense", True)
    except (KeyError, ValueError, TypeError):
        q8 = True
    sizes = PACK_GB if q8 else PACK_GB_NO_Q8
    return BASE_GB + sum(sizes.get(p, 100) for p in (profile_packs(cfg) if packs is None else packs))


def setup_plan(name: str) -> dict:
    """What `./setup.sh` downloads and needs for profile `name` on this machine (Ubuntu): with Models to keep at lazy
    or one (the default lazy before presets.json exists), the boot preset's model only; at all, every model of the
    profile.  {"packs", "need_gb": the disk with what every install needs, "download_gb": about how much is fetched}."""
    cur = current()
    if cur and (cur.get("profile") or {}).get("name") == name:
        cfg = cur
    else:
        c = compose(name)                          # (its default preset: profiles list speed first, not every default)
        cfg = {"profile": {"name": name, "default_preset": c["profile"].get("default_preset")},
               "presets": c.get("presets") or {}, "settings": (cur or {}).get("settings")}
    packs = wanted_packs(cfg)
    flash = [p for p in packs if p not in MODEL_PACKS]
    download = sum(PACK_GB_NO_Q8.get(p, 100) for p in packs) + (SHARED_GB if flash else 0)
    return {"packs": packs, "need_gb": disk_need_gb(cfg, packs), "download_gb": download}


def disk_free_gb() -> int:
    """Free space where the models go, in GiB: the unit PACK_GB's sizes come out in (du on a StartOS server, 2026-11-24:
    Q2_0 77, IQ3_XXS 94, IQ3_S 109 with their Q8 copies; the shared files 35)."""
    d = OUTCROP_HOME / "models"                    # (on Ubuntu it may be a link to another disk)
    while not d.exists() and d != d.parent:
        d = d.parent
    return shutil.disk_usage(d).free // 2**30


def _on_disk_gb(packs: list[str]) -> int:
    """What the packs already downloaded take, of `packs`: room the downloads will not need again."""
    total = 0
    for pack in packs:
        for p in pack_paths(pack):
            if p.is_dir():
                for f in p.rglob("*"):
                    if f.is_file() and not f.is_symlink():
                        total += f.stat().st_size
            elif p.is_file() and not p.is_symlink():       # a model pack's own files (MODEL_PACKS)
                total += p.stat().st_size
    return total // 2**30


# ------------------------------------------------------------------------------------------------- hardware changes

def _ram_low(name: str) -> int:
    return (compose(name)["profile"].get("match", {}).get("ram_gib") or [0])[0]


def hardware(cfg: dict | None = None, f: dict | None = None) -> dict:
    """The profile presets.json came from against the one that fits this machine now.

    change: "none" (it still fits), "more" (more RAM or a second card: a bigger profile fits, offered), "less" (less RAM,
    or fewer cards than the profile runs on: its presets may not fit or start, so follow() moves to `target` by itself),
    "other" (another GPU, offered), or "unknown" (no profile fits, or no presets.json yet).  `fits` is the best profile
    for this machine; `target` the one to take now: `fits`, except after less RAM, where it uses no more cards than
    before (a second card is only ever offered).  `message` says it in words, for the console's alert and StartOS's
    task; `download_gb` is what taking `target` downloads."""
    cfg = current() if cfg is None else cfg
    f = f or facts()
    cur = ((cfg or {}).get("profile") or {}).get("name")
    fits, kind, why = suggest(f)
    out = {"profile": cur, "fits": fits, "target": fits, "ram_gib": f.get("ram_gib"), "change": "none", "message": "",
           "download_gb": 0, "new_packs": []}
    if not cur or not fits:
        out["change"] = "unknown"
        out["message"] = "; ".join(why[:3]) if not fits else ""
        return out
    try:
        cp = compose(cur)
    except (KeyError, ValueError):
        cp = None                                     # a profile this version no longer has
    fp = compose(fits)
    cur_cards = gpu_count(cp) if cp else 1
    have = len(matched_gpus(cp or fp, f))             # this machine's cards of the kind the profiles are for
    still = cp is not None and fit(cp, f)[0]
    if fits == cur or (still and gpu_count(fp) <= cur_cards):
        return out
    gpu_same = cp is None or bool(matched_gpu(cp, f))
    lower = cp is not None and _ram_low(fits) < _ram_low(cur)
    target = fits
    if not still and gpu_same and have < cur_cards:
        out["change"] = "less"                        # a card taken out, or failed: the split cannot start
        # by itself only to a profile that needs no download: the two-card profile's own one-card profile (the same
        # RAM), when what fits now is for more RAM; that is offered at the next start
        parent = (cp["profile"].get("extends") if cp else None)
        if cp and _ram_low(fits) > _ram_low(cur) and parent and parent in names() and gpu_count(compose(parent)) <= have:
            target = parent
    elif not still and gpu_same and lower:
        out["change"] = "less"
        if gpu_count(fp) > cur_cards:                 # never a second card by itself: the best fit with as many as before
            target = suggest(f, max_cards=cur_cards)[0] or fits
    elif not gpu_same:
        out["change"] = "other"
    else:
        out["change"] = "more"
    out["target"] = target
    tp = compose(target)
    out["cards"] = {"profile": cur_cards, "fits": gpu_count(fp), "target": gpu_count(tp), "machine": have}
    keep = wanted_packs({**(cfg or {}), "profile": {"name": target}, "presets": tp.get("presets", {})})
    out["new_packs"] = [p for p in keep if not pack_ready(p)]
    out["download_gb"] = disk_need_gb({"profile": {"name": target}}, out["new_packs"]) - BASE_GB if out["new_packs"] else 0
    title = tp["profile"].get("title", target)
    presets = ", ".join(tp.get("presets", {}))
    dl = f" It downloads {out['download_gb']} GB ({', '.join(out['new_packs'])})." if out["new_packs"] else ""
    if out["change"] == "less" and have < cur_cards:
        out["message"] = (f"This server now has {have} of the {cur_cards} cards profile {cur} runs on: profile {target} "
                          f"({title}) fits it.{dl}")
    elif out["change"] == "less":
        out["message"] = (f"This server now has {f['ram_gib']} GiB of RAM, less than profile {cur} is for: profile "
                          f"{target} ({title}) fits it, and its presets fit in this RAM.{dl}")
    elif out["change"] == "more":
        what = []
        if gpu_count(fp) > cur_cards:
            what.append(f"{have} cards")
        if cp is not None and _ram_low(fits) != _ram_low(cur):
            what.append(f"{f['ram_gib']} GiB of RAM")
        fewer = (f" It runs on {gpu_count(fp)} of the {have} cards (no profile for {have} at this RAM yet)."
                 if gpu_count(fp) < have else "")
        out["message"] = (f"This server now has {' and '.join(what) or 'new hardware'}: hardware profile {fits} ({title}) "
                          f"fits it, with presets {presets}. Outcrop keeps {cur} until you apply it.{fewer}{dl}")
    else:
        out["message"] = (f"This server's GPU is not the one profile {cur} was made for: {fits} ({title}) fits it. "
                          f"Outcrop keeps {cur} until you apply it.")
    return out


def change_to(name: str) -> dict:
    """Apply profile `name` because the hardware changed: presets.json (keeping the settings and the network sections,
    as apply), and a boot preset the new profile has.  Returns what changed, for the message."""
    before = current() or {}
    old_boot = boot_preset(before) if before else None
    apply(name)
    cfg = current() or {}
    boot = old_boot if old_boot in (cfg.get("presets") or {}) else (cfg.get("profile") or {}).get("default_preset")
    if boot and boot != old_boot:
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = STATE / "default_preset.tmp"
        tmp.write_text(boot + "\n", encoding="utf-8")
        tmp.replace(STATE / "default_preset")
    gone = [p for p in (before.get("presets") or {}) if p not in (cfg.get("presets") or {})]
    return {"from": (before.get("profile") or {}).get("name"), "to": name, "boot_from": old_boot, "boot": boot,
            "presets_gone": gone}


def offered(cfg: dict | None = None) -> dict:
    """The presets the profile presets.json was made from offers now and presets.json lacks: an update of Outcrop added
    them (Qwen4's), and "Update hardware settings" takes them.  {"presets": [...], "packs": the packs they need that are
    not downloaded, "download_gb": about how much, "message": what the task says, or None}.  Nothing for a preset the
    profile no longer has, nor when presets.json names no profile."""
    cfg = cfg if cfg is not None else (current() or {})
    out: dict = {"presets": [], "packs": [], "download_gb": 0, "message": None}
    name = (cfg.get("profile") or {}).get("name")
    if not name:
        return out
    try:
        prof = compose(name)
    except (KeyError, ValueError):
        return out
    have = cfg.get("presets") or {}
    # a preset the profile already had when presets.json was made and that is gone now was removed by the user: not new
    # (a presets.json from before 0.3.0 has no list, and offers whatever it lacks)
    seen = (cfg.get("profile") or {}).get("presets_offered") or []
    new = [n for n in prof.get("presets") or {} if n not in have and n not in seen]
    if not new:
        return out
    packs = [p for p in dict.fromkeys(prof["presets"][n].get("pack") for n in new) if p and not pack_ready(p)]
    sizes = PACK_GB if prof.get("common", {}).get("q8_dense", True) else PACK_GB_NO_Q8
    gb = sum(sizes.get(p, 100) for p in packs)
    names = ", ".join(f"{n} ({MODEL_PACKS[prof['presets'][n]['pack']].get('title')})"
                      if prof["presets"][n].get("pack") in MODEL_PACKS else n for n in new)
    out.update(presets=new, packs=packs, download_gb=gb,
               message=(f"This version of Outcrop adds {'a preset' if len(new) == 1 else 'presets'} for this server: "
                        f"{names}. Run Update hardware settings to add {'it' if len(new) == 1 else 'them'}"
                        + ((f"; the next start downloads about {gb} GB, after the boot preset is answering."
                            if packs_mode(cfg) == "all" else
                            f"; {'its model downloads' if len(new) == 1 else 'their models download'} when first "
                            f"switched to (about {gb} GB).") if gb else ".")
                        + " Your settings and the boot preset are kept."))
    return out


def follow(f: dict | None = None) -> dict:
    """At every start, before a preset runs: hardware(), and when the RAM went down, the move to the profile that fits
    (it needs no new downloads, and a profile made for more RAM can promise more than fits, such as the conversation
    cache of the 128 GB profile or its million-token presets).  More RAM or another GPU is only reported: taking it can
    download a pack, so the user chooses.  The move is recorded in $OUTCROP_HOME/state/hardware.json.  StartOS runs this
    before every start (docker/profile.py follow); on Ubuntu the boot runs only a root-owned script, never this code,
    so there the console's alert asks for `outcrop profile apply`."""
    f = f or facts()
    h = hardware(None, f)
    if h["change"] != "less":
        return h
    moved = change_to(h["target"])
    rec = {**moved, "ram_gib": f.get("ram_gib"), "at": dt.datetime.now().isoformat(timespec="seconds")}
    STATE.mkdir(parents=True, exist_ok=True)
    HARDWARE_FILE.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    words = f"; the boot preset is now {moved['boot']}" if moved["boot"] != moved["boot_from"] else ""
    gone = f" Presets no longer offered: {', '.join(moved['presets_gone'])}." if moved["presets_gone"] else ""
    h["moved"] = rec
    cards = h.get("cards") or {}
    why = (f"This server now has {cards.get('machine')} of the {cards['profile']} cards profile {moved['from']} runs on"
           if cards.get("machine", 1) < cards.get("profile", 1) else
           f"This server now has {f.get('ram_gib')} GiB of RAM, less than profile {moved['from']} is for")
    h["message"] = (f"{why}: Outcrop "
                    f"moved to {moved['to']} ({compose(moved['to'])['profile'].get('title', '')}){words}.{gone} Your "
                    "settings were kept; the old presets.json was kept beside it.")
    return h


def last_move() -> dict | None:
    """The last move follow() made (state/hardware.json), or None."""
    try:
        return json.loads(HARDWARE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def first_packs(cfg: dict) -> str | None:
    """At the first start, after the profile is applied: with "Models to keep" at all and a disk that cannot hold every
    pack of the profile, keep them as they are chosen instead (lazy); with a disk too small even for the boot preset's,
    say so.  Returns a message when it said or chose something, else None."""
    pack = boot_pack(cfg)
    one = disk_need_gb(cfg, [pack] if pack else [])
    free = disk_free_gb() + _on_disk_gb(profile_packs(cfg))
    msg = None
    if packs_mode(cfg) == "all":
        # 10% to spare: the estimates are measured sizes, and the logs, the database and the conversations grow
        need = round(disk_need_gb(cfg) * 1.1)
        if free >= need:
            return None
        cfg["settings"] = {**(cfg.get("settings") or {}), "packs": "lazy"}
        with open(PRESETS_FILE, "a+", encoding="utf-8") as fh:
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(cfg, indent=2) + "\n")
        msg = (f"The disk has about {free} GB free; every model of profile {cfg['profile']['name']} needs about {need}. "
               "Outcrop downloads each preset's model when it is first chosen instead (Models to keep: as they are "
               "chosen).")
    if free < one:
        msg = ((msg + " ") if msg else "") + (f"The boot preset's model needs about {one} GB with what every install "
                                              f"needs, and the disk has {free} GB: free some space, or use a bigger disk.")
    if msg:
        STATE.mkdir(parents=True, exist_ok=True)
        PACKS_NOTICE.write_text(msg + "\n", encoding="utf-8")
    return msg


def take_packs_notice() -> str | None:
    """first_packs()'s message, once: StartOS's start shows it in a notification (presets.json is often made before,
    by the install's password step, which runs docker/prepare.sh)."""
    try:
        msg = PACKS_NOTICE.read_text(encoding="utf-8").strip()
        PACKS_NOTICE.unlink()
        return msg or None
    except OSError:
        return None


def remove_unwanted(cfg: dict, running: str | None = None) -> list[str]:
    """With "Models to keep" at one: delete the files of every other pack (a bigger profile's too, left from before),
    so the disk holds one model.  Never the running preset's pack, nor the shared files.  Returns the packs removed."""
    if packs_mode(cfg) != "one":
        return []
    keep = set(wanted_packs(cfg))
    run_pack = ((cfg.get("presets") or {}).get(running) or {}).get("pack") if running else None
    if run_pack:
        keep.add(run_pack)
    keep.add(downloading_pack())                   # a download under way
    gone = []
    for pack in sorted(set(PACK_GB) | set(profile_packs(cfg))):
        if pack in keep:
            continue
        try:
            if remove_pack(pack):
                gone.append(pack)
        except (OSError, ValueError) as e:         # (a folder linked to another disk): kept, and setup goes on
            print(f"{pack}'s model was not deleted: {e}", file=sys.stderr)
    return gone


def not_downloaded(cfg: dict, preset: str) -> str | None:
    """Why preset `preset` cannot run now because its pack is not on this machine, or None.  Only on a machine with a
    models folder (the tests and the development stack have none).  A switch from the console or `outcrop switch` downloads it
    first (outcrop_control.request_download); an app's switch is refused with this."""
    pack = ((cfg.get("presets") or {}).get(preset) or {}).get("pack")
    # no models folder at all: the tests and the development stack (a real machine has one from its first download,
    # and keeps it while one model is deleted for another's download, Models to keep at one)
    if not pack or pack_ready(pack) or not (OUTCROP_HOME / "models").is_dir():
        return None
    gb = pack_need_gb(cfg, pack)
    if packs_mode(cfg) == "one":
        return (f"preset {preset}'s model is not on this machine (Models to keep: only the one that runs): switching to "
                f"it from the console or with `outcrop switch` downloads it (about {gb} GB) and replaces the one there")
    return (f"preset {preset}'s model is not downloaded yet: switching to it from the console or with `outcrop switch` "
            f"downloads it (about {gb} GB) and then switches")
