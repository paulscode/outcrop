#!/usr/bin/env python3
"""A stand-in for llama-server, for lib/llama_adapter.py's tests: /health (loading, then ok), /props, and
/v1/chat/completions, whose streamed tokens arrive in bursts (verify steps of 3, 1 and 4 tokens) with llama.cpp's
timings at the end, as the real server sends them with MTP drafts."""
import json
import random
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[sys.argv.index("--port") + 1])
LONG = "--long" in sys.argv          # console/dev.py --dense: longer answers, steps of 1 to 4 tokens like a real one
T0 = time.time()
STEPS = [3, 1, 4]
TIMINGS = {"prompt_n": 20, "cache_n": 100, "prompt_ms": 400.0, "predicted_n": 8, "predicted_per_second": 24.5,
           "draft_n": 9, "draft_n_accepted": 5}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/health":
            return self._json(200, {"status": "ok"}) if time.time() - T0 > 0.4 else self._json(503, {"status": "loading"})
        if self.path == "/props":
            return self._json(200, {"build_info": "b9999-test"})
        if self.path == "/v1/models":
            return self._json(200, {"data": [{"id": "x", "meta": {"n_params": 27_300_000_000, "size": 28_600_000_000,
                                                                   "n_ctx": 262144}}]})
        self._json(404, {"error": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path != "/v1/chat/completions":
            return self._json(404, {"error": "nope"})
        if not body.get("stream"):
            return self._json(200, {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 120, "completion_tokens": 8}, "timings": TIMINGS})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def send(obj):
            line = b"data: " + json.dumps(obj).encode() + b"\n\n"
            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
            self.wfile.flush()
        steps = [random.choice([1, 2, 3, 4, 4, 4]) for _ in range(random.randint(40, 90))] if LONG else STEPS
        time.sleep(0.8 if LONG else 0.05)                 # reading the prompt
        for size in steps:
            for _ in range(size):
                send({"choices": [{"delta": {"content": "x " if LONG else "x"}, "index": 0}]})
            time.sleep(0.114 if LONG else 0.06)           # the next verify step
        n = sum(steps)
        t = TIMINGS if not LONG else {**TIMINGS, "predicted_n": n, "predicted_per_second": round(n / (len(steps) * 0.114), 1),
                                      "draft_n": 3 * len(steps), "draft_n_accepted": n - len(steps),
                                      "prompt_n": random.randint(20, 400), "cache_n": random.randint(2000, 30000)}
        send({"choices": [{"delta": {}, "finish_reason": "stop", "index": 0}], "timings": t})
        line = b"data: [DONE]\n\n"
        self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.write(b"0\r\n\r\n")


ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
