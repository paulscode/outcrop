"""lib/llama_adapter.py: a dense model's llama-server behind an adapter that looks like Strata to the gateway and the
console.  Run against a stand-in llama-server (fixtures/fake_llama.py), whose streamed tokens arrive in verify steps of
3, 1 and 4 tokens with llama.cpp's timings at the end."""
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).resolve().parent / "fixtures" / "fake_llama.py"
KEY = "sk-internal-test"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(port, method, path, body=None, key=KEY, timeout=10):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


@pytest.fixture
def adapter(tmp_path):
    port, up = free_port(), free_port()
    cfg = {"kind": "llama", "exe": sys.executable, "args": [str(FAKE)], "env": {"NCCL_P2P_DISABLE": "1"},
           # a list, as lib/strata_presets.py api_key() writes it behind the gateway
           "lib_dirs": [], "host": "127.0.0.1", "port": port, "upstream_port": up, "api_key": [KEY],
           "model_name": "qwen3.8-flash-next", "aliases": ["qwen3.8-flash-next:dense"], "preset": "dense",
           "log": str(tmp_path / "engine.log"), "model_file": "/x/Qwen3.8-27B-Q8_0.gguf", "gpu": [0, 1], "slots": 1,
           "context": 262144, "drafts": 3, "images": True, "quantization": "Q8_0", "cache_ram_mib": 8192}
    f = tmp_path / "dense.json"
    f.write_text(json.dumps(cfg))
    p = subprocess.Popen([sys.executable, str(ROOT / "lib" / "llama_adapter.py"), "--config", str(f)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            if req(port, "GET", "/health", key=None)[0] == 200:
                break
        except OSError:
            pass
        time.sleep(0.1)
    else:
        p.kill()
        raise AssertionError("the adapter never became ready: " + (p.stdout.read() if p.stdout else ""))
    yield port, p, tmp_path
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)


def test_health_and_models_as_strata_has_them(adapter):
    port, _, _ = adapter
    code, b = req(port, "GET", "/health", key=None)                    # public, as the gateway's probe expects
    assert code == 200 and json.loads(b)["loaded"] is True
    assert req(port, "GET", "/v1/models", key="wrong")[0] == 401
    data = json.loads(req(port, "GET", "/v1/models")[1])["data"]
    alias = [m for m in data if m.get("alias_of")]
    assert alias and alias[0]["id"] == "qwen3.8-flash-next:dense"       # the gateway learns the preset from it
    # what Strata's give, which the gateway's /health, `outcrop status` and the Ollama bridge report
    h = json.loads(req(port, "GET", "/health", key=None)[1])
    assert (h["model"], h["max_context"], h["images"]) == ("qwen3.8-flash-next", 262144, True)
    m = data[0]
    assert m["meta"]["n_ctx"] == 262144 and m["meta"]["quantization"] == "Q8_0"
    assert "image" in m["architecture"]["input_modalities"]
    deadline = time.time() + 5                                          # llama.cpp's own count, read once it is ready
    while time.time() < deadline and "n_params" not in m["meta"]:
        time.sleep(0.2)
        m = json.loads(req(port, "GET", "/v1/models")[1])["data"][0]
    assert m["meta"]["n_params"] == 27_300_000_000


def test_the_prompt_cache_budget_is_reported_as_strata_reports_its_conversation_cache(adapter):
    """llama-server's prompt cache in RAM (--cache-ram): its budget where Strata's conversation cache has its own, so the
    gateway's status can count the prompts it keeps; llama.cpp has no parking slots and no count of what it holds."""
    port, _, _ = adapter
    cc = json.loads(req(port, "GET", "/metrics")[1])["conversation_cache"]
    assert cc == {"enabled": True, "slots": None, "parked": None, "budget_mib": 8192, "unlimited": False}


@pytest.mark.parametrize("mib, want", [
    (0, {"enabled": False, "slots": None, "parked": None, "budget_mib": 0, "unlimited": False}),
    (-1, {"enabled": True, "slots": None, "parked": None, "budget_mib": None, "unlimited": True}),
    (None, {}),                                         # a config written before the budget was set: nothing said
])
def test_the_prompt_cache_off_unlimited_or_unknown(mib, want):
    sys.path.insert(0, str(ROOT / "lib"))
    import llama_adapter
    cfg = {} if mib is None else {"cache_ram_mib": mib}
    assert llama_adapter.State(cfg).prompt_cache() == want


def test_a_streamed_answer_passes_through_and_its_steps_are_counted(adapter):
    port, _, _ = adapter
    code, b = req(port, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "stream": True})
    assert code == 200
    lines = [ln for ln in b.decode().splitlines() if ln.startswith("data: ")]
    assert lines[-1] == "data: [DONE]" and sum('"content": "x"' in ln for ln in lines) == 8    # unchanged for the client
    m = json.loads(req(port, "GET", "/metrics")[1])
    r = m["requests"][-1]
    assert r["output_tokens"] == 8 and r["steps"] == 3 and r["decode_tok_s"] == 24.5
    assert (r["prompt_tokens"], r["reused"], r["prompt_read"], r["prompt_ms"]) == (120, 100, 20, 400.0)
    assert (r["drafts_offered"], r["drafts_accepted"]) == (9, 5)
    assert m["engine"]["shape"] == "dense" and m["engine"]["draft_max"] == 3 and m["engine"]["context_used"] == 128
    assert m["engine"]["version"] == "b9999-test" and m["totals"]["drafts_accepted"] == 5
    tel = json.loads(req(port, "GET", "/v1/telemetry")[1])
    assert [n for _, n in tel["steps"]] == [3, 1, 4]                    # the draft lane's columns
    assert tel["model"]["loaded"] is True and tel["work"]["live"]["state"] == "idle"


def test_a_plain_answer_is_recorded_too(adapter):
    port, _, _ = adapter
    code, b = req(port, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]})
    assert code == 200 and json.loads(b)["choices"][0]["message"]["content"] == "hello"
    r = json.loads(req(port, "GET", "/metrics")[1])["requests"][-1]
    assert r["output_tokens"] == 8 and r["finish"] == "stop"


def test_the_key_is_required_where_strata_requires_it(adapter):
    port, _, _ = adapter
    assert req(port, "POST", "/v1/chat/completions", {"messages": []}, key=None)[0] == 401
    assert req(port, "GET", "/metrics", key=None)[0] == 401


def test_stopping_the_adapter_stops_llama_server(adapter):
    port, p, tmp = adapter
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=20)
    time.sleep(0.3)
    up = json.loads((tmp / "dense.json").read_text())["upstream_port"]
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", up), timeout=1).close()
    assert "starting" in (tmp / "engine.log").read_text() or (tmp / "engine.log").exists()


def test_the_adapter_exits_when_llama_server_dies(adapter):
    port, p, tmp = adapter
    up = json.loads((tmp / "dense.json").read_text())["upstream_port"]
    pid = int(subprocess.run(["sh", "-c", f"ss -ltnp 'sport = :{up}' | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2"],
                             capture_output=True, text=True).stdout.strip() or 0)
    if not pid:
        pytest.skip("ss cannot show the stand-in's pid here")
    os.kill(pid, signal.SIGKILL)
    assert p.wait(timeout=10) != 0


def test_tool_call_arguments_count_as_tokens():
    """A tool call streams its arguments, not content: those tokens are the answer's too (all three dialects)."""
    sys.path.insert(0, str(ROOT / "lib"))
    import llama_adapter as LA
    st = LA.State({"drafts": 3})
    a = st.begin("/v1/chat/completions")
    for line in (b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"q"}}]}}]}',
                 b'data: {"type":"content_block_delta","delta":{"type":"input_json_delta","partial_json":"{\\"q"}}',
                 b'data: {"type":"response.function_call_arguments.delta","delta":"{\\"q"}'):
        LA.observe_line(st, a, line)
    assert a.tokens == 3 and a.state == "answering"


def test_a_request_body_sent_in_chunks_reaches_llama_server(adapter):
    port, _, _ = adapter
    body = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", "/v1/chat/completions", body=iter([body[:10], body[10:]]),
              headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}, encode_chunked=True)
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["choices"][0]["message"]["content"] == "hello"
    c.close()


def test_the_ollama_bridge_tells_the_dense_model_by_its_size():
    """The bridge's /api/tags and /api/show details: llama.cpp's parameter count and quantization for the dense model,
    Flash-Next's 125B and GSQ-RCO otherwise."""
    script = f"""
import importlib.machinery, importlib.util, json, sys
sys.argv = ["outcrop-ollama-bridge"]
loader = importlib.machinery.SourceFileLoader("bridge", {str(ROOT / 'bin' / 'outcrop-ollama-bridge')!r})
spec = importlib.util.spec_from_loader("bridge", loader)
b = importlib.util.module_from_spec(spec)
loader.exec_module(b)
print(json.dumps([b.details("qwen3.8-flash-next:dense", {{"params": 27_300_000_000, "quant": "Q8_0"}}),
                  b.details("qwen3.8-flash-next:speed", {{}})]))
"""
    r = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    dense, flash = json.loads(r.stdout)
    assert (dense["parameter_size"], dense["quantization_level"]) == ("27B", "Q8_0")
    assert (flash["parameter_size"], flash["quantization_level"]) == ("125B", "speed")
