"""Where lib/strata_presets.py looks for the engine: the Ubuntu paths by default, the StartOS image's when its environment says."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
import strata_presets as SP
print(json.dumps({"strata": str(SP.STRATA), "engines": str(SP.ENGINE_DIR), "cuda": SP.CUDA_LIB}))
"""
KEYS = ("OUTCROP_STRATA", "OUTCROP_ENGINE_DIR", "OUTCROP_CUDA_LIB")


def paths(tmp_path, **env) -> dict:
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path), **env)
    r = subprocess.run([sys.executable, "-c", PROBE, str(ROOT / "lib")], env=e, capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def test_ubuntu_defaults(tmp_path):
    assert paths(tmp_path) == {"strata": str(tmp_path / "src" / "Strata"), "engines": str(tmp_path / "bin"),
                               "cuda": "/usr/local/cuda-12.9/lib64"}


def test_image_overrides(tmp_path):
    got = paths(tmp_path, OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR="/opt/outcrop-engine/bin",
                OUTCROP_CUDA_LIB="/usr/local/cuda-12.9/targets/x86_64-linux/lib")
    assert got == {"strata": "/opt/strata", "engines": "/opt/outcrop-engine/bin",
                   "cuda": "/usr/local/cuda-12.9/targets/x86_64-linux/lib"}


def test_render_uses_them(tmp_path):
    """A rendered preset runs the engine, the picture encoder and Strata's server from the overridden places."""
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "strata-0211").write_text("")
    (eng / "strata-vision").write_text("")
    vision = tmp_path / "home" / "models" / "vision"
    vision.mkdir(parents=True)
    (vision / "mmproj-Qwen3.8-Flash-Next-BF16.gguf").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("m6000-64g")
cfg.pop("profile", None)
path, notes = SP.render("quality", cfg)
print(open(path).read())
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    run = json.loads(r.stdout)
    assert run["exe"] == str(eng / "strata-0211")
    assert run["cwd"] == "/opt/strata"
    assert run["lib_dirs"] == ["/opt/cuda/lib"]
    assert run["vision"]["exe"] == str(eng / "strata-vision")
    assert run["vision"]["gpu"] is False and "elastic" not in run["vision"]     # the CPU encoder: Strata's own default


def test_render_gb10_keeps_its_gpu_encoder_loaded(tmp_path):
    """The GB10's encoder runs on the GPU and is loaded with the engine (started on demand, it found no memory CUDA counts free)."""
    eng = tmp_path / "engines"
    eng.mkdir()
    for exe in ("strata", "strata-0211", "strata-vision"):
        (eng / exe).write_text("")
    vision = tmp_path / "home" / "models" / "vision"
    vision.mkdir(parents=True)
    (vision / "mmproj-Qwen3.8-Flash-Next-BF16.gguf").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("gb10-128g")
cfg.pop("profile", None)
path, notes = SP.render("quality", cfg)
print(open(path).read())
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    run = json.loads(r.stdout)
    assert run["vision"]["gpu"] is True
    assert run["vision"]["elastic"] is False


def test_a_preset_on_two_gpus(tmp_path):
    """A preset's "gpu" goes to Strata's config (two cards: its layer split) and replaces the profile's one-card pin;
    anything but a short list of card numbers is refused."""
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "strata-0211").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("m6000-64g")
cfg.pop("profile", None)
cfg.setdefault("common", {{}}).setdefault("env", {{}})["CUDA_VISIBLE_DEVICES"] = "GPU-1234"   # as profiles.render pins it
cfg["presets"]["two"] = dict(cfg["presets"]["quality"], gpu=[0, 1])
out = {{"two": json.load(open(SP.render("two", cfg)[0])), "one": json.load(open(SP.render("quality", cfg)[0]))}}
bad = []
for g in ("0,1", [0, 0], [0, 9], [True], [], [0, 1, 2, 3, 4]):
    cfg["presets"]["bad"] = dict(cfg["presets"]["quality"], gpu=g)
    bad.append(bool(SP.unsafe(cfg, "bad")))
out["bad"] = bad
print(json.dumps(out))
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["two"]["gpu"] == [0, 1] and "CUDA_VISIBLE_DEVICES" not in out["two"].get("env", {})
    assert "gpu" not in out["one"] and out["one"]["env"]["CUDA_VISIBLE_DEVICES"] == "GPU-1234"
    assert all(out["bad"])


def test_the_qwen4_preset_renders_for_llama_server(tmp_path):
    """The M6000 profiles' qwen4 preset: the same llama-server, on one card with 131,072 tokens, or on two by layer with
    its 262,144; MTP drafts of 2 from the model's own head (no draft file), the picture encoder on the CPU, Qwen4's
    sampling; the dense model's setting for four conversations at once leaves it as it is."""
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "llama-server").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
out = {{}}
for prof in ("m6000-32g", "m6000x2-64g"):
    cfg = profiles.compose(prof)
    cfg.pop("profile", None)
    if prof.startswith("m6000x2"):
        cfg.setdefault("common", {{}})["gpu"] = [0, 1]
    out[prof] = json.load(open(SP.render("qwen4", cfg)[0]))
    cfg["settings"] = {{"dense_slots": "4", "context": "262144"}}
    out[prof + "-set"] = json.load(open(SP.render("qwen4", cfg)[0]))
print(json.dumps(out))
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    for prof in ("m6000-32g", "m6000x2-64g"):
        one = out[prof]
        a = " ".join(one["args"])
        assert one["kind"] == "llama" and one["exe"].endswith("llama-server")
        assert one["model_file"].endswith("models/qwen4/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf")
        assert "--spec-type draft-mtp --spec-draft-n-max 2" in a and "-md" not in one["args"] and "-ngld" not in a
        assert one["draft_file"] is None and one["drafts"] == 2
        if prof == "m6000-32g":
            assert "-sm none -mg 0" in a and one["env"]["CUDA_VISIBLE_DEVICES"] == "0" and "-np 1 -c 131072" in a
        else:                                   # both cards, each its half of the layers, and the model's 262K
            assert "-sm layer" in a and "-sm tensor" not in a and one["env"]["CUDA_VISIBLE_DEVICES"] == "0,1"
            assert "-np 1 -c 262144" in a
        assert "--no-mmproj-offload" in a and "mmproj-Qwen4-35B-A3B-F16.gguf" in a
        assert "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0" in a and "--chat-template-kwargs" not in a
        assert one["model_name"] == "qwen4-35b-a3b" and "--alias qwen4-35b-a3b" in a
        assert one["aliases"][0] == "qwen4-35b-a3b:qwen4" and one["cache_ram_mib"] == 8192
        # four at once is the dense model's (measured there only); the context setting applies, never past what the
        # card holds (one card: 131,072, its max_context; 262,144 does not start)
        st = out[prof + "-set"]
        want = "-np 1 -c 131072" if prof == "m6000-32g" else "-np 1 -c 262144"
        assert st["slots"] == 1 and st["drafts"] == 2 and want in " ".join(st["args"])


def test_a_one_card_preset_runs_on_the_card_the_profile_pinned(tmp_path):
    """A one-card profile on a machine with another card (a display card at index 0, an M40 beside it) pins its card
    by UUID: Qwen4's "gpu": [0] means that card, not nvidia-smi's first."""
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "llama-server").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("m6000-32g")
cfg.pop("profile", None)
cfg.setdefault("common", {{}}).setdefault("env", {{}})["CUDA_VISIBLE_DEVICES"] = "GPU-bbbb"
print(json.dumps(json.load(open(SP.render("qwen4", cfg)[0]))["env"]))
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["CUDA_VISIBLE_DEVICES"] == "GPU-bbbb"


def test_the_deepseek_preset_renders_for_strata_dsv41(tmp_path):
    """The GB10 profile's deepseek preset: Strata's own server with the arch deepseek41, which starts strata-dsv41 on the
    pack prep-packs.sh made; its settings as measured on the GB10 (the drafts' floor 0.65, a 16K prompt chunk, no
    DS4_ASYNC_T), pictures with the engine's tower, its own model ID; the context setting applies, exact answers not."""
    eng = tmp_path / "engines"
    eng.mkdir()
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("gb10-128g")
cfg.pop("profile", None)
out = {{}}
try:
    SP.render("deepseek", cfg)
except ValueError as e:
    out["missing"] = str(e)
open({str(eng / 'strata-dsv41')!r}, "w").close()
out["run"] = json.load(open(SP.render("deepseek", cfg)[0]))
cfg["settings"] = {{"context": "262144", "exact_answers": "on"}}
out["set"] = json.load(open(SP.render("deepseek", cfg)[0]))
out["label"] = SP.model_label(cfg["presets"]["deepseek"])
out["min"] = SP.min_start_gib(cfg["presets"]["deepseek"])
cfg["presets"]["bad"] = {{**cfg["presets"]["deepseek"], "pack": "iq3_s"}}
out["bad"] = SP.unsafe(cfg, "bad")
print(json.dumps(out))
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert "strata-dsv41" in out["missing"] and "BUILD_DSV41" in out["missing"]
    run = out["run"]
    a = " ".join(run["args"])
    assert run["exe"] == str(eng / "strata-dsv41") and run["arch"] == "deepseek41" and "kind" not in run
    pack = str(tmp_path / "home" / "data" / "packs" / "dsv41-iq2")
    assert run["args"][:2] == ["--pack", pack] and run["tokenizer"] == pack + "/tokenizer"
    assert "--max-context 131072" in a and "--vision on" in a and "--dspark auto --dspark-conf 0.65" in a
    assert "--prefill-chunk 16384" in a and "DS4_ASYNC_T" not in json.dumps(run)
    assert run["model_name"] == "deepseek-v4.1-flash" and run["aliases"] == ["deepseek-v4.1-flash:deepseek",
                                                                            "qwen3.8-flash-next:deepseek"]
    assert run["host"] == "127.0.0.1" and run["cwd"] == "/opt/strata" and run["engine_ready_s"] == 3600
    assert run["cuda"] == 13 and run["log"].endswith("logs/engine-deepseek.log")
    st = out["set"]
    # Longest conversation at 262,144: never past its measured 131,072 (max_context); exact answers is not its setting
    assert "--max-context 131072" in " ".join(st["args"]) and "STRATA_ROUTE_TAIL_SKIP" not in json.dumps(st)
    assert out["label"] == "DeepSeek" and out["min"] == 24
    assert any("not a DeepSeek model" in w for w in out["bad"])


def test_the_dense_preset_renders_for_llama_server(tmp_path):
    """The two-card profiles' dense preset: llama.cpp's server behind lib/llama_adapter.py, both cards (the tensor split,
    NCCL without peer-to-peer), MTP drafts of 3, one conversation; the setting for four at once turns drafts off."""
    eng = tmp_path / "engines"
    eng.mkdir()
    (eng / "llama-server").write_text("")
    script = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'lib')!r})
import profiles, strata_presets as SP
cfg = profiles.compose("m6000x2-64g")
cfg.pop("profile", None)
cfg.setdefault("common", {{}})["gpu"] = [0, 1]
one = json.load(open(SP.render("dense", cfg)[0]))
cfg["settings"] = {{"dense_slots": "4"}}
four = json.load(open(SP.render("dense", cfg)[0]))
bad = dict(cfg["presets"]["dense"], pack="q2_0")
cfg["presets"]["bad"] = bad
cfg["settings"] = {{}}
cfg["presets"]["dense"]["args"] = ["--cache-ram 4096"]
mine = json.load(open(SP.render("dense", cfg)[0]))
cfg["presets"]["dense"]["args"] = ["-cram=0"]
off = json.load(open(SP.render("dense", cfg)[0]))
print(json.dumps({{"one": one, "four": four, "bad": SP.unsafe(cfg, "bad"), "mine": mine, "off": off}}))
"""
    e = {k: v for k, v in os.environ.items() if k not in KEYS}
    e.update(OUTCROP_HOME=str(tmp_path / "home"), OUTCROP_STRATA="/opt/strata", OUTCROP_ENGINE_DIR=str(eng),
             OUTCROP_CUDA_LIB="/opt/cuda/lib")
    r = subprocess.run([sys.executable, "-c", script], env=e, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    one, four = out["one"], out["four"]
    a = " ".join(one["args"])
    assert one["kind"] == "llama" and one["exe"].endswith("llama-server")
    assert "-sm tensor" in a and "--spec-type draft-mtp" in a and "--spec-draft-n-max 3" in a and "-np 1 -c 262144" in a
    assert one["model_file"].endswith("models/dense/Qwen3.8-27B-Q8_0.gguf") and one["draft_file"].endswith("mtp-Qwen3.8-27B-Q8_0.gguf")
    assert "--no-mmproj-offload" in a and "mmproj-Qwen3.8-27B-Q8_0.gguf" in a          # pictures, on the CPU
    assert one["env"]["NCCL_P2P_DISABLE"] == "1" and one["env"]["CUDA_VISIBLE_DEVICES"] == "0,1"
    # the dense model's own ID, its preset alias, and the server's name with the preset (what it answered to before)
    assert one["model_name"] == "qwen3.8-27b" and "--alias qwen3.8-27b" in a
    assert one["aliases"] == ["qwen3.8-27b:dense", "qwen3.8-flash-next:dense"] and one["upstream_port"] != one["port"]
    b = " ".join(four["args"])
    assert "-np 4 -c 131072" in b and "--spec-type" not in b and four["drafts"] == 0
    assert out["bad"] and "not a dense model" in out["bad"][0]
    # llama-server's prompt cache in RAM: its default budget set, so the status knows it; a preset's own wins
    assert "--cache-ram 8192" in a and one["cache_ram_mib"] == 8192 and four["cache_ram_mib"] == 8192
    assert out["mine"]["cache_ram_mib"] == 4096 and out["off"]["cache_ram_mib"] == 0


def test_deepseek_s_context_never_passes_what_was_measured():
    """Longest conversation at 262,144: DeepSeek keeps its measured 131,072 (max_context), as Qwen4 on one card does."""
    sys.path.insert(0, str(ROOT / "lib"))
    import profiles as PF
    import strata_presets as SP
    p = PF.compose("gb10-128g")["presets"]["deepseek"]
    assert SP.with_settings(p, {"context": "262144"})["context"] == 131072
    assert SP.with_settings(p, {"context": "profile"})["context"] == 131072
