"""A client that vanishes without a FIN or RST, for test_gateway_conn.py: run as root of its own user and network
namespace (`unshare -rn`), where iptables can drop the client's packets without real root.

    python keepalive_probe.py [--stream] [--wait S] [--user-timeout S] [--off]

Starts the test stack with the gateway's own protocol and keep-alive shortened to 1 s idle, 1 s between probes, 2 probes
(about 3 s alone) and TCP_USER_TIMEOUT to --user-timeout (default 5 s; 0: not set); sends a request that waits in the fake engine's prompt read; then drops every packet from the client, which stays open.
--off leaves keep-alive off, to show the test needs it.  Prints one JSON line: whether Strata cancelled the request
within --wait seconds, and when.
"""
from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402
from conftest import Stack, chat  # noqa: E402

from outcrop.gateway import conn  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--wait", type=float, default=15.0)
    ap.add_argument("--user-timeout", type=float, default=5.0)
    ap.add_argument("--off", action="store_true")
    a = ap.parse_args()
    conn.KEEPALIVE_IDLE_S, conn.KEEPALIVE_INTVL_S, conn.KEEPALIVE_CNT = 1, 1, 2
    conn.KEEPALIVE_USER_TIMEOUT_S = a.user_timeout
    if a.off:
        conn.keepalive = lambda sock: None
    tmp = tempfile.TemporaryDirectory(prefix="outcrop-keepalive-")
    stack = Stack(Path(tmp.name), http=conn.GatewayProtocol)
    s = None
    try:
        t = stack.token()
        httpx.post(stack.fake.url + "/_fake/config", json={"first_delay_s": 120})
        body = json.dumps(chat(stream=a.stream)).encode()
        s = socket.create_connection(("127.0.0.1", stack.openai_port))
        s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + t.encode() +
                  b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        time.sleep(0.5)
        before = stack.fake.state.cancels
        port = s.getsockname()[1]
        subprocess.run(["iptables", "-A", "INPUT", "-p", "tcp", "--sport", str(port), "-j", "DROP"], check=True)
        t0 = time.time()
        while stack.fake.state.cancels == before and time.time() - t0 < a.wait:
            time.sleep(0.05)
        done = stack.fake.state.cancels != before
        print(json.dumps({"cancelled": done, "after_s": round(time.time() - t0, 2) if done else None}), flush=True)
    finally:
        subprocess.run(["iptables", "-F", "INPUT"], check=False)
        if s is not None:
            s.close()
        stack.stop()
        tmp.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
