"""TCP keep-alive on the gateway's client connections (gateway/conn.py), and a connection that breaks without a FIN
cancelling its request at the engine."""
import asyncio
import contextlib
import errno
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import Stack, chat
from outcrop.gateway import conn


@pytest.fixture
def gstack(tmp_path):
    """The test stack with the gateway's own protocol, as in production (the other tests use uvicorn's)."""
    s = Stack(tmp_path, http=conn.GatewayProtocol)
    try:
        yield s
    finally:
        s.stop()


def server_end(stack, client: socket.socket) -> conn.GatewayProtocol:
    """The gateway's protocol for the connection `client` opened."""
    port = client.getsockname()[1]

    async def find():
        return [p for p in stack.api.server_state.connections if p.client and p.client[1] == port]

    for _ in range(100):
        found = asyncio.run_coroutine_threadsafe(find(), stack.loop).result(5)
        if found:
            return found[0]
        time.sleep(0.02)
    raise AssertionError("the gateway has no such connection")


def test_client_connections_carry_tcp_keepalive(gstack):
    for port in (gstack.openai_port, gstack.ollama_port):
        with socket.create_connection(("127.0.0.1", port)) as c:
            sk = server_end(gstack, c).transport.get_extra_info("socket")
            assert sk.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) == 1
            if sys.platform.startswith("linux"):
                assert sk.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == conn.KEEPALIVE_IDLE_S == 60
                assert sk.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) == conn.KEEPALIVE_INTVL_S == 10
                assert sk.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT) == conn.KEEPALIVE_CNT == 5
                assert sk.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == conn.KEEPALIVE_USER_TIMEOUT_S * 1000
                assert conn.KEEPALIVE_USER_TIMEOUT_S == 120


def test_keepalive_never_raises():
    conn.keepalive(None)
    a, b = socket.socketpair()               # a unix socket: no TCP options
    with a, b:
        conn.keepalive(a)


def _zero_window(monkeypatch, read_every: float | None, seconds: float) -> OSError | None:
    """Send as fast as possible for `seconds` on a connection with the gateway's options (TCP_USER_TIMEOUT 1 s) to a
    live client that reads 64 KiB every `read_every` seconds, or never (None): the error the sender got, if any."""
    monkeypatch.setattr(conn, "KEEPALIVE_USER_TIMEOUT_S", 1)
    lsock = socket.create_server(("127.0.0.1", 0))
    with lsock, socket.create_connection(lsock.getsockname()) as client:
        server, _ = lsock.accept()
        with server:
            conn.keepalive(server)
            server.setblocking(False)
            end = time.time() + seconds
            nxt = time.time()
            client.setblocking(False)
            while time.time() < end:
                if read_every is not None and time.time() >= nxt:
                    with contextlib.suppress(BlockingIOError):
                        client.recv(65536)
                    nxt = time.time() + read_every
                try:
                    server.send(b"x" * 65536)
                except BlockingIOError:
                    time.sleep(0.01)
                except OSError as e:
                    return e
            err = server.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            return OSError(err, os.strerror(err)) if err else None


@pytest.mark.skipif(not hasattr(socket, "TCP_USER_TIMEOUT"), reason="TCP_USER_TIMEOUT is Linux's")
def test_user_timeout_keeps_a_slow_reader_and_drops_a_stalled_one(monkeypatch):
    """A live client that reads, however slowly, keeps its connection past TCP_USER_TIMEOUT; one that stops reading
    while its window is shut loses it after the timeout, though it answers the window probes (Linux's choice)."""
    assert _zero_window(monkeypatch, 0.05, 4) is None
    e = _zero_window(monkeypatch, None, 4)
    assert e is not None and e.errno == errno.ETIMEDOUT, e


def _send(stack, t: str, stream: bool) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", stack.openai_port))
    body = json.dumps(chat(stream=stream)).encode()
    s.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + t.encode() +
              b"\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
    return s


@pytest.mark.parametrize("how", ["timed_out", "reset"])
@pytest.mark.parametrize("stream", [False, True])
def test_a_broken_connection_cancels_its_request(gstack, how, stream):
    """The gateway's existing disconnect path, not keepalive() itself (test_a_vanished_client_is_noticed_by_keepalive
    covers that): timed_out: the error keep-alive gives once a peer stops answering (ETIMEDOUT on the next read), raised on the
    gateway's end as asyncio's transport does, while the client stays open (no FIN, no RST).  reset: the client sends a
    RST.  Either way Strata's work stops within a second."""
    t = gstack.token()
    gstack.fake.state.cfg["first_delay_s"] = 10
    s = _send(gstack, t, stream)
    try:
        p = server_end(gstack, s)
        time.sleep(0.6)
        before = gstack.fake.state.cancels
        if how == "timed_out":
            exc = TimeoutError(errno.ETIMEDOUT, os.strerror(errno.ETIMEDOUT))
            gstack.loop.call_soon_threadsafe(p.transport._fatal_error, exc, "keep-alive")
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.close()
        t0 = time.time()
        while gstack.fake.state.cancels == before:
            assert time.time() - t0 < 1.0, "Strata not cancelled within 1 s"
            time.sleep(0.02)
    finally:
        s.close()
        gstack.fake.state.cfg["first_delay_s"] = 0.0


def _namespace_problem() -> str | None:
    """Why the namespace test cannot run here, or None when it can."""
    if not sys.platform.startswith("linux"):
        return "needs Linux (user and network namespaces)"
    missing = [x for x in ("unshare", "ip", "iptables") if not shutil.which(x)]
    if missing:
        return f"needs {', '.join(missing)}"
    r = subprocess.run(["unshare", "-rn", "sh", "-c", "ip link set lo up && iptables -L INPUT -n"],
                       capture_output=True, text=True, timeout=20)
    if r.returncode == 0:
        return None
    why = "unshare -rn with iptables failed: " + (r.stderr.strip().splitlines() or ["no message"])[-1][:200]
    aa = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    if aa.exists() and aa.read_text().strip() == "1":
        why += ("; AppArmor restricts unprivileged user namespaces here "
                "(sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 allows them)")
    return why


_NS_PROBLEM = _namespace_problem()


def _probe(*args) -> dict:
    probe = Path(__file__).resolve().parent / "keepalive_probe.py"
    r = subprocess.run(["unshare", "-rn", "sh", "-c", 'ip link set lo up && exec "$0" "$@"', sys.executable,
                        str(probe), *args], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(_NS_PROBLEM is not None, reason=f"NOT RUN, a vanished client is untested: {_NS_PROBLEM}")
def test_a_vanished_client_is_noticed_by_keepalive():
    """A real vanished client, in a user and network namespace of its own: its packets are dropped (nothing reaches
    the gateway, no FIN or RST) while its request waits in the prompt read.  Keep-alive is shortened to about 3 s and
    TCP_USER_TIMEOUT to 5 s.

    - Not streamed, nothing written: keep-alive breaks the connection, after the user timeout (which replaces the probe
      count), not sooner; Strata's work is cancelled.
    - Streamed (the engine's SSE keep-alives passed on, unacknowledged, so keep-alive never probes): the user timeout
      breaks it, and Strata's work is cancelled.
    - With neither, nothing happens."""
    idle = _probe("--wait", "12")
    assert idle["cancelled"] and 3.5 < idle["after_s"] < 9, idle
    streamed = _probe("--stream", "--wait", "12")
    assert streamed["cancelled"] and streamed["after_s"] < 9, streamed
    off = _probe("--stream", "--off", "--wait", "8")
    assert not off["cancelled"], off
