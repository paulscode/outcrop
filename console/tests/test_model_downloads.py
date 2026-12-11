"""Models to keep (lib/profiles.py, lib/outcrop_control.py): one, lazy (the default) or all; a switch to a preset whose
model is not on the disk downloads it first (outcrop-download@PRESET) and switches when it is ready; a download that
does not fit is refused naming what could be removed (lazy, all), or replaces the running model (one)."""
import json

import pytest

import outcrop_control as LC
import profiles as P
import strata_presets as SP
from test_hardware_profiles import home, install, make_pack  # noqa: F401  (home: a fixture)


@pytest.fixture
def ctl(home, monkeypatch):  # noqa: F811
    """outcrop_control on the test machine: its state there, the units and the engine faked."""
    monkeypatch.setattr(SP, "PRESETS_FILE", P.PRESETS_FILE)
    monkeypatch.setattr(LC, "STATE", home / "state")
    monkeypatch.setattr(LC, "SWITCH_LOCK", home / "state" / "switch.lock")
    monkeypatch.setattr(LC, "DOWNLOAD_FILE", home / "state" / "download.json")
    calls = {"systemctl": [], "audit": [], "stopped": [], "running": None, "units": {}, "switched": []}

    def systemctl(*args, check=True, timeout=180):
        calls["systemctl"].append(args)
        if args[0] == "start":
            calls["units"][args[-1]] = "active"
        if args[0] == "stop":
            calls["units"][args[1]] = "inactive"

    def stop_all(by="cli"):
        was = [calls["running"]] if calls["running"] else []
        calls["stopped"] += was
        calls["running"] = None
        return was

    monkeypatch.setattr(LC, "systemctl", systemctl)
    monkeypatch.setattr(LC, "unit_state", lambda u: calls["units"].get(u, "inactive"))
    monkeypatch.setattr(LC, "audit", lambda *a, **k: calls["audit"].append(a[1]))
    monkeypatch.setattr(LC, "current", lambda: calls["running"])
    monkeypatch.setattr(LC, "stop_all", stop_all)
    monkeypatch.setattr(LC, "tell_gateway", lambda *a, **k: None)
    monkeypatch.setattr(LC, "journal_since", lambda unit, since: [(0.0, "== fetching DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf")])
    return calls


def settings(mode):
    c = P.current()
    c["settings"] = {"packs": mode}
    P.PRESETS_FILE.write_text(json.dumps(c))


def test_the_modes_and_what_each_downloads(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="balanced", monkeypatch=monkeypatch)
    monkeypatch.setattr(P, "disk_free_gb", lambda: 2000)
    c = P.current()
    assert P.packs_mode(c) == "lazy"                                  # the default
    assert P.wanted_packs(c) == ["iq3_xxs"] and P.packs_in_order(c) == (["iq3_xxs"], [])
    settings("boot")                                                  # the old name of one
    assert P.packs_mode(P.current()) == "one" and SP.settings(P.current())["packs"] == "one"
    settings("all")
    assert P.packs_in_order(P.current()) == (["iq3_xxs"], ["q2_0", "qwen4-iq4"])
    # all, on a disk that holds only some of them: the ones that do not fit are left out, in the profile's order
    monkeypatch.setattr(P, "disk_free_gb", lambda: P.DISK_SPARE_GB + P.SHARED_GB + P.PACK_GB["q2_0"] + 5)
    assert P.packs_in_order(P.current()) == (["iq3_xxs"], ["q2_0"])


def test_lazy_refuses_a_download_that_does_not_fit_and_names_what_could_go(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    for p in ("q2_0", "iq3_xxs"):
        make_pack(home, p)
    (home / "models" / "ngram").mkdir()
    c = P.current()
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    plan = P.download_plan(c, "qwen4", running="speed")
    assert plan["fits"] and plan["need_gb"] == P.PACK_GB["qwen4-iq4"] and not plan["delete_first"]
    monkeypatch.setattr(P, "disk_free_gb", lambda: 20)
    plan = P.download_plan(c, "qwen4", running="speed")
    assert not plan["fits"] and [r["pack"] for r in plan["removable"]] == ["iq3_xxs"]    # not the running or boot one
    assert "remove a model that is kept (iq3_xxs" in plan["message"] and "balanced" in plan["message"]


def test_one_deletes_the_others_and_the_running_one_only_without_room(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    c = P.current()
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    plan = P.download_plan(c, "balanced", running="speed")
    assert plan["fits"] and plan["delete_first"] == []               # beside it; the running one goes after the switch
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    plan = P.download_plan(c, "balanced", running="speed")
    assert plan["fits"] and plan["delete_first"] == ["q2_0"] and "answers nothing until the download ends" in plan["message"]
    assert "only the one that runs" in P.not_downloaded(c, "balanced")


def test_a_switch_to_a_missing_model_downloads_it_then_switches(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    ctl["running"] = "speed"
    events = []
    with pytest.raises(LC.SwitchDeferred) as e:
        LC.switch("qwen4", by="paul", on=events.append)
    assert "downloading qwen4's model (about 33 GB)" in str(e.value) and "switches to it when it is ready" in str(e.value)
    assert events[0]["type"] == "download" and events[0]["pack"] == "qwen4-iq4"
    assert ("start", "--no-block", "outcrop-download@qwen4.service") in ctl["systemctl"]
    st = LC.download_status()
    assert st["state"] == "running" and st["switch_after"] and st["step"] == "fetching DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf"
    assert ctl["stopped"] == []                                       # the running model kept answering
    # asked again while it downloads: the same download, nothing started twice
    n = len(ctl["systemctl"])
    assert "downloading already" in LC.request_download("qwen4")["message"] and len(ctl["systemctl"]) == n
    # an app's switch never starts a download
    with pytest.raises(LC.SwitchError) as e2:
        LC.switch("balanced", never_cancel=True, on=lambda ev: None)
    assert not isinstance(e2.value, LC.SwitchDeferred)
    # the download's end makes the switch, as the one who asked
    monkeypatch.setattr(LC, "switch", lambda name, **kw: ctl["switched"].append((name, kw.get("by"))) or {"ok": True})
    assert LC.download_done("qwen4") == {"ok": True} and ctl["switched"] == [("qwen4", "paul")]
    assert LC.download_status() is None


def test_a_switch_elsewhere_meanwhile_takes_the_download_s_switch_back(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("qwen4", by="paul")
    LC._supersede_download("speed")                                   # (what a switch to speed does first)
    assert LC.download_status()["switch_after"] is False
    monkeypatch.setattr(LC, "switch", lambda name, **kw: ctl["switched"].append(name))
    assert LC.download_done("qwen4") is None and ctl["switched"] == []
    # and a cancel stops the unit and forgets it
    LC.request_download("qwen4", by="paul")
    assert LC.cancel_download()["preset"] == "qwen4" and LC.download_status() is None
    assert ("stop", "outcrop-download@qwen4.service") in [c[:2] for c in ctl["systemctl"]]


def test_one_without_room_stops_the_running_model_and_deletes_it_first(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    ctl["running"] = "speed"
    info = LC.request_download("balanced", by="paul")
    assert ctl["stopped"] == ["speed"] and not P.pack_ready("q2_0") and (home / "models" / "ngram").is_dir()
    assert "speed was stopped and its model deleted to make room" in info["message"]


def test_lazy_refuses_without_room_and_removes_only_what_may_go(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    for p in ("q2_0", "iq3_xxs"):
        make_pack(home, p)
    monkeypatch.setattr(P, "disk_free_gb", lambda: 20)
    ctl["running"] = "speed"
    with pytest.raises(LC.DownloadRefused) as e:
        LC.request_download("qwen4")
    assert [r["pack"] for r in e.value.plan["removable"]] == ["iq3_xxs"] and not ctl["systemctl"]
    with pytest.raises(LC.SwitchError):
        LC.remove_model("q2_0")                                       # the running and boot preset's
    LC.remove_model("iq3_xxs")
    assert not P.pack_ready("iq3_xxs") and P.pack_ready("q2_0")


def test_a_download_a_restart_stopped_resumes_at_boot(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("qwen4", by="paul")
    ctl["units"]["outcrop-download@qwen4.service"] = "inactive"     # (the restart)
    assert LC.download_status()["state"] == "stopped"
    assert LC.resume_download()["preset"] == "qwen4"
    assert LC.download_status()["state"] == "running" and LC.download_status()["switch_after"]
    assert LC.resume_download() is None                               # running already: nothing twice


def test_what_is_on_the_disk_counts_toward_a_model_pack_s_download(home, monkeypatch):  # noqa: F811
    """A model pack's own files (Qwen4's, DeepSeek's) count as downloaded: a pack whose files are there needs no more
    room (the Ascent: DeepSeek's 241 GB were there and the plan said 242 GB to fetch)."""
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    d = home / "models" / "qwen4"
    d.mkdir(parents=True)
    with open(d / P.DENSE_PACKS["qwen4-iq4"]["files"][0], "wb") as f:
        f.truncate(20 * 2**30)                                        # sparse: 20 GiB that take no room
    assert P.pack_need_gb(P.current(), "qwen4-iq4") == P.PACK_GB["qwen4-iq4"] - 20
