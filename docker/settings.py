#!/usr/bin/env python3
"""settings.py [get | set | presets]  - (StartOS) the settings for every preset (lib/strata_presets.py SETTINGS) and the
boot preset, for the package's Configure action.  Run as the service user.

  get      prints {"exact_answers": "off", "context": "profile", ..., "boot_preset": "speed"}: this machine's settings,
           defaults filled in, and the preset started at boot ("" before the first start has made presets.json)
  set      reads the same shape on stdin and writes each one that changed: the settings to presets.json (as `outcrop
           setting` does), the boot preset to the state file (as `outcrop default` does); prints {"changed": [...]} or
           exits 1 with the reason on stderr, one line, for the action to show
  presets  prints {"speed": "speed (Flash-Next)", ...}: the presets, for Configure's Model at start

The console's Settings and Presets pages and `outcrop setting` and `outcrop default` change the same files, so Configure
shows what any of them chose last."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import strata_presets as SP  # noqa: E402

cmd = sys.argv[1] if len(sys.argv) > 1 else "get"
try:
    cfg = SP.load()
except SystemExit:                 # no presets.json yet (the first start makes it): the defaults
    cfg = None
cur = SP.settings(cfg) if cfg else {k: d["default"] for k, d in SP.SETTINGS.items()}


def boot_preset() -> str:
    if not cfg:
        return ""
    import outcrop_control as LC
    return LC.default_preset() or str((cfg.get("profile") or {}).get("default_preset") or "")


if cmd == "presets":
    names = list((cfg or {}).get("presets") or {})
    print(json.dumps({n: f"{n} ({SP.model_label(cfg['presets'][n])})" for n in names}))
    sys.exit(0)
if cmd == "get":
    print(json.dumps({**cur, "boot_preset": boot_preset()}))
    sys.exit(0)
if cmd != "set":
    sys.exit("usage: settings.py get | set | presets")
want = json.loads(sys.stdin.read() or "{}")
changed = []
try:
    for k, v in want.items():
        if k in SP.SETTINGS and str(v) != cur.get(k):
            now = SP.set_setting(k, str(v))
            changed.append(k)
            import outcrop_control as LC        # as the console's Settings page and `outcrop setting` record it
            LC.audit("settings.engine", f"setting {k} changed to {now[k]}", actor="startos", source="Configure",
                     details={"key": k, "from": cur.get(k), "to": now[k]})
    boot = want.get("boot_preset")
    if cfg and boot and boot in (cfg.get("presets") or {}) and boot != boot_preset():
        import outcrop_control as LC
        LC.set_default(str(boot), by="startos", source="Configure")
        changed.append("boot_preset")
except (KeyError, ValueError, SystemExit) as e:
    print(e.args[0] if e.args else str(e), file=sys.stderr)
    sys.exit(1)
print(json.dumps({"changed": changed}))
