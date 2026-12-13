"""Preset control shared by outcrop and the console: units, the boot default, Strata and gateway access, and the switch.

Standard library only.  The units are run by systemd on Ubuntu and by Outcrop's supervisor in the StartOS container: every call
to them goes through lib/units.py, which picks the backend.

A switch is a small state machine, each step timed and recorded:
  plan (render, RAM, page cache, estimate) -> hold (the gateway queues new requests) -> drain or cancel what runs ->
  stop -> start -> phases (from the unit's journal) -> ready -> release (held requests go to the new preset)
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "lib"))
import profiles as PF  # noqa: E402
import strata_presets as SP  # noqa: E402
import units  # noqa: E402

UNIT = "outcrop-engine@{}.service"
BOOT_UNIT = "outcrop-boot.service"
GATEWAY_UNIT = "outcrop-gateway.service"
BRIDGE_UNIT = "outcrop-ollama-bridge.service"
STATE = SP.STATE
DEFAULT_FILE = STATE / "default_preset"
GATEWAY_SOCK = Path(os.environ.get("OUTCROP_RUN") or "/run/outcrop") / "gateway.sock"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
DB_PATH = None          # the console sets its own database here; None: the default ($OUTCROP_HOME/state/outcrop.db)


# ------------------------------------------------------------------------------------------------------------- units

def _run(cmd, timeout=None):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def systemctl(*args, check: bool = True, timeout: float | None = 180) -> subprocess.CompletedProcess:
    """A verb for the service manager, in systemctl's terms (lib/units.py)."""
    return units.ctl(*args, check=check, timeout=timeout)


def out(cmd) -> str:
    try:
        return _run(cmd, 30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def unit_state(unit: str) -> str:
    return units.is_active(unit)


def unit_props(unit: str) -> dict[str, str]:
    """A unit's ActiveState, SubState and NRestarts ({} when the service manager does not say)."""
    return units.show([unit], ["ActiveState", "SubState", "NRestarts"]).get(unit, {})


# An engine that fails to start this many times in a row (its own start and the service manager's first automatic
# restart) is given up at once, rather than after StartLimitBurst's five (about 150 s of held requests on two M6000s):
# the second try covers a transient failure, such as a card not yet released by the engine stopped just before.
FAILED_STARTS = 2


def restarts(unit: str) -> int | None:
    """The unit's automatic restarts so far; None when the service manager does not say (the supervisor never resets
    its count, so a missing figure must not count as 0)."""
    try:
        return max(0, int(unit_props(unit)["NRestarts"]))
    except (KeyError, TypeError, ValueError):
        return None


def failed_starts(unit: str, restarts_before: int | None) -> int:
    """How many starts of `unit` failed since it had `restarts_before` automatic restarts: each restart was one, and one
    more while it waits to restart (auto-restart) or has given up (failed).  0 when either count is unknown: then only
    the unit's own failed state ends a start."""
    if restarts_before is None:
        return 0
    p = unit_props(unit)
    try:
        n = max(0, int(p["NRestarts"]) - restarts_before)
    except (KeyError, TypeError, ValueError):
        return 0
    return n + (1 if p.get("SubState") == "auto-restart" or p.get("ActiveState") == "failed" else 0)


def running() -> list[tuple[str, str]]:
    """Presets whose unit is active or starting: [(name, state)]."""
    return [(u[len("outcrop-engine@"):-len(".service")], sub) for u, active, sub in units.list_engine()
            if active in ("active", "activating", "reloading")]


def current() -> str | None:
    r = running()
    return r[0][0] if r else None


def boot_unit_installed() -> bool:
    return units.boot_unit_installed()


def default_preset() -> str | None:
    """The preset started at boot: the state file read by outcrop-boot.service (or, before that is installed, the
    enabled outcrop-engine@ instance)."""
    if boot_unit_installed():
        try:
            v = DEFAULT_FILE.read_text(encoding="utf-8").strip()
            return v if v in SP.names() else None
        except OSError:
            return None
    for n in SP.names():
        if units.is_enabled(UNIT.format(n)) == "enabled":
            return n
    return None


def set_default(name: str, by: str = "cli", source: str = "", check: bool = True) -> None:
    if name not in SP.names():
        raise ValueError(f"unknown preset {name!r}; presets: {', '.join(SP.names())}")
    if check and os.environ.get("OUTCROP_PLATFORM") != "startos":
        # on Ubuntu the boot only starts it (StartOS's start downloads the boot preset's model first)
        missing = PF.not_downloaded(SP.load(), name)
        if missing:
            raise ValueError(f"{missing}; then make it the boot preset")
    if not boot_unit_installed():
        for n in SP.names():
            if n != name and units.is_enabled(UNIT.format(n)) == "enabled":
                systemctl("disable", "-q", UNIT.format(n))
        systemctl("enable", "-q", UNIT.format(name))
    else:
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = DEFAULT_FILE.with_suffix(".tmp")
        tmp.write_text(name + "\n", encoding="utf-8")
        tmp.replace(DEFAULT_FILE)
    audit("preset.default", f"boot default set to {name}", actor=by, source=source, details={"preset": name})


# ------------------------------------------------------------------------------------------------------ the database

def _db():
    sys.path.insert(0, str(PROJECT / "console"))
    from outcrop.common import db  # noqa: E402
    return db


def audit(kind: str, summary: str, *, actor: str = "cli", source: str = "", level: str = "info",
          details: dict | None = None) -> None:
    """Add to the audit log, if the console's database exists (best effort: never stops a command)."""
    try:
        db = _db()
        con = db.connect(DB_PATH)
        try:
            db.add_event(con, kind, summary, actor=actor, source=source or _ssh_source(), level=level, details=details)
        finally:
            con.close()
    except Exception:
        pass


def _ssh_source() -> str:
    c = os.environ.get("SSH_CLIENT", "").split()
    return f"ssh {c[0]}" if c else ("ssh" if os.environ.get("SSH_TTY") else "local")


# ----------------------------------------------------------------------------------------------------------- Strata

def strata_addr() -> tuple[str, int]:
    host, port = SP.bind(SP.load())
    return ("127.0.0.1" if host in ("0.0.0.0", "::", "") else host), port


def strata_key() -> str | None:
    k = SP.api_key(SP.load())
    if isinstance(k, list):
        return k[0] if k else None
    return None if k in (None, "", "none") else k


def strata(path: str, timeout: float = 3.0, method: str = "GET", body: dict | None = None):
    """GET (or POST) Strata directly on its own port with the internal key; None if it does not answer."""
    host, port = strata_addr()
    try:
        c = http.client.HTTPConnection(host, port, timeout=timeout)
        h = {"Content-Type": "application/json"}
        k = strata_key()
        if k:
            h["Authorization"] = f"Bearer {k}"
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        if r.status != 200:
            return None
        return json.loads(data or b"null")
    except (OSError, ValueError, http.client.HTTPException):
        return None


def health():
    return strata("/health")


# ---------------------------------------------------------------------------------------------------------- gateway

class _UnixConn(http.client.HTTPConnection):
    def __init__(self, path, timeout=5.0):
        super().__init__("gateway", timeout=timeout)
        self._path = str(path)

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


def gateway(method: str, path: str, body: dict | None = None, timeout: float = 5.0):
    """Call the gateway's control socket; None when the gateway is not running."""
    if not GATEWAY_SOCK.exists():
        return None
    try:
        c = _UnixConn(GATEWAY_SOCK, timeout)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return json.loads(data or b"null")
    except (OSError, ValueError, http.client.HTTPException):
        return None


def gateway_events(timeout: float | None = None):
    """Yield the gateway's events (dicts) from its control socket."""
    c = _UnixConn(GATEWAY_SOCK, timeout or 3600)
    c.request("GET", "/events")
    r = c.getresponse()
    buf = b""
    while True:
        chunk = r.read1(65536) if hasattr(r, "read1") else r.read(1)
        if not chunk:
            return
        buf += chunk
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            for ln in block.split(b"\n"):
                if ln.startswith(b"data: "):
                    try:
                        yield json.loads(ln[6:])
                    except ValueError:
                        pass


# -------------------------------------------------------------------------------------------------- start phases

# The lines a start writes to the unit's journal, in order: (pattern, phase, label)
PHASES = [
    (re.compile(r"Stopping outcrop-engine@"), "stop", "Stop the running preset"),
    (re.compile(r"Starting outcrop-engine@"), "start", "Start the unit"),
    (re.compile(r"loading the vision encoder"), "vision", "Picture encoder"),
    (re.compile(r"reading the model's weights|loading the model"), "weights", "Model weights"),
    (re.compile(r"loading the experts into RAM(?: \(about (?P<gb>[\d.]+) GB\))?"), "experts", "Experts into RAM"),
    (re.compile(r"filling the GPU's expert cache \((?P<slots>\d+) experts, (?P<vram>[\d.]+) GiB"), "gpu_cache",
     "GPU expert cache"),
    (re.compile(r"almost ready"), "final", "Final checks"),
    (re.compile(r"^ready: |\] ready\b|^\s*ready: http"), "ready", "Ready"),
]
LOADED_RE = re.compile(r"experts loaded: (?P<gib>[\d.]+) GiB at (?P<rate>[\d.]+) GiB/s")
STOPPED_RE = re.compile(r"\[strata\] stopped|Deactivated successfully|Stopped outcrop-engine@")
FAILED_RE = re.compile(r"Failed with result|Main process exited, code=exited, status=[1-9]|Traceback|Error:", re.I)


def parse_phase(line: str) -> tuple[str, dict] | None:
    for rx, phase, _ in PHASES:
        m = rx.search(line)
        if m:
            return phase, {k: v for k, v in m.groupdict().items() if v is not None}
    m = LOADED_RE.search(line)
    if m:
        return "experts_loaded", m.groupdict()
    if STOPPED_RE.search(line):
        return "stopped", {}
    return None


def journal_since(unit: str, since: float) -> list[tuple[float, str]]:
    """The unit's journal lines since a Unix time: [(time, message)]."""
    return units.journal(unit, since=since)


def engine_pid(unit: str) -> int | None:
    """The engine process under the unit (the largest descendant of its main process)."""
    main = units.show([unit], ["MainPID"]).get(unit, {}).get("MainPID", "")
    try:
        root = int(main)
    except ValueError:
        return None
    if root <= 0:
        return None
    kids: dict[int, list[int]] = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(d.name))
    best, best_rss = root, -1.0
    stack = [root]
    while stack:
        p = stack.pop()
        rss = rss_anon_gib(p)
        if rss is not None and rss > best_rss:
            best, best_rss = p, rss
        stack.extend(kids.get(p, []))
    return best


def rss_anon_gib(pid: int) -> float | None:
    try:
        for ln in Path(f"/proc/{pid}/status").read_text().splitlines():
            if ln.startswith("RssAnon:"):
                return int(ln.split()[1]) / (1 << 20)
    except (OSError, ValueError):
        return None
    return None


def pack_files(name: str) -> list[Path]:
    p = SP.load()["presets"][name]
    if p["pack"] in PF.MODEL_PACKS:                       # a model with its own files (lib/profiles.py)
        d = PF.MODEL_PACKS[p["pack"]]
        names = d["files"]
        if p["pack"] in PF.DS_PACKS:      # DeepSeek: the weights and drafter it loads; the Engram stays on the disk
            names = [n for n in names if "Engram" not in n]
        return [f for f in (SP.OUTCROP_HOME / "models" / d["dir"] / n for n in names) if f.exists()]
    q = p["pack"].upper()
    mdir = SP.OUTCROP_HOME / "models" / (f"{q}-q8dense" if p.get("q8_dense", True) else q)
    files = [mdir / SP.SHARD.format(Q=q, n=1)]
    pack_dir = SP.OUTCROP_HOME / "data" / "packs" / p["pack"]
    if pack_dir.is_dir():
        files += [f for f in pack_dir.rglob("*") if f.is_file() and f.stat().st_size > (64 << 20)]
    return [f for f in files if f.exists()]


def _resident(path: Path) -> tuple[int, int]:
    """(bytes in the page cache, size) of one file, by mmap + mincore(2): reads nothing from the disk."""
    import ctypes
    import ctypes.util
    import mmap
    size = path.stat().st_size
    if size == 0:
        return 0, 0
    libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    fd = os.open(path, os.O_RDONLY)
    try:
        addr = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
    finally:
        os.close(fd)
    if addr in (None, ctypes.c_void_p(-1).value):
        return 0, size
    try:
        page = mmap.PAGESIZE
        n = (size + page - 1) // page
        vec = (ctypes.c_ubyte * n)()
        if libc.mincore(ctypes.c_void_p(addr), size, vec) != 0:
            return 0, size
        res = (n - bytes(vec).count(0)) * page       # a non-zero byte: the page is resident (counted in C)
        return min(res, size), size
    finally:
        libc.munmap(ctypes.c_void_p(addr), size)


def page_cache_share(files: list[Path]) -> float | None:
    """The share of these files in the page cache (0..1), or None."""
    res = size = 0
    for f in files:
        try:
            r, sz = _resident(f)
        except OSError:
            continue
        res += r
        size += sz
    return round(res / size, 3) if size else None


# ----------------------------------------------------------------------------------------------------------- switch

class SwitchError(RuntimeError):
    pass


TELL_AGAIN_S = 60          # a switch tells the gateway where it is again this often (its SWITCH_LAPSE_S is longer)


def tell_gateway(rec: dict | None, phase: str | None = None, call=None) -> None:
    """Tell the gateway where a switch is (its control socket's /switch), for the status's engine.switch: the switch
    record's to, from, start, estimate and who, with the phase; rec None: it ended (the switches table has it then).
    `call`: the gateway's control socket as (method, path, body) (gateway() by default).  Nothing when the gateway does
    not answer."""
    call = call or gateway
    body = {"done": True} if rec is None else {"to": rec.get("to"), "from": rec.get("from"),
                                               "started_at": rec.get("started_at"), "estimate_s": rec.get("estimate_s"),
                                               "phase": phase, "by": rec.get("by")}
    try:
        call("POST", "/switch", body)
    except Exception:
        pass


GENERATING = ("chat", "messages", "responses", "ollama-chat", "ollama-generate")


def estimate_s(name: str, warm: float | None) -> float | None:
    """From past switches to this preset (the median of the last five with a similar page-cache state)."""
    try:
        db = _db()
        con = db.connect(DB_PATH)
        rows = con.execute("SELECT started_at, ended_at, warm FROM switches WHERE to_preset=? AND ok=1 "
                           "ORDER BY started_at DESC LIMIT 20", (name,)).fetchall()
        con.close()
    except Exception:
        return None
    vals = [r["ended_at"] - r["started_at"] for r in rows
            if r["ended_at"] and (warm is None or r["warm"] is None or abs((r["warm"] or 0) - warm) < 0.3)][:5]
    if not vals:
        return None
    vals.sort()
    return round(vals[len(vals) // 2], 1)


SWITCH_LOCK = STATE / "switch.lock"


def switch_running() -> bool:
    """True while some process (the console, outcrop, a schedule) is switching presets."""
    import fcntl
    try:
        fd = os.open(SWITCH_LOCK, os.O_RDONLY)              # read-only: works where state/ is not writable
    except FileNotFoundError:
        return False                                       # never switched since install
    except OSError:
        return True                                        # can't tell: assume one runs (callers wait)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)     # shared: a probe never blocks a switch from starting
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def switch(name: str, *, cancel_inflight: bool = False, by: str = "cli", source: str = "", on=None,
           timeout: float = 1500, restart: bool = False, should_cancel=None, never_cancel: bool = False,
           recheck=None, allow_download: bool = False) -> dict:
    """Run preset `name` now (or restart it).  `on(event: dict)` is told about each step.  Returns the switch record.
    never_cancel: an app's switch, which never cancels a running answer: it gives up (SwitchRefused) when the plan says
    the preset would not fit in the RAM free, when `recheck()` (the polite rule, asked again once new requests are
    held) gives a refusal {reason, message}, or when an answer still runs after DRAIN_MAX_S.  An `on` event
    {"type": "committed"} says the switch goes ahead from there.  A switch that fails once the running preset was
    stopped starts that preset again.  allow_download: a preset whose model is not on the disk downloads it first
    (SwitchDeferred) and, with Models to keep at one, the preset switched to becomes the boot preset and the other
    models are deleted: only for a person's switch in the console or with `outcrop switch` (and the download's own
    switch), never an app's, a schedule's or Telegram's, which are refused for a model that is not there.

    One switch at a time across processes: the console, outcrop and the schedules take a lock on state/switch.lock
    (an flock: the kernel lets go when a process dies, so a crashed switch never blocks the next)."""
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    with open(SWITCH_LOCK, "a+") as lock:
        for _ in range(20):                                # a probe may hold it for a moment
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.05)
        else:
            raise SwitchBusy("another preset switch is running; wait for it to finish")
        try:
            return _switch(name, cancel_inflight=cancel_inflight, by=by, source=source, on=on, timeout=timeout,
                           restart=restart, should_cancel=should_cancel, never_cancel=never_cancel, recheck=recheck,
                           allow_download=allow_download)
        finally:
            tell_gateway(None)              # however it ended (recorded in the switches table by then)


DRAIN_MAX_S = 600          # how long a switch lets running answers finish before it cancels them


def _switch(name: str, *, cancel_inflight: bool = False, by: str = "cli", source: str = "", on=None,
            timeout: float = 1500, restart: bool = False, should_cancel=None, never_cancel: bool = False,
            recheck=None, allow_download: bool = False) -> dict:
    on = on or (lambda ev: None)
    should_cancel = should_cancel or (lambda: False)
    cfg = SP.load()
    if name not in cfg["presets"]:
        raise SwitchError(f"unknown preset {name!r}; presets: {', '.join(cfg['presets'])}")
    missing = PF.not_downloaded(cfg, name)
    if missing:
        if never_cancel or not allow_download:
            # only a person's switch in the console or with `outcrop switch` starts a download (hours, the disk's
            # space, and with one model kept the running one deleted): an app's, a schedule's or Telegram's is refused
            # (not a failure: no alert)
            raise SwitchRefused("not_downloaded", missing)
        info = request_download(name, by=by, source=source, on=on, cancel_inflight=cancel_inflight,
                                should_cancel=should_cancel)
        on({"type": "download", **info})
        raise SwitchDeferred(info["message"], info)
    t0 = time.time()
    rec = {"started_at": t0, "from": current(), "to": name, "by": by, "phases": [], "ok": False, "error": None}
    phases = rec["phases"]

    def phase(key, label, **kw):
        now = time.time()
        if phases and phases[-1].get("end") is None:
            phases[-1]["end"] = now
        phases.append({"key": key, "label": label, "start": now, "end": None, **kw})
        on({"type": "phase", "phase": key, "label": label, "at": now, **kw})
        told["phase"], told["at"] = key, now
        tell_gateway(rec, key)

    told = {"phase": None, "at": 0.0}       # the phase the gateway was last told, and when (renew tells it again)

    # 1. plan
    phase("plan", "Plan")
    try:
        # a bad preset fails here, with a clear message; not strict about the RAM, which the running engine still holds
        # (the engine's start renders again, strictly)
        SP.render(name, cfg, strict=False)
    except (KeyError, ValueError) as e:
        raise SwitchError(str(e.args[0] if e.args else e)) from None
    pack = cfg["presets"][name]["pack"]
    # a dense model lives on the cards: only its picture encoder and llama.cpp's buffers in RAM (a few GiB)
    # DeepSeek sizes itself from what is free once the old engine has stopped, and reads the rest from the files: its
    # least (on the GB10 the old engine's GPU memory, which this count cannot see, is freed as well)
    need = (12 if pack in PF.DENSE_PACKS else SP.DSV41_MIN_GIB if pack in PF.DS_PACKS
            else SP.FULL_ARENA_GIB.get(pack, 60))   # dense: + its 8 GiB prompt cache
    freed = 0.0
    for n, _ in running():
        pid = engine_pid(UNIT.format(n))
        freed += rss_anon_gib(pid) or 0.0 if pid else 0.0
    avail = SP.mem_available_gib() + freed
    warm = page_cache_share(pack_files(name))
    est = estimate_s(name, warm)
    rec.update(warm=warm, estimate_s=est, ram_need_gib=need, ram_avail_gib=round(avail, 1))
    on({"type": "plan", "preset": name, "from": rec["from"], "warm": warm, "estimate_s": est, "ram_need_gib": need,
        "ram_avail_gib": round(avail, 1), "low_ram": avail < need})
    least = SP.min_start_gib(SP.with_settings(cfg["presets"][name], SP.settings(cfg)))
    if never_cancel and avail < least:
        # an app's switch to a preset that could not start: refused before anything is held (the console may still
        # try).  Not `need`: below it a Flash-Next preset still runs, keeping the most used experts in RAM
        raise SwitchRefused("low_ram", f"{name} needs at least {least:.0f} GiB of RAM to start and about {avail:.0f} "
                            "GiB are free: the switch was not made")

    # 2. hold new requests at the gateway, 3. drain or cancel what runs
    _HOLD["id"] = None
    last_renew = time.time()

    def renew():
        """Keep the hold alive through a long answer or a long start (it lapses after 600 s otherwise)."""
        nonlocal last_renew
        if told["phase"] and time.time() - told["at"] > TELL_AGAIN_S:      # the gateway forgets a switch not heard of
            told["at"] = time.time()
            tell_gateway(rec, told["phase"])
        if _HOLD["id"] and time.time() - last_renew > 60:
            h2 = gateway("POST", "/hold", {"reason": f"switching to {name}", "max_s": 600})
            if h2:
                gateway("POST", "/release", {"hold_id": _HOLD["id"]})
                _HOLD["id"] = h2.get("hold_id")
            last_renew = time.time()

    gw = gateway("GET", "/state")
    try:
        if gw is not None:
            _hold_and_drain(name, gw, restart, cancel_inflight and not never_cancel, phase, on, should_cancel, renew,
                            never_cancel, recheck)
        elif recheck is not None:
            raise SwitchRefused("gateway", "the gateway does not answer, so the switch could not check that nobody is "
                                "using the server")
    except BaseException as e:
        # cancelled, interrupted or failed while draining: the hold must not outlive the switch
        if _HOLD["id"]:
            gateway("POST", "/release", {"hold_id": _HOLD["id"]})
        _HOLD["id"] = None
        rec["error"] = (str(e) if isinstance(e, SwitchCancelled) else
                        "interrupted while running requests finished" if isinstance(e, KeyboardInterrupt) else
                        f"failed while running requests finished: {e}")
        rec["ended_at"] = time.time()
        _record_switch(rec, source)
        raise
    if should_cancel():                                    # cancelled during the plan or the hold: nothing stopped yet
        if _HOLD["id"]:
            gateway("POST", "/release", {"hold_id": _HOLD["id"]})
        _HOLD["id"] = None
        rec["error"] = "cancelled before the running preset was stopped"
        rec["ended_at"] = time.time()
        _record_switch(rec, source)
        raise SwitchCancelled(rec["error"])
    if not restart:
        _supersede_download(name)                          # a download asked for another preset no longer switches to it
    on({"type": "committed"})                              # from here the switch goes ahead
    try:
        # 4. stop
        others = [n for n, _ in running() if n != name or restart]
        if others:
            phase("stop", "Stop " + ", ".join(others), preset=others[0])
            for n in others:
                systemctl("stop", UNIT.format(n), timeout=300)
        # 5. start, 6. phases, 7. ready
        unit = UNIT.format(name)
        t_start = time.time()
        phase("start", f"Start {name}")
        systemctl("reset-failed", unit, check=False)        # manual starts count toward StartLimitBurst too
        prev = rec["from"]
        # FAILED_STARTS gives up early only when the preset that ran will be started again: a restart of the same
        # preset, or a start from a stopped server, leaves the service manager's own retries to run (one may succeed)
        restorable = bool(prev and prev != name and not restart and prev in cfg["presets"]
                          and prev not in [n for n, _ in running()])
        restarts_before = restarts(unit) if restorable else None
        systemctl("start", "--no-block", unit)
        seen = set()
        arena_target = None
        while True:
            if time.time() - t_start > timeout:
                raise SwitchError(f"{name} was not ready after {timeout:.0f} s (outcrop logs)")
            h = health()
            if h and h.get("loaded"):
                break
            st = unit_state(unit)
            fails = failed_starts(unit, restarts_before)
            if (st in ("failed", "inactive") and time.time() - t_start > 3) or fails >= FAILED_STARTS:
                tail = "\n".join(m for _, m in journal_since(unit, t_start)[-15:])
                why = f"{st}" if fails < FAILED_STARTS else f"it failed {fails} times"
                # the reason alone on the first line (the status shows that line), the engine's last lines below it
                raise SwitchError(f"{name} stopped while starting ({why})\nLast lines:\n{tail}")
            for _t, msg in journal_since(unit, t_start - 0.5):
                p = parse_phase(msg)
                if not p:
                    continue
                key, info = p
                if key in seen or key in ("stop", "stopped", "start"):
                    continue
                seen.add(key)
                if key == "experts_loaded":
                    if phases:
                        phases[-1].update(info)
                    on({"type": "experts_loaded", **info})
                    continue
                if key == "experts" and info.get("gb"):
                    arena_target = float(info["gb"]) * 1e9 / (1 << 30) * 0.88
                label = next(lb for _, k, lb in PHASES if k == key)
                phase(key, label, **info)
            if "experts" in seen and "gpu_cache" not in seen:
                pid = engine_pid(unit)
                rss = rss_anon_gib(pid) if pid else None
                if rss is not None:
                    on({"type": "progress", "phase": "experts", "rss_gib": round(rss, 2),
                        "target_gib": round(arena_target, 1) if arena_target else None})
            on({"type": "tick", "elapsed_s": round(time.time() - t0, 1)})
            renew()
            time.sleep(1.0)
        if not phases or phases[-1]["key"] != "ready":
            phase("ready", "Ready")
        phases[-1]["end"] = time.time()
        rec["ok"] = True
        if PF.packs_mode(cfg) == "one" and not restart and allow_download and not never_cancel:
            # Models to keep: one.  The only model on the disk is this one from here: it starts at boot, and the others
            # (the one that ran before, when there was room for both during the download) are deleted
            try:
                if default_preset() != name:
                    set_default(name, by=by, source=source, check=False)
                gone = PF.remove_unwanted(SP.load(), running=name)
                if gone:
                    rec["removed"] = gone
                    audit("pack.remove", f"removed {', '.join(gone)} (Models to keep: one)", actor=by, source=source,
                          details={"packs": gone})
            except Exception as e:             # the switch itself succeeded: the other model stays, and that is said
                rec["removed_error"] = str(e)
                audit("pack.remove", f"could not delete the other models after switching to {name} ({e}): more than "
                      "one model is on the disk (Models to keep: one)", actor=by, source=source, level="error")
        return rec
    except Exception as e:
        rec["error"] = str(e)
        prev = rec["from"]
        if prev and prev != name and not restart and prev in cfg["presets"] and prev not in [n for n, _ in running()]:
            # the preset that ran was stopped and this one did not start: the one that ran starts again, so the server
            # is not left without a model (new requests stay held meanwhile)
            back = _restore(prev, name, phase, renew, timeout)
            rec["restored"] = back
            first, _, rest = str(e).partition("\n")           # the reason's first line says it (the status shows it)
            rec["error"] = (f"{first}; {prev} runs again" if back else f"{first}; {prev} did not start again either") + (
                "\n" + rest if rest else "")
            raise SwitchError(rec["error"]) from e
        raise
    finally:
        if _HOLD["id"]:
            gateway("POST", "/release", {"hold_id": _HOLD["id"]})
        _HOLD["id"] = None
        rec["ended_at"] = time.time()
        if phases and phases[-1].get("end") is None:
            phases[-1]["end"] = rec["ended_at"]
        _record_switch(rec, source)
        on({"type": "done", "ok": rec["ok"], "error": rec["error"], "total_s": round(rec["ended_at"] - t0, 1)})

_HOLD = {"id": None}         # the hold this process's switch has (for the release after an interrupted drain)


def _restore(prev: str, failed: str, phase, renew, timeout: float) -> bool:
    """Start preset `prev` again after the switch to `failed` failed: True once it is loaded."""
    try:
        phase("restore", f"Start {prev} again", preset=prev)
        systemctl("stop", UNIT.format(failed), check=False, timeout=300)
        unit = UNIT.format(prev)
        systemctl("reset-failed", unit, check=False)
        restarts_before = restarts(unit)
        systemctl("start", "--no-block", unit)
        t = time.time()
        while time.time() - t < timeout:
            h = health()
            if h and h.get("loaded"):
                return True
            if ((unit_state(unit) in ("failed", "inactive") and time.time() - t > 3)
                    or failed_starts(unit, restarts_before) >= FAILED_STARTS):
                systemctl("stop", unit, check=False, timeout=300)      # no restart left pending behind us
                return False
            renew()
            time.sleep(1.0)
    except Exception:
        pass
    return False


class SwitchCancelled(SwitchError):
    pass


class SwitchRefused(SwitchCancelled):
    """An app's switch given up before anything was stopped (reason: low_ram, busy, others_recent, ... as the gateway's
    refusals name them): not a failure, and no alert."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class SwitchBusy(SwitchError):
    """Another process holds the switch lock: nothing was done."""


class SwitchDeferred(SwitchCancelled):
    """A switch to a preset whose model is not on the disk: its download started (info: request_download's), and the
    switch is made when it ends.  Not a failure."""
    def __init__(self, message: str, info: dict):
        super().__init__(message)
        self.info = info


class DownloadRefused(SwitchError):
    """A download that does not fit on the disk (plan: profiles.download_plan's, with what could be removed)."""
    def __init__(self, message: str, plan: dict):
        super().__init__(message)
        self.plan = plan


# ------------------------------------------------------------------------------------------- downloads on demand
# A switch to a preset whose model is not on the disk (Models to keep: one or lazy, or all before the background
# download got to it) downloads it first: outcrop-download@PRESET runs setup/download-model.sh, which ends with
# `outcrop download-done PRESET`, and that makes the switch.  state/download.json says which download runs and whether
# it still switches: a switch to another preset meanwhile, or a cancel, takes that back.  One download at a time.
DL_UNIT = "outcrop-download@{}.service"
DOWNLOAD_FILE = STATE / "download.json"


def _read_download() -> dict | None:
    try:
        d = json.loads(DOWNLOAD_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and d.get("preset") else None
    except (OSError, ValueError):
        return None


def _write_download(d: dict | None) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    if d is None:
        DOWNLOAD_FILE.unlink(missing_ok=True)
        return
    tmp = DOWNLOAD_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d) + "\n", encoding="utf-8")
    tmp.replace(DOWNLOAD_FILE)


_KEEP = object()


def _update_download(fn):
    """state/download.json changed under a lock (the console, `outcrop`, the download unit and the boot read and
    write it): fn(record or None) -> the new record, None to remove it, or _KEEP.  Returns what is there after."""
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "download.lock", "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = _read_download()
        new = fn(d)
        if new is _KEEP:
            return d
        _write_download(new)
        return new


def _supersede_download(name: str) -> None:
    def take_back(d):
        if d and d.get("switch_after") and d["preset"] != name:
            return {**d, "switch_after": False, "superseded_by": name}
        return _KEEP
    _update_download(take_back)


def request_download(name: str, *, by: str = "cli", source: str = "", switch_after: bool = True, on=None,
                     cancel_inflight: bool = False, should_cancel=None) -> dict:
    """Start downloading preset `name`'s model, to switch to it when it is ready (switch_after).  DownloadRefused when
    the disk cannot hold it (lazy, all: the message names the kept models that could be removed).  With Models to keep
    at one and no room for both, the running preset is stopped and its model deleted first.  Returns
    {"preset", "pack", "need_gb", "message", "stopped": the presets stopped to make room}."""
    cfg = SP.load()
    if name not in cfg["presets"]:
        raise SwitchError(f"unknown preset {name!r}; presets: {', '.join(cfg['presets'])}")
    d = _read_download()
    if d and d["preset"] == name and unit_state(DL_UNIT.format(name)) in ("active", "activating"):
        if switch_after:
            d = _update_download(lambda x: ({**{k: v for k, v in x.items() if k != "superseded_by"}, "switch_after": True}
                                            if x and x["preset"] == name else _KEEP)) or d
        return {**d, "message": f"{name}'s model is downloading already; Outcrop switches to it when it is ready"}
    # its engine is there (Ubuntu builds llama.cpp's server with setup.sh): found out now, not after hours of download
    # and, with one model kept, after the running one was deleted
    pre = cfg["presets"][name]
    exe = SP.ENGINE_DIR / str(pre.get("engine") or cfg.get("engine") or "strata")
    if pre.get("engine") in (SP.LLAMA, SP.DSV41) and not exe.exists():
        raise SwitchError(f"{name} runs on {exe.name}, which is not installed here: run ./setup.sh again, then switch")
    cur = current()
    plan = PF.download_plan(cfg, name, cur)
    if not plan["fits"]:
        raise DownloadRefused(plan["message"], plan)
    if unit_state("outcrop-models-more.service") in ("active", "activating"):
        # StartOS, Models to keep at all: the background download of the profile's packs (it may be on this one) stops;
        # the next start resumes it, skipping what this download finishes
        systemctl("stop", "outcrop-models-more.service", check=False, timeout=60)
    stopped = []
    run_pack = ((cfg.get("presets") or {}).get(cur) or {}).get("pack") if cur else None
    if plan["delete_first"]:
        if run_pack in plan["delete_first"]:
            # as a switch stops it: new requests held at the gateway, running answers let finish (or cancelled) first
            gw = gateway("GET", "/state")
            renewed = [time.time()]

            def renew():                           # (as a switch's: the hold lapses after 600 s otherwise)
                if _HOLD["id"] and time.time() - renewed[0] > 60:
                    h2 = gateway("POST", "/hold", {"reason": f"downloading {name}'s model", "max_s": 600})
                    if h2:
                        gateway("POST", "/release", {"hold_id": _HOLD["id"]})
                        _HOLD["id"] = h2.get("hold_id")
                    renewed[0] = time.time()
            tell = on or (lambda ev: None)

            def phase(key, label, **kw):           # (the console's Cancel works while the phase is hold or drain)
                tell({"type": "phase", "phase": key, "label": label, "at": time.time(), **kw})
            try:
                if gw is not None:
                    _hold_and_drain(name, gw, False, cancel_inflight, phase, tell, should_cancel or (lambda: False),
                                    renew)
                phase("stop", f"Stop {cur} and delete its model")       # (no Cancel from here)
                if should_cancel and should_cancel():
                    raise SwitchCancelled("the switch was cancelled before anything was stopped")
                stopped = stop_all(by=by)
            finally:
                if _HOLD["id"]:
                    gateway("POST", "/release", {"hold_id": _HOLD["id"]})
                _HOLD["id"] = None
    if d and d["preset"] != name:                  # one download at a time: the other stops (its files resume later)
        systemctl("stop", DL_UNIT.format(d["preset"]), check=False, timeout=60)
        audit("pack.download", f"stopped downloading {d['preset']}'s model for {name}'s", actor=by, source=source)
    # written before anything is deleted: a crash or a kill part way (or a unit that does not start) leaves a download
    # the next start resumes, never a deleted model with nothing to fetch it again
    rec = {"preset": name, "pack": plan["pack"], "need_gb": plan["need_gb"], "by": by, "source": source,
           "started_at": time.time(), "switch_after": switch_after, "stopped": stopped,
           "deleted": [p for p in plan["delete_first"] if PF.pack_ready(p)]}

    before = {}

    def put(x):
        # what an earlier request (a retry, or another download) stopped and deleted is still gone: kept, so a cancel
        # still knows that stopping this one leaves no model
        before["rec"] = x
        if x:
            rec["deleted"] = list(dict.fromkeys([*(x.get("deleted") or []), *rec["deleted"]]))
            rec["stopped"] = list(dict.fromkeys([*(x.get("stopped") or []), *rec["stopped"]]))
        return rec
    _update_download(put)
    if plan["delete_first"]:
        old_boot = default_preset()
        if boot_pack_of(cfg) in plan["delete_first"]:
            # (Models to keep: one) the boot preset's model goes: the preset downloading becomes the boot preset, so a
            # start before the download ends resumes it instead of fetching the deleted model again
            set_default(name, by=by, source=source, check=False)
        gone = []
        whole = [p for p in plan["delete_first"] if PF.pack_ready(p)]
        try:
            for p in plan["delete_first"]:
                if PF.remove_pack(p):
                    gone.append(p)
        except (OSError, ValueError) as e:
            # (a folder this process may not write, or one linked outside the model folders): what is still whole on the disk says what can be put back; a pack
            # deleted part way is no longer ready (its marks go first), so it is never started half deleted
            broken = [p for p in whole if not PF.pack_ready(p)]
            if old_boot and old_boot != name and boot_pack_of(cfg) not in broken:
                set_default(old_boot, by=by, source=source, check=False)
            back = [n for n in stopped if ((cfg["presets"].get(n) or {}).get("pack")) not in broken]
            for n in back:
                systemctl("start", "--no-block", UNIT.format(n), check=False)
            if broken:
                # (the record stays: the next start resumes the download, as for a deleted model)
                audit("pack.remove", f"removed part of {', '.join(broken)} to make room for {name}'s model ({e})",
                      actor=by, source=source, level="error", details={"packs": broken})
            else:                                  # nothing lost: the download from before this one, as it was
                _update_download(lambda x: before.get("rec") if x and x.get("started_at") == rec["started_at"] else _KEEP)
            raise SwitchError(f"the models to make room could not be deleted ({e}); "
                              + (("nothing that runs was deleted" + (", and what ran starts again" if back else ""))
                                 if not broken else
                                 f"{', '.join(broken)} was deleted part way: switch to {name} with `outcrop switch {name}` "
                                 "once the folder can be written")) from None
        if gone:
            audit("pack.remove", f"removed {', '.join(gone)} to make room for {name}'s model (Models to keep: one)",
                  actor=by, source=source, details={"packs": gone})
    unit = DL_UNIT.format(name)
    systemctl("reset-failed", unit, check=False)
    systemctl("start", "--no-block", unit)
    audit("pack.download", f"downloading {name}'s model ({plan['pack']}, about {plan['need_gb']} GB)", actor=by,
          source=source, details={"preset": name, "pack": plan["pack"], "gb": plan["need_gb"]})
    # its size; part of it may be there from a download stopped before (aria2 allocates a file whole at its start, so
    # what is on the disk says nothing of how much is left: the progress comes from the download itself)
    total = PF.pack_gb(cfg, plan["pack"])
    resumed = plan["need_gb"] < total
    msg = (f"downloading {name}'s model (about {total} GB{', resuming where it stopped' if resumed else ''})"
           + ("; Outcrop switches to it when it is ready" if switch_after else ""))
    if stopped:
        msg += f". {', '.join(stopped)} was stopped and its model deleted to make room: nothing answers until then"
    return {**rec, "message": msg}


_STEP = re.compile(r"^== (fetching|checking) (\S+)|^(PREP_DONE|PREP_FAILED|FAILED|SHA MISMATCH|NOT DONE)(.*)|^== (preparing.*)")


def download_status() -> dict | None:
    """The download asked for, or None: {"preset", "pack", "need_gb", "switch_after", "state": running | failed |
    done | stopped, "step": the file it is on, "done_gb", "total_gb", "started_at", "error": its last lines when it
    failed}."""
    d = _read_download()
    if not d:
        return None
    unit = DL_UNIT.format(d["preset"])
    st = unit_state(unit)
    if st not in ("active", "activating") and current() == d["preset"] and PF.pack_ready(d.get("pack") or ""):
        # its preset runs (it switched, or a start ran it): nothing to show (that record only: re-read under the lock)
        _update_download(lambda x: None if x and x.get("started_at") == d.get("started_at") else _KEEP)
        return None
    state = "running" if st in ("active", "activating") else "failed" if st == "failed" else "stopped"
    cfg = SP.load()
    if PF.pack_ready(d.get("pack") or ""):
        state = "done" if state != "running" else state
    step = None
    lines = journal_since(unit, float(d.get("started_at") or 0) - 1)
    for _, msg in reversed(lines):
        m = _STEP.search(msg)
        if m:
            step = (f"{m.group(1)} {m.group(2)}" if m.group(1) else m.group(5) if m.group(5)
                    else (m.group(3) + m.group(4)).strip())
            break
    total = PF.pack_gb(cfg, d["pack"]) if d.get("pack") else None
    done = _download_progress_gb(d.get("pack"), lines) if d.get("pack") else None
    if d.get("switching") and state == "running":
        state = "switching"                        # downloaded: its switch runs
    if state in ("switching", "done"):
        done = total                               # (the size counts copies prepared after the download: all there now)
    out = {**d, "state": state, "step": step, "done_gb": done, "total_gb": total}
    if d.get("switch_error"):
        out["state"], out["error"] = "failed", f"downloaded, but the switch to {d['preset']} failed: {d['switch_error']}"
    elif state == "failed":
        out["error"] = " / ".join(m for _, m in lines[-3:] if m.strip())
    return out


_ARIA = re.compile(r"\[#\w+ ([\d.]+)([KMGT]i?B)/([\d.]+)([KMGT]i?B)\(")
_UNIT_GIB = {"KiB": 1 / 2**20, "MiB": 1 / 2**10, "GiB": 1.0, "TiB": 2**10, "KB": 1 / 2**20, "MB": 1 / 2**10, "GB": 1.0,
             "TB": 2**10}


def _download_progress_gb(pack: str, lines: list) -> int:
    """How much of the pack is downloaded, in GiB: the files checked (.ok), and of the one being fetched what aria2's
    last progress line says (its files are allocated at their full size at the start, so their size says nothing)."""
    total = 0.0
    for p in PF.pack_paths(pack):
        if p.is_file() and not p.is_symlink() and p.name.endswith(".gguf") and p.with_name(p.name + ".ok").is_file():
            total += p.stat().st_size / 2**30
        elif p.is_dir():
            for f in p.rglob("*.gguf"):
                if f.is_file() and not f.is_symlink() and f.with_name(f.name + ".ok").is_file():
                    total += f.stat().st_size / 2**30
    # aria2's count, only for a file still being fetched: its last progress line after the last "== fetching", with
    # no check or result after it (a file checked is counted above)
    for _, msg in reversed(lines[-200:]):
        if msg.startswith("== checking "):
            # fetched, its SHA-256 being checked (a minute for a big file): all of it is there
            name = msg[len("== checking "):].strip()
            for f in [q if q.name == name else q / name for q in PF.pack_paths(pack)]:
                if f.is_file() and not f.is_symlink() and not f.with_name(f.name + ".ok").is_file():
                    total += f.stat().st_size / 2**30
                    break
            break
        if msg.startswith(("OK ", "SHA MISMATCH", "FAILED", "== ", "PREP_")) and not msg.startswith("== fetching"):
            break
        m = _ARIA.search(msg)
        if m:
            if "(100%)" not in msg:
                total += float(m.group(1)) * _UNIT_GIB.get(m.group(2), 0)
            break
        if msg.startswith("== fetching"):
            break
    return int(total)


def boot_pack_of(cfg: dict) -> str | None:
    b = default_preset()
    return ((cfg.get("presets") or {}).get(b) or {}).get("pack") if b else None


def resume_download() -> dict | None:
    """At boot (outcrop boot-start, setup/outcrop-boot on Ubuntu): a download a restart stopped part way starts again,
    its switch as it was asked (finished files are skipped; one whose files were all there only makes the switch).  One
    that failed is tried again (a unit's state does not outlive a reboot, and a network error may have passed).  One whose
    preset runs already is forgotten."""
    d = _read_download()
    if not d:
        return None
    if current() == d["preset"] or d["preset"] not in SP.names() or d.get("cancelled"):
        _update_download(lambda x: None if x and x.get("started_at") == d.get("started_at") else _KEEP)
        return None
    if d.get("switch_error"):
        # downloaded, and its switch failed (RAM, the engine): shown on the Presets page for the person to try again,
        # not tried again at every start (each try stops what runs)
        return None
    unit = DL_UNIT.format(d["preset"])
    if unit_state(unit) in ("active", "activating", "failed"):
        return None
    systemctl("start", "--no-block", unit, check=False)
    audit("pack.download", f"resumed downloading {d['preset']}'s model after a restart", actor="boot")
    return d


def cancel_download(by: str = "cli", source: str = "", force: bool = False) -> dict | None:
    """Stop the download (its finished files stay: asking again resumes it) and forget its switch."""
    cfg = SP.load()

    def mark(x):
        if not x:
            return _KEEP
        if x.get("switching") and unit_state(DL_UNIT.format(x["preset"])) in ("active", "activating"):
            # downloaded: its switch runs (or waits for another switch to end) inside the unit, and stopping it part
            # way could leave nothing running
            raise SwitchError(f"{x['preset']}'s model is downloaded and the switch to it is under way (or waits for "
                              "another switch to end): wait for it")
        left = [p for p in PF.packs_on_disk(cfg) if p != x.get("pack")]
        active = unit_state(DL_UNIT.format(x["preset"])) in ("active", "activating")
        if not active and not x.get("cancelled") and switch_running() and not PF.pack_ready(x.get("pack") or ""):
            # a switch is setting this download up (making room, then starting its unit): a cancel now would lose the
            # record while the download still starts, with nothing to switch to it afterwards
            raise SwitchError("a switch is under way (it may be starting this download): wait for it to end, then try again")
        if active and not left and not force and not PF.pack_ready(x.get("pack") or ""):
            # no other model on the disk (Models to keep at one deleted it to make room, or none was ever downloaded):
            # stopping this one leaves nothing to run (one that failed or ended is only dismissed: nothing stops)
            why = (f"{', '.join(x.get('deleted') or x.get('stopped'))} was deleted to make room for {x['preset']}'s"
                   if x.get("deleted") or x.get("stopped") else "no other model is on the disk")
            raise SwitchError(f"stopping it would leave no model to run: {why} (it resumes after a restart; Stop "
                              "anyway, or `outcrop models cancel --force`, stops it)")
        return {**x, "switch_after": False, "cancelled": True}     # its own switch does not begin from here
    d = _update_download(mark)
    if not d:
        return None
    systemctl("stop", DL_UNIT.format(d["preset"]), check=False, timeout=60)
    _update_download(lambda x: None if x and x.get("started_at") == d.get("started_at") else _KEEP)
    audit("pack.download", f"cancelled downloading {d['preset']}'s model", actor=by, source=source)
    return d


def download_done(name: str) -> dict | None:
    """setup/download-model.sh's last step: the switch the download was asked for, unless it was taken back.  Returns
    the switch record, or None."""
    d = _read_download()
    if not d or d["preset"] != name:
        return None
    audit("pack.download", f"{name}'s model is downloaded", actor=d.get("by") or "cli", source=d.get("source") or "",
          details={"preset": name, "pack": d.get("pack")})
    running_now, boot = current(), default_preset()

    def start_switch(x):
        # read again under the lock (a switch that went ahead meanwhile took it back): its switch, as asked; or,
        # taken back, the start of the boot preset when it is this one and nothing runs (Ubuntu's boot leaves a preset
        # whose model is downloading to its download)
        if not x or x["preset"] != name or x.get("cancelled"):
            return _KEEP
        if not (x.get("switch_after") or (running_now is None and boot == name)) or running_now == name:
            return None
        y = {k: v for k, v in x.items() if k != "switch_error"}      # (an earlier attempt's: this one is under way)
        return {**y, "switch_after": True, "switching": True}
    now = _update_download(start_switch)
    if not now or now.get("preset") != name or not now.get("switching"):
        return None
    d = {k: v for k, v in now.items() if k != "switching"}      # (the status says so; a switch elsewhere meanwhile takes it back)
    end = time.time() + DONE_WAIT_S
    while True:                                    # another switch may run at this moment (the console's, a schedule's)
        d2 = _read_download()
        if d2 is None or d2.get("preset") != name or not d2.get("switch_after") or current() == name:
            if d2 is not None and d2.get("preset") == name:
                _update_download(lambda x: None if x and x.get("preset") == name else _KEEP)
            return None                            # taken back, or a new download asked meanwhile takes it from here
        try:
            rec = switch(name, by=d.get("by") or "cli", source=d.get("source") or "download", allow_download=True)
            _update_download(lambda x: None if x and x.get("preset") == name else _KEEP)
            return rec
        except SwitchBusy:
            if time.time() > end:
                msg = f"another switch held the server for {DONE_WAIT_S // 60} minutes"
                _update_download(lambda x, msg=msg: {**x, "switching": False, "switch_error": msg}
                                 if x and x.get("preset") == name else _KEEP)
                raise
            time.sleep(5)
        except SwitchError as e:
            # the model is there; the switch did not happen (RAM, the engine): said where the download was shown
            err = str(e).split("\n")[0]
            _update_download(lambda x, err=err: {**x, "switching": False, "switch_error": err}
                             if x and x.get("preset") == name else _KEEP)
            raise


DONE_WAIT_S = 1800         # how long a finished download's switch waits for another switch to end


def remove_model(pack: str, by: str = "cli", source: str = "") -> None:
    """Delete a kept model to make room (never the running preset's or the boot preset's).  Under the switch lock, so a
    switch cannot start to it meanwhile."""
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True)
    with open(SWITCH_LOCK, "a+") as lock:
        for _ in range(20):                                # a probe (switch_running) may hold it for a moment
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.05)
        else:
            raise SwitchError("a switch is under way: remove a model once it is done")
        _remove_model(pack, by, source)


def _remove_model(pack: str, by: str, source: str) -> None:
    cfg = SP.load()
    ok = {r["pack"] for r in PF.removable_packs(cfg, current())}
    if pack not in ok:
        raise SwitchError(f"{pack} cannot be removed: it is not on the disk, or the running or boot preset uses it")
    d = _read_download()
    if d and d.get("pack") == pack:
        raise SwitchError(f"{pack} is downloading: cancel the download first")
    try:
        PF.remove_pack(pack)
    except (OSError, ValueError) as e:
        part = "; it was deleted part way, so it no longer runs" if not PF.pack_ready(pack) else ""
        raise SwitchError(f"{pack} could not be deleted ({e}){part}: remove it again once its folder can be "
                          "written") from None
    audit("pack.remove", f"removed {pack}", actor=by, source=source, details={"packs": [pack]})


def _hold_and_drain(name, gw, restart, cancel_inflight, phase, on, should_cancel, renew, never_cancel=False,
                    recheck=None) -> None:
    """Hold new requests at the gateway, then let running answers finish (or cancel them).  Running answers get
    DRAIN_MAX_S; then they are cancelled, so a stuck generation can't hold every client forever, or with never_cancel
    (an app's switch) the switch gives up instead.  What runs is read again once the hold is in place: a request let
    through just before it is waited for like any other.  `recheck()`, once the hold is in place: a refusal gives the
    switch up at once (SwitchRefused).  `should_cancel()` true: give up the switch (the hold is released by the
    caller)."""
    phase("hold", "Hold new requests")
    h = gateway("POST", "/hold", {"reason": f"switching to {name}" if not restart else f"restarting {name}", "max_s": 600})
    _HOLD["id"] = (h or {}).get("hold_id")
    gw = gateway("GET", "/state") or gw
    if recheck is not None:
        no = recheck()
        if no:
            raise SwitchRefused(str(no.get("reason") or "busy"), str(no.get("message") or "the server is in use"))
    busy = [f for f in (gw.get("inflight") or []) if f.get("kind") in GENERATING and f.get("phase") != "held"]
    if not busy:
        return
    phase("drain", "Cancel running requests" if cancel_inflight else "Let running requests finish", count=len(busy))
    if cancel_inflight:
        for f in busy:
            gateway("POST", "/cancel", {"request_id": f["rid"], "reason": f"switching to {name}"})
    t_drain = time.time()
    while True:
        if should_cancel():
            raise SwitchCancelled("the switch was cancelled while running requests finished")
        st = gateway("GET", "/state") or {}
        # only requests already at Strata; held ones wait for this switch (counting them would deadlock)
        left = [f for f in st.get("inflight") or [] if f.get("kind") in GENERATING and f.get("phase") != "held"]
        if not left:
            return
        if time.time() - t_drain > DRAIN_MAX_S and never_cancel:
            raise SwitchRefused("busy", f"gave up: an answer was still running after {DRAIN_MAX_S // 60} minutes, "
                                "and an app's switch never stops one")
        if time.time() - t_drain > DRAIN_MAX_S:
            on({"type": "drain", "left": len(left), "cancelling": True})
            for f in left:
                gateway("POST", "/cancel", {"request_id": f["rid"],
                                            "reason": f"switching to {name}: waited {DRAIN_MAX_S // 60} minutes"})
            t_drain = time.time() + 30 - DRAIN_MAX_S              # give the cancels 30 s, then look again
        on({"type": "drain", "left": len(left)})
        renew()
        time.sleep(1)


def _record_switch(rec: dict, source: str) -> None:
    try:
        db = _db()
        con = db.connect(DB_PATH)
        try:
            con.execute("INSERT INTO switches(started_at, ended_at, from_preset, to_preset, by, phases, ok, error, warm) "
                        "VALUES(?,?,?,?,?,?,?,?,?)", (rec["started_at"], rec["ended_at"], rec["from"], rec["to"],
                                                      rec["by"], json.dumps(rec["phases"]), int(rec["ok"]),
                                                      rec["error"], rec.get("warm")))
            took = rec["ended_at"] - rec["started_at"]
            what = (f"restarted {rec['to']}" if rec["from"] == rec["to"] else
                    f"switched from {rec['from']} to {rec['to']}" if rec["from"] else f"started {rec['to']}")
            db.add_event(con, "preset.switch", f"{what} in {took:.0f} s" if rec["ok"] else f"{what}: failed",
                         actor=rec["by"], source=source or _ssh_source(), level="info" if rec["ok"] else "error",
                         details={"from": rec["from"], "to": rec["to"], "ok": rec["ok"], "error": rec["error"],
                                  "seconds": round(took, 1)})
        finally:
            con.close()
    except Exception:
        pass


def stop_all(by: str = "cli") -> list[str]:
    names = [n for n, _ in running()]
    for n in names:
        systemctl("stop", UNIT.format(n), timeout=300)
    if names:
        audit("preset.stop", f"stopped {', '.join(names)}", actor=by)
    return names
