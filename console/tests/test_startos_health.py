"""docker/health.py: StartOS's health checks for the models and the engine, read from the supervisor."""
import importlib.util
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
import supervisor as S  # noqa: E402

spec = importlib.util.spec_from_file_location("health", ROOT / "docker" / "health.py")
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)
PY = sys.executable


def until(cond, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_models_and_engine_checks(tmp_path, monkeypatch):
    go = tmp_path / "go"
    script = ("import pathlib, time, sys\n"
              "print('== fetching Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf', flush=True)\n"
              f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.05)\n"
              "print('PREP_DONE q2_0', flush=True)\n"
              "print('== models ready', flush=True)\n")
    sup = S.Supervisor({"outcrop-models.service": S.Spec([PY, "-c", script], type="oneshot", remain_after_exit=True),
                        "outcrop-engine@.service": S.Spec([PY, "-c", "import time; time.sleep(60)"])},
                       tmp_path / "home" / "logs" / "units")
    srv = sup.serve(tmp_path / "run" / "supervisor.sock")
    monkeypatch.setenv("OUTCROP_PLATFORM", "startos")
    monkeypatch.setenv("OUTCROP_SUPERVISOR_SOCK", str(tmp_path / "run" / "supervisor.sock"))
    monkeypatch.setenv("OUTCROP_HOME", str(tmp_path / "home"))
    try:
        assert health.models() == {"result": "loading", "message": "Waiting to download the models"}
        assert health.engine()["message"] == "Waiting for the models"
        sup.start("outcrop-models.service", block=False)
        r = until(lambda: (lambda a: a if "fetching" in a["message"] else None)(health.models()))
        assert r["result"] == "loading" and r["message"].endswith("fetching Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf")
        go.write_text("")
        assert until(lambda: health.models()["result"] == "success")
        assert health.engine() == {"result": "failure", "message": "No preset is running (choose one in the console)"}
    finally:
        srv.shutdown()
        sup.shutdown()


def test_models_check_follows_the_other_presets_download(tmp_path, monkeypatch):
    """The boot preset's pack first, then the others in the background (outcrop-models-more): the check stays a
    success and names the file; a stopped background download says so, still a success (the server answers)."""
    go = tmp_path / "go"
    more = ("import pathlib, time, sys\n"
            "print('== fetching DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf', flush=True)\n"
            f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.05)\n"
            "print('FAILED DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf', flush=True)\n"
            "sys.exit(1)\n")
    sup = S.Supervisor({"outcrop-models.service": S.Spec([PY, "-c", "print('== models ready')"], type="oneshot",
                                                         remain_after_exit=True),
                        "outcrop-models-more.service": S.Spec([PY, "-c", more], type="oneshot", remain_after_exit=True)},
                       tmp_path / "home" / "logs" / "units")
    srv = sup.serve(tmp_path / "run" / "supervisor.sock")
    monkeypatch.setenv("OUTCROP_PLATFORM", "startos")
    monkeypatch.setenv("OUTCROP_SUPERVISOR_SOCK", str(tmp_path / "run" / "supervisor.sock"))
    monkeypatch.setenv("OUTCROP_HOME", str(tmp_path / "home"))
    try:
        sup.start("outcrop-models.service", block=True)
        assert health.models() == {"result": "success", "message": "The models are downloaded and prepared"}
        sup.start("outcrop-models-more.service", block=False)
        r = until(lambda: (lambda a: a if "fetching" in a["message"] else None)(health.models()))
        assert r == {"result": "success", "message": "The boot preset's models are ready; the other presets' are "
                                                     "downloading: fetching DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf"}
        go.write_text("")
        r = until(lambda: (lambda a: a if "stopped" in a["message"] else None)(health.models()))
        assert r["result"] == "success" and "FAILED DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf" in r["message"]
    finally:
        srv.shutdown()
        sup.shutdown()


def test_engine_check_hides_a_crash_only_behind_a_download_that_stopped_it(monkeypatch):
    """Nothing runs during a download: loading only when that download stopped the preset (or its switch runs); in lazy
    or all the preset that ran should still answer, so its failed engine is a failure."""
    monkeypatch.setattr(health.LC, "running", lambda: [])
    monkeypatch.setattr(health.units, "show", lambda units, props: {u: {"ActiveState": "active"} for u in units})
    monkeypatch.setattr(health.units, "list_engine", lambda: [("outcrop-engine@quality.service", "failed", "")])
    rec = {"preset": "deepseek", "state": "running", "stopped": []}
    monkeypatch.setattr(health.LC, "download_status", lambda: rec)
    assert health.engine() == {"result": "failure", "message": "quality failed to start (the console's Logs page says why)"}
    rec["stopped"] = ["quality"]
    assert health.engine()["result"] == "loading"
    rec.update(stopped=[], state="switching")
    assert health.engine()["result"] == "loading"
