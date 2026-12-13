#!/usr/bin/env python3
"""downgrade.py  - (StartOS) going back from 0.3.0:0 to 0.2.x, run by the version's down migration as the service user.

0.2.x knows Models to keep as all or boot, and neither Qwen4's llama.cpp pack nor DeepSeek's engine.  So:
  - Models to keep: one becomes boot (its old name), and the models 0.2.x cannot run are deleted.  Lazy and all become
    every pack (0.2.x's default) when the disk holds the ones missing, which 0.2.x then downloads before it starts; else
    boot, and 0.2.x keeps only the boot preset's pack (deleting the other Flash-Next packs).  (0.3.0's all keeps only the
    packs that fit; 0.2.x's all downloads every one before anything starts, and would fill the disk);
  - the presets whose pack or engine 0.2.x does not know (qwen4, deepseek) leave presets.json, and their names leave the
    list of presets already offered, so going up again offers them again;
  - a boot preset that was one of them becomes the profile's default preset.
Prints what it changed."""
import json
import os
import sys
from pathlib import Path

HOME = Path(os.environ.get("OUTCROP_HOME") or "/data")
PRESETS = HOME / "presets.json"
BOOT = HOME / "state" / "default_preset"
NEW_PACKS = {"qwen4-iq4", "dsv41-iq2"}
NEW_ENGINES = {"strata-dsv41"}

try:
    cfg = json.loads(PRESETS.read_text(encoding="utf-8"))
except (OSError, ValueError):
    print("no presets.json: nothing to change")
    sys.exit(0)
done = []
st = cfg.get("settings") or {}
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import profiles as PF  # noqa: E402

mode = PF.packs_mode(cfg)
old_packs = [p for p in PF.profile_packs(cfg) if p not in NEW_PACKS]          # what 0.2.x's profile keeps
missing = [p for p in old_packs if not PF.pack_ready(p)]
fits = not missing or sum(PF.pack_need_gb(cfg, p) for p in missing) <= PF.disk_free_gb() - PF.DISK_SPARE_GB
if mode == "one" or (mode in ("lazy", "all") and not fits):
    # 0.2.x reads a missing setting as "every pack" and downloads them all before anything starts (its own check for a
    # small disk runs only at the first start); with boot it keeps the boot preset's pack and deletes the others
    st["packs"] = "boot"
    done.append(f"Models to keep: {mode} -> boot" + (" (the other packs do not fit: 0.2.x keeps the boot preset's "
                                                       "and deletes the others)" if mode != "one" else ""))
elif mode == "lazy":
    # every pack of the profile, which the disk holds: nothing is deleted, the missing ones download at the start
    st.pop("packs", None)
    done.append("Models to keep: lazy -> all" + (f" (0.2.x downloads {', '.join(missing)} when it starts)"
                                                  if missing else ""))
if st or "settings" in cfg:
    cfg["settings"] = st
gone = [n for n, p in (cfg.get("presets") or {}).items()
        if p.get("pack") in NEW_PACKS or p.get("engine") in NEW_ENGINES]
for n in gone:
    del cfg["presets"][n]
if gone:
    done.append(f"removed presets 0.2.x cannot run: {', '.join(gone)}")
prof = cfg.get("profile") or {}
if prof.get("presets_offered"):
    prof["presets_offered"] = [n for n in prof["presets_offered"] if n not in gone]
if prof.get("default_preset") in gone:
    prof["default_preset"] = next(iter(cfg.get("presets") or {}), None)
tmp = PRESETS.with_suffix(".downgrade.tmp")
tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
tmp.replace(PRESETS)
try:
    boot = BOOT.read_text(encoding="utf-8").strip()
except OSError:
    boot = ""
if boot and boot not in cfg.get("presets", {}):
    new = prof.get("default_preset") or next(iter(cfg.get("presets") or {}), "")
    BOOT.write_text(new + "\n", encoding="utf-8")
    done.append(f"boot preset: {boot} -> {new}")
if mode == "one":
    # one model is kept, and 0.2.x cannot run these or delete them: their room goes to 0.2.x's boot pack
    for pk in sorted(NEW_PACKS):
        try:
            if PF.remove_pack(pk):
                done.append(f"deleted {pk} (only the model that runs is kept)")
        except (OSError, ValueError) as e:
            done.append(f"could not delete {pk}: {e}")
try:
    (HOME / "state" / "download.json").unlink()        # 0.2.x has no downloads on demand
    done.append("forgot the download on demand")
except OSError:
    pass
print("; ".join(done) or "nothing to change")
