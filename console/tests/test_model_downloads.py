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
    monkeypatch.setattr(LC, "DEFAULT_FILE", home / "state" / "default_preset")
    eng = home / "engines"                                            # llama.cpp's server is installed
    eng.mkdir()
    (eng / "llama-server").write_text("")
    monkeypatch.setattr(SP, "ENGINE_DIR", eng)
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
    (home / "models" / "ngram" / "ngram.gguf.ok").write_text("ok")   # Flash-Next's shared files, checked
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
    (home / "models" / "ngram" / "ngram.gguf.ok").write_text("ok")   # Flash-Next's shared files, checked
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
    (home / "models" / "ngram" / "ngram.gguf.ok").write_text("ok")   # Flash-Next's shared files, checked
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    ctl["running"] = "speed"
    events = []
    with pytest.raises(LC.SwitchDeferred) as e:
        LC.switch("qwen4", by="paul", on=events.append, allow_download=True)
    assert "downloading qwen4's model (about 33 GB)" in str(e.value) and "switches to it when it is ready" in str(e.value)
    assert events[0]["type"] == "download" and events[0]["pack"] == "qwen4-iq4"
    assert ("start", "--no-block", "outcrop-download@qwen4.service") in ctl["systemctl"]
    st = LC.download_status()
    assert st["state"] == "running" and st["switch_after"] and st["step"] == "fetching DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf"
    assert ctl["stopped"] == []                                       # the running model kept answering
    # asked again while it downloads: the same download, nothing started twice
    n = len(ctl["systemctl"])
    assert "downloading already" in LC.request_download("qwen4")["message"] and len(ctl["systemctl"]) == n
    # an app's switch never starts a download, nor a schedule's or Telegram's (no allow_download)
    for kw in ({"never_cancel": True}, {"by": "schedule"}, {"never_cancel": True, "allow_download": True}):
        with pytest.raises(LC.SwitchError) as e2:
            LC.switch("balanced", on=lambda ev: None, **kw)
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
    (home / "models" / "ngram" / "ngram.gguf.ok").write_text("ok")   # Flash-Next's shared files, checked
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


def test_one_that_deleted_the_boot_model_makes_the_download_the_boot_preset(home, monkeypatch, ctl):  # noqa: F811
    """A start before the download ends resumes it (instead of fetching the deleted model), and keeps its files."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "ngram.gguf.ok").write_text("ok")   # Flash-Next's shared files, checked
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    monkeypatch.setattr(LC, "default_preset", lambda: (home / "state" / "default_preset").read_text().strip())
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: (home / "state" / "default_preset")
                        .write_text(name + "\n"))
    ctl["running"] = "speed"
    LC.request_download("balanced", by="paul")
    assert P.boot_preset(P.current()) == "balanced" and P.boot_pack(P.current()) == "iq3_xxs"
    make_pack(home, "iq3_xxs")                                        # (part of it, as far as remove_unwanted cares)
    assert "iq3_xxs" not in P.remove_unwanted(P.current())


def test_resume_makes_a_switch_a_finished_download_never_made(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")
    make_pack(home, "iq3_xxs")                                        # downloaded; download-done never ran (a crash)
    ctl["units"]["outcrop-download@balanced.service"] = "inactive"
    assert LC.resume_download()["preset"] == "balanced"               # the unit again: it finds the files, and switches
    # once its preset runs, the download is over: nothing to show, nothing to resume
    ctl["units"]["outcrop-download@balanced.service"] = "inactive"
    ctl["running"] = "balanced"
    assert LC.download_status() is None and LC.resume_download() is None


def test_a_finished_download_waits_for_another_switch_to_end(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")
    tries = []

    def busy_then_ok(name, **kw):
        tries.append(name)
        if len(tries) < 3:
            raise LC.SwitchBusy("another preset switch is running")
        return {"ok": True}
    monkeypatch.setattr(LC, "switch", busy_then_ok)
    monkeypatch.setattr(LC.time, "sleep", lambda s: None)
    assert LC.download_done("balanced") == {"ok": True} and tries == ["balanced"] * 3


def test_a_machine_with_no_model_left_still_knows_what_is_missing(home, monkeypatch):  # noqa: F811
    """One model kept and deleted for a download: no pack is ready, yet a switch must still see the model missing
    (only a home without a models folder, the tests and the dev stack, has nothing to say)."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    assert P.not_downloaded(P.current(), "speed") is None              # no models folder at all
    (home / "models" / "ngram").mkdir(parents=True)
    assert "only the one that runs" in P.not_downloaded(P.current(), "speed")


def test_shared_files_count_only_when_checked(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    (home / "models" / "ngram").mkdir(parents=True)                    # (download-models.sh makes it every run)
    assert P.pack_need_gb(P.current(), "q2_0") == P.PACK_GB["q2_0"] + P.SHARED_GB
    (home / "models" / "ngram" / "x.gguf.ok").write_text("ok")
    assert P.pack_need_gb(P.current(), "q2_0") == P.PACK_GB["q2_0"]


def test_partial_downloads_can_be_removed_but_not_the_one_downloading(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    d = home / "models" / "qwen4"
    d.mkdir(parents=True)
    with open(d / P.DENSE_PACKS["qwen4-iq4"]["files"][0], "wb") as f:
        f.truncate(5 * 2**30)                                         # a stopped download's file, allocated
    rm = {r["pack"]: r for r in P.removable_packs(P.current(), running="speed")}
    assert rm["qwen4-iq4"]["partial"] and rm["qwen4-iq4"]["gb"] == 5
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("qwen4", by="paul")                           # downloading now: not removable, not fetched twice
    assert "qwen4-iq4" not in {r["pack"] for r in P.removable_packs(P.current(), running="speed")}
    settings("all")
    assert "qwen4-iq4" not in P.packs_in_order(P.current())[1]
    LC.cancel_download()
    import fcntl
    LC.STATE.mkdir(parents=True, exist_ok=True)
    with open(LC.SWITCH_LOCK, "a+") as lk:      # a switch holds the lock (flock is per open file: the next open waits)
        fcntl.flock(lk, fcntl.LOCK_EX)
        with pytest.raises(LC.SwitchError, match="a switch is under way"):
            LC.remove_model("qwen4-iq4")


def test_schedules_and_telegram_are_refused_not_failed(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    with pytest.raises(LC.SwitchRefused) as e:
        LC.switch("balanced", by="schedule", on=lambda ev: None)
    assert e.value.reason == "not_downloaded" and not ctl["systemctl"]


def test_a_failed_switch_after_a_download_is_shown(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")

    def fails(name, **kw):
        raise LC.SwitchError("balanced stopped while starting (failed)\nLast lines: ...")
    monkeypatch.setattr(LC, "switch", fails)
    with pytest.raises(LC.SwitchError):
        LC.download_done("balanced")
    st = LC.download_status()
    assert st["state"] == "failed" and "the switch to balanced failed: balanced stopped while starting" in st["error"]


def test_progress_counts_checked_files_and_aria2_s_own_count(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    d = home / "models" / "qwen4"
    d.mkdir(parents=True)
    f1, f2 = (d / P.DENSE_PACKS["qwen4-iq4"]["files"][i] for i in (0, 1))
    for f, gib in ((f1, 3), (f2, 11)):
        with open(f, "wb") as fh:
            fh.truncate(gib * 2**30)                                  # both allocated at their full size
    (d / (f1.name + ".ok")).write_text("ok")                          # only the first checked
    lines = [(0.0, " *** Download Progress Summary ***"), (0.0, "[#2089b0 4.5GiB/11.0GiB(40%) CN:16 DL:110MiB]")]
    assert LC._download_progress_gb("qwen4-iq4", lines) == 7          # 3 checked + 4.5 of the one being fetched


def test_the_download_s_own_switch_cannot_be_cancelled_and_a_retry_clears_its_old_error(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")
    LC._write_download({**LC._read_download(), "switch_error": "it did not start"})     # an earlier attempt
    seen = []

    def watch(name, **kw):
        seen.append(LC.download_status()["state"])
        with pytest.raises(LC.SwitchError, match="switch to it is under way"):
            LC.cancel_download()
        return {"ok": True}
    monkeypatch.setattr(LC, "switch", watch)
    assert LC.download_done("balanced") == {"ok": True} and seen == ["switching"]


def test_progress_does_not_count_a_checked_file_twice(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    d = home / "models" / "qwen4"
    d.mkdir(parents=True)
    f1 = d / P.DENSE_PACKS["qwen4-iq4"]["files"][0]
    with open(f1, "wb") as fh:
        fh.truncate(3 * 2**30)
    (d / (f1.name + ".ok")).write_text("ok")
    lines = [(0.0, f"== fetching {f1.name}"), (0.0, "[#1 2.9GiB/3.0GiB(96%) CN:16]"), (0.0, f"== checking {f1.name}"),
             (0.0, f"OK {f1.name}")]
    assert LC._download_progress_gb("qwen4-iq4", lines) == 3


def test_one_with_room_and_nothing_running_keeps_the_boot_model_until_the_switch(home, monkeypatch):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    plan = P.download_plan(P.current(), "balanced", running=None)
    assert plan["fits"] and plan["delete_first"] == []


def test_stopping_a_download_that_deleted_the_running_model_is_refused(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: None)
    ctl["running"] = "speed"
    LC.request_download("balanced", by="paul")
    with pytest.raises(LC.SwitchError, match="would leave no model"):
        LC.cancel_download()
    assert LC.cancel_download(force=True)["preset"] == "balanced"


def test_dismissing_a_failed_download_needs_no_stop_anyway(home, monkeypatch, ctl):  # noqa: F811
    """The download stopped by itself (a network error): Dismiss stops nothing, so it is not refused."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: None)
    ctl["running"] = "speed"
    LC.request_download("balanced", by="paul")
    ctl["units"][LC.DL_UNIT.format("balanced")] = "failed"
    import fcntl
    with open(LC.SWITCH_LOCK, "a") as fh:          # a switch holds the lock (it may be starting this download)
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(LC.SwitchError, match="switch is under way"):
            LC.cancel_download()
    assert LC.cancel_download()["preset"] == "balanced" and LC.download_status() is None


def test_a_switch_that_goes_ahead_while_the_download_ends_is_not_overridden(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")
    monkeypatch.setattr(LC, "audit", lambda *a, **k: LC._supersede_download("speed"))   # (another switch, right then)
    monkeypatch.setattr(LC, "switch", lambda name, **kw: ctl["switched"].append(name))
    assert LC.download_done("balanced") is None and ctl["switched"] == []


def test_a_download_whose_engine_is_missing_is_refused_before_anything(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (SP.ENGINE_DIR / "llama-server").unlink()
    monkeypatch.setattr(P, "disk_free_gb", lambda: 10)
    ctl["running"] = "speed"
    with pytest.raises(LC.SwitchError, match="llama-server, which is not installed"):
        LC.request_download("qwen4")
    assert ctl["stopped"] == [] and P.pack_ready("q2_0")


def test_setup_plans_the_boot_model_only_unless_all(home, monkeypatch):  # noqa: F811
    plan = P.setup_plan("m6000-32g")                                  # no presets.json yet: lazy, the profile's boot
    assert plan["packs"] == ["q2_0"] and plan["download_gb"] == P.PACK_GB_NO_Q8["q2_0"] + P.SHARED_GB
    install(home, "m6000-32g", 31, boot="balanced", settings={"packs": "all"}, monkeypatch=monkeypatch)
    assert P.setup_plan("m6000-32g")["packs"] == ["q2_0", "iq3_xxs", "qwen4-iq4"]


def test_setup_plans_the_profile_s_default_not_its_first_preset(home):  # noqa: F811
    """m6000-128g lists speed first and boots quality: setup.sh must size and announce quality's model."""
    assert P.setup_plan("m6000-128g")["packs"] == ["iq3_s"]


def test_a_delete_that_fails_puts_back_what_ran(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    defaults = []
    monkeypatch.setattr(LC, "default_preset", lambda: defaults[-1] if defaults else "speed")
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: defaults.append(name))

    def read_only(pack):
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(P, "remove_pack", read_only)
    ctl["running"] = "speed"
    with pytest.raises(LC.SwitchError, match="could not be deleted"):
        LC.request_download("balanced", by="paul")
    assert defaults[-1] == "speed" and ("start", "--no-block", "outcrop-engine@speed.service") in ctl["systemctl"]
    assert LC.download_status() is None


def test_stopping_a_download_with_no_model_left_is_refused_even_with_nothing_running(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: None)
    LC.request_download("balanced", by="paul")                        # nothing ran: speed's model deleted all the same
    assert LC.download_status()["deleted"] == ["q2_0"]
    with pytest.raises(LC.SwitchError, match="would leave no model"):
        LC.cancel_download()


def test_a_failed_switch_is_written_onto_the_record_as_it_is(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("balanced", by="paul")

    def fails_after_a_switch_elsewhere(name, **kw):
        LC._supersede_download("speed")                               # the console's switch went ahead meanwhile
        raise LC.SwitchError("balanced stopped while starting")
    monkeypatch.setattr(LC, "switch", fails_after_a_switch_elsewhere)
    with pytest.raises(LC.SwitchError):
        LC.download_done("balanced")
    d = LC._read_download()
    assert d["switch_after"] is False and d["superseded_by"] == "speed"


def test_a_retry_or_another_download_keeps_the_no_model_guard(home, monkeypatch, ctl):  # noqa: F811
    """One without room: speed's model was deleted for balanced's; a retry of balanced, or a switch to another missing
    model meanwhile, has nothing left to delete, yet stopping it still leaves no model (and the record says what went)."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 60)
    monkeypatch.setattr(LC, "set_default", lambda name, by="cli", source="", check=True: None)
    ctl["running"] = "speed"
    LC.request_download("balanced", by="paul")
    ctl["units"]["outcrop-download@balanced.service"] = "failed"     # it failed; the person switches to it again
    monkeypatch.setattr(P, "disk_free_gb", lambda: 200)               # (speed's model is gone: room for one now)
    LC.request_download("balanced", by="paul")
    assert LC.download_status()["deleted"] == ["q2_0"]
    with pytest.raises(LC.SwitchError, match="speed was deleted|q2_0 was deleted"):
        LC.cancel_download()
    LC.request_download("qwen4", by="paul")                           # another model instead
    with pytest.raises(LC.SwitchError, match="would leave no model"):
        LC.cancel_download()


def test_stopping_the_only_download_on_an_empty_disk_needs_force(home, monkeypatch, ctl):  # noqa: F811
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    LC.request_download("speed", by="paul")
    with pytest.raises(LC.SwitchError, match="no other model is on the disk"):
        LC.cancel_download()
    assert LC.cancel_download(force=True)["preset"] == "speed"


def test_a_cancel_marks_the_record_so_the_download_s_switch_does_not_begin(home, monkeypatch, ctl):  # noqa: F811
    """The cancel and the download's last step race: once cancel has marked the record, download-done switches
    nothing, whatever order the unit stop and the record's removal come in."""
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    monkeypatch.setattr(P, "disk_free_gb", lambda: 500)
    ctl["running"] = "speed"
    LC.request_download("balanced", by="paul")
    switched = []
    monkeypatch.setattr(LC, "switch", lambda name, **k: switched.append(name) or {"ok": True})
    LC._update_download(lambda x: {**x, "switch_after": False, "cancelled": True})    # cancel's first step, then:
    assert LC.download_done("balanced") is None and switched == []


def test_one_counts_another_download_s_unfinished_files_as_room(home, monkeypatch):  # noqa: F811
    """aria2 allocates a file whole at its start: a download stopped part way may hold most of a disk sized for one
    model.  With one model kept, those files go before the next download, and their size counts as room."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    q = home / "models" / "qwen4"                                     # qwen4's download, stopped part way
    q.mkdir(parents=True)
    f = P.DENSE_PACKS["qwen4-iq4"]["files"][0]
    with open(q / f, "wb") as fh:
        fh.truncate(30 * 2**30)                                       # (sparse: 30 GiB allocated, as aria2 does)
    (home / "models" / "ngram").mkdir()
    (home / "models" / "ngram" / "n.gguf.ok").write_text("ok")
    monkeypatch.setattr(P, "disk_free_gb", lambda: P.DISK_SPARE_GB + 10)
    plan = P.download_plan(P.current(), "balanced", running="speed")
    assert "qwen4-iq4" in plan["delete_first"] and "q2_0" in plan["delete_first"] and plan["fits"]


def test_a_pack_deleted_part_way_is_never_ready(home, monkeypatch):  # noqa: F811
    """remove_pack deletes what makes a pack ready first: a delete that stops part way leaves a pack that is not ready
    (so it is never started half deleted)."""
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    make_pack(home, "q2_0")
    import shutil
    real = shutil.rmtree
    calls = []

    def fail_on_the_model(p, *a, **k):
        calls.append(p)
        if p.name == "Q2_0":
            raise OSError(13, "Permission denied")
        return real(p, *a, **k)
    monkeypatch.setattr(shutil, "rmtree", fail_on_the_model)
    with pytest.raises(OSError):
        P.remove_pack("q2_0")
    assert calls[0] == home / "data" / "packs" / "q2_0" and not P.pack_ready("q2_0")


def test_a_profile_name_or_pack_from_presets_json_never_reaches_outside_the_model_folders(home, monkeypatch):  # noqa: F811
    """presets.json may be edited by hand: its profile name is only ever a profile's plain name, its packs only ones
    Outcrop knows, and a pack's delete never leaves the models and packs folders."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "one"}, monkeypatch=monkeypatch)
    victim = home / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("x")
    c = P.current()
    for bad in (str(home / "presets"), "../../x", "m6000-32g/../m6000-32g"):
        c["profile"]["name"] = bad
        with pytest.raises(KeyError):
            P.raw(bad)
        assert P.profile_packs(c) and all(p in P.PACK_GB for p in P.profile_packs(c))
    c["profile"]["name"] = "m6000-32g"
    c["presets"]["evil"] = {**c["presets"]["speed"], "pack": str(victim)}
    P.PRESETS_FILE.write_text(json.dumps(c))
    assert str(victim) not in P.profile_packs(P.current())
    P.remove_unwanted(P.current(), running="speed")
    assert (victim / "keep.txt").is_file()
    with pytest.raises(ValueError):
        P.remove_pack(str(victim))
    (home / "models").mkdir(exist_ok=True)
    (home / "models" / "Q2_0").symlink_to(victim)                     # a link where a model folder goes: the link goes
    P.remove_pack("q2_0")
    assert (victim / "keep.txt").is_file() and not (home / "models" / "Q2_0").exists()


def test_every_model_downloads_only_the_presets_this_machine_has(home, monkeypatch):  # noqa: F811
    """all: a preset the profile gained in an update (qwen4 here) downloads once Update hardware settings added it."""
    install(home, "m6000-32g", 31, boot="speed", settings={"packs": "all"}, monkeypatch=monkeypatch)
    c = P.current()
    del c["presets"]["qwen4"]
    assert "qwen4-iq4" not in P.wanted_packs(c) and P.wanted_packs(c) == ["q2_0", "iq3_xxs"]


def test_progress_counts_a_file_being_checked(home, monkeypatch):  # noqa: F811
    """A file fetched and being checked (its SHA-256 takes a minute) counts whole, not as nothing."""
    install(home, "m6000-32g", 31, boot="speed", monkeypatch=monkeypatch)
    d = home / "models" / "IQ3_XXS"
    d.mkdir(parents=True)
    f = d / "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
    with open(f, "wb") as fh:
        fh.truncate(3 * 2**30)
    lines = [(0.0, f"== fetching {f.name}"), (1.0, "[#ab 3.0GiB/3.0GiB(100%) CN:1 DL:0B]"), (2.0, f"== checking {f.name}")]
    assert LC._download_progress_gb("iq3_xxs", lines) == 3
