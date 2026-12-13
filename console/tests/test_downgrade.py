"""docker/downgrade.py: going back to 0.2.x leaves a presets.json and a boot preset 0.2.x can run, and no setting that
makes 0.2.x download every pack before anything starts."""
import json
import os
import subprocess
import sys
from pathlib import Path

from test_hardware_profiles import home, install, make_pack  # noqa: F401  (home: a fixture)
import profiles as P

SCRIPT = Path(__file__).resolve().parents[2] / "docker" / "downgrade.py"


def run(home):  # noqa: F811
    r = subprocess.run([sys.executable, str(SCRIPT)], env={**os.environ, "OUTCROP_HOME": str(home)},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads((home / "presets.json").read_text()), r.stdout


def test_lazy_keeps_every_pack_when_the_disk_holds_them_and_new_presets_go(home, monkeypatch):  # noqa: F811
    install(home, "m6000-128g", 127, boot="qwen4", monkeypatch=monkeypatch)
    (home / "state").mkdir(exist_ok=True)
    (home / "state" / "default_preset").write_text("qwen4\n")
    make_pack(home, "iq3_s")
    cfg, out = run(home)                                              # (the test machine's disk holds the others)
    assert "packs" not in (cfg.get("settings") or {}) and "downloads" in out and "qwen4" not in cfg["presets"]
    assert "qwen4" not in cfg["profile"]["presets_offered"]
    assert (home / "state" / "default_preset").read_text().strip() == cfg["profile"]["default_preset"]


def test_lazy_on_a_small_disk_becomes_boot(home, monkeypatch, capsys):  # noqa: F811
    """The packs still missing do not fit: boot, so 0.2.x does not download what the disk cannot hold."""
    import runpy
    install(home, "m6000-128g", 127, boot="quality", monkeypatch=monkeypatch)
    make_pack(home, "iq3_s")
    monkeypatch.setenv("OUTCROP_HOME", str(home))
    monkeypatch.setattr(P, "disk_free_gb", lambda: 50)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    cfg = json.loads((home / "presets.json").read_text())
    assert cfg["settings"]["packs"] == "boot" and "do not fit" in capsys.readouterr().out


def test_all_on_a_small_disk_becomes_boot(home, monkeypatch, capsys):  # noqa: F811
    """0.3.0's all keeps the packs that fit; 0.2.x's all would download every one before it starts: boot."""
    import runpy
    install(home, "m6000-128g", 127, boot="quality", monkeypatch=monkeypatch)
    make_pack(home, "iq3_s")
    pj = home / "presets.json"
    cfg = json.loads(pj.read_text())
    cfg.setdefault("settings", {})["packs"] = "all"
    pj.write_text(json.dumps(cfg))
    monkeypatch.setenv("OUTCROP_HOME", str(home))
    monkeypatch.setattr(P, "disk_free_gb", lambda: 50)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    cfg = json.loads(pj.read_text())
    out = capsys.readouterr().out
    assert cfg["settings"]["packs"] == "boot" and "all -> boot" in out and "do not fit" in out


def test_lazy_with_every_pack_on_the_disk_keeps_every_pack(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    for p in ("q2_0", "iq3_xxs"):
        make_pack(home, p)
    cfg, _ = run(home)
    assert "packs" not in (cfg.get("settings") or {})


def test_lazy_on_a_full_disk_with_nothing_missing_keeps_every_pack(home, monkeypatch, capsys):  # noqa: F811
    """Nothing to download: a disk with less than the spare free does not make 0.2.x delete packs it can run."""
    import runpy
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    for p in ("q2_0", "iq3_xxs"):
        make_pack(home, p)
    monkeypatch.setenv("OUTCROP_HOME", str(home))
    monkeypatch.setattr(P, "disk_free_gb", lambda: 3)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert "packs" not in (json.loads((home / "presets.json").read_text()).get("settings") or {})


def test_one_becomes_boot_and_deletes_what_0_2_cannot_run(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="qwen4", settings={"packs": "one"}, monkeypatch=monkeypatch)
    q = home / "models" / "qwen4"
    q.mkdir(parents=True)
    for f in P.DENSE_PACKS["qwen4-iq4"]["files"]:
        (q / f).write_text("x")
        (q / f"{f}.ok").write_text("ok")
    cfg, out = run(home)
    assert cfg["settings"]["packs"] == "boot" and "deleted qwen4-iq4" in out and not any(q.iterdir())
