"""Pairing a computer (docs/SECURITY.md, "Pairing"): a computer asks for a token, someone signed in to the console approves
it by typing the last four characters of the code the computer shows, and the token goes straight to that computer.

Everything here is the gateway's memory: the window, the waiting requests, the approved tokens' plaintext until they are
collected.  A restart of the gateway forgets all of it and closes the window; an approved token it held is in the database
with a two-minute expiry and kind 'pairing', and the gateway revokes it when it starts (Gateway.start).

This module only keeps the state and applies the limits; the gateway answers the HTTP requests, writes the tokens and the
audit log, and calls tick() once a second.  Every limit is a constant below.
"""
from __future__ import annotations

import collections
import hashlib
import hmac
import ipaddress
import re
import secrets
from dataclasses import dataclass

from ..common import policy, tokens

WINDOW_MAX_S = 600.0            # a window lasts ten minutes at most
WAITING_MAX = 5                 # requests waiting at once in a window
WAITING_PER_ADDR = 3            # ... from one address (an IPv6 /64)
ASK_PER_MIN = 6                 # asks a minute from one address (an IPv6 /64); then 429
COLLECT_EVERY_S = 1.0           # one collection a second for one request
COLLECT_FAILS_PER_MIN = 120     # failed collections (an unknown id, a wrong secret) a minute from one address or /64; a
                                # right one is never refused by it, so a neighbour on the same /64 cannot lock a computer out
EXPIRY_MIN_S = 3600.0           # an approved token's expiry, counted from its collection, is an hour at least
UNCOLLECTED_S = 120.0           # an approved token nobody collects is revoked after two minutes
GONE_KEEP_S = 120.0             # a rejected or expired request answers its computer once, for two minutes at most
POLL_S = 2                      # how often a computer is told to ask
BODY_MAX = 1024                 # bytes
# what can be asked for (in this order); admin and telemetry never.  switch: switching the server's model when nobody
# else uses it, which the approver sees on its own line and can leave out
WANTS = ("inference", "web", "switch")
LISTENERS = ["openai"]          # a paired token works on the API port (and its HTTPS twin), not the Ollama port
# the code: 8 characters from 31 that cannot be confused (no 0 O 1 I L); the console shows the first 4, you type the last 4
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_RE = re.compile(f"^[{CODE_ALPHABET}]{{8}}$")


class PairError(Exception):
    """A pairing request refused: the HTTP status, the error code, the message for the computer."""

    def __init__(self, status: int, code: str, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.code, self.retry_after = status, code, retry_after


@dataclass
class Window:
    opened_at: float
    until: float
    by: str
    multi: bool = False             # False: it closes once one computer is approved


@dataclass
class Approval:
    token_id: str
    plaintext: str                  # only here, never logged; gone when collected or after UNCOLLECTED_S
    name: str                       # the name the token gets when collected
    scopes: list[str]
    cidrs: list[str]
    expires_s: float | None         # the expiry chosen as a duration (90d), counted from the collection
    exact: bool                     # "only this address": collected from that very address, not its IPv6 /64
    replace_id: str | None          # the token revoked when this one is collected
    by: str
    at: float
    collect_by: float
    expires_on: float | None = None     # the expiry chosen as a date (2030-01-31): that very moment; neither: never


@dataclass
class Request:
    id: str
    secret_hmac: str
    code: str
    name: str
    wants: list[str]
    ip: str
    key: str                        # policy.addr_key(ip): an IPv6 address by its /64
    subnet: str | None              # the LAN network it came from, when that is a real LAN address
    app: str
    host: str                       # the Host it asked under, for the HTTPS address it is given
    created_at: float
    state: str = "waiting"          # waiting | approved | rejected | expired
    gone_at: float | None = None    # rejected or expired: when
    last_collect: float = float("-inf")
    approval: Approval | None = None

    def public(self, now: float) -> dict:
        """What the console and outcrop see: never the secret, the whole code or the token."""
        a = self.approval
        return {"id": self.id, "name": self.name, "ip": self.ip, "app": self.app, "wants": list(self.wants),
                "code": self.code[:4], "created_at": self.created_at, "state": self.state, "subnet": self.subnet,
                # the token's id (an id, not a secret: Access lists it) lets the Connect page know that token's requests
                "approved": None if a is None else {"token_id": a.token_id, "name": a.name, "scopes": a.scopes, "networks": a.cidrs,
                                                    "expires_s": a.expires_s, "expires_on": a.expires_on, "replace": a.replace_id is not None,
                                                    "by": a.by, "collect_by": a.collect_by}}


def norm_code(text: str | None) -> str:
    """A code as typed: upper case, without spaces or dashes."""
    return re.sub(r"[\s-]", "", str(text or "")).upper()


def lan_subnet(ip: str, networks, *, proxied: bool, trusted: frozenset, startos: bool) -> str | None:
    """The LAN network a request came from, when that is a real LAN address, else None (only that address is offered).

    Real: it arrived straight from the client (not through the proxy port, nor from a trusted proxy's own address), on a
    server that sees its LAN (not inside StartOS's container, whose interfaces are its bridge), from an address in one
    of this machine's LAN interfaces' networks: a private IPv4 network, or an IPv6 /64 or narrower.  A request through a
    tunnel, a proxy on the server or its internal bridge comes from an address whose "subnet" would be all such traffic."""
    if proxied or startos or ip in trusted:
        return None
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified:
        return None
    for n in networks:
        if n.version != a.version or a not in n or n.prefixlen == n.max_prefixlen:
            continue
        if (a.version == 4 and not n.is_private) or (a.version == 6 and n.prefixlen < 64):
            continue
        return str(n)
    return None


def host_network(ip: str) -> str:
    return str(ipaddress.ip_network(ip))


class Pairing:
    def __init__(self, pepper: bytes):
        self.pepper = pepper
        self.window: Window | None = None
        self.requests: dict[str, Request] = {}
        self.asks: dict[str, collections.deque] = {}
        self.collects: dict[str, collections.deque] = {}

    # ---------------------------------------------------------------------------------------------------- the window
    def is_open(self, now: float) -> bool:
        return self.window is not None and now < self.window.until

    def answers(self, now: float) -> bool:
        """Whether collecting is answered: while a window is open, or while a request still has something to tell its
        computer (an approved token not yet collected, a refusal not yet told).  Otherwise both endpoints answer 403."""
        return self.is_open(now) or any(r.state != "waiting" for r in self.requests.values())

    def open(self, now: float, seconds: float, by: str, multi: bool) -> Window:
        seconds = max(1.0, min(WINDOW_MAX_S, float(seconds)))
        if self.is_open(now):
            # opened again: the same window, for its new length from now (still ten minutes at most)
            self.window.until, self.window.by, self.window.multi = now + seconds, by, multi
        else:
            self.window = Window(now, now + seconds, by, multi)
        return self.window

    def close(self, now: float) -> list[Request]:
        """Close the window: its waiting requests end (their computers are told so once, if they ask in time).  Approved
        tokens stay collectable for their two minutes."""
        self.window = None
        dropped = []
        for r in self.requests.values():
            if r.state == "waiting":
                r.state, r.gone_at = "expired", now
                dropped.append(r)
        return dropped

    # -------------------------------------------------------------------------------------------------------- asking
    def _hit(self, table: dict, key: str, now: float, limit: int) -> float | None:
        """A sliding minute per key: None when allowed (and counted), else the seconds until it would be."""
        dq = table.setdefault(key, collections.deque())
        while dq and dq[0] <= now - 60:
            dq.popleft()
        if len(dq) >= limit:
            return max(1.0, 60 - (now - dq[0]))
        dq.append(now)
        if len(table) > 4096:
            for k in [k for k, v in table.items() if not v or v[-1] <= now - 60]:
                table.pop(k, None)
        return None

    def ask(self, now: float, ip: str, body: dict, *, subnet: str | None, app: str, host: str) -> tuple[Request, str]:
        """A computer asks.  Returns the request and its secret (only its HMAC is kept), or raises PairError."""
        if not self.is_open(now):
            raise PairError(403, "pairing_closed", "pairing is not open on this server: in the Outcrop console choose "
                            "Connect, then Pair a device (or run outcrop pair open on the server)")
        key = policy.addr_key(ip)
        wait = self._hit(self.asks, key, now, ASK_PER_MIN)
        if wait is not None:
            raise PairError(429, "rate_limit_exceeded", f"at most {ASK_PER_MIN} pairing requests a minute from one "
                            "address", wait)
        try:
            name = tokens.check_name(body.get("name") if isinstance(body.get("name"), str) else "")
        except tokens.TokenError as e:
            raise PairError(400, "invalid_name", f"name: {e}") from None
        wants = body.get("wants", ["inference"])
        if (not isinstance(wants, list) or not wants or not all(isinstance(w, str) for w in wants)
                or len(wants) > len(WANTS) or len(set(wants)) != len(wants)):
            raise PairError(400, "invalid_wants", "wants is a list: \"inference\", \"web\" for the web tools, and "
                            "\"switch\" to switch the server's model")
        bad = [w for w in wants if w not in WANTS]
        if bad:
            raise PairError(400, "invalid_wants", f"{bad[0][:40]!r} cannot be asked for by pairing: ask for inference "
                            "and, if you need them, web and switch")
        wants = [w for w in WANTS if w in wants]
        waiting = [r for r in self.requests.values() if r.state == "waiting"]
        if len(waiting) >= WAITING_MAX:
            raise PairError(429, "pairing_full", f"{WAITING_MAX} computers are already waiting for approval; ask again "
                            "once the console has approved or rejected them", 10)
        if sum(r.key == key for r in waiting) >= WAITING_PER_ADDR:
            raise PairError(429, "pairing_full", f"{WAITING_PER_ADDR} requests from this address are already waiting "
                            "for approval", 10)
        secret = secrets.token_urlsafe(32)                 # 256 bits
        taken = {r.code[:4] for r in self.requests.values()}
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            if code[:4] not in taken:
                break
        rid = "pr_" + secrets.token_hex(12)
        r = Request(rid, self._hmac(secret), code, name, wants, ip, key, subnet, app, host, now)
        self.requests[rid] = r
        return r, secret

    def _hmac(self, secret: str) -> str:
        return hmac.new(self.pepper, ("pairing:" + secret).encode(), hashlib.sha256).hexdigest()

    # ---------------------------------------------------------------------------------------------------- collecting
    def collect(self, now: float, ip: str, body: dict) -> Request:
        """A computer collects: its request when the id, the secret and the address are right; PairError otherwise.  A
        wrong secret, an unknown id, another address and a request already collected all get the same 404.  Only such
        failures count against the address's budget (COLLECT_FAILS_PER_MIN): a right collection is never refused by it,
        so another device on the same IPv6 /64 guessing away cannot keep a computer from its token."""
        if not self.answers(now):
            raise PairError(403, "pairing_closed", "nothing is waiting to be collected on this server (the window "
                            "closed, the request ended or the server restarted): start pairing again")
        key = policy.addr_key(ip)
        rid, secret = body.get("id"), body.get("secret")

        def nothing() -> PairError:
            wait = self._hit(self.collects, key, now, COLLECT_FAILS_PER_MIN)
            if wait is not None:
                return PairError(429, "rate_limit_exceeded", f"at most {COLLECT_FAILS_PER_MIN} failed collections a "
                                 "minute from one address", wait)
            return PairError(404, "not_found", "no such pairing request (a wrong id or secret, another address, or one "
                             "already collected): start pairing again if it was yours")
        if not isinstance(rid, str) or not isinstance(secret, str) or len(secret) > 128:
            raise nothing()
        r = self.requests.get(rid)
        if r is None or r.key != key:
            raise nothing()
        if now - r.last_collect < COLLECT_EVERY_S:
            raise PairError(429, "rate_limit_exceeded", "collect once a second at most", COLLECT_EVERY_S - (now - r.last_collect))
        r.last_collect = now
        if not hmac.compare_digest(r.secret_hmac, self._hmac(secret)):
            raise nothing()
        if r.approval is not None and r.approval.exact and ip != r.ip:
            # approved for its address alone: collected from that address, as the token will be used from it
            raise nothing()
        return r

    def forget(self, r: Request) -> None:
        self.requests.pop(r.id, None)

    # ----------------------------------------------------------------------------------------------------- approving
    def find(self, ref: str) -> Request | None:
        """A request by its id, its whole code (outcrop pair approve) or the first half of it (the list shows that)."""
        if ref in self.requests:
            return self.requests[ref]
        c = norm_code(ref)
        for r in self.requests.values():
            if c and (c == r.code or c == r.code[:4]):
                return r
        return None

    @staticmethod
    def code_matches(r: Request, typed: str, whole: bool = False) -> bool:
        c = norm_code(typed)
        want = r.code if whole else r.code[4:]
        return len(c) == len(want) and hmac.compare_digest(c.encode(), want.encode())

    # ---------------------------------------------------------------------------------------------------------- time
    def tick(self, now: float) -> tuple[Window | None, list[Request], list[Request]]:
        """What has run out: the window (returned when it closed now), the waiting requests it took with it, and the
        approved tokens nobody collected in time (the gateway revokes them; each stays, expired and without its token,
        for GONE_KEEP_S, so its computer is told once with a 410)."""
        closed, dropped = None, []
        if self.window is not None and now >= self.window.until:
            closed = self.window
            dropped = self.close(now)
        uncollected = []
        for r in list(self.requests.values()):
            if r.state == "approved" and r.approval and now >= r.approval.collect_by:
                uncollected.append(r)
                r.state, r.gone_at, r.approval.plaintext = "expired", now, ""
            elif r.state in ("rejected", "expired") and r.gone_at is not None and now - r.gone_at >= GONE_KEEP_S:
                self.forget(r)
        return closed, dropped, uncollected

    def public(self, now: float) -> dict:
        w = self.window if self.is_open(now) else None
        return {"open": w is not None, "until": w.until if w else None, "opened_at": w.opened_at if w else None,
                "by": w.by if w else None, "multi": w.multi if w else False, "max_s": WINDOW_MAX_S,
                "requests": [r.public(now) for r in sorted(self.requests.values(), key=lambda r: r.created_at)
                             if r.state in ("waiting", "approved")]}
