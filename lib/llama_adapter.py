#!/usr/bin/env python3
"""llama_adapter.py --config FILE  - a dense model's engine: llama.cpp's server behind an adapter that looks like Strata's.

outcrop-serve runs this for a preset whose engine is llama-server (lib/strata_presets.py render_llama writes FILE).  It
starts llama-server on a private port (FILE's upstream_port, loopback) and serves on Strata's own address:

  - the API, passed through as it is (OpenAI chat and completions, Responses, Anthropic messages, embeddings ...), with
    Strata's internal key checked here as Strata checks it, so the gateway and the console need not know which engine
    runs;
  - GET /health ({"loaded": ...}), GET /v1/models (the model and its preset alias, as Strata lists them), and what the
    console reads from Strata: GET /v1/telemetry and GET /metrics, in Strata's shapes, built from what passes through:
    each answer's state (reading, thinking, answering), its speed, the per-answer timings llama.cpp sends at the end,
    and its verify steps: with MTP drafts, the tokens of one step arrive together (within a few milliseconds), so a
    burst is a step and its size is 1 + the drafts kept (the Overview's draft lane and twin cards show them).

It stops llama-server on SIGTERM, and exits when llama-server exits, so a crash shows as a failed engine.  Standard
library only: it runs with the interpreter outcrop-serve runs with.
"""
from __future__ import annotations

import argparse
import collections
import hmac
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEP_GAP = 0.005           # tokens closer together than this came from one verify step
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding",
       "upgrade", "host", "authorization", "x-api-key", "content-length"}
OBSERVED = ("/v1/chat/completions", "/v1/completions", "/completions", "/v1/responses", "/v1/messages",
            "/chat/completions")


def log(msg: str) -> None:
    print(f"llama-adapter: {msg}", flush=True)


class Answer:
    """One request on its way through: what the console's live view and the request log need."""

    def __init__(self, rid: int, path: str):
        self.id = rid
        self.path = path
        self.start = time.time()
        self.first: float | None = None
        self.last: float | None = None
        self.tokens = 0
        self.thinking = 0
        self.state = "reading"
        self.steps: list[list[float]] = []      # [t, tokens] per verify step
        self.timings: dict = {}
        self.usage: dict = {}
        self.finish: str | None = None

    def token(self, now: float, thinking: bool) -> None:
        if self.first is None:
            self.first = now
        if self.steps and now - self.steps[-1][0] < STEP_GAP:
            self.steps[-1][1] += 1
        else:
            self.steps.append([now, 1])
        self.last = now
        self.tokens += 1
        if thinking:
            self.thinking += 1
        self.state = "thinking" if thinking else "answering"


class State:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.loaded = False
        self.version: str | None = None
        self.meta: dict = {}                     # llama-server's own /v1/models meta (n_params, size ...), once loaded
        self.active: dict[int, Answer] = {}
        self.done: collections.deque[dict] = collections.deque(maxlen=50)
        self.steps: collections.deque[list[float]] = collections.deque(maxlen=600)   # every step of the last minute or so
        self.next_id = 1
        self.totals = {"requests": 0, "prompt_tokens": 0, "output_tokens": 0, "drafts_offered": 0, "drafts_accepted": 0,
                       "reused_tokens": 0}
        self.context_used = 0
        self.started = time.time()

    def begin(self, path: str) -> Answer:
        with self.lock:
            a = Answer(self.next_id, path)
            self.next_id += 1
            self.active[a.id] = a
            return a

    def token(self, a: Answer, thinking: bool) -> None:
        now = time.time()
        with self.lock:
            new_step = not a.steps or now - a.steps[-1][0] >= STEP_GAP
            a.token(now, thinking)
            if new_step:
                self.steps.append(a.steps[-1])

    def end(self, a: Answer) -> None:
        t = a.timings or {}
        u = a.usage or {}
        out = t.get("predicted_n") or u.get("completion_tokens") or u.get("output_tokens") or a.tokens or None
        read = t.get("prompt_n")
        reused = t.get("cache_n")
        prompt = (read + (reused or 0)) if read is not None else (u.get("prompt_tokens") or u.get("input_tokens"))
        if t.get("predicted_per_second"):
            decode = round(float(t["predicted_per_second"]), 2)
        elif a.first and a.last and a.last > a.first and a.tokens > 1:
            decode = round((a.tokens - 1) / (a.last - a.first), 2)
        else:
            decode = None
        rec = {"id": a.id, "time": a.start, "path": a.path, "prompt_tokens": prompt, "reused": reused,
               "prompt_read": read, "prompt_ms": t.get("prompt_ms"), "output_tokens": out, "decode_tok_s": decode,
               "drafts_offered": t.get("draft_n"), "drafts_accepted": t.get("draft_n_accepted"),
               "steps": len(a.steps), "first_token_s": round(a.first - a.start, 3) if a.first else None,
               "finish": a.finish, "ended": time.time()}
        with self.lock:
            self.active.pop(a.id, None)
            self.done.append(rec)
            tt = self.totals
            tt["requests"] += 1
            for k, v in (("prompt_tokens", prompt), ("output_tokens", out), ("drafts_offered", t.get("draft_n")),
                         ("drafts_accepted", t.get("draft_n_accepted")), ("reused_tokens", reused)):
                if isinstance(v, (int, float)):
                    tt[k] += int(v)
            if prompt is not None:
                self.context_used = int(prompt) + int(out or 0)

    # ----------------------------------------------------------------------------------------- what the console reads
    def live(self) -> dict:
        now = time.time()
        with self.lock:
            act = sorted(self.active.values(), key=lambda a: a.start)
            recent = [s for s in self.steps if now - s[0] < 2.0]
        if not act:
            return {"state": "idle", "phase": None, "tok_s": None, "generated": None, "prompt_read": None,
                    "prompt_total": None, "active": 0}
        a = next((x for x in act if x.tokens), act[0])
        tok_s = round(sum(s[1] for s in recent) / 2.0, 1) if recent else None
        return {"state": a.state, "phase": a.state, "tok_s": tok_s if a.tokens else None, "generated": a.tokens,
                "prompt_read": None, "prompt_total": None, "active": len(act), "elapsed_s": round(now - a.start, 1)}

    def images(self) -> bool:
        """Pictures are read (the model's encoder was given to llama-server)."""
        return bool(self.cfg.get("images", "--mmproj" in (self.cfg.get("args") or [])))

    def model_entry(self, mid: str, alias_of: str | None = None) -> dict:
        """One /v1/models entry as Strata lists it: the context a conversation has and what it reads, which the Ollama
        bridge reports (its context length, vision), with llama.cpp's own facts about the model (n_params, size)."""
        c = self.cfg
        e = {"id": mid, "object": "model", "owned_by": "outcrop", "created": int(self.started),
             "meta": {**self.meta, "n_ctx": c.get("context"), "quantization": c.get("quantization")},
             "architecture": {"input_modalities": ["text", "image"] if self.images() else ["text"],
                              "output_modalities": ["text"]},
             "aliases": list(c.get("aliases") or [])}
        if alias_of:
            e["alias_of"] = alias_of
        return e

    def engine(self) -> dict:
        c = self.cfg
        return {"model": c.get("model_name"), "version": self.version, "context": c.get("context"),
                "drafting": f"MTP, {c['drafts']} tokens a step (llama.cpp)" if c.get("drafts") else "off",
                "spec": c.get("drafts") or 0, "mtp_max": c.get("drafts") or 0,
                "shape": "dense", "engine_kind": "llama.cpp", "draft_max": c.get("drafts") or 0,
                "slots": c.get("slots"), "gpus": c.get("gpu"), "context_used": self.context_used,
                "model_file": os.path.basename(c.get("model_file") or ""), "preset": c.get("preset")}

    def telemetry(self) -> dict:
        now = time.time()
        live = self.live()
        with self.lock:
            steps = [[round(t, 3), n] for t, n in self.steps if now - t < 10]
        return {"model": {"loaded": self.loaded, "name": self.cfg.get("model_name"), "shape": "dense"},
                "work": {"queued": 0, "active": live["active"], "live": live},
                "devices": [], "steps": steps, "time": now}

    def prompt_cache(self) -> dict:
        """llama-server's prompt cache in RAM, in the shape of Strata's conversation cache as far as it goes: its budget
        (budget_mib; None and unlimited for no limit) and whether it is on.  llama.cpp has no parking slots and does not
        say how many prompts it holds, so slots and parked are None.  Empty when the config does not say (an older one
        written before the budget was set): the status then counts on no prompt cache."""
        mib = self.cfg.get("cache_ram_mib")
        if not isinstance(mib, int) or isinstance(mib, bool):
            return {}
        return {"enabled": mib != 0, "slots": None, "parked": None, "budget_mib": mib if mib >= 0 else None,
                "unlimited": mib < 0}

    def metrics(self) -> dict:
        with self.lock:
            reqs = list(self.done)
            totals = dict(self.totals)
        return {"engine": self.engine(), "live": self.live(), "conversation_cache": self.prompt_cache(), "totals": totals,
                "requests": reqs, "hardware_static": {}, "time": time.time()}


class Upstream:
    def __init__(self, port: int):
        self.port = port

    def conn(self, timeout: float = 3600) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)

    def get_json(self, path: str, timeout: float = 3) -> dict | None:
        try:
            c = self.conn(timeout)
            c.request("GET", path)
            r = c.getresponse()
            body = r.read()
            c.close()
            return json.loads(body) if r.status == 200 else None
        except (OSError, ValueError, http.client.HTTPException):
            return None


def observe_line(st: State, a: Answer, line: bytes) -> None:
    """One SSE line of a streamed answer: its tokens (a verify step's arrive together), and llama.cpp's timings at the end."""
    if not line.startswith(b"data:"):
        return
    raw = line[5:].strip()
    if not raw or raw == b"[DONE]":
        return
    try:
        d = json.loads(raw)
    except ValueError:
        return
    if not isinstance(d, dict):
        return
    if isinstance(d.get("timings"), dict):
        a.timings = d["timings"]
    if isinstance(d.get("usage"), dict):
        a.usage = d["usage"]
    for ch in d.get("choices") or []:                                  # OpenAI chat and completions
        delta = ch.get("delta") or {}
        if delta.get("reasoning_content"):
            st.token(a, True)
        elif delta.get("content") or ch.get("text") or delta.get("tool_calls"):   # a tool call's arguments are tokens too
            st.token(a, False)
        if ch.get("finish_reason"):
            a.finish = ch["finish_reason"]
    t = d.get("type")
    if t == "content_block_delta":                                      # Anthropic messages
        dd = d.get("delta") or {}
        if dd.get("thinking"):
            st.token(a, True)
        elif dd.get("text") or dd.get("partial_json"):
            st.token(a, False)
    elif t in ("response.output_text.delta", "response.reasoning_text.delta",
               "response.function_call_arguments.delta"):                        # Responses
        st.token(a, t == "response.reasoning_text.delta")
    elif t == "message_delta":
        a.usage = {**a.usage, **(d.get("usage") or {})}
        a.finish = (d.get("delta") or {}).get("stop_reason") or a.finish
    elif t == "response.completed":
        a.usage = (d.get("response") or {}).get("usage") or a.usage


def make_handler(st: State, up: Upstream, key: str | list | None):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "outcrop-llama-adapter"

        def log_message(self, fmt, *args):                              # the gateway logs requests; this stays quiet
            pass

        def _json(self, code: int, obj) -> None:
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _authorized(self) -> bool:
            # as Strata reads its config's api_key: one key, a list (the internal key; a bypass's emergency keys), or "none"
            keys = [str(k) for k in (key if isinstance(key, list) else [key]) if k]
            if not keys or "none" in keys:
                return True
            auth = self.headers.get("Authorization", "")
            given = auth[7:].strip() if auth.lower().startswith("bearer ") else self.headers.get("x-api-key", "")
            return any(hmac.compare_digest(given.encode(), k.encode()) for k in keys)

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_DELETE(self):
            self._handle("DELETE")

        def _handle(self, method: str) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":                                         # as Strata's: what the gateway and status show
                return self._json(200 if st.loaded else 503, {
                    "status": "ok" if st.loaded else "loading", "loaded": st.loaded, "engine": "llama.cpp",
                    "service": "strata", "model": st.cfg.get("model_name"), "max_context": st.cfg.get("context"),
                    "images": st.images(), "image_generation": False, "api_key": bool(key and key != "none")})
            if not self._authorized():
                return self._json(401, {"error": {"message": "invalid api key", "type": "authentication_error"}})
            if method == "GET" and path in ("/v1/models", "/models"):
                m = st.cfg.get("model_name")
                data = [st.model_entry(m)] + [st.model_entry(al, m) for al in st.cfg.get("aliases") or []]
                return self._json(200, {"object": "list", "data": data if st.loaded else []})
            if method == "GET" and path == "/v1/telemetry":
                return self._json(200, st.telemetry())
            if method == "GET" and path == "/metrics":
                return self._json(200, st.metrics())
            self._proxy(method)

        def _body(self) -> bytes | None:
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():      # a body sent in chunks
                parts = []
                while True:
                    size = int(self.rfile.readline().split(b";", 1)[0].strip() or b"0", 16)
                    if not size:
                        while self.rfile.readline() not in (b"\r\n", b"\n", b""):   # trailers
                            pass
                        return b"".join(parts)
                    parts.append(self.rfile.read(size))
                    self.rfile.readline()
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else None

        def _proxy(self, method: str) -> None:
            body = self._body()
            path = self.path.split("?", 1)[0]
            a = st.begin(path) if method == "POST" and path in OBSERVED else None
            try:
                c = up.conn()
                hdrs = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
                if body is not None:
                    hdrs["Content-Length"] = str(len(body))
                c.request(method, self.path, body=body, headers=hdrs)
                r = c.getresponse()
            except (OSError, http.client.HTTPException) as e:
                if a:
                    a.finish = "error"
                    st.end(a)
                return self._json(502, {"error": {"message": f"the engine did not answer: {e}", "type": "server_error"}})
            try:
                stream = "text/event-stream" in (r.getheader("Content-Type") or "")
                self.send_response(r.status)
                for k, v in r.getheaders():
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                if stream:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    while True:
                        line = r.readline()
                        if not line:
                            break
                        if a:
                            observe_line(st, a, line)
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                else:
                    data = r.read()
                    if a:
                        try:
                            d = json.loads(data)
                            a.timings = d.get("timings") or {}
                            a.usage = d.get("usage") or {}
                            ch = (d.get("choices") or [{}])[0]
                            a.finish = ch.get("finish_reason") or d.get("stop_reason")
                            a.tokens = int(a.timings.get("predicted_n") or a.usage.get("completion_tokens") or 0)
                        except (ValueError, AttributeError, TypeError, IndexError):
                            pass
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                if a:                                  # the client hung up: closing the upstream stops the answer
                    a.finish = "client_gone"
            finally:
                c.close()
                if a:
                    st.end(a)

    return H


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(cfg: dict, child: subprocess.Popen | None) -> None:
    st = State(cfg)
    up = Upstream(int(cfg["upstream_port"]))
    host = cfg.get("host") or "127.0.0.1"
    if ":" in host:
        Server.address_family = socket.AF_INET6
    httpd = Server((host, int(cfg["port"])), make_handler(st, up, cfg.get("api_key")))

    def watch() -> None:
        while True:
            if child is not None and child.poll() is not None:
                log(f"llama-server exited ({child.returncode}): see {cfg.get('log')}")
                os._exit(child.returncode or 1)
            h = up.get_json("/health", timeout=3)
            ok = bool(h and h.get("status") == "ok")
            if ok and not st.loaded:
                props = up.get_json("/props", timeout=5) or {}
                st.version = props.get("build_info") or "llama.cpp"
                models = up.get_json("/v1/models", timeout=5) or {}
                first = (models.get("data") or [{}])[0]
                st.meta = {k: v for k, v in (first.get("meta") or {}).items() if k in ("n_params", "size", "n_ctx_train")}
                log(f"ready: {cfg.get('model_name')} ({os.path.basename(cfg.get('model_file') or '')}), "
                    f"{len(cfg.get('gpu') or []) or 1} card(s), {cfg.get('slots')} conversation(s) of "
                    f"{cfg.get('context'):,} tokens, drafts {cfg.get('drafts') or 'off'}")
            st.loaded = ok
            time.sleep(1.0)

    threading.Thread(target=watch, daemon=True).start()
    log(f"serving on {host}:{cfg['port']}, llama-server on 127.0.0.1:{cfg['upstream_port']}")
    httpd.serve_forever()


def start_child(cfg: dict) -> subprocess.Popen:
    env = dict(os.environ)
    env.update({str(k): str(v) for k, v in (cfg.get("env") or {}).items()})
    env["LD_LIBRARY_PATH"] = ":".join([*(cfg.get("lib_dirs") or []), env.get("LD_LIBRARY_PATH", "")]).strip(":")
    argv = [cfg["exe"], *cfg.get("args", []), "--host", "127.0.0.1", "--port", str(cfg["upstream_port"])]
    logf = open(cfg["log"], "ab") if cfg.get("log") else subprocess.DEVNULL
    if cfg.get("log"):
        logf.write(f"\n[outcrop] {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(argv)}\n".encode())
        logf.flush()
    log(f"loading the model: {os.path.basename(cfg.get('model_file') or '')}")    # the switch's Model weights phase
    log(f"starting {' '.join(argv)}")
    return subprocess.Popen(argv, env=env, stdout=logf, stderr=subprocess.STDOUT)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    a = ap.parse_args()
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    child = start_child(cfg)

    def stop(signum, frame):
        log("stopping llama-server")
        child.terminate()
        try:
            child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            child.kill()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    serve(cfg, child)


if __name__ == "__main__":
    main()
