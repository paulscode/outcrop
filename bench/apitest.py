#!/usr/bin/env python3
"""apitest.py [--host 192.168.1.20] [--port 8080] [--ollama-port 11434] [--key TOKEN] [--fast] [--self-revoke TOKEN]  - check
every API an app might use.  --key defaults to $OUTCROP_API_KEY or the local-tools token in ~/.outcrop/state/local_token;
--no-key sends none.

OpenAI chat (plain, streamed, a tool call, a picture), OpenAI Responses, Anthropic Messages, the Ollama bridge (tags, chat
streamed and not, generate), and what Outcrop adds for apps: /health's features, the status endpoint (every field, and the
caller's own request while it runs), and the app a request is recorded as (X-Outcrop-App; only on the server itself, where
the request log can be read).  Thinking is off for speed except in one check.  Exit 0 only if every check passes.

--self-revoke TOKEN also checks DELETE /v1/outcrop/token, which REVOKES THAT TOKEN for good: give it a second token made for
the purpose (outcrop token create apitest-revoke), never the one the other checks use.  It is never run without the option,
and it is refused when TOKEN is the same token as --key.
"""
import argparse
import base64
import json
import os
import sqlite3
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from pathlib import Path


STATE = Path(os.environ.get("OUTCROP_STATE") or Path(os.environ.get("OUTCROP_HOME") or Path.home() / ".outcrop") / "state")


def default_key():
    """$OUTCROP_API_KEY, else the local-tools token outcrop keeps in ~/.outcrop/state/local_token (none if neither exists)."""
    k = os.environ.get("OUTCROP_API_KEY")
    if k:
        return k
    try:
        return (STATE / "local_token").read_text().strip() or None
    except OSError:
        return None


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8080)
ap.add_argument("--ollama-port", type=int, default=11434)
ap.add_argument("--fast", action="store_true", help="skip the thinking and picture checks")
ap.add_argument("--key", default=default_key(), help="API token (default: $OUTCROP_API_KEY or ~/.outcrop/state/local_token)")
ap.add_argument("--no-key", action="store_true", help="send no token (to check that the server refuses, or in open mode)")
ap.add_argument("--self-revoke", metavar="TOKEN", help="also check DELETE /v1/outcrop/token, which REVOKES this token for good: "
                "a second token made for the purpose, never the one in --key (refused if it is the same token)")
a = ap.parse_args()
AUTH = {"Authorization": f"Bearer {a.key}"} if a.key and not a.no_key else {}
BASE = f"http://{a.host}:{a.port}"
OLL = f"http://{a.host}:{a.ollama_port}"
NOTHINK = {"chat_template_kwargs": {"enable_thinking": False}}


def post(url, body, headers=None, stream=False, timeout=600):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **AUTH, **(headers or {})})
    r = urllib.request.urlopen(req, timeout=timeout)
    return r if stream else json.load(r)


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AUTH), timeout=30) as r:
        return json.load(r)


def call(method, url, key):
    """(status, JSON body or None) of a request with this token (None: no token), whatever its status."""
    h = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=h), timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except ValueError:
            return e.code, None


def png(w=64, h=64, rgb=(220, 20, 20)):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + \
        chunk(b"IEND", b"")


results = []


def check(name, fn):
    """Run one check: fn returns (passed, what to show), or (None, why) when it cannot be checked from here (not counted)."""
    t0 = time.time()
    try:
        ok, info = fn()
    except Exception as e:  # report and go on
        ok, info = False, f"{type(e).__name__}: {e}"
    if ok is None:
        print(f"SKIP {name:28s} {time.time() - t0:6.1f}s  {str(info)[:110]!r}", flush=True)
        return
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name:28s} {time.time() - t0:6.1f}s  {str(info)[:110]!r}", flush=True)


def models():
    d = get(BASE + "/v1/models")
    ids = [m["id"] for m in d["data"]]
    return any(i.startswith("qwen3.8-flash-next") for i in ids), ids


def chat_plain():
    r = post(BASE + "/v1/chat/completions", {"model": "anything", "messages": [{"role": "user", "content": "What is 12*12? Answer with the number only."}],
                                              "max_tokens": 20, **NOTHINK})
    t = r["choices"][0]["message"]["content"]
    return "144" in t, t


def chat_stream():
    r = post(BASE + "/v1/chat/completions", {"model": "x", "stream": True, "max_tokens": 30, **NOTHINK,
                                              "messages": [{"role": "user", "content": "Say the word 'banana' and nothing else."}]}, stream=True)
    text = ""
    for raw in r:
        if raw.startswith(b"data: ") and not raw.startswith(b"data: [DONE]"):
            for ch in json.loads(raw[6:]).get("choices") or []:
                text += (ch.get("delta") or {}).get("content") or ""
    return "banana" in text.lower(), text


def chat_thinking():
    r = post(BASE + "/v1/chat/completions", {"model": "x", "max_tokens": 1500,
                                              "messages": [{"role": "user", "content": "Which is larger, 9.11 or 9.9? Reply with the number."}]})
    m = r["choices"][0]["message"]
    return "9.9" in (m.get("content") or "") and bool(m.get("reasoning_content")), (m.get("content") or "")[-60:]


def chat_tools():
    tools = [{"type": "function", "function": {"name": "get_weather", "description": "Current weather for a city",
                                                "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                                               "required": ["city"]}}}]
    r = post(BASE + "/v1/chat/completions", {"model": "x", "max_tokens": 200, "tools": tools, **NOTHINK,
                                              "messages": [{"role": "user", "content": "What is the weather in Zagreb right now? Use the tool."}]})
    calls = r["choices"][0]["message"].get("tool_calls") or []
    ok = bool(calls) and calls[0]["function"]["name"] == "get_weather" and "zagreb" in calls[0]["function"]["arguments"].lower()
    return ok, calls[0]["function"] if calls else r["choices"][0]["message"].get("content")


def chat_picture():
    b64 = base64.b64encode(png()).decode()
    r = post(BASE + "/v1/chat/completions", {"model": "x", "max_tokens": 30, **NOTHINK, "messages": [{"role": "user", "content": [
        {"type": "text", "text": "What color is this image? One word."},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]})
    t = r["choices"][0]["message"]["content"]
    return "red" in t.lower(), t


def responses():
    r = post(BASE + "/v1/responses", {"model": "x", "input": "What is the capital of Japan? One word.", "max_output_tokens": 300,
                                       "reasoning": {"effort": "none"}})
    t = r.get("output_text") or "".join(c.get("text", "") for o in r.get("output", []) for c in o.get("content", []) or [])
    return "tokyo" in t.lower(), t


def anthropic():
    r = post(BASE + "/v1/messages", {"model": "claude-x", "max_tokens": 300, "thinking": {"type": "disabled"},
                                      "messages": [{"role": "user", "content": "What is the capital of Italy? One word."}]},
             {"x-api-key": "anything", "anthropic-version": "2023-06-01"})
    t = "".join(c.get("text", "") for c in r.get("content", []) if c.get("type") == "text")
    return "rome" in t.lower(), t


def ollama_tags():
    d = get(OLL + "/api/tags")
    names = [m["name"] for m in d["models"]]
    return bool(names), names


def ollama_chat():
    d = post(OLL + "/api/chat", {"model": "qwen3.8-flash-next:latest", "stream": False, "think": False,
                                 "messages": [{"role": "user", "content": "What is 7+8? Number only."}], "options": {"num_predict": 20}})
    return "15" in d["message"]["content"] and d["done"], d["message"]["content"]


def ollama_chat_stream():
    r = post(OLL + "/api/chat", {"model": "qwen3.8-flash-next:latest", "think": False,
                                 "messages": [{"role": "user", "content": "Name a primary color. One word."}]}, stream=True)
    text, done = "", False
    for line in r:
        d = json.loads(line)
        text += d.get("message", {}).get("content", "")
        done = done or d.get("done")
    return done and len(text.strip()) > 0, text


def ollama_generate():
    d = post(OLL + "/api/generate", {"model": "qwen3.8-flash-next:latest", "prompt": "Complete: The quick brown fox jumps over the lazy",
                                     "stream": False, "think": False, "options": {"num_predict": 10}})
    return "dog" in d["response"].lower(), d["response"]


def ollama_openai_passthrough():
    r = post(OLL + "/v1/chat/completions", {"model": "x", "max_tokens": 10, **NOTHINK, "messages": [{"role": "user", "content": "Say OK."}]})
    return "ok" in r["choices"][0]["message"]["content"].lower(), r["choices"][0]["message"]["content"]


# ------------------------------------------------------------------------------------- what Outcrop adds for apps

NUM, OPT_NUM, OPT_INT = (int, float), (int, float, None), (int, None)
# GET /v1/outcrop/status: every field and its types, as docs/CHAT-API.md has them.  A tuple: any of these (None: null);
# a one-item list: a list of these
STATUS = {
    "server": {"version": str, "features": [str]},
    "engine": {"state": str, "reason": str, "since": NUM, "preset": (str, None), "model": str, "context": OPT_INT,
               "images": (bool, None), "kind": str},
    "speed": {"reads_tok_s": OPT_NUM, "writes_tok_s": OPT_NUM},
    "conversations": {"at_once": OPT_INT, "kept_ready": OPT_INT,
                      "cache": {"slots": OPT_INT, "parked": OPT_INT, "budget_mib": OPT_INT},
                      "recent": {"yours": int, "others": int, "window_s": int}},
    "queue": {"running": OPT_INT, "waiting": OPT_INT},
    "presets": [{"name": str, "model": str, "context": OPT_INT, "running": bool, "default": bool, "at_once": int}],
    "you": {"token": {"id": str, "name": str, "scopes": [str], "expires_at": OPT_NUM, "networks": [str], "rpm": OPT_INT,
                      "concurrency": OPT_INT},
            "requests": [{"rid": str, "conversation": (str, None), "phase": str, "ahead": OPT_INT, "started_at": NUM,
                          "held_ms": NUM, "reading_for_s": OPT_NUM, "prompt_tokens": OPT_INT, "prompt_read": OPT_INT,
                          "written": int}]},
    "web": {"enabled": bool},
}
STATES = {"ready", "loading", "switching", "unavailable"}
PHASES = {"held", "waiting", "queued", "reading", "thinking", "answering"}


def shape(value, spec, at="status"):
    """Where value differs from spec: a field missing, or of another type (true and false are not numbers)."""
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            return [f"{at}: not an object"]
        return [f"{at}.{k}: missing" for k in spec if k not in value] + \
            [p for k in spec if k in value for p in shape(value[k], spec[k], f"{at}.{k}")]
    if isinstance(spec, list):
        if not isinstance(value, list):
            return [f"{at}: not a list"]
        return [p for i, v in enumerate(value) for p in shape(v, spec[0], f"{at}[{i}]")]
    types = spec if isinstance(spec, tuple) else (spec,)
    if value is None:
        return [] if None in types else [f"{at}: null"]
    ok = any(t is not None and isinstance(value, t) and (t is bool or not isinstance(value, bool)) for t in types)
    return [] if ok else [f"{at}: {type(value).__name__}"]


def health_features():
    """/health on both ports says what this server has for apps: the status endpoint and a token's revoking itself."""
    feats = [get(u + "/health").get("features") for u in (BASE, OLL)]
    return all(isinstance(f, list) and {"status", "self-revoke"} <= set(f) for f in feats), feats[0]


def status_shape():
    """GET /v1/outcrop/status on both ports: every field there, of its type."""
    problems, st = [], None
    for u in (BASE, OLL):
        st = get(u + "/v1/outcrop/status")
        problems += shape(st, STATUS) + ([f"engine.state {st['engine'].get('state')!r}"]
                                         if isinstance(st.get("engine"), dict) and st["engine"].get("state") not in STATES else [])
    return not problems, problems or {"state": st["engine"]["state"], "token": st["you"]["token"]["name"]}


def status_my_request():
    """A streamed chat (with a prompt_cache_key of its own) is listed among the caller's requests while it runs."""
    key, out = "apitest-" + uuid.uuid4().hex[:12], {}

    def run():
        try:
            r = post(BASE + "/v1/chat/completions", {"model": "x", "stream": True, "max_tokens": 300, "prompt_cache_key": key,
                                                      **NOTHINK, "messages": [{"role": "user", "content":
                                                                               "Count from 1 to 100, one number a line."}]},
                     stream=True)
            out["rid"] = r.headers.get("x-request-id")
            for _ in r:
                pass
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
        out["done"] = True
    th = threading.Thread(target=run, daemon=True)
    th.start()
    seen = None
    while seen is None and not out.get("done"):
        seen = next((x for x in get(BASE + "/v1/outcrop/status")["you"]["requests"] if x.get("conversation") == key), None)
        time.sleep(0.25)                            # four a second: within the status endpoint's own limit
    th.join(600)
    if out.get("error") or seen is None:
        return False, out.get("error") or "it ended before the status listed it"
    problems = shape(seen, STATUS["you"]["requests"][0], "request") + \
        ([f"phase {seen['phase']!r}"] if seen.get("phase") not in PHASES else []) + \
        ([f"rid {seen.get('rid')} is not the request's {out.get('rid')}"] if seen.get("rid") != out.get("rid") else [])
    return not problems, problems or {k: seen[k] for k in ("rid", "phase", "ahead", "written")}


def app_label():
    """A request with X-Outcrop-App: fieldbook/0.0.0-test is recorded as Fieldbook.  Only on the server itself, which can
    read the request log (~/.outcrop/state/outcrop.db); elsewhere it is skipped."""
    req = urllib.request.Request(BASE + "/v1/models", headers={**AUTH, "X-Outcrop-App": "fieldbook/0.0.0-test"})
    with urllib.request.urlopen(req, timeout=30) as r:
        rid = r.headers.get("x-request-id")
    log = STATE / "outcrop.db"
    if a.host not in ("127.0.0.1", "localhost", "::1") or not os.access(log, os.R_OK):
        return None, f"{rid} sent; the request log that names its app is on the server: run this there"
    con = sqlite3.connect(log.as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        for _ in range(40):                             # the gateway writes its log once a second
            row = con.execute("SELECT app FROM requests WHERE rid=?", (rid,)).fetchone()
            if row:
                return row[0] == "Fieldbook", row[0]
            time.sleep(0.25)
    finally:
        con.close()
    return False, f"{rid} is not in the request log after 10 s"


def self_revoke():
    """DELETE /v1/outcrop/token with --self-revoke's token: it is revoked (its name back), then refused everywhere, and the
    --key token still works.  Refused unless the two are different tokens."""
    rk = a.self_revoke
    if not a.key or a.no_key or rk == a.key:
        return False, "--self-revoke needs --key and a second token, never the same one: nothing was revoked"
    code, me = call("GET", BASE + "/v1/outcrop/status", a.key)
    code2, it = call("GET", BASE + "/v1/outcrop/status", rk)
    if code != 200 or code2 != 200:
        return False, f"both tokens must work first (--key: {code}, --self-revoke: {code2}): nothing was revoked"
    if me["you"]["token"]["id"] == it["you"]["token"]["id"]:
        return False, f"--self-revoke is token {it['you']['token']['name']!r}, the same as --key: nothing was revoked"
    name = it["you"]["token"]["name"]
    code, body = call("DELETE", BASE + "/v1/outcrop/token", rk)
    if code != 200 or body != {"revoked": True, "name": name}:
        return False, (code, body)
    then = [call(m, u + p, rk)[0] for m, u, p in (("DELETE", BASE, "/v1/outcrop/token"), ("GET", BASE, "/v1/outcrop/status"),
                                                   ("GET", OLL, "/v1/outcrop/status"))]
    still = call("GET", BASE + "/v1/outcrop/status", a.key)[0]
    return then == [401, 401, 401] and still == 200, {"revoked": name, "then": then, "--key": still}


check("GET /v1/models", models)
check("chat completion", chat_plain)
check("chat streamed", chat_stream)
check("chat tool call", chat_tools)
if not a.fast:
    check("chat thinking", chat_thinking)
    check("chat picture", chat_picture)
check("responses API", responses)
check("anthropic messages", anthropic)
check("ollama /api/tags", ollama_tags)
check("ollama /api/chat", ollama_chat)
check("ollama /api/chat streamed", ollama_chat_stream)
check("ollama /api/generate", ollama_generate)
check("ollama /v1 passthrough", ollama_openai_passthrough)
check("/health features", health_features)
check("status: every field", status_shape)
check("status: my request listed", status_my_request)
check("X-Outcrop-App: Fieldbook", app_label)
if a.self_revoke:
    check("a token revokes itself", self_revoke)
print(f"{sum(results)} of {len(results)} passed")
sys.exit(0 if all(results) else 1)
