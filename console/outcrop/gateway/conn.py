"""The gateway's HTTP connections: uvicorn's httptools protocol with what uvicorn does not have.

- **Headers in time.**  A request's headers must arrive within HEADER_TIMEOUT_S of the connection opening (or of the
  request's first byte on a kept-alive connection); else the connection is closed.  uvicorn waits for ever, so idle
  half-sent requests could pile up until the process runs out of file descriptors (slowloris).
- **Connections per address.**  At most MAX_PER_IP open connections from one client address (an IPv6 /64, since a
  device can use any address in it); more are closed at once.
- **TCP keep-alive.**  A client whose computer vanishes (asleep, unplugged, off the network) sends no FIN or RST, and an
  idle connection to it stays open for ever: a request held, or reading a long prompt, would go on for nothing.  With
  keep-alive the kernel asks after KEEPALIVE_IDLE_S of silence, then every KEEPALIVE_INTVL_S, and after KEEPALIVE_CNT
  unanswered probes reports the connection broken (about two minutes): uvicorn then sends http.disconnect, and app.py
  closes the request's connection to Strata, which cancels the work, as for a client that hangs up.  Keep-alive probes
  only a connection with nothing unacknowledged in flight, so it covers a request held or answered without streaming;
  once the gateway writes to a vanished client (a streamed answer, or the engine's SSE keep-alives passed on while it
  reads the prompt), TCP_USER_TIMEOUT breaks the connection when what was written stays unacknowledged for
  KEEPALIVE_USER_TIMEOUT_S (Linux's retransmissions alone take 15 minutes or more).  Either way about two minutes.
  This holds for clients connected directly (ports 8080, 11434, 8443).  On the port behind StartOS's TLS proxy
  (gateway.proxied_port) the gateway's peer is the proxy: these options notice only the proxy going away, not a
  client behind it.

The body's own time limits are in app.py (BODY_IDLE_S, BODY_TOTAL_S).
"""
from __future__ import annotations

import collections
import contextlib
import socket

from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

from ..common.policy import addr_keys

HEADER_TIMEOUT_S = 20.0
MAX_PER_IP = 256
# TCP keep-alive on every client connection: constants, like the limits above (gateway settings live in presets.json,
# but these need no tuning per server)
KEEPALIVE_IDLE_S = 60       # silence before the first probe
KEEPALIVE_INTVL_S = 10      # between probes
KEEPALIVE_CNT = 5           # unanswered probes before the connection is broken: 60 + 5 * 10 s
# Keep-alive probes only while nothing sent is unacknowledged, so it never fires for a client vanished mid-stream (a
# streamed answer, or the engine's SSE keep-alives passed on while it reads the prompt): Linux's retransmissions give up
# after 15 minutes or more.  TCP_USER_TIMEOUT bounds that to two minutes: the connection is broken once data sent stays
# unacknowledged this long.  A live client's kernel acknowledges at once, whatever its app does.  Linux also breaks a
# connection whose peer keeps its window shut (zero) this long, though it answers the window probes: a client that
# stops reading altogether once its buffers are full, not one that reads slowly (reading about a sixteenth of its
# receive buffer within the timeout opens the window again).  Such a client is cut sooner anyway: once the buffers are
# full a write waits, and app.py gives up after WRITE_TIMEOUT (60 s), so this adds nothing harsher.  With keep-alive
# on, Linux also uses it in place of KEEPALIVE_CNT: an idle connection is broken this long after the peer was last
# heard, once a probe has gone unanswered (120 s here, against 110 s from the three options alone).
# test_gateway_conn.py checks all three
KEEPALIVE_USER_TIMEOUT_S = 120


def keepalive(sock) -> None:
    """Turn on TCP keep-alive with the timings above, and TCP_USER_TIMEOUT, on a client connection; where the system
    lacks one of these options (they are Linux's; macOS has TCP_KEEPALIVE for the idle time), its own default stays."""
    if sock is None:
        return
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    # each option on its own: one the system refuses leaves the others set
    for name, value in (("TCP_KEEPIDLE", KEEPALIVE_IDLE_S), ("TCP_KEEPINTVL", KEEPALIVE_INTVL_S),
                        ("TCP_KEEPCNT", KEEPALIVE_CNT), ("TCP_USER_TIMEOUT", int(KEEPALIVE_USER_TIMEOUT_S * 1000))):
        opt = getattr(socket, name, None)                   # TCP_USER_TIMEOUT in milliseconds
        if opt is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, opt, value)


class GatewayProtocol(HttpToolsProtocol):
    per_ip: collections.Counter = collections.Counter()     # client address -> open connections (one event loop)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._header_timer = None
        self._keys: list[tuple[str, int]] = []

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        keepalive(transport.get_extra_info("socket"))
        self._keys = addr_keys(self.client[0]) if self.client else []
        over = False
        for key, mult in self._keys:
            GatewayProtocol.per_ip[key] += 1
            over = over or GatewayProtocol.per_ip[key] > MAX_PER_IP * mult
        if over:
            transport.close()
            return
        self._arm()

    def connection_lost(self, exc) -> None:
        self._disarm()
        for key, _ in self._keys:
            GatewayProtocol.per_ip[key] -= 1
            if GatewayProtocol.per_ip[key] <= 0:
                del GatewayProtocol.per_ip[key]
        self._keys = []
        super().connection_lost(exc)

    def on_message_begin(self) -> None:
        super().on_message_begin()
        self._arm()

    def on_headers_complete(self) -> None:
        self._disarm()
        super().on_headers_complete()

    def _arm(self) -> None:
        self._disarm()
        self._header_timer = self.loop.call_later(HEADER_TIMEOUT_S, self._headers_late)

    def _disarm(self) -> None:
        if self._header_timer is not None:
            self._header_timer.cancel()
            self._header_timer = None

    def _headers_late(self) -> None:
        self._header_timer = None
        if not self.transport.is_closing():
            self.transport.close()
