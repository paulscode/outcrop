"""Preset control for the console: systemd through lib/outcrop_control.py on the server, or a fake for development."""
from __future__ import annotations

import json
import random
import statistics
import sys
import threading
import time
from pathlib import Path

import httpx

from ..common import config

sys.path.insert(0, str(config.PROJECT / "lib"))
import outcrop_control as LC  # noqa: E402
import strata_presets as SP  # noqa: E402
import units  # noqa: E402,F401  (the service manager, for the console's other modules)


class Controller:
    """The real thing: systemd units, the state file for the boot default, the journal for phases."""
    fake = False

    def presets(self) -> dict:
        return SP.effective(SP.load())

    def current(self) -> str | None:
        return LC.current()

    def default(self) -> str | None:
        return LC.default_preset()

    def set_default(self, name: str, by: str, source: str) -> None:
        LC.set_default(name, by=by, source=source)

    def switch(self, name: str, *, cancel_inflight: bool, by: str, source: str, on, restart: bool = False,
               should_cancel=None, never_cancel: bool = False, recheck=None, allow_download: bool = False) -> dict:
        return LC.switch(name, cancel_inflight=cancel_inflight, by=by, source=source, on=on, restart=restart,
                         should_cancel=should_cancel, never_cancel=never_cancel, recheck=recheck,
                         allow_download=allow_download)

    def estimate(self, name: str, warm: float | None) -> float | None:
        return LC.estimate_s(name, warm)

    _warm_cache: dict = {}
    _warm_thread = None

    def _pack_of(self, name: str) -> str | None:
        p = SP.load()["presets"].get(name)
        return p["pack"] if p else None

    def _measure(self, name: str) -> float | None:
        try:
            return LC.page_cache_share(LC.pack_files(name))
        except Exception:
            return None

    def _refresh(self) -> None:
        while True:
            seen = set()
            for name in SP.names():
                pack = self._pack_of(name)
                if pack and pack not in seen:
                    seen.add(pack)
                    self._warm_cache[pack] = (time.time(), self._measure(name))
            time.sleep(60)

    def warm(self, name: str) -> float | None:
        """The share of the preset's model files in the page cache (a warm switch is quicker).  Measured per pack, about a
        second each, by a background thread every minute; the first ask for a pack measures it at once."""
        if Controller._warm_thread is None:
            Controller._warm_thread = threading.Thread(target=self._refresh, daemon=True, name="outcrop-warm")
            Controller._warm_thread.start()
        pack = self._pack_of(name)
        hit = self._warm_cache.get(pack)
        if hit is not None:
            return hit[1]
        v = self._measure(name)
        self._warm_cache[pack] = (time.time(), v)
        return v

    def stop(self, by: str) -> list[str]:
        return LC.stop_all(by=by)

    # the models on the disk (Models to keep): a switch to a preset whose model is not there downloads it first
    def download_status(self) -> dict | None:
        return LC.download_status()

    def cancel_download(self, by: str, source: str, force: bool = False) -> dict | None:
        return LC.cancel_download(by=by, source=source, force=force)

    def remove_model(self, pack: str, by: str, source: str) -> None:
        LC.remove_model(pack, by=by, source=source)

    def models(self) -> dict:
        """{"mode": one | lazy | all, "free_gb", "packs": {pack: {"gb", "on_disk", "removable"}}}"""
        import profiles as PF
        cfg = SP.load()
        removable = {r["pack"]: r for r in PF.removable_packs(cfg, self.current())}
        packs = {}
        for p in dict.fromkeys([*PF.profile_packs(cfg), *PF.packs_on_disk(cfg), *removable]):
            r = removable.get(p)
            packs[p] = {"gb": PF.pack_gb(cfg, p), "on_disk": PF.pack_ready(p), "removable": r is not None,
                        "partial": bool(r and r.get("partial"))}
            if r and r.get("partial"):
                packs[p]["partial_gb"] = r["gb"]       # what a stopped download left: what Remove frees
        return {"mode": PF.packs_mode(cfg), "free_gb": PF.disk_free_gb(), "packs": packs}

    def restart_unit(self, unit: str) -> None:
        LC.systemctl("restart", unit)


class FakeController(Controller):
    """Development without systemd or a GPU: switches act out the real phases against the fake Strata."""
    fake = True
    time_scale = 1.0             # tests make the acted-out phases quicker

    def __init__(self, strata_url: str, gateway=None):
        self.strata_url = strata_url.rstrip("/")
        self.gateway = gateway                  # (method, path, body) -> dict | None: the gateway's control socket
        self._current = "quality"
        self._default = "quality"
        self.lock = threading.Lock()

    def current(self):
        return self._current

    def default(self):
        return self._default

    def set_default(self, name, by, source):
        if name not in SP.names():
            raise ValueError(f"unknown preset {name!r}")
        self._default = name
        LC.audit("preset.default", f"boot default set to {name}", actor=by, source=source)

    def warm(self, name):
        return {"quality": 0.98, "balanced": 0.41, "speed": 0.12}.get(name.replace("-1m", ""), 0.0)

    def download_status(self):
        return None

    def cancel_download(self, by, source, force=False):
        return None

    def remove_model(self, pack, by, source):
        raise LC.SwitchError("the development server keeps every model")

    def models(self):
        packs = {p["pack"]: {"gb": 100, "on_disk": True, "removable": False} for p in SP.load()["presets"].values()}
        return {"mode": "lazy", "free_gb": 500, "packs": packs}

    def estimate(self, name, warm):
        return 52.0 if (warm or 0) > 0.5 else 66.0

    def _fake(self, **kw):
        try:
            httpx.post(self.strata_url + "/_fake/config", json=kw, timeout=5)
        except httpx.HTTPError:
            pass

    def switch(self, name, *, cancel_inflight, by, source, on, restart=False, should_cancel=None, never_cancel=False,
               recheck=None, allow_download=False):
        if name not in SP.names():
            raise LC.SwitchError(f"unknown preset {name!r}")
        t0 = time.time()
        rec = {"started_at": t0, "from": self._current, "to": name, "by": by, "phases": [], "ok": False, "error": None}
        speed = (1.0 if self.warm(name) > 0.5 else 1.4) * self.time_scale

        def phase(key, label, dur, **kw):
            now = time.time()
            if rec["phases"]:
                rec["phases"][-1]["end"] = now
            rec["phases"].append({"key": key, "label": label, "start": now, "end": None, **kw})
            on({"type": "phase", "phase": key, "label": label, "at": now, **kw})
            if self.gateway is not None:            # like the real switch: the status's engine.switch
                LC.tell_gateway(rec, key, self.gateway)
            end = now + dur * speed
            while time.time() < end:
                on({"type": "tick", "elapsed_s": round(time.time() - t0, 1)})
                if key == "experts":
                    done = min(1.0, 1 - (end - time.time()) / (dur * speed))
                    on({"type": "progress", "phase": "experts", "rss_gib": round(46.8 * done, 2), "target_gib": 46.8})
                time.sleep(min(0.25, max(0.01, end - time.time())))

        try:
            warm = self.warm(name)
            rec["estimate_s"] = self.estimate(name, warm)
            on({"type": "plan", "preset": name, "from": self._current, "warm": warm, "estimate_s": rec["estimate_s"],
                "ram_need_gib": 57, "ram_avail_gib": 150.0, "low_ram": False})
            hold_id = None
            if self.gateway is not None:            # like the real switch: new requests wait at the gateway
                hold_id = (self.gateway("POST", "/hold", {"reason": f"switching to {name}", "max_s": 300}) or {}).get("hold_id")
            rec["hold_id"] = hold_id
            phase("hold", "Hold new requests", 0.3)
            if should_cancel and should_cancel():          # as the real switch: cancelled before anything is stopped
                raise LC.SwitchCancelled("cancelled before the running preset was stopped")
            no = recheck() if recheck is not None else None   # as the real switch: an app's, given up once held
            if no:
                raise LC.SwitchRefused(str(no.get("reason") or "busy"), str(no.get("message") or "the server is in use"))
            on({"type": "committed"})
            if self._current:
                phase("stop", f"Stop {self._current}", 2.5, preset=self._current)
            self._fake(loaded=False)
            phase("start", f"Start {name}", 0.6)
            phase("vision", "Picture encoder", 1.5)
            phase("weights", "Model weights", 3.0)
            phase("experts", "Experts into RAM", 6.0, gb="59")
            on({"type": "experts_loaded", "gib": "46.84", "rate": f"{random.uniform(5, 21):.2f}"})
            slots = {"speed": 12301, "balanced": 9736, "quality": 8310}.get(name.replace("-1m", ""), 8000)
            phase("gpu_cache", "GPU expert cache", 1.5, slots=str(slots), vram="15.76")
            phase("final", "Final checks", 1.0)
            cfg = SP.load()
            self._fake(loaded=True, preset=name, model=SP.model_id(cfg, cfg["presets"][name]))
            self._current = name
            phase("ready", "Ready", 0.0)
            rec["phases"][-1]["end"] = time.time()
            rec["ok"] = True
            return rec
        except Exception as e:
            rec["error"] = str(e)
            raise
        finally:
            if rec.get("hold_id") and self.gateway is not None:
                self.gateway("POST", "/release", {"hold_id": rec.pop("hold_id")})
            rec.pop("hold_id", None)
            rec["ended_at"] = time.time()
            LC._record_switch(rec, source)
            if self.gateway is not None:
                LC.tell_gateway(None, call=self.gateway)
            on({"type": "done", "ok": rec["ok"], "error": rec["error"], "total_s": round(rec["ended_at"] - t0, 1)})

    def stop(self, by):
        self._fake(loaded=False)
        was, self._current = self._current, None
        return [was] if was else []

    def restart_unit(self, unit):
        pass


def measured(name: str) -> dict:
    """The latest measured decode speeds for a preset (bench/results/validate-<preset>.json, quickbench's format)."""
    p = config.BENCH_RESULTS / f"validate-{name}.json"
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return {}
    out = {"at": p.stat().st_mtime}
    for case, runs in d.items():
        if isinstance(runs, list) and runs:
            out[case] = {"decode": round(statistics.median(r["decode_tps"] for r in runs), 1),
                         "prompt": round(statistics.median(r["prompt_tps"] for r in runs), 1),
                         "ttft": round(statistics.median(r["ttft_s"] for r in runs), 2)}
    return out


def last_switch_info(con, name: str) -> dict:
    """Expert slots and VRAM from the newest successful start of this preset."""
    r = con.execute("SELECT phases, started_at, ended_at FROM switches WHERE to_preset=? AND ok=1 ORDER BY started_at DESC "
                    "LIMIT 1", (name,)).fetchone()
    if r is None:
        return {}
    info = {"last_switch_s": round(r["ended_at"] - r["started_at"], 1), "last_switch_at": r["ended_at"]}
    for ph in json.loads(r["phases"] or "[]"):
        if ph.get("key") == "gpu_cache":
            info["expert_slots"] = int(ph.get("slots") or 0) or None
            info["expert_vram_gib"] = float(ph.get("vram") or 0) or None
        if ph.get("key") == "experts" and ph.get("gib"):
            info["arena_gib"] = float(ph["gib"])
            info["load_rate"] = float(ph.get("rate") or 0) or None
    return info


def parse_description(desc: str) -> dict:
    import re
    out = {}
    m = re.search(r"task average ([\d.]+)", desc or "")
    if m:
        out["quality"] = float(m.group(1))
    m = re.search(r"([\d.]+) bits/weight", desc or "")
    if m:
        out["bits"] = float(m.group(1))
    return out


FALLBACK_SLOTS = {"speed": 12301, "balanced": 9736, "quality": 8310, "speed-1m": 11018, "balanced-1m": 8720,
                  "quality-1m": 7449}
FALLBACK_QUALITY = {"q2_0": (89.1, 2.4), "iq3_xxs": (92.6, 3.0), "iq3_s": (93.3, 3.5)}


LEARN_MIN_READ = 2000          # a request teaches the reading speed only when it read at least this many new tokens
LEARN_LAST = 20                # the median of this many of a preset's latest such requests
LEARN_ENOUGH = 3               # below this many, the profile's figure stands in
LEARN_DAYS = 14
_reading_cache: dict[str, tuple[float, list[float]]] = {}


def learned_reading(con, name: str, now: float | None = None) -> list[float]:
    """The engine's own reading speeds (prefill_tok_s, matched to each request when it ended) for preset `name`'s latest
    requests that read at least LEARN_MIN_READ new tokens, newest first.  Kept for a minute."""
    now = time.time() if now is None else now
    hit = _reading_cache.get(name)
    if hit and now - hit[0] < 60:
        return hit[1]
    rows = con.execute(
        "SELECT prefill_tok_s FROM requests WHERE started_at > ? AND preset = ? AND prefill_tok_s > 0 "
        "AND coalesce(prompt_tokens, 0) - coalesce(reused_tokens, 0) >= ? ORDER BY started_at DESC LIMIT ?",
        (now - LEARN_DAYS * 86400, name, LEARN_MIN_READ, LEARN_LAST)).fetchall()
    speeds = [float(r[0]) for r in rows]
    _reading_cache[name] = (now, speeds)
    return speeds


def reading_speed(con, name: str, p: dict, profile: dict, bench: dict) -> tuple[float | None, str | None]:
    """How fast this server reads prompts on preset `name`, and where the figure comes from: learned (the median of its
    own latest requests), profile (the profile's measured figure, or the preset's own), bench (an Ubuntu install's
    benchmark files), or none."""
    learned = learned_reading(con, name)
    if len(learned) >= LEARN_ENOUGH:
        return round(statistics.median(learned), 1), "learned"
    fig = p.get("reading_tok_s") or profile.get("reading_tok_s")
    if isinstance(fig, (int, float)) and not isinstance(fig, bool) and fig > 0:
        return float(fig), "profile"
    b = (bench.get("doc4k") or {}).get("prompt")
    if isinstance(b, (int, float)) and b > 0:
        return float(b), "bench"
    return None, None


def model_title(p: dict) -> str | None:
    """A model pack's model by name and quantization (Qwen4-35B-A3B IQ4_XS, DeepSeek-V4.1-Flash IQ2_XXS); None for
    Flash-Next's (the console names those by their pack)."""
    import profiles as PF
    d = PF.MODEL_PACKS.get(p.get("pack"))
    return f"{d.get('title', d['model_id'])} {d.get('quantization', '')}".strip() if d else None


def preset_cards(ctl: Controller, con) -> list[dict]:
    cfg = SP.effective(SP.load())
    cur, dflt = ctl.current(), ctl.default()
    cards = []
    # the profile's own block (its measured reading speed): presets.json keeps only its name, the profile file the rest,
    # so a server set up before a profile gained a figure has it too
    prof_block: dict = {}
    try:
        import profiles as PF
        prof_block = PF.compose((cfg.get("profile") or {}).get("name") or "").get("profile") or {}
    except Exception:
        prof_block = {}
    for name, p in cfg["presets"].items():
        desc = p.get("description", "")
        q = parse_description(desc)
        fq = FALLBACK_QUALITY.get(p["pack"], (None, None))
        base = name.replace("-1m", "")
        warm = ctl.warm(name)
        info = last_switch_info(con, name)
        meas = measured(base)
        rtok, rfrom = reading_speed(con, name, p, prof_block, meas)
        cards.append({"name": name, "pack": p["pack"], "description": desc, "context": int(p["context"]),
                      "rope": p.get("rope"), "quality": q.get("quality", fq[0]), "bits": q.get("bits", fq[1]),
                      "running": name == cur, "default": name == dflt, "warm": warm,
                      "estimate_s": ctl.estimate(name, warm), "expert_slots": info.get("expert_slots")
                      or FALLBACK_SLOTS.get(name), "measured": meas,
                      "measured_from": base, "engine": p.get("engine", "strata"),
                      "shape": "dense" if p.get("engine") == SP.LLAMA else "moe", "drafts": p.get("drafts"),
                      "slots": p.get("parallel"), "depth": p.get("depth"),
                      # the model's names (Flash-Next, Dense, Qwen4; Qwen3.8-27B, Qwen4-35B-A3B) and the cards it runs on
                      # (a llama.cpp preset may name its own: Qwen4 runs on the first card alone)
                      "label": SP.model_label(p), "model_title": model_title(p),
                      "gpus": len(p["gpu"]) if isinstance(p.get("gpu"), list) and p.get("engine") == SP.LLAMA else None,
                      # how a llama.cpp model shares two cards: tensor (both on every layer) or layer (half the layers each)
                      "split": (p.get("split") or "tensor") if p.get("engine") == SP.LLAMA else None,
                      "reading_tok_s": rtok, "reading_from": rfrom,
                      **{k: v for k, v in info.items() if k != "expert_slots"}})
    return cards


def page_cache_note(warm: float | None) -> str:
    if warm is None:
        return "unknown"
    return "warm" if warm > 0.8 else "partly warm" if warm > 0.3 else "cold"


Path  # noqa: B018  (re-exported for callers)
