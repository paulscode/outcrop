"""outcrop-gateway: checks an API token on every request to ports 8080 and 11434, then passes it to Strata (or to the Ollama bridge)
on loopback with the internal key, streams the answer back, and records what happened.

Raw ASGI (served by uvicorn), so streaming, disconnects and timeouts are under direct control:
  - a client that hangs up closes the upstream connection at once, so Strata cancels the work;
  - nothing times out while Strata reads a long prompt (a 1M-token prompt sends nothing for two hours when not streamed);
  - writing to a client that stopped reading gives up after 60 s.
"""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

from ..common import apps, cafile, config, db, policy, tokens
from ..common.policy import INFERENCE, OLLAMA, OPENAI, PAIR, PUBLIC, SELF, TELEMETRY
from . import bodies, pairing, status, streams
from .state import DenyLog, Hold, Hub, Limits, Recorder, Settings, Store, json_dumps

log = logging.getLogger("outcrop.gateway")

HOP = {b"connection", b"keep-alive", b"proxy-connection", b"te", b"trailer", b"transfer-encoding", b"upgrade"}
DROP_REQ = HOP | {b"host", b"authorization", b"x-api-key", b"cookie", b"proxy-authorization", b"content-length", b"expect",
                  b"x-forwarded-for", b"x-forwarded-proto", b"x-forwarded-host", b"forwarded", b"x-real-ip", b"origin"}
DROP_RESP = HOP | {b"server", b"date", b"set-cookie"}
MAX_HEADER_BYTES = 64 << 10
WRITE_TIMEOUT = 60.0
BODY_IDLE_S = 30.0          # the longest wait for the next piece of a request body
BODY_TOTAL_S = 300.0        # the longest a whole request body may take to arrive
SMALL_BODY = 1 << 20        # the body limit for routes that do not take a conversation (admin, Ollama's /api/show, MCP)
INLINE_PARSE = 1 << 20      # bodies up to this size are read on the event loop; larger ones on a thread, one at a time
BIG_BODY_KINDS = policy.GENERATING | {"count", "images"}
STATUS_FETCH_S = 2.0        # the status endpoint's reading of the engine's /metrics and /v1/telemetry gives up after this
STATUS_WAIT_S = STATUS_FETCH_S + 0.5    # its callers wait for it this long at most: longer than the reading may take, so
                                        # that it always lands first, fresh or empty, and none gets an older one instead
STATUS_USE_S = 60.0         # asking for the status is noted as a use of the token at most this often
CA_PATH = "/v1/outcrop/ca.crt"  # the CA that signs the API's HTTPS port, public
CONSOLE_TLS_S = 30.0        # /health looks again this often whether the console has its certificate (Gateway._console_tls)
RELEARN_S = 5.0             # a stale running preset is learnt again by the probe at most this often (Gateway._probe)
# an app asks to switch the model (POST /v1/outcrop/switch, Gateway._switch_ask)
SWITCH_EVERY_S = 60.0       # one switch a token at most this often (a refusal does not count)
SWITCH_TRIES_PER_MIN = 10   # asks a minute from one token, refused or not; then 429
SWITCH_PENDING_S = 30.0     # a request the console has not taken in this long is no longer waited for (the console's
                            # SwitchRequests gives it up at the same age)
SWITCH_KEEP_S = 600.0       # a token's last request stays in its status (you.switch_request) this long
SWITCH_BODY_MAX = 1024      # bytes


class ClientGone(Exception):
    pass


@dataclass
class Flight:
    """One request in progress."""
    rid: str
    listener: str
    method: str
    path: str
    route: policy.Route
    client_ip: str
    user_agent: str
    app: str
    decision: policy.Decision
    started_at: float
    token_id: str | None = None
    token_name: str | None = None
    model: str | None = None
    stream: bool | None = None
    held_ms: float = 0.0
    forwarded_at: float | None = None
    first_byte_at: float | None = None
    status: int | None = None
    bytes_in: int = 0
    bytes_out: int = 0
    parser: streams.Parser | None = None
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_reason: str = ""
    cancel_by: str = "the server's administrator"       # who cancelled it, for its client (Gateway.cancel)
    response_started: bool = False
    outcome: str | None = None
    error: str | None = None
    phase: str = "waiting"
    last_progress: float = 0.0
    words_seq: int = 0          # the parser's words last sent to the console (request.text)
    last_words: float = 0.0
    capture_req: bytes | None = None
    capture_resp: bytearray | None = None
    retry_ok: bool = False      # a refused connection to Strata may wait in the hold and try once more
    body: bytes | None = None   # the request body, until Strata (or the bridge) has it
    budget: int = 0             # its bytes in the gateway's body budget, given back with the body
    conversation: str | None = None     # the client's prompt_cache_key (bodies.cache_key), for the status endpoint
    held_since: float | None = None     # held now, since then
    noted: bool = False                 # among the recent conversations (Gateway._note_conversation)
    removed_billing: bool = False       # Claude Code's billing line was dropped from its system prompt (bodies.py)

    def public(self) -> dict:
        s = self.parser.stats if self.parser else None
        return {"rid": self.rid, "listener": self.listener, "method": self.method, "path": self.path[:300],
                "client_ip": self.client_ip, "app": self.app, "token_id": self.token_id, "token": self.token_name,
                "auth": self.decision.mode, "model": self.model, "stream": self.stream, "started_at": self.started_at,
                "first_token_at": s.first_token_at if s else None, "answer_at": s.answer_at if s else None,
                "tokens": s.tokens_so_far if s else 0, "phase": self.phase, "held_ms": self.held_ms,
                "kind": self.route.kind}


def norm_ip(ip: str | None) -> str:
    if not ip:
        return ""
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        return str(a.ipv4_mapped)
    return str(a)


def client_ip(peer: str | None, headers: dict[str, str], proxied: bool, trusted: frozenset[str]) -> str:
    """The client's address: the TCP peer, except on the port behind a reverse proxy (gateway.proxied_port) when the peer is
    one of the trusted proxies.  Then it is the last X-Forwarded-For entry, the one that proxy wrote (StartOS's replaces
    whatever the client sent).  Forwarded and X-Real-IP are never read: StartOS passes a client's Forwarded through."""
    ip = norm_ip(peer)
    if not proxied or ip not in trusted:
        return ip
    last = (headers.get("x-forwarded-for") or "").split(",")[-1].strip()
    try:
        ipaddress.ip_address(last.split("%", 1)[0])
    except ValueError:
        return ip                    # nothing usable: the proxy itself
    return norm_ip(last)


def error_body(dialect: str, status: int, message: str, code: str | None = None) -> bytes:
    if dialect == policy.D_ANTHROPIC:
        t = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error", 404: "not_found_error",
             405: "invalid_request_error", 409: "invalid_request_error", 413: "request_too_large",
             429: "rate_limit_error"}.get(status, "api_error")
        return json_dumps({"type": "error", "error": {"type": t, "message": message}})
    if dialect == policy.D_OLLAMA:
        return json_dumps({"error": message})
    t = {401: "authentication_error", 403: "permission_error", 404: "not_found_error", 429: "rate_limit_error",
         413: "invalid_request_error", 400: "invalid_request_error", 405: "invalid_request_error",
         409: "invalid_request_error"}.get(status, "server_error")
    c = code or {401: "invalid_api_key", 403: "forbidden", 404: "not_found", 429: "rate_limit_exceeded",
                 503: "unavailable"}.get(status)
    return json_dumps({"error": {"message": message, "type": t, "code": c}})


class Gateway:
    def __init__(self, net: config.Net, *, db_path=None, pepper: bytes | None = None, upstream_key: str | None = None,
                 strata_url: str | None = None, bridge_url: str | None = None, ports: dict | None = None,
                 searx_url: str | None = None, fetch_sock=None):
        self.net = net
        self.store = Store(db_path or config.DB_PATH)
        self.pepper = pepper if pepper is not None else tokens.load_pepper()
        self.upstream_key = upstream_key if upstream_key is not None else config.upstream_key(create=True)
        self.strata_url = (strata_url or net.strata_url).rstrip("/")
        self.bridge_url = (bridge_url or net.bridge_url).rstrip("/")
        self.upstream_host = self.strata_url.split("://", 1)[-1].encode()
        # local port -> listener
        self.ports = ports or {net.openai_port: OPENAI, net.ollama_port: OLLAMA,
                               **({net.https_port: OPENAI} if net.https_port else {}),
                               **({net.proxied_port: OPENAI} if net.proxied_port else {})}
        self.proxied_ports = frozenset({net.proxied_port} - {0})
        self.trusted_proxies = frozenset(norm_ip(x) for x in net.trusted_proxies)
        self.tokens = tokens.TokenCache(self.pepper)
        self.settings = Settings()
        self.names: set[str] = set()
        self.hub = Hub()
        self.hold = Hold()
        self.limits = Limits()
        self.denylog = DenyLog()
        self.inflight: dict[str, Flight] = {}
        self.held = 0
        self.started_at = time.time()
        self.health: dict = {}
        self.preset: str | None = None
        # the running preset may have changed since it was learnt (the engine stopped, or a hold was released): learnt
        # again before a request's model is checked against it (_wrong_model)
        self._preset_stale = True
        self._relearn_at = float("-inf")           # when the probe last tried to learn a stale preset (monotonic)
        self._engine_models: list[dict] = []        # the engine's own /v1/models entries, as last learnt
        # the switch in progress as the console tells it (Control /switch), and the last one that ended (the switches
        # table): the status's engine.switch and engine.last_switch
        self.switch: dict | None = None
        self.last_switch: dict | None = None
        # apps' requests to switch (the switch_requests table, as last read, and as written here): each token's last one
        # of the last SWITCH_KEEP_S, {id, to, from, at, state, reason}; and each token's asks of the last minute
        self.switch_asks: dict[str, dict] = {}
        self._switch_tries: dict[str, list[float]] = {}
        self.counts = {"requests": 0, "denied": 0, "errors": 0}
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=60.0, pool=10.0),
            limits=httpx.Limits(max_connections=512, max_keepalive_connections=0),
            trust_env=False, follow_redirects=False)
        self.recorder = Recorder(self.store, self._fetch_metrics, self.hub)
        from .webmcp import WebMCP
        self.webmcp = WebMCP(searx_url, fetch_sock, store=self.store)
        self.tasks: list[asyncio.Task] = []
        self.db_ok = True
        self._dv = None
        self.capture_count = 0
        self.body_inflight = 0                      # bytes of request bodies held in memory now
        self._parse_lock = asyncio.Semaphore(1)     # large bodies are parsed one at a time (memory)
        self._lan: list[str] | None = None          # this machine's LAN addresses, read once at start
        self._probe_fails = 0
        # the status endpoint (gateway/status.py): the engine's state and since when, the engine's /metrics and
        # /v1/telemetry as last read (at most once a second), and what is kept between requests
        self._state = ("", self.started_at)
        self._view = status.Reading()
        self._view_at = float("-inf")                   # when the last reading finished (monotonic)
        self._view_task: asyncio.Task | None = None     # the reading under way, shared by every caller
        self.speeds = status.Speeds()
        self.recent = status.Recent()
        self.presets = status.Presets()
        self.parking = status.Parking()
        self._status_used: dict[tuple, float] = {}  # (token id, address) -> when asking was last noted as a use
        # pairing (gateway/pairing.py): all in memory; one change at a time (approving writes a token meanwhile)
        self.pairing = pairing.Pairing(self.pepper)
        self._pair_lock = asyncio.Lock()
        self._lan_nets: list = []                   # this machine's LAN networks, read once at start (pairing's subnet)
        self.startos = os.environ.get("OUTCROP_PLATFORM") == "startos"
        # HTTPS for apps: the gateway's own TLS port runs when it has the console's certificate (as __main__ decides), or
        # StartOS's proxy serves it (https_public_port); the CA apps need for it, read again when its file changes
        self.https_live = bool(net.https_port and (config.TLS_DIR / "server-chain.pem").exists()
                               and (config.TLS_DIR / "server.key").exists())
        self._cafile = cafile.CAFile()
        self._console_tls_ok, self._console_tls_at = False, float("-inf")     # _console_tls

    # ---------------------------------------------------------------------------------------------------------- startup
    async def start(self) -> None:
        await self.store.call(self.store.open)
        self._lan = await asyncio.to_thread(config.lan_addresses)
        self._lan_nets = await asyncio.to_thread(config.lan_networks)
        await self._revoke_unpaired()
        self._dv = await self.store.call(self.store.data_version)
        await self.reload()
        await self._probe()
        for name, fn in (("poll_db", self._poll_db), ("probe", self._probe_loop), ("flush", self.recorder.flush_loop),
                         ("match", self.recorder.match_loop), ("tick", self._tick)):
            self.tasks.append(asyncio.create_task(self._supervise(name, fn), name=f"gateway-{name}"))
        log.info("gateway ready: %d tokens, auth %s, upstream %s, bridge %s", len(self.tokens.by_id),
                 "open" if self.settings.open else "enforced", self.strata_url, self.bridge_url)

    async def _supervise(self, name: str, fn) -> None:
        """A background loop that fails is logged and started again, never lost without a word."""
        while True:
            try:
                await fn()
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the gateway's %s loop failed; starting it again", name)
                await asyncio.sleep(1.0)

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        with contextlib.suppress(Exception):
            await self.recorder.flush()
            # whatever still waits for a match goes in as it is
            self.recorder.ready += self.recorder.pending
            self.recorder.pending = []
            await self.recorder.flush()
        await self.client.aclose()
        self.store.close()

    async def reload(self) -> bool:
        def load():
            con = self.store.open()
            cache = tokens.TokenCache(self.pepper)
            cache.load(con)
            st = Settings.from_db(con)
            cap = 0
            c = st.capture
            if c.get("enabled") and c.get("started_at"):
                cap = con.execute("SELECT count(*) FROM request_bodies WHERE created_at >= ?",
                                  (c["started_at"],)).fetchone()[0]
            last = con.execute("SELECT to_preset, ended_at, by, ok, error FROM switches WHERE ended_at IS NOT NULL "
                               "ORDER BY ended_at DESC LIMIT 1").fetchone()
            last = {"to": last[0], "at": last[1], "by": last[2], "ok": bool(last[3]),
                    "error": status.short_error(last[4]) if not last[3] else None} if last else None
            asks = {r["token_id"]: {"id": r["id"], "to": r["preset"], "from": r["from_preset"], "at": r["at"],
                                    "state": r["state"], "reason": r["reason"]}
                    for r in con.execute("SELECT * FROM switch_requests WHERE at > ? ORDER BY id",
                                         (time.time() - SWITCH_KEEP_S,))}
            return cache, st, cap, last, asks
        try:
            cache, st, cap, last, asks = await self.store.call(load)
        except Exception:
            self.db_ok = False
            log.exception("reading tokens and settings failed; serving from memory")
            self.hub.publish("db.error")
            return False
        self.db_ok = True
        was_open = self.settings.open
        self.tokens, self.settings, self.capture_count, self.last_switch = cache, st, cap, last
        # a request written here after that read (or being written): kept, so a second one cannot pass meanwhile
        now = time.time()
        for t_id, a in self.switch_asks.items():
            if (a["state"] == "waiting" and now - a["at"] < SWITCH_PENDING_S
                    and (a["id"] is None or t_id not in asks or a["id"] > asks[t_id]["id"])):
                asks[t_id] = a
        self.switch_asks = asks
        self.webmcp.configure(st.web_allowed, st.apps_any_link)
        self.names = config.own_host_names(self.net.extra_hosts + st.extra_hosts, lan=self._lan)
        if bool(was_open) != bool(st.open):
            self.hub.publish("auth.mode", mode="open" if st.open else "enforced", until=st.open.until if st.open else None)
        return True

    async def _poll_db(self) -> None:
        """Another process (the console, outcrop) changed tokens or settings: SQLite's data_version moves."""
        while True:
            await asyncio.sleep(1.0)
            await self._poll_once()

    async def _poll_once(self) -> None:
        try:
            dv = await self.store.call(self.store.data_version)
        except Exception:
            if self.db_ok:
                log.exception("the database cannot be read; serving from memory")
                self.hub.publish("db.error")
            self.db_ok = False
            return
        # the version is recorded only once the reload worked, so a failed reload is tried again next second
        if dv != self._dv and await self.reload():
            self._dv = dv

    async def _tick(self) -> None:
        """Once a second: close an open window that has run out (it is also checked on every request), end old holds."""
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            w = self.settings.open
            if w is not None and now >= w.until:
                self.settings.open = None
                self.hub.publish("auth.mode", mode="enforced", until=None, reason="expired")
                try:
                    await self.store.call(self._close_window, w.until)
                except Exception:
                    log.exception("recording the end of the open window failed")
            if self.hold.explicit and self.hold.update():
                self._publish_hold()
            await self._pair_tick(now)
            row = self.denylog.summary(now)
            if row:
                self.recorder.add(row, want_match=False)

    def _close_window(self, until: float) -> None:
        con = self.store.open()
        with db.tx(con):
            cur = db.get_setting(con, "auth.mode")
            if cur.get("mode") == "open" and float(cur.get("until") or 0) <= time.time():
                opened = cur.get("at")
                db.set_setting(con, "auth.mode", {"mode": "enforced"}, by="expiry")
                mins = f" (it was open {(until - opened) / 60:.0f} min)" if opened else ""
                db.add_event(con, "auth.close", "the API closed by itself: tokens are required again" + mins,
                             actor="gateway", details={"reason": "expired", "until": until})
        # _dv is left alone: this connection's own commit does not move data_version, and recording the current value
        # here would swallow another process's change (a revocation) made since the last poll

    async def _probe_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            await self._probe()

    async def _probe(self) -> None:
        up, loaded, h, answered = False, False, {}, False
        try:
            r = await self.client.get(self.strata_url + "/health", timeout=2.0)
            if r.status_code == 200:
                h = r.json()
                if isinstance(h, dict):
                    up, loaded, answered = True, bool(h.get("loaded")), True
                else:
                    h = {}
        except Exception:
            pass
        if answered:
            self._probe_fails = 0
        else:
            self._probe_fails += 1
            if self._probe_fails < 2 and self.hold.strata_up:
                return              # one slow or failed probe (Strata busy) does not close the gate: the next decides
        changed = (up, loaded) != (self.hold.strata_up, self.hold.loaded)
        self.hold.strata_up, self.hold.loaded = up, loaded
        if h:
            self.health = h
        if changed:
            if not loaded:
                self._preset_stale = True
            if loaded:
                await self._learn_preset()
            self.hub.publish("strata", up=up, loaded=loaded, preset=self.preset, images=(self.health or {}).get("images"))
        elif loaded and self._preset_stale and time.monotonic() - self._relearn_at >= RELEARN_S:
            # a hold was let go with the engine up all along (a switch quicker than the probe): learnt again, every
            # RELEARN_S at most until the engine's model list says it
            self._relearn_at = time.monotonic()
            await self._learn_preset()
        if self.hold.update():
            self._publish_hold()
        self._engine_state()                    # notes when the state changed, for the status endpoint's `since`

    async def _learn_preset(self) -> None:
        """The running preset, from the engine's model list: the alias after the colon (strata_presets.render,
        llama_run), and the list itself for the gateway's own answer to /v1/models (_models)."""
        try:
            r = await self.client.get(self.strata_url + "/v1/models", headers=self._up_auth(), timeout=5.0)
            data = [m for m in r.json().get("data", []) if isinstance(m, dict) and isinstance(m.get("id"), str)]
            for m in data:
                if ":" in m["id"] and m.get("alias_of"):
                    self.preset = m["id"].split(":", 1)[1]
                    self._engine_models = data
                    self._preset_stale = False
                    return
        except Exception:
            pass

    def _publish_hold(self) -> None:
        self.hub.publish("hold" if not self.hold.ready.is_set() else "release", reason=self.hold.reason(),
                         waiting=self.held)

    def _up_auth(self) -> dict:
        return {"Authorization": f"Bearer {self.upstream_key}"} if self.upstream_key else {}

    async def _fetch_metrics(self) -> dict | None:
        try:
            r = await self.client.get(self.strata_url + "/metrics", headers=self._up_auth(), timeout=5.0)
            if r.status_code == 200:
                return r.json()
        except Exception:
            return None
        return None

    # ---------------------------------------------------------------------------------------------------------- policy
    def decide(self, listener: str, route: policy.Route, ip: str, method: str, raw_headers, h: dict,
               now: float, local_ip: str = "") -> policy.Decision:
        if route.cls == PUBLIC:
            return policy.Decision(True, "public", reason="public")
        try:
            presented_all = policy.credentials(raw_headers)
        except policy.BadCredential as e:
            return policy.Decision(False, "denied", 401, str(e), "bad credential", bad_credential=True)
        # every key presented (two at most) is looked at first, so that one that is no token counts whatever else the
        # request carries: beside a token over its rate limit, or let in
        looks = []
        for cand in presented_all:
            secret = tokens.digest(self.pepper, cand)
            looks.append((cand, secret, self.tokens.check(secret, now)))
        unusable = [self._unusable(cand, lk) for cand, _, lk in looks if lk.status != "ok"]
        bad = unusable[0][2] if unusable else ""       # the reason of the first: the request then counts as a bad key's
        bad_key = next((secret for _, secret, lk in looks if lk.status != "ok"), None)
        if route.cls in (SELF, policy.SWITCH) and unusable:
            # asking about itself, or revoking itself, takes only valid keys: beside another key, a guess would say
            # whether it hit (the status names the token it was taken as)
            u = next((u for u in unusable if u[3] is not None), unusable[0])
            return self._refused(u[0], u[1], u[2], u[3], bad=bad)
        fail: tuple | None = None
        for cand, secret, lk in looks:
            t = lk.token
            this: tuple
            if lk.status == "ok":
                if listener not in t.listeners:
                    port = self.net.ollama_port if listener == OLLAMA else self.net.openai_port
                    this = (403, f"token {t.name!r} is not allowed on port {port}", "listener", t)
                elif not t.allows_ip(ip):
                    this = (403, f"token {t.name!r} is not allowed from {ip}", "network", t)
                elif route.cls == SELF:
                    # any valid token may ask about itself or revoke itself, whatever its scopes, and neither counts
                    # against its own limits (a token allowed one request at a time must be able to ask about that
                    # request, and to revoke itself).  Asking has a limit of its own instead; revoking needs none: it
                    # is done once, and the token is refused from then on
                    if route.kind == "revoke" and self._another_token(presented_all, t, now):
                        return self._refused(400, "two different API keys were sent (Authorization and x-api-key): "
                                             "send only the one to revoke", policy.TWO_KEYS, t)
                    lim = self.limits.check_status(t, now) if route.kind == "status" else None
                    if lim:
                        return self._refused(429, lim[0], policy.OWN_LIMIT, t, lim[1])
                    return policy.Decision(True, "token", reason="token", token=t, secret=secret)
                elif not t.allows_scope(route.cls):
                    this = (403, f"token {t.name!r} does not have the {route.cls} scope", "scope", t)
                elif route.cls == policy.SWITCH:
                    # asking for a switch counts against a limit of its own (Gateway._switch_ask), not the token's: it
                    # runs nothing, and the token's one request at a time may be the one it waits to finish
                    return policy.Decision(True, "token", reason="token", token=t, secret=secret)
                else:
                    lim = self.limits.check(t, now)         # reserves a concurrency slot: handle() gives it back
                    if lim:
                        return self._refused(429, lim[0], policy.OWN_LIMIT, t, lim[1], bad)
                    # let in on this token, beside a key that is no token: the reason says so, and handle() tells the
                    # console, which counts it for the bad-token alert
                    return policy.Decision(True, "token", reason="token" + (f"; {bad}" if bad else ""), token=t,
                                           reserved=True, secret=secret, bad_credential=bool(bad),
                                           bad_key=bad_key if bad else None)
            else:
                this = self._unusable(cand, lk)
            # keep the most telling refusal: a known token's reason over "unknown"
            if fail is None or (fail[3] is None and this[3] is not None):
                fail = this
        # no usable token: open mode, or the token-less Ollama option
        w = self.settings.open
        if route.cls in (INFERENCE, TELEMETRY) and w is not None and w.covers(listener, ip, now):
            no = self._browser_check(method, h, local_ip) or self._anon_limit(ip, now)
            if no:
                no.bad_credential = bool(bad)
                return no
            why = "open" + (f"; {fail[2]}" if fail else "")
            return policy.Decision(True, "open", reason=why)
        if (route.cls == INFERENCE and listener == OLLAMA and self.settings.tokenless
                and policy.ip_in(ip, self.settings.tokenless_nets)):
            no = self._browser_check(method, h, local_ip) or self._anon_limit(ip, now)
            if no:
                no.bad_credential = bool(bad)
                return no
            return policy.Decision(True, "tokenless", reason=f"token-less Ollama option for {ip}")
        if fail:
            return self._refused(fail[0], fail[1], fail[2], fail[3], bad=bad)
        return policy.Decision(False, "denied", 401, "an API key is required: send it as Authorization: Bearer <token>",
                               "missing")

    @staticmethod
    def _unusable(cand: str, lk: tokens.Lookup) -> tuple:
        """The refusal for a key that is no token, or no longer one: (status, message, reason, its token or None)."""
        if lk.status == "unknown":
            return (401, "unknown API key", f"unknown key {policy.unknown_hint(cand)}", None)
        return {"revoked": (401, "this API key was revoked", "revoked", lk.token),
                "expired": (401, "this API key has expired", "expired", lk.token)}.get(
            lk.status, (401, "this API key was replaced by a new one (rotated)", "rotated", lk.token))

    @staticmethod
    def _refused(status: int, message: str, reason: str, token=None, retry_after: float | None = None,
                 bad: str = "") -> policy.Decision:
        """A refusal.  bad: the reason of a credential looked at that is no token, or no longer one; the refusal then
        counts as one of a bad token whatever its own reason (policy.OWN_LIMIT), and names it when it is another's."""
        if bad and bad != reason:
            reason = f"{reason}; {bad}"
        return policy.Decision(False, "denied", status, message, reason, token, retry_after, bad_credential=bool(bad))

    def _another_token(self, presented: list[str], t: tokens.Token, now: float) -> bool:
        """Whether a request's credentials hold a valid token other than t, or two valid keys of t (its current key and
        one rotated away): which of them a revocation would act on must not depend on the headers' order."""
        keys = set()
        for cand in presented:
            lk = self.tokens.lookup(cand, now)
            if lk.status == "ok":
                if lk.token.id != t.id:
                    return True
                keys.add(cand)
        return len(keys) > 1

    def _anon_limit(self, ip: str, now: float) -> policy.Decision | None:
        lim = self.limits.check_anon(ip, now, self.net.open_rpm)
        if lim:
            return policy.Decision(False, "denied", 429, lim[0], "limit", None, lim[1])
        return None

    def _own_ports(self) -> frozenset:
        """The ports a page of this server's own can come from: the gateway's and the console's HTTPS."""
        n = self.net
        return frozenset(p for p in (n.openai_port, n.ollama_port, n.https_port, n.console_port, *self.ports) if p)

    def _browser_check(self, method: str, h: dict, local_ip: str = "") -> policy.Decision | None:
        """While a request needs no token, the browser protections Strata drops with a key are ours to keep.  The address
        the connection arrived on is one of this server's own, so it is always an acceptable Host."""
        names = self.names | {local_ip} if local_ip else self.names
        if not policy.host_allowed(h.get("host"), names):
            return policy.Decision(False, "denied", 403, "this server does not answer to that host name "
                                   "(add it to the gateway's hosts if it is yours)", "host")
        if method not in ("GET", "HEAD") and not policy.origin_allowed(h.get("origin"), h.get("host"), names,
                                                                        self.settings.cors, self._own_ports()):
            return policy.Decision(False, "denied", 403, "requests from other web sites are refused "
                                   "(list the site's origin for CORS if it should be allowed)", "origin")
        if h.get("sec-fetch-site") == "cross-site" and method not in ("GET", "HEAD") and h.get("origin") is None:
            return policy.Decision(False, "denied", 403, "requests from other web sites are refused", "origin")
        return None

    # ------------------------------------------------------------------------------------------------------------ ASGI
    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._lifespan(receive, send)
        if scope["type"] != "http":
            return
        server = scope.get("server") or ("", 0)
        listener = self.ports.get(server[1] if server else 0, OPENAI)
        try:
            await self.handle(listener, scope, receive, send)
        except ClientGone:
            pass

    async def _lifespan(self, receive, send):
        while True:
            m = await receive()
            if m["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif m["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def handle(self, listener: str, scope, receive, send):
        now = time.time()
        method = scope["method"].upper()
        raw = scope.get("raw_path")
        raw_path = raw.decode("latin-1") if raw else scope["path"]
        qs = scope.get("query_string") or b""
        raw_headers = scope.get("headers") or []
        h: dict[str, str] = {}
        size = 0
        for k, v in raw_headers:
            size += len(k) + len(v)
            h[k.decode("latin-1").lower()] = v.decode("latin-1")
        client = scope.get("client")
        server = scope.get("server")
        ip = client_ip(client[0] if client else "", h, bool(server and server[1] in self.proxied_ports), self.trusted_proxies)
        rid = "req_" + secrets.token_hex(6)
        if size > MAX_HEADER_BYTES:
            return await self._plain(send, 431, b'{"error":{"message":"request headers too large"}}', rid)
        route = policy.classify(listener, method, raw_path)
        if route is None:
            status = 405 if policy.known_path(listener, raw_path) else 404
            dialect = policy.D_OLLAMA if listener == OLLAMA and raw_path.startswith("/api/") else policy.D_OPENAI
            msg = "method not allowed" if status == 405 else "not found"
            return await self._error(send, dialect, status, msg, rid, h)
        if route.cls == PAIR or (route.kind == "preflight" and policy.pair_path(raw_path)):
            proxied = bool(server and server[1] in self.proxied_ports)
            local_ip = norm_ip(server[0]) if server and server[0] else ""
            return await self._pair(route, receive, send, h, ip, rid, now, local_ip, listener, method, raw_path, proxied)
        if route.kind == "preflight":
            return await self._preflight(send, h, rid, listener, raw_path)
        ua = h.get("user-agent", "")
        app = apps.recognize(ua, h)
        local_ip = norm_ip(server[0]) if server and server[0] else ""
        decision = self.decide(listener, route, ip, method, raw_headers, h, now, local_ip)
        if decision.allowed and decision.bad_credential:
            # let in on a valid token, beside a key that is no token: the console counts each different such key once,
            # by its HMAC, for an alert of its own, so keys cannot be guessed unseen beside one's own token, and an app
            # that sends one foreign key beside its token (the Anthropic SDK sends both headers when both are set)
            # sets off nothing.  Allowed: not shown as a refused request
            self.hub.publish("auth.fail", rid=rid, ip=ip, app=app, path=raw_path.split("?")[0], listener=listener,
                             status=None, reason=decision.reason, token=getattr(decision.token, "name", None),
                             bad_credential=True, allowed=True, bad_key=(decision.bad_key or "")[:16])
        if not decision.allowed:
            self.counts["denied"] += 1
            tok = decision.token
            self.hub.publish("auth.fail", rid=rid, ip=ip, app=app, path=raw_path.split("?")[0], listener=listener,
                             status=decision.status, reason=decision.reason, token=getattr(tok, "name", None),
                             bad_credential=decision.bad_credential)
            if self.denylog.allow(ip, now):
                self.recorder.add({"rid": rid, "started_at": now, "ended_at": now, "listener": listener, "client_ip": ip,
                                   "user_agent": ua[:300], "app": app, "token_id": getattr(tok, "id", None),
                                   "auth": "denied", "auth_reason": decision.reason, "method": method,
                                   "path": raw_path.split("?")[0][:300], "route_class": route.cls,
                                   "status": decision.status, "outcome": "denied"}, want_match=False)
            extra = []
            if decision.status == 401:
                extra.append((b"www-authenticate", b'Bearer realm="outcrop"'))
            if decision.retry_after:
                # whole seconds, and never 0: a client told 0 asks again at once, and is refused again
                extra.append((b"retry-after", str(max(1, math.ceil(decision.retry_after))).encode()))
            if route.kind == "switch" and decision.status == 403 and decision.reason.startswith("scope"):
                # a token without the switch scope: the reason as the status's you.may_switch gives it
                return await self._switch_refuse(send, rid, h, 403, "scope", decision.message + ": the server's "
                                                 "owner can allow this app to switch the model (Tokens, or pairing "
                                                 "again with it), or switch it in the Outcrop console")
            return await self._error(send, route.dialect, decision.status, decision.message, rid, h, extra)
        # only a slot decide() took is given back (the status endpoint takes none)
        reserved = decision.token.id if decision.reserved and decision.token is not None else None
        held_bytes = 0
        try:
            if route.kind == "health":
                return await self._health(send, listener, ip, rid, h)
            if route.kind == "status":
                return await self._status(send, rid, h, decision.token, ip, app)
            if route.kind == "revoke":
                return await self._revoke_self(send, rid, h, decision.token, decision.secret, ip, app)
            if route.kind == "switch":
                return await self._switch_ask(receive, send, rid, h, decision.token, ip, app)
            if route.kind == "home":
                return await self._home(send, h, local_ip, rid)
            if route.kind == "ca":
                return await self._ca_route(send, rid, h)

            # the body: read whole (the gateway needs `stream` and `model`), within the limit, the memory budget and
            # the time limits (a client that sends a body slowly or never cannot hold the connection for ever)
            limit = self.net.body_max_mib << 20
            if route.kind not in BIG_BODY_KINDS:
                limit = min(limit, SMALL_BODY)
            budget = self.net.body_budget_mib << 20
            too_big = f"the request body is over {max(1, limit >> 20)} MiB"
            busy = "the server holds too many large request bodies right now; try again shortly"
            cl = h.get("content-length")
            if cl is not None:
                try:
                    n = int(cl)
                except ValueError:
                    return await self._error(send, route.dialect, 400, "invalid Content-Length", rid, h)
                if n > limit:
                    return await self._error(send, route.dialect, 413, too_big, rid, h)
                if n > 0:
                    if self.body_inflight + n > budget:
                        return await self._error(send, route.dialect, 503, busy, rid, h, [(b"retry-after", b"5")])
                    self.body_inflight += n
                    held_bytes = n
            chunks, total = [], 0
            deadline = time.monotonic() + BODY_TOTAL_S
            while True:
                left = deadline - time.monotonic()
                try:
                    if left <= 0:
                        raise asyncio.TimeoutError
                    m = await asyncio.wait_for(receive(), min(BODY_IDLE_S, left))
                except asyncio.TimeoutError:
                    return await self._error(send, route.dialect, 408, "the request body did not arrive in time",
                                             rid, h, [(b"connection", b"close")])
                if m["type"] == "http.disconnect":
                    return
                b = m.get("body", b"")
                total += len(b)
                if total > limit:
                    return await self._error(send, route.dialect, 413, too_big, rid, h, [(b"connection", b"close")])
                if total > held_bytes:
                    if self.body_inflight + (total - held_bytes) > budget:
                        return await self._error(send, route.dialect, 503, busy, rid, h,
                                                 [(b"retry-after", b"5"), (b"connection", b"close")])
                    self.body_inflight += total - held_bytes
                    held_bytes = total
                chunks.append(b)
                if not m.get("more_body"):
                    break
            body = b"".join(chunks)
            del chunks

            tok = decision.token
            f = Flight(rid=rid, listener=listener, method=method, path=raw_path.split("?")[0], route=route,
                       client_ip=ip, user_agent=ua[:300], app=app, decision=decision, started_at=now,
                       token_id=getattr(tok, "id", None), token_name=getattr(tok, "name", None), bytes_in=len(body))
            f.budget, held_bytes = held_bytes, 0       # from here the budget goes with the body (_drop_body)
            self.inflight[f.rid] = f
            self.counts["requests"] += 1
            try:
                gone = self._key_gone_meanwhile(f)
                if gone:
                    # the key it was let in on stopped while the body arrived (its token revoked, or the key rotated away
                    # or expired), when cancelling the token's requests could not find this one yet: refused, with the
                    # reason the key has now.  Also in open mode, where a request without a usable key would be let in:
                    # this one was let in as the token's.  From here on a cancel reaches it
                    f.outcome, f.status, f.error = "refused", 401, gone
                    return await self._error(send, route.dialect, 401, f.error, rid, h,
                                             [(b"www-authenticate", b'Bearer realm="outcrop"')])
                if method == "POST" and route.kind != "mcp" and body:
                    try:
                        seen = await self._inspect(body, route)
                    except bodies.Refused as e:
                        f.outcome, f.status, f.error = "refused", e.status, str(e)[:300]
                        return await self._error(send, route.dialect, e.status, str(e), rid, h)
                    if seen.removed_mcp:
                        log.info("removed strata_mcp from a request by %s", getattr(tok, "name", None) or ip)
                    if seen.removed_billing:
                        f.removed_billing = True
                        log.debug("%s: dropped Claude Code's billing line from the system prompt", rid)
                    if len(seen.body) > f.budget and not self._budget_more(f, len(seen.body) - f.budget, budget):
                        f.outcome, f.status = "refused", 503
                        return await self._error(send, route.dialect, 503, busy, rid, h, [(b"retry-after", b"5")])
                    body = seen.body
                    f.bytes_in = len(body)
                    f.model, f.stream = seen.model, seen.stream
                    if route.kind in ("chat", "responses"):         # OpenAI's field, in its chat and responses bodies
                        f.conversation = seen.cache_key
                    del seen
                if self._capturing(f):
                    f.capture_req = body[:4 << 20]
                    f.capture_resp = bytearray()
                f.body = body
                del body
                self.hub.publish("request.start", **f.public())
                await self._serve(f, scope, receive, send, h, qs)
            finally:
                self._drop_body(f)
                self.inflight.pop(f.rid, None)
                self._finish(f)
        finally:
            self.body_inflight -= held_bytes
            if reserved:
                self.limits.end(reserved)

    def _key_gone_meanwhile(self, f: Flight) -> str | None:
        """Why the key decide() let request f in on is no longer usable (its token revoked, the key rotated away or past
        its grace, the token expired), or None while it is."""
        if not f.decision.secret:
            return None
        status = self.tokens.check(f.decision.secret).status
        return None if status == "ok" else {"revoked": "this API key was revoked", "expired": "this API key has expired"}.get(
            status, "this API key was replaced by a new one (rotated)")

    def _budget_more(self, f: Flight, n: int, budget: int) -> bool:
        """A body the gateway changed came out n bytes larger than what was counted for it (bodies.dump): count those
        too, if the budget has room; False when it has not."""
        if self.body_inflight + n > budget:
            return False
        self.body_inflight += n
        f.budget += n
        return True

    def _drop_body(self, f: Flight) -> None:
        """The body has been passed on (or the request ended): give its bytes back to the budget and let it go."""
        if f.budget:
            self.body_inflight -= f.budget
            f.budget = 0
        f.body = None

    async def _body_stream(self, f: Flight):
        body = f.body
        yield body
        del body
        self._drop_body(f)                          # written whole to Strata (or the bridge)

    async def _inspect(self, body: bytes, route: policy.Route) -> bodies.Seen:
        """bodies.inspect: on the event loop for a small body, else on a thread, one large body at a time."""
        ollama = route.dialect == policy.D_OLLAMA
        gen = ollama and route.kind in ("ollama-chat", "ollama-generate")
        anthropic = route.dialect == policy.D_ANTHROPIC and route.kind in ("messages", "count")
        if len(body) <= INLINE_PARSE:
            return bodies.inspect(body, ollama, gen, anthropic)
        async with self._parse_lock:
            return await asyncio.to_thread(bodies.inspect, body, ollama, gen, anthropic)

    def _capturing(self, f: Flight) -> bool:
        c = self.settings.capture
        if not c.get("enabled") or f.route.kind not in policy.GENERATING:
            return False
        if c.get("until") and time.time() >= float(c["until"]):
            return False
        if c.get("token_id") and c["token_id"] != f.token_id:
            return False
        tok = f.decision.token
        if getattr(tok, "kind", None) == "console" and c.get("token_id") != f.token_id:
            return False            # the console's own chat and playground: only when capture names that token
        if c.get("max_requests") and self.capture_count >= int(c["max_requests"]):
            return False
        self.capture_count += 1
        return True

    async def _serve(self, f: Flight, scope, receive, send, h: dict, qs: bytes):
        if f.route.kind == "mcp":
            return await self._mcp(f, receive, send, h, f.body or b"")
        if f.route.kind == "models":
            return await self._models(f, send, h)
        retried = False
        while True:
            # wait while a switch or a start is in progress
            if f.route.hold and not self.hold.ready.is_set():
                if not await self._hold_wait(f, receive, send, h):
                    return
            # a request for another model of this server than the one that runs: refused, never a switch (and checked
            # once it is let go after a switch, against the model that runs then)
            if f.route.kind in policy.MODEL_CHECKED and await self._wrong_model(f, send, h):
                return
            upstream = (self.bridge_url if f.route.target == policy.T_BRIDGE else self.strata_url) + f.path
            if qs:
                upstream += "?" + qs.decode("latin-1")
            fwd = [(k, v) for k, v in scope.get("headers") or [] if k.lower() not in DROP_REQ]
            fwd.append((b"host", self.upstream_host if f.route.target == policy.T_STRATA else
                        self.bridge_url.split("://", 1)[-1].encode()))
            if self.upstream_key:
                fwd.append((b"authorization", f"Bearer {self.upstream_key}".encode()))
            fwd.append((b"x-forwarded-for", f.client_ip.encode()))
            fwd.append((b"x-forwarded-proto", b"https" if scope.get("scheme") == "https" else b"http"))
            fwd.append((b"x-request-id", f.rid.encode()))
            origin = h.get("origin")
            if origin:
                # Strata's own page (same origin as this gateway) stays "own" behind the proxy: Strata compares Origin
                # with Host
                same = h.get("host") and origin.rstrip("/").split("://", 1)[-1].lower() == h["host"].lower()
                fwd.append((b"origin", (f"http://{self.upstream_host.decode()}" if same else origin).encode()))
            # Strata refused the connection (it stopped or restarts between two probes): the request waits in the hold
            # like one that arrived a moment later, and is tried once more
            f.retry_ok = not retried and f.route.hold and f.route.target == policy.T_STRATA
            await self._forward(f, upstream, fwd, receive, send, h)
            if f.outcome != "retry":
                return
            retried = True
            f.outcome = f.status = f.error = None
            self._strata_down()

    async def _wrong_model(self, f: Flight, send, h: dict) -> bool:
        """Refuse request f with a 409 when its body names another model of this server than the one that runs
        (status.find_model): True when it was refused.  docs/CHAT-API.md, "Which model answers"."""
        if not f.model:
            return False
        presets, _ = self.presets.get()
        sid = self.presets.server_id()
        # the engine is asked again only for a request that names one of the server's models (most name the server's
        # own, or anything), and only when the running preset may have changed since it was learnt
        if (self._preset_stale and self.hold.ready.is_set()
                and any(status.find_model(f.model, presets, p["name"], sid) for p in presets)):
            await self._learn_preset()
        # what runs, only while it is known: the engine loaded and its preset learnt since it last changed.  Otherwise
        # the request goes on, as before there were checks (never refused on a guess)
        known = self.hold.strata_up and self.hold.loaded and not self._preset_stale
        want = status.find_model(f.model, presets, self.preset if known else None, sid)
        if want is None:
            return False
        run = next(p for p in presets if p["name"] == self.preset)
        if f.decision.token is None:
            # a request without a token (the API open, the token-less Ollama option): told nothing of the presets
            msg, extra = f"{f.model} is not running on this server", None
        else:
            msg = (f"{f.model} is not running: this server runs {run['name']} ({run['model']}). Switching changes the "
                   "model for everyone: use the Outcrop console, or an app allowed to switch")
            extra = {"running": run["name"], "requested": want["name"]}
        f.outcome, f.status, f.error = "refused", 409, msg[:300]
        body = error_body(f.route.dialect, 409, msg, "model_not_loaded")
        if extra and f.route.dialect in (policy.D_OPENAI, policy.D_RESPONSES):
            body = json_dumps({**json.loads(body), "outcrop": extra})
        f.bytes_out = len(body)
        await self._plain(send, 409, body, f.rid, self._cors_headers(h))
        return True

    async def _models(self, f: Flight, send, h: dict) -> None:
        """GET /v1/models, answered by the gateway itself and never held (docs/CHAT-API.md, "Which model answers"): in
        `data` what answers now, the server's own ID (whatever runs) and the running model's ID and aliases, each with
        `outcrop: {running, preset}`; beside it, `outcrop.available`, the server's other presets with their models.
        Generic apps list `data` only, so their pickers show nothing that would be refused."""
        presets, _ = self.presets.get()
        sid = self.presets.server_id()
        loaded = self.hold.strata_up and self.hold.loaded
        running = self.preset if loaded else None
        run = next((p for p in presets if p["name"] == running), None)
        engine = {m["id"]: m for m in self._engine_models} if loaded else {}
        ids = [sid] + ([n for n in run["names"] if n != sid] if run else [i for i in engine if i != sid])
        main = engine.get(run["model"]) if run else next(iter(engine.values()), None)
        data = []
        for i in ids:
            e = engine.get(i)
            if e is None:
                e = {k: v for k, v in (main or {}).items() if k not in ("id", "alias_of")}
                e = {"id": i, "object": "model", "created": int(self.started_at), "owned_by": "outcrop", **e}
                if main is not None and i == sid:
                    e["alias_of"] = main["id"]                  # the server's own ID: the model that runs now
            data.append(e)
        if f.decision.token is None:
            # a request without a token (the API open, the token-less Ollama option): the list as the engine's was,
            # nothing of the presets
            body = json_dumps({"object": "list", "data": data})
        else:
            data = [{**e, "outcrop": {"running": running is not None, "preset": running}} for e in data]
            can = self.presets.can_run(time.time())
            avail = [{"id": p["model"], "alias": p["alias"], "preset": p["name"], "running": False,
                      "context": p["context"], "at_once": p["at_once"], "can_run": can.get(p["name"], True)}
                     for p in presets if p["name"] != running]
            body = json_dumps({"object": "list", "data": data, "outcrop": {"available": avail}})
        f.status, f.bytes_out = 200, len(body)
        await self._plain(send, 200, body, f.rid, self._cors_headers(h))

    def _strata_down(self) -> None:
        """A connection to Strata was refused: close the gate now rather than at the next probes."""
        self.hold.strata_up = self.hold.loaded = False
        self._probe_fails = max(self._probe_fails, 2)
        if self.hold.update():
            self._publish_hold()

    def _cancel_msg(self, f: Flight) -> str:
        return f"cancelled by {f.cancel_by}{': ' + f.cancel_reason if f.cancel_reason else ''}"

    async def _hold_wait(self, f: Flight, receive, send, h: dict) -> bool:
        """Wait for the gate.  True: go on; False: the request was answered (or its client left)."""
        if self.held >= self.net.max_held:
            f.outcome, f.status = "held_full", 503
            msg = f"the model is not available right now ({self.hold.reason()}) and too many requests wait already"
            await self._error(send, f.route.dialect, 503, msg, f.rid, h, [(b"retry-after", b"10")])
            return False
        f.phase = "held"
        self.held += 1
        self.hub.publish("request.held", rid=f.rid, reason=self.hold.reason())
        t0 = f.held_since = time.time()
        gone = asyncio.create_task(self._wait_disconnect(receive))
        ok = asyncio.create_task(self.hold.wait(self.net.hold_max_s))
        cancel = asyncio.create_task(f.cancel.wait())
        try:
            done, _ = await asyncio.wait({gone, ok, cancel}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.held -= 1
            for t in (gone, ok, cancel):
                if not t.done():
                    t.cancel()
        f.held_ms = round(f.held_ms + (time.time() - t0) * 1000, 1)
        f.held_since = None
        if gone in done:
            f.outcome = "client_gone"
            return False
        if cancel in done:
            f.outcome, f.status = "cancelled", 503
            with contextlib.suppress(Exception):
                await self._error(send, f.route.dialect, 503, self._cancel_msg(f), f.rid, h)
            return False
        if not ok.result():
            if self.hold.active() is not None or not self.hold.strata_up:
                f.outcome = "held_timeout"
                f.status = 503
                msg = f"the model is not available right now ({self.hold.reason()}); try again shortly"
                await self._error(send, f.route.dialect, 503, msg, f.rid, h, [(b"retry-after", b"10")])
                return False
            # Strata answers but says it is not loaded: let it decide (it may load on use)
        f.phase = "waiting"
        return True

    async def _forward(self, f: Flight, upstream: str, fwd, receive, send, h: dict):
        proxy = asyncio.create_task(self._proxy(f, upstream, fwd, send, h))
        gone = asyncio.create_task(self._wait_disconnect(receive))
        cancel = asyncio.create_task(f.cancel.wait())
        try:
            done, _ = await asyncio.wait({proxy, gone, cancel}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (gone, cancel):
                if not t.done():
                    t.cancel()
        if proxy in done:
            exc = proxy.exception()
            if isinstance(exc, ClientGone):
                f.outcome = "client_gone"
            elif exc is not None:
                log.error("passing on %s %s failed", f.method, f.path, exc_info=exc)
                f.outcome, f.error = "error", f"{type(exc).__name__}: {exc}"[:300]
                if not f.response_started:
                    f.status = 502
                    with contextlib.suppress(Exception):
                        await self._error(send, f.route.dialect, 502, "the gateway could not pass this request on",
                                          f.rid, h)
            return
        # the client hung up, or the request was cancelled: close the upstream connection now, so Strata stops
        proxy.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await proxy
        if cancel in done and gone not in done:
            f.outcome = "cancelled"
            msg = self._cancel_msg(f)
            with contextlib.suppress(Exception):
                if not f.response_started:
                    f.status = 503
                    await self._error(send, f.route.dialect, 503, msg, f.rid, h)
                else:
                    tail = self._error_tail(f, msg)
                    if tail:
                        await self._send(send, {"type": "http.response.body", "body": tail, "more_body": True})
                    await self._send(send, {"type": "http.response.body", "body": b"", "more_body": False})
        else:
            f.outcome = "client_gone"

    async def _wait_disconnect(self, receive) -> None:
        while True:
            m = await receive()
            if m["type"] == "http.disconnect":
                return

    async def _proxy(self, f: Flight, url: str, headers, send, h: dict):
        if f.body:
            # sent as a stream with its length, so the moment it has all been written is known: the body leaves the
            # budget then, not at the end of a generation that can last hours (Strata answers only after the prompt)
            headers = [*headers, (b"content-length", str(len(f.body)).encode())]
            content = self._body_stream(f)
        else:
            content = None
        req = self.client.build_request(f.method, url, headers=headers, content=content)
        f.forwarded_at = time.time()
        f.phase = "waiting"
        try:
            resp = await self.client.send(req, stream=True)
            self._drop_body(f)                      # an answer has started (a refused connection keeps it for a retry)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            if f.retry_ok:
                f.outcome = "retry"            # _serve waits in the hold and tries once more
                return
            f.outcome, f.status, f.error = "upstream_down", 503, type(e).__name__
            msg = "the model server is not running (starting, switching or stopped); try again shortly"
            await self._error(send, f.route.dialect, 503, msg, f.rid, h, [(b"retry-after", b"10")])
            return
        except httpx.HTTPError as e:
            f.outcome, f.status, f.error = "error", 502, f"{type(e).__name__}: {e}"[:300]
            await self._error(send, f.route.dialect, 502, "the model server did not answer properly", f.rid, h)
            return
        try:
            f.status = resp.status_code
            ct = resp.headers.get("content-type", "")
            if f.route.kind in policy.GENERATING:
                f.parser = streams.Parser(f.route.dialect, f.route.kind, ct)
                if self._words_live(f):
                    f.parser.words = streams.Words()
            out = [(k, v) for k, v in resp.headers.raw if k.lower() not in DROP_RESP]
            out.append((b"x-request-id", f.rid.encode()))
            out += self._cors_headers(h)
            await self._send(send, {"type": "http.response.start", "status": resp.status_code, "headers": out})
            f.response_started = True
            async for chunk in resp.aiter_raw():
                if not chunk:
                    continue
                if f.first_byte_at is None:
                    f.first_byte_at = time.time()
                    self.hub.publish("request.first_byte", rid=f.rid, at=f.first_byte_at)
                f.bytes_out += len(chunk)
                if f.parser:
                    f.parser.feed(chunk)            # never raises: a parser problem stops parsing, not the answer
                    self._progress(f)
                    if not f.noted and resp.status_code < 400 and status.answered(f):
                        self._note_conversation(f)
                if f.capture_resp is not None and len(f.capture_resp) < (4 << 20):
                    f.capture_resp += chunk[: (4 << 20) - len(f.capture_resp)]
                await self._send(send, {"type": "http.response.body", "body": chunk, "more_body": True})
            await self._send(send, {"type": "http.response.body", "body": b"", "more_body": False})
            f.outcome = f.outcome or ("ok" if resp.status_code < 400 else "error")
        except httpx.HTTPError as e:
            # Strata closed the connection mid-answer (a crash or a restart)
            f.outcome, f.error = "error", f"upstream: {type(e).__name__}"
            with contextlib.suppress(Exception):
                tail = self._error_tail(f, "the model server stopped while answering")
                if tail:
                    await self._send(send, {"type": "http.response.body", "body": tail, "more_body": True})
                await self._send(send, {"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            await resp.aclose()

    def _note_conversation(self, f: Flight) -> None:
        """A generation's conversation among the recent ones (status.Recent), once the engine has started answering it, at
        that moment: by the client's prompt_cache_key, else one per token and app.  A request without a token counts as
        its address's, an IPv6 address's /64 (policy.addr_key): one device can answer from any address of its /64, and
        each would otherwise be a caller of its own, with 32 conversations."""
        f.noted = True
        self.recent.note(f.token_id or ("address", policy.addr_key(f.client_ip)), ("key", f.conversation) if f.conversation
                         else ("app", f.app), time.time())

    def _words_live(self, f: Flight) -> bool:
        """Whether this request's words may be shown live in the console: its token is the console's own, or its owner
        gave it the option (Token.words_live), as the token cache has it now (the option turned off stops them at once)."""
        t = self.tokens.by_id.get(f.token_id) if f.token_id else None
        return t is not None and t.revoked_at is None and t.words_live

    def _words(self, f: Flight, final: bool = False) -> None:
        """The newest words of a request whose words are shown live, to the console (request.text): at most four times
        a second, and only when they moved; once more as it ends.  Kept nowhere: the console passes them to signed-in
        sessions only."""
        w = f.parser.words if f.parser else None
        if w is None:
            return
        now = time.time()
        if not final and (w.seq == f.words_seq or now - f.last_words < 0.25):
            return
        if not self._words_live(f):
            f.parser.words = None
            self.hub.publish("request.text", rid=f.rid, gone=True)
            return
        f.words_seq, f.last_words = w.seq, now
        self.hub.publish("request.text", rid=f.rid, final=final, **w.snapshot())

    def _progress(self, f: Flight) -> None:
        self._words(f)
        s = f.parser.stats
        ph = s.phase
        now = time.time()
        if ph != f.phase or now - f.last_progress >= 1.0:
            f.phase = ph
            f.last_progress = now
            self.hub.publish("request.progress", rid=f.rid, phase=ph, tokens=s.tokens_so_far,
                             think_tokens=s.think_tokens, answer_tokens=s.answer_tokens,
                             first_token_at=s.first_token_at, answer_at=s.answer_at)

    def _error_tail(self, f: Flight, msg: str) -> bytes | None:
        """An error event in the stream's own format, for a stream cut short."""
        ct = f.parser.mode if f.parser else None
        if ct == "sse":
            if f.route.dialect == policy.D_ANTHROPIC:
                return b"event: error\ndata: " + json_dumps({"type": "error", "error": {"type": "api_error",
                                                                                        "message": msg}}) + b"\n\n"
            return b"data: " + json_dumps({"error": {"message": msg, "type": "server_error"}}) + b"\n\n"
        if ct == "ndjson":
            return json_dumps({"error": msg}) + b"\n"
        return None

    async def _send(self, send, msg) -> None:
        try:
            await asyncio.wait_for(send(msg), WRITE_TIMEOUT)
        except (asyncio.TimeoutError, OSError, RuntimeError) as e:
            raise ClientGone() from e

    def _finish(self, f: Flight) -> None:
        end = time.time()
        s = f.parser.close() if f.parser else None
        if f.outcome is None:
            f.outcome = "error" if (f.status or 500) >= 400 else "ok"
        if f.outcome not in ("ok",):
            self.counts["errors"] += 1
        rec = {"rid": f.rid, "started_at": f.started_at, "first_byte_at": f.first_byte_at, "ended_at": end,
               "listener": f.listener, "client_ip": f.client_ip, "user_agent": f.user_agent, "app": f.app,
               "token_id": f.token_id, "auth": f.decision.mode, "auth_reason": f.decision.reason, "method": f.method,
               "path": f.path[:300], "route_class": f.route.cls, "model": f.model, "stream": None if f.stream is None
               else int(f.stream), "status": f.status, "outcome": f.outcome, "held_ms": f.held_ms or None,
               "bytes_in": f.bytes_in, "bytes_out": f.bytes_out, "preset": self.preset, "error": f.error,
               "_forwarded_at": f.forwarded_at}
        if s is not None:
            base = f.forwarded_at or f.started_at
            ttft = (s.first_token_at - base) * 1000 if s.first_token_at else None
            rec.update(prompt_tokens=s.prompt_tokens, output_tokens=s.output_tokens, reused_tokens=s.reused_tokens,
                       ttft_ms=round(ttft, 1) if ttft is not None else None,
                       think_ms=round((s.answer_at - s.first_token_at) * 1000, 1)
                       if s.answer_at and s.first_token_at and s.think_tokens else None,
                       prefill_tok_s=s.prefill_tok_s, decode_tok_s=s.decode_tok_s, drafts_offered=s.drafts_offered,
                       drafts_accepted=s.drafts_accepted, finish=s.finish)
            if s.error and not f.error:
                rec["error"] = s.error[:300]
            if f.outcome == "ok":
                self.speeds.add(self.preset, s, end, f.token_id or "")
        want = (f.route.kind in policy.GENERATING and f.forwarded_at is not None and (f.status or 0) < 400
                and f.route.target in (policy.T_STRATA, policy.T_BRIDGE))
        pub = {k: v for k, v in rec.items() if not k.startswith("_")}
        if f.parser is not None and f.parser.words is not None:
            self._words(f, final=True)
        self.hub.publish("request.end", **pub, token=f.token_name, phase="done")
        self.recorder.add(rec, want_match=want)
        if f.capture_req is not None:
            try:
                import zstandard
                z = zstandard.ZstdCompressor(level=6)
                self.recorder.add_body(f.rid, end, z.compress(f.capture_req), z.compress(bytes(f.capture_resp or b"")))
            except Exception:
                log.exception("capturing a request failed")

    # ---------------------------------------------------------------------------------------------------- local answers
    async def _mcp(self, f: Flight, receive, send, h: dict, body: bytes):
        """The web tools for apps: one JSON-RPC message in, its answer out (gateway/webmcp.py).  A call stops when its
        client hangs up or the token's requests are cancelled (revoke --disconnect)."""
        if f.method != "POST":
            f.status = 405
            return await self._error(send, policy.D_OPENAI, 405, "the MCP endpoint takes POST (Streamable HTTP, no "
                                     "server stream)", f.rid, h, [(b"allow", b"POST")])
        work = asyncio.create_task(self.webmcp.handle(body, f.decision.token, f))
        gone = asyncio.create_task(self._wait_disconnect(receive))
        cancel = asyncio.create_task(f.cancel.wait())
        try:
            done, _ = await asyncio.wait({work, gone, cancel}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in (gone, cancel):
                if not t.done():
                    t.cancel()
        if work not in done:
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await work
            if cancel in done and gone not in done:
                f.outcome, f.status = "cancelled", 503
                await self._error(send, policy.D_OPENAI, 503, self._cancel_msg(f), f.rid, h)
            else:
                f.outcome = "client_gone"
            return
        exc = work.exception()
        if exc is not None:
            log.error("a web tool call failed", exc_info=exc)
            f.status, f.error = 500, f"{type(exc).__name__}: {exc}"[:300]
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": "internal error"}}
            return await self._plain(send, 500, json.dumps(out).encode(), f.rid, self._cors_headers(h))
        status, out = work.result()
        f.status = status
        if out is None:
            await send({"type": "http.response.start", "status": 202,
                        "headers": [(b"content-length", b"0"), (b"x-request-id", f.rid.encode())]})
            await send({"type": "http.response.body", "body": b""})
            return
        data = json.dumps(out).encode()
        f.bytes_out = len(data)
        await self._plain(send, status, data, f.rid, self._cors_headers(h))

    async def _plain(self, send, status: int, body: bytes, rid: str, headers=None):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"x-request-id", rid.encode()), *(headers or [])]})
        await send({"type": "http.response.body", "body": body})

    async def _error(self, send, dialect, status, message, rid, h, extra=None):
        body = error_body(dialect, status, message)
        await self._plain(send, status, body, rid, (extra or []) + self._cors_headers(h))

    def _cors_headers(self, h: dict) -> list:
        o = h.get("origin")
        if o and (o.rstrip("/") in self.settings.cors or "*" in self.settings.cors):
            return [(b"access-control-allow-origin", o.encode()), (b"vary", b"Origin"),
                    (b"access-control-expose-headers", b"x-request-id")]
        return []

    async def _preflight(self, send, h: dict, rid: str, listener: str, raw_path: str):
        o = h.get("origin")
        if o and (o.rstrip("/") in self.settings.cors or "*" in self.settings.cors):
            # DELETE only where a page may need it: a token revoking itself (an app being removed)
            revoke = getattr(policy.classify(listener, "DELETE", raw_path), "kind", None) == "revoke"
            hdrs = [(b"access-control-allow-origin", o.encode()), (b"vary", b"Origin"),
                    (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS" if revoke else b"GET, POST, OPTIONS"),
                    (b"access-control-allow-headers", (h.get("access-control-request-headers") or
                                                       "authorization, content-type, x-api-key").encode()[:1000]),
                    (b"access-control-max-age", b"600"), (b"content-length", b"0"), (b"x-request-id", rid.encode())]
            await send({"type": "http.response.start", "status": 204, "headers": hdrs})
            await send({"type": "http.response.body", "body": b""})
            return
        await self._plain(send, 403, json_dumps({"error": {"message": "this origin is not allowed (CORS)"}}), rid)

    async def _home(self, send, h: dict, local_ip: str, rid: str):
        """GET / on the API ports: to the console's view of Strata's page (HTTPS, a sandboxed origin)."""
        host = policy.host_of(h.get("host")) or local_ip
        if not host or (host not in self.names and host != local_ip):
            host = f"{socket.gethostname().lower()}.local"     # never a redirect to a name this server does not answer to
        if ":" in host:
            host = f"[{host}]"
        port = self.net.console_port
        url = f"https://{host}{'' if port in (443, 0) else f':{port}'}/strata"
        body = (f"Strata's chat page is in the console: {url}\n").encode()
        await send({"type": "http.response.start", "status": 302,
                    "headers": [(b"location", url.encode()), (b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(body)).encode()), (b"x-request-id", rid.encode()),
                                (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    def open_for(self, listener: str, ip: str) -> bool:
        w = self.settings.open
        return w is not None and w.covers(listener, ip, time.time())

    def _engine_status(self) -> str:
        """/health's status: ok, loading, switching or unavailable.  The status endpoint's engine.state is the same (ready
        for ok), so the two never disagree."""
        if not self.hold.strata_up:
            return "unavailable"
        if not self.hold.ready.is_set():
            return "switching" if self.hold.active() else "loading"
        return "ok"

    def _engine_state(self) -> tuple[str, float]:
        """The engine's status and since when: noted at every probe (each second) and every status answer."""
        s = self._engine_status()
        if s != self._state[0]:
            self._state = (s, time.time())
        return self._state

    async def _health(self, send, listener: str, ip: str, rid: str, h: dict):
        hl = self.health or {}
        w = self.settings.open
        is_open = self.open_for(listener, ip)
        # model: the server's own ID, whatever runs (apps pin it, and a request for it is answered by whatever runs);
        # running_model: the ID of the model that runs (qwen3.8-27b for the dense preset), as last known
        body = {"status": self._engine_status(), "service": "strata",
                "model": self.presets.server_id(), "running_model": hl.get("model"), "max_context": hl.get("max_context"),
                "images": hl.get("images", False), "image_generation": hl.get("image_generation", False),
                "loaded": bool(self.hold.loaded and self.hold.ready.is_set()), "api_key": not is_open,
                "auth": "open" if w is not None and time.time() < w.until else "enforced",
                "open_until": datetime.fromtimestamp(w.until).astimezone().isoformat(timespec="seconds")
                if w is not None and time.time() < w.until else None,
                "gateway": config.VERSION, "features": list(status.FEATURES),
                "pairing": "open" if self.pairing.is_open(time.time()) else "closed", "https": self.https_info()}
        own = self._own_host(h)
        console = self.console_url(own)
        if console:
            body["console"] = console
        dashboard = self.startos_url(own)
        if dashboard:
            body["startos"] = dashboard
        await self._plain(send, 200, json_dumps(body), rid, self._cors_headers(h))

    def _own_host(self, h: dict) -> str | None:
        """The request's Host, without its port, when it is one of this server's names, as config.host_key gives it; None
        for no Host or any other.  So nothing this server hands out is built from a name a client made up.  Unlike
        pairing, the address the connection arrived on does not count by itself (a VPN's, a tunnel's or a container
        bridge's, which the console's certificate does not cover)."""
        host = policy.host_of(h.get("host"))
        if not host:
            return None
        key = config.host_key(host)
        return key if key in {config.host_key(n) for n in self.names} else None

    def startos_url(self, host: str | None) -> str | None:
        """/health's `startos`: StartOS's own interface (its dashboard) on `host` (one of this server's names, _own_host),
        only on StartOS and only for the server's own .local name or IP addresses as the package gave them (net.lan_names;
        never a domain or an onion).  By StartOS's convention it is on port 443 there; the SDK does not give its address,
        so this is unverified on a running StartOS (docs/STARTOS.md)."""
        if not (self.startos and host and host in self.net.lan_names):
            return None
        return f"https://{f'[{host}]' if ':' in host else host}/"

    def _console_tls(self) -> bool:
        """Whether the console has its certificate (it serves HTTPS with it), looked at most every CONSOLE_TLS_S rather
        than at every /health: the console makes it at its first start, which can come after the gateway's."""
        now = time.monotonic()
        if now - self._console_tls_at >= CONSOLE_TLS_S:
            self._console_tls_ok = ((config.TLS_DIR / "server-chain.pem").exists()
                                    and (config.TLS_DIR / "server.key").exists())
            self._console_tls_at = now
        return self._console_tls_ok

    def console_url(self, host: str | None) -> str | None:
        """/health's `console`: the web console's address on `host` (one of this server's names, _own_host), or None when
        this server cannot say.  Behind StartOS's proxy, the HTTPS port StartOS assigned to the console's interface for
        that very name (net.console_ports, from the package); a name StartOS did not list gets none, rather than a port
        that may be another's.  Otherwise the console's own HTTPS port, once it has its certificate (as on Ubuntu; the dev
        console's plain HTTP is not known here)."""
        if not host:
            return None
        n = self.net
        if n.console_proxied_port:
            port = n.console_ports.get(host)
        elif self._console_tls():
            port = n.console_port
        else:
            port = None
        if not port:
            return None
        h = f"[{host}]" if ":" in host else host
        return f"https://{h}{'' if port == 443 else f':{port}'}/"

    # ------------------------------------------------------------------------------------------------- the status
    async def _engine_json(self, path: str) -> dict | None:
        """One of the engine's answers as an object, or None: whatever goes wrong in fetching or parsing it (a JSON
        nested too deep to parse raises RecursionError, not a ValueError)."""
        try:
            r = await self.client.get(self.strata_url + path, headers=self._up_auth(), timeout=STATUS_FETCH_S)
            d = r.json() if r.status_code == 200 else None
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    async def _engine_view(self) -> status.Reading:
        """The engine's /metrics and /v1/telemetry for the status endpoint, read with the gateway's own key.  One reading
        at a time, shared by every caller that asks while it runs, and fresh for a second after it finished: so the engine
        is read at most once a second whatever the number of callers.  A caller waits for the reading under way, which
        gives up on the engine after STATUS_FETCH_S, and so gets it fresh, or empty when the engine did not answer in
        time: never the last reading in its place (a caller that stopped waiting at the same moment as the reading got
        figures from long before).  None waits more than STATUS_WAIT_S."""
        if time.monotonic() - self._view_at < 1.0:
            return self._view
        if self._view_task is None:
            self._view_task = asyncio.create_task(self._read_engine())
        try:
            await asyncio.wait_for(asyncio.shield(self._view_task), STATUS_WAIT_S)
        except asyncio.TimeoutError:
            return status.Reading()             # not even then (an event loop held up): nothing rather than old figures
        return self._view

    async def _read_engine(self) -> None:
        """One reading of the engine for _engine_view, all of it within STATUS_FETCH_S (an empty one when the engine is
        down or does not answer in time), with the pairing of the requests in flight worked out once (status.Reading)."""
        try:
            try:
                met = tel = None
                if self.hold.strata_up:
                    with contextlib.suppress(asyncio.TimeoutError):
                        met, tel = await asyncio.wait_for(asyncio.gather(self._engine_json("/metrics"),
                                                                         self._engine_json("/v1/telemetry")),
                                                          STATUS_FETCH_S)
                # only generations: a count of tokens, a web tool call or the model list is not in the engine's queue
                flights = [f for f in self.inflight.values() if f.route.kind in policy.GENERATING]
                met, tel = status.shaped(met, tel)
                if met is not None:
                    self.parking.note(self.preset, met.get("conversation_cache") or {}, time.time())
                reading = status.Reading(met, tel, flights)
            except Exception:
                # whatever goes wrong in reading or parsing the engine's answers: an empty reading, as if the engine had
                # not answered, kept for a second like any other (never an error for every caller, nor the engine read
                # again at every call)
                log.warning("the engine's /metrics or /v1/telemetry could not be read for the status", exc_info=True)
                reading = status.Reading()
            self._view, self._view_at = reading, time.monotonic()
        finally:
            self._view_task = None

    async def _status(self, send, rid: str, h: dict, tok, ip: str, app: str) -> None:
        """GET /v1/outcrop/status (gateway/status.py, docs/CHAT-API.md): the server's state, its queue and capacity, and
        this token's own requests.  Everyone else's requests only as counts."""
        reading = await self._engine_view()
        met, tel = reading.met, reading.tel
        now = time.time()
        # a use of the token (its last use, address and app), but no row in the request log: noted at most once a minute
        # for each address it asks from, so a token that only asks still shows as in use without a write a second, and a
        # copy of it asking from somewhere else shows too
        if now - self._status_used.get((tok.id, ip), float("-inf")) >= STATUS_USE_S:
            if len(self._status_used) >= 1024:          # forget the ones a minute old: they would be noted again anyway
                self._status_used = {k: t for k, t in self._status_used.items() if now - t < STATUS_USE_S}
            self._status_used[(tok.id, ip)] = now
            self.recorder.note_use(tok.id, now, ip, app)
        hl = self.health or {}
        state, since = self._engine_state()
        kind = status.engine_kind(hl, met)
        slots = status.at_once(met, tel)
        presets, default = self.presets.get()
        running = self.preset if self.hold.strata_up and self.hold.loaded else None
        can = self.presets.can_run(now)
        ram = status._num(((met or {}).get("hardware") or {}).get("ram_total")) or status.machine_ram()
        cost = next((p["cost"] for p in presets if p["name"] == self.preset), None)
        mine = sorted((f for f in self.inflight.values() if f.token_id == tok.id and f.route.kind in policy.GENERATING),
                      key=lambda f: f.started_at)
        body = {
            "server": {"version": config.VERSION, "features": list(status.FEATURES)},
            "engine": {"state": "ready" if state == "ok" else state, "reason": self.hold.reason(), "since": since,
                       "preset": self.preset, "model": self.presets.server_id(), "running_model": hl.get("model"),
                       "context": hl.get("max_context"), "images": hl.get("images"), "kind": kind,
                       "switch": self._switch_now(tok.id, now) or self._switch_asked(tok.id, now),
                       "last_switch": self._last_switch(tok.id)},
            "speed": self.speeds.figures(self.preset, now, tok.id),
            "conversations": {"at_once": slots, "kept_ready": status.kept_ready(kind, slots, met, self.parking, now),
                              "cache": status.cache_figures(met, kind, slots, cost),
                              "recent": self.recent.counts(tok.id, now)},
            "queue": status.queue(tel, slots),
            "presets": [{"name": p["name"], "model": p["server_alias"], "model_id": p["model"], "label": p["label"],
                         "summary": p["summary"], "context": p["context"], "running": p["name"] == running,
                         "default": p["name"] == default, "at_once": p["at_once"], "can_run": can.get(p["name"], True),
                         "kept_ready": status.preset_kept_ready(p, ram),
                         "speed": self.speeds.figures(p["name"], now, tok.id, running=p["name"] == self.preset)}
                        for p in presets],
            "you": {"token": {"id": tok.id, "name": tok.name, "scopes": sorted(tok.scopes), "expires_at": tok.expires_at,
                              "networks": [str(n) for n in tok.networks], "rpm": tok.rpm, "concurrency": tok.concurrency},
                    "requests": [self._my_request(f, status.where(f, reading, now), now) for f in mine],
                    # whether this token may switch the server's model now (POST /v1/outcrop/switch): true, or why not,
                    # by the same rules as the switch's refusals; and its last request to, of the last SWITCH_KEEP_S
                    "may_switch": self._may_switch(tok, now, status.queue(tel, slots)),
                    "switch_request": self._my_switch_ask(tok.id, now)},
            "web": {"enabled": bool(tok.allows_scope(policy.WEB) and self.settings.web_allowed)},
        }
        await self._plain(send, 200, json_dumps(body), rid, [(b"cache-control", b"no-store"), *self._cors_headers(h)])

    SWITCH_LAPSE_S = 900        # a switch the console has said nothing of for this long is over (the console stopped)

    def note_switch(self, req: dict) -> None:
        """The console's word on a switch (Control /switch): its phase, or {"done": true} when it ended (the switches
        table then has it, for last_switch)."""
        now = time.time()
        if req.get("done"):
            self.switch = None
            return
        def num(v):
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
        def txt(v):
            return str(v)[:120] if v is not None else None
        self.switch = {"to": txt(req.get("to")), "from": txt(req.get("from")), "started_at": num(req.get("started_at")),
                       "estimate_s": num(req.get("estimate_s")), "phase": status.switch_phase(req.get("phase")),
                       "by": txt(req.get("by")), "noted_at": now}

    def _switch_now(self, token_id: str, now: float) -> dict | None:
        sw = self.switch
        if sw is None or now - sw["noted_at"] > self.SWITCH_LAPSE_S:
            return None
        return {"to": sw["to"], "from": sw["from"], "started_at": sw["started_at"], "estimate_s": sw["estimate_s"],
                "phase": sw["phase"], "by": status.switch_by(sw["by"], token_id)}

    def _last_switch(self, token_id: str) -> dict | None:
        ls = self.last_switch
        if ls is None:
            return None
        return {"to": ls["to"], "at": ls["at"], "by": status.switch_by(ls["by"], token_id), "ok": ls["ok"],
                "error": ls.get("error")}

    # --------------------------------------------------------------------------- an app switches the model (A3)
    # POST /v1/outcrop/switch (docs/CHAT-API.md, "An app switches the model"): a token with the switch scope, while the
    # setting app_switch allows apps to, asks for another preset.  The polite rule: only while nothing runs and no other
    # caller has had an answer in the last RECENT_S; a request is refused rather than queued, and never cancels anyone.
    # The gateway writes it to the switch_requests table; the console takes it within a second (console/schedules.py
    # SwitchRequests), asks again here whether it may (Control /switch/check), and runs it as any switch, recorded as by
    # "token:<id>".

    def _switch_pending(self, now: float, ignore: int | None = None) -> dict | None:
        """An app's request to switch that the console has not taken yet (younger than SWITCH_PENDING_S), with its
        token's ID; `ignore`: that request's ID (the console checking it is no reason to refuse it)."""
        for tid, a in self.switch_asks.items():
            if (a["state"] in ("waiting", "taken") and now - a["at"] < SWITCH_PENDING_S
                    and (ignore is None or a["id"] != ignore)):
                return {**a, "token_id": tid}
        return None

    def _switch_asked(self, token_id: str, now: float) -> dict | None:
        """The status's engine.switch while an app's request waits for the console to take it: its phase is waiting."""
        a = self._switch_pending(now)
        if a is None:
            return None
        return {"to": a["to"], "from": a["from"], "started_at": a["at"], "estimate_s": None, "phase": "waiting",
                "by": status.switch_by(f"token:{a['token_id']}", token_id)}

    def _my_switch_ask(self, token_id: str, now: float) -> dict | None:
        """This token's last request to switch, of the last SWITCH_KEEP_S: what became of it."""
        a = self.switch_asks.get(token_id)
        if a is None or a["id"] is None or now - a["at"] > SWITCH_KEEP_S:
            return None
        state, reason = a["state"], a["reason"]
        if state == "waiting" and now - a["at"] >= SWITCH_PENDING_S:
            state, reason = "expired", "console"        # the console did not take it (it is not running)
        return {"id": a["id"], "to": a["to"], "at": a["at"], "state": state, "reason": reason}

    def _switch_permission(self, tok: tokens.Token) -> tuple[int, str, str] | None:
        """Whether token `tok` may ever switch: None, or (status, reason, message)."""
        if not tok.allows_scope(policy.SWITCH):
            return (403, "scope", f"token {tok.name!r} does not have the switch scope: the server's owner can allow this "
                    "app to switch the model (Tokens, or pairing again with it), or switch it in the Outcrop console")
        if self.presets.app_switch() != "idle":
            return (403, "disabled", "this server does not let apps switch its model: its owner can switch it in the "
                    "Outcrop console, or allow apps to (Apps may switch the model: StartOS's Configure, the console's "
                    "Settings, or outcrop setting app_switch idle)")
        return None

    def _switch_polite(self, token_id: str, now: float, queue: dict | None, ignore: int | None = None,
                       held: bool = False) -> tuple[int, str, str, dict] | None:
        """The polite rule, now: None, or (status, reason, message, what the app may show beside it).  held: asked by
        the app's own switch once it holds new requests, so its own switch and hold are no reason to refuse; a request
        that arrived meanwhile (held, or let through just before) is: it is busy."""
        if not held and (self._switch_now(token_id, now) is not None or self.hold.active() is not None
                         or self._switch_pending(now, ignore) is not None):
            return 409, "switching", "the server is switching its model already: ask again once it is done", {}
        if not (self.hold.strata_up and self.hold.loaded):
            return (409, "not_ready", "the server's engine is not running now (it is starting, or was stopped): ask "
                    "again once it answers", {})
        q = queue or {}
        if (any(f.route.kind in policy.GENERATING for f in self.inflight.values())
                or (q.get("running") or 0) > 0 or (q.get("waiting") or 0) > 0):
            return (409, "busy", "an answer is running on this server, and an app's switch never stops one: ask again "
                    "once nothing runs", {})
        last = self.recent.others_last(token_id, now)
        if last is not None:
            ago = max(1, round((now - last) / 60))
            return (409, "others_recent", f"someone else used this server {ago} minute{'s' if ago != 1 else ''} ago: an "
                    f"app switches the model only when nobody else has used it for {status.RECENT_S // 60} minutes, so "
                    "it does not change under them (the Outcrop console can switch it if they agree)",
                    {"others_last_at": round(last, 1), "retry_at": round(last + status.RECENT_S, 1)})
        return None

    def _may_switch(self, tok: tokens.Token, now: float, queue: dict | None) -> bool | str:
        """The status's you.may_switch: true, or the reason a switch would be refused now (_switch_ask's own rules)."""
        no = self._switch_permission(tok) or self._switch_polite(tok.id, now, queue)
        return True if no is None else no[1]

    async def _switch_refuse(self, send, rid: str, h: dict, status_: int, reason: str, message: str,
                             extra: dict | None = None, retry_after: float | None = None) -> None:
        code = {403: "switch_not_allowed", 400: "invalid_request", 408: "invalid_request", 413: "invalid_request",
                429: "rate_limit_exceeded", 503: "unavailable"}.get(status_, "switch_refused")
        body = json_dumps({**json.loads(error_body(policy.D_OPENAI, status_, message, code)),
                           "outcrop": {"reason": reason, **(extra or {})}})
        headers = [(b"cache-control", b"no-store")]
        if retry_after:
            headers.append((b"retry-after", str(max(1, math.ceil(retry_after))).encode()))
        await self._plain(send, status_, body, rid, headers + self._cors_headers(h))

    async def _switch_ask(self, receive, send, rid: str, h: dict, tok: tokens.Token, ip: str, app: str) -> None:
        """POST /v1/outcrop/switch {"preset": NAME} (or {"model": ID}): 202 once the request is written for the console,
        else a refusal with its reason (403 scope or disabled; 400; 409 same, not_downloaded, boot_only, switching,
        not_ready, busy, others_recent; 429).  Answered here, never held; no Flight, no row in the request log: the
        accepted ones are in the audit log, and the switch in the switches table."""
        now = time.time()
        tries = [t for t in self._switch_tries.get(tok.id, ()) if now - t < 60]
        if len(tries) >= SWITCH_TRIES_PER_MIN:
            self._switch_tries[tok.id] = tries
            return await self._switch_refuse(send, rid, h, 429, "rate", f"at most {SWITCH_TRIES_PER_MIN} switch requests "
                                             "a minute", retry_after=60 - (now - tries[0]))
        if len(self._switch_tries) >= 1024:
            self._switch_tries = {k: v for k, v in self._switch_tries.items() if v and now - v[-1] < 60}
        self._switch_tries[tok.id] = tries + [now]
        body = await self._small_body(receive, h, SWITCH_BODY_MAX)
        if isinstance(body, tuple):
            return await self._switch_refuse(send, rid, h, body[0], "invalid", body[2])
        self.recorder.note_use(tok.id, now, ip, app)
        no = self._switch_permission(tok)
        if no:
            return await self._switch_refuse(send, rid, h, *no)
        presets, default = self.presets.get()
        running = self.preset if self.hold.strata_up and self.hold.loaded else None
        target, why = status.switch_target(body, presets, default, running)
        if target is None:
            return await self._switch_refuse(send, rid, h, 400, "unknown", why)
        name = target["name"]
        # a switch under way, or asked for and not yet taken, comes first: asking for the preset it leaves is not "same"
        if (self._switch_now(tok.id, now) is not None or self.hold.active() is not None
                or self._switch_pending(now) is not None):
            return await self._switch_refuse(send, rid, h, 409, "switching", "the server is switching its model "
                                             "already: ask again once it is done", {"to": name})
        if name == running:
            return await self._switch_refuse(send, rid, h, 409, "same", f"{name} runs already", {"to": name})
        can = self.presets.can_run(now).get(name, True)
        if can is not True:
            # (boot_only: the API's name since Models to keep had "the boot preset's only"; one model kept now)
            reason = "boot_only" if can == status.Presets.ONE_MODEL else "not_downloaded"
            return await self._switch_refuse(send, rid, h, 409, reason, f"{name} cannot run on this server: {can}",
                                             {"to": name})
        reading = await self._engine_view()
        queue = status.queue(reading.tel, status.at_once(reading.met, reading.tel))
        now = time.time()
        # from here to the request's place in switch_asks nothing awaits: two asks at once cannot both pass
        no = self._switch_polite(tok.id, now, queue)
        if no:
            return await self._switch_refuse(send, rid, h, *no)
        mine = self.switch_asks.get(tok.id)
        # a switch made or under way counts; one refused, or never started (another held the lock), does not
        if mine and mine["state"] in ("waiting", "taken", "started", "failed") and now - mine["at"] < SWITCH_EVERY_S:
            return await self._switch_refuse(send, rid, h, 429, "rate", f"one switch a token every {SWITCH_EVERY_S:.0f} "
                                             "seconds at most", retry_after=SWITCH_EVERY_S - (now - mine["at"]))
        ask = {"id": None, "to": name, "from": running, "at": now, "state": "waiting", "reason": None}
        self.switch_asks[tok.id] = ask

        def write() -> tuple[int, float | None]:
            con = self.store.open()
            with db.tx(con):
                cur = con.execute("INSERT INTO switch_requests(preset, from_preset, token_id, at) VALUES(?,?,?,?)",
                                  (name, running, tok.id, now))
                db.add_event(con, "switch.ask", f"an app asked to switch from {running} to {name} (token {tok.id})",
                             actor=f"token:{tok.id}", source=ip, details={"request": cur.lastrowid, "to": name,
                                                                          "from": running, "token_id": tok.id})
            took = sorted(r[0] for r in con.execute(
                "SELECT ended_at - started_at FROM switches WHERE to_preset=? AND from_preset IS NOT to_preset AND ok=1 "
                "AND ended_at IS NOT NULL "
                "ORDER BY started_at DESC LIMIT 5", (name,)))
            return int(cur.lastrowid), (round(took[len(took) // 2], 1) if took else None)
        try:
            ask["id"], est = await self.store.call(write)
        except Exception:
            if self.switch_asks.get(tok.id) is ask:
                del self.switch_asks[tok.id]
            log.exception("writing a switch request failed")
            return await self._switch_refuse(send, rid, h, 503, "unavailable", "the server cannot write its database "
                                             "right now; try again shortly", retry_after=5)
        log.info("token %s asks to switch from %s to %s (request %s)", tok.id, running, name, ask["id"])
        out = {"switch": {"to": name, "from": running, "started_at": now, "estimate_s": est},
               "request": {"id": ask["id"], "state": "waiting"}}
        await self._plain(send, 202, json_dumps(out), rid, [(b"cache-control", b"no-store"), *self._cors_headers(h)])

    async def switch_check(self, req: dict) -> dict:
        """Control /switch/check, the console about to run an app's request: whether its token may switch to that preset
        now, by the same rules as when it asked ({"ok": true}, or {"ok": false, "reason", "message"})."""
        now = time.time()
        t = self.tokens.by_id.get(str(req.get("token_id") or ""))
        if t is None or t.revoked_at or (t.expires_at is not None and t.expires_at <= now):
            return {"ok": False, "reason": "scope", "message": "the token that asked is no longer valid"}
        no = self._switch_permission(t)
        if no:
            return {"ok": False, "reason": no[1], "message": no[2]}
        name = str(req.get("preset") or "")
        presets, _ = self.presets.get()
        if not any(p["name"] == name for p in presets):
            return {"ok": False, "reason": "unknown", "message": f"there is no preset {name[:60]!r} on this server"}
        if self.hold.strata_up and self.hold.loaded and self.preset == name and req.get("held") is not True:
            return {"ok": False, "reason": "same", "message": f"{name} runs already"}
        can = self.presets.can_run(now).get(name, True)
        if can is not True:
            return {"ok": False, "reason": "boot_only" if can == status.Presets.ONE_MODEL
                    else "not_downloaded", "message": f"{name} cannot run on this server: {can}"}
        reading = await self._engine_view()
        queue = status.queue(reading.tel, status.at_once(reading.met, reading.tel))
        ignore = req.get("request_id") if isinstance(req.get("request_id"), int) else None
        no = self._switch_polite(t.id, time.time(), queue, ignore, held=req.get("held") is True)
        if no:
            return {"ok": False, "reason": no[1], "message": no[2]}
        return {"ok": True}

    @staticmethod
    def _my_request(f: Flight, w: dict, now: float) -> dict:
        """One of the caller's requests; w: where it is (status.where), with the engine's figures only when paired."""
        held = f.held_ms + ((now - f.held_since) * 1000 if f.held_since else 0)
        s = f.parser.stats if f.parser else None
        return {"rid": f.rid, "conversation": f.conversation, "phase": w["phase"], "ahead": w["ahead"],
                "started_at": f.started_at, "held_ms": round(held), "reading_for_s": w["reading_for_s"],
                "prompt_tokens": w["prompt_tokens"], "prompt_read": w["prompt_read"],
                "written": max(s.tokens_so_far if s else 0, w["written"])}

    # ------------------------------------------------------------------------------------------ a token revokes itself
    async def _revoke_self(self, send, rid: str, h: dict, tok: tokens.Token, secret: str, ip: str, app: str) -> None:
        """DELETE /v1/outcrop/token (docs/CHAT-API.md): the calling token revokes itself, through tokens.revoke as `outcrop
        token revoke` and the console do, so they all show the same.  Then the gateway forgets it at once: any later
        request with it gets a 401, and its requests in flight are cancelled.  Answered here, like the status: never held,
        no Flight, no row in the request log; the call is noted as the token's last use.

        Called with an old secret, one a rotation replaced (in its grace, or rotated away a moment ago and not read back
        yet), it ends that secret alone (tokens.end_secret): the token and its current secret go on working.  That is
        `fieldbook uninstall` on the computer a token moved from, which must not take the new computer's secret with
        it."""
        now = time.time()

        def write() -> tuple[dict, bool]:
            con = self.store.open()
            cur = tokens.get(con, tok.id)           # by its ID alone (tokens.find would try a token named like it)
            if cur is None:
                raise tokens.TokenError("unknown API key")
            by = f"token:{cur['name']}"
            old = con.execute("SELECT expires_at FROM token_secrets WHERE hmac=?", (secret,)).fetchone()
            if old is None or old["expires_at"] is not None:            # not the token's current secret
                return tokens.end_secret(con, tok.id, secret, by=by, source=ip), True
            return tokens.revoke(con, tok.id, by=by, source=ip, reason="it revoked itself"), False

        try:
            row, secret_only = await self.store.call(write)
        except tokens.TokenError as e:
            # revoked a moment ago by the console or outcrop (or gone), and not read back yet: a 401, as a moment later
            await self.reload()
            return await self._error(send, policy.D_OPENAI, 401, str(e), rid, h,
                                     [(b"www-authenticate", b'Bearer realm="outcrop"')])
        except Exception:
            log.exception("token %r could not revoke itself", tok.name)
            return await self._error(send, policy.D_OPENAI, 503, "the token could not be revoked: the server cannot write "
                                     "its database right now; try again shortly", rid, h, [(b"retry-after", b"5")])
        # from now on no request with it is let in, none still sending its body is passed on (_key_gone_meanwhile), and
        # none of its own keeps running.  Then the reload reads it back: the gateway does not see its own writes in the
        # database's data_version, which moves only for other connections' writes
        if secret_only:
            self.tokens.mark_ended(secret, now)
            n = self.cancel(secret=secret, reason="this request's API key, an old one, revoked itself", by="the gateway")
        else:
            self.tokens.mark_revoked(tok.id, row["revoked_at"])
            n = self.cancel(token_id=tok.id, reason="this request's API key revoked itself", by="the gateway")
        self.recorder.note_use(tok.id, now, ip, app)
        await self.reload()
        log.info("token %r revoked %s from %s; %d request(s) in flight cancelled", row["name"],
                 "one of its old secrets" if secret_only else "itself", ip, n)
        out = {"revoked": True, "name": row["name"], **({"secret_only": True} if secret_only else {})}
        await self._plain(send, 200, json_dumps(out), rid, [(b"cache-control", b"no-store"), *self._cors_headers(h)])

    # ------------------------------------------------------------------------------------------ HTTPS for apps: the CA
    def _ca(self) -> cafile.CA | None:
        """The CA that signs what apps see on the API's HTTPS port: StartOS's root CA behind StartOS (net.https_ca, which
        docker/prepare.sh writes), else the console's private CA, which signs the gateway's own TLS port."""
        if self.net.https_ca:
            return self._cafile.get(Path(self.net.https_ca))
        return self._cafile.get(config.TLS_DIR / "ca.crt") if self.https_live else None

    def https_info(self) -> dict | None:
        """/health's `https`: the API's HTTPS port, and where its CA is when this server can serve it.  None: no HTTPS.
        No fingerprint here: /health travels over plain HTTP too, so the fingerprint comes from the console, outcrop
        console ca, or a pairing's answer."""
        port = self.net.https_public_port or (self.net.https_port if self.https_live else 0)
        if not port:
            return None
        return {"port": port, **({"ca": CA_PATH} if self._ca() is not None else {})}

    def https_details(self) -> dict | None:
        """For the console and outcrop (the control socket): https_info and the CA's fingerprint."""
        info = self.https_info()
        if info is None:
            return None
        ca = self._ca()
        return {**info, "ca": CA_PATH if ca else None, "ca_sha256": ca.sha256 if ca else None,
                "ca_from": ("startos" if self.net.https_ca or self.startos else "console") if ca else None,
                "startos": self.startos or bool(self.net.proxied_port)}

    async def _ca_route(self, send, rid: str, h: dict) -> None:
        """GET /v1/outcrop/ca.crt: the CA certificate, PEM.  Public: a certificate is no secret, and an app compares its
        fingerprint with one it got another way (the console, a pairing's answer) before trusting it."""
        ca = self._ca() if self.https_info() is not None else None
        if ca is None:
            if self.startos or self.net.proxied_port:
                msg = ("this server's HTTPS port uses StartOS's certificate and the server could not read StartOS's root "
                       "CA: trust your StartOS server's root CA instead (download it from StartOS's own interface)")
            else:
                msg = "this server's API has no HTTPS port, so there is no certificate authority for it"
            return await self._plain(send, 404, json_dumps({"error": {"message": msg, "type": "not_found_error",
                                                                      "code": "no_ca"}}), rid, self._cors_headers(h))
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/x-pem-file"), (b"content-length", str(len(ca.pem)).encode()),
                                (b"content-disposition", b'attachment; filename="outcrop-ca.crt"'),
                                (b"cache-control", b"no-cache"), (b"x-request-id", rid.encode()), *self._cors_headers(h)]})
        await send({"type": "http.response.body", "body": ca.pem})

    def _https_for(self, host: str) -> dict | None:
        """What a paired computer needs to move to HTTPS: the address (on the name it paired under), and the CA's
        fingerprint, which it checks the certificate it fetches from CA_PATH against."""
        info = self.https_info()
        if info is None:
            return None
        ca = self._ca()
        k = config.host_key(host)
        if self.startos or self.net.proxied_port:
            # behind StartOS each name has its own HTTPS port (net.https_ports, from the package's interface): the one
            # for the name the computer paired under.  A name StartOS did not list for it (its onion, a public domain)
            # gets none rather than another name's port; with no list at all, the one /health lists
            port = self.net.https_ports.get(k) if self.net.https_ports else info["port"]
            if not port:
                return None
        else:
            # the console's certificate names this server's own names and IPv4 addresses (console/tls.py Names.default),
            # and its CA's name constraints the same: an IPv6 address, or one the connection arrived on that is not
            # among them (a VPN's, a tunnel's), could never pass TLS
            if ":" in host or k not in {config.host_key(n) for n in self.names}:
                return None
            port = info["port"]
        h = f"[{host}]" if ":" in host else host
        return {"url": f"https://{h}:{port}", "port": port, "ca": CA_PATH if ca else None,
                "ca_sha256": ca.sha256 if ca else None}

    # ------------------------------------------------------------------------------------------------------- pairing
    async def _audit(self, kind: str, summary: str, *, actor: str = "gateway", source: str = "", level: str = "info",
                     details: dict | None = None) -> None:
        def write():
            db.add_event(self.store.open(), kind, summary, actor=actor, source=source, level=level, details=details)
        await self.store.call(write)

    def _pair_publish(self) -> None:
        self.hub.publish("pair", **self.pairing.public(time.time()))

    async def _revoke_unpaired(self) -> None:
        """At start: a token approved by pairing and not collected before the gateway stopped has no holder (its plaintext
        was only in the gateway's memory).  Revoked now rather than left to its two-minute expiry."""
        def sweep():
            con = self.store.open()
            gone = tokens.revoke_unpaired(con, by="gateway", reason="not collected: the gateway restarted")
            for t in gone:
                db.add_event(con, "pair.uncollected", f"pairing: token {t['name']!r} was not collected before the gateway "
                             "restarted; revoked", actor="gateway", level="warn", details={"token_id": t["id"]})
            return gone
        try:
            if await self.store.call(sweep):
                await self.reload()
        except Exception:
            log.exception("revoking uncollected pairing tokens failed (they expire by themselves)")

    async def _pair_tick(self, now: float) -> None:
        """Once a second: the window that ran out, the waiting requests it took, the approved tokens nobody collected."""
        async with self._pair_lock:
            closed, dropped, uncollected = self.pairing.tick(now)
        if not (closed or dropped or uncollected):
            return
        try:
            if closed is not None:
                await self._audit("pair.close", "pairing closed by itself (its time ran out)", details={"reason": "expired"})
            for r in dropped:
                await self._audit("pair.expire", f"pairing: the request from {r.name!r} ({r.ip}) ended with the window, "
                                  "not approved", source=r.ip, details={"request": r.id, "name": r.name})
            for r in uncollected:
                tid = r.approval.token_id

                def revoke(tid=tid, r=r):
                    con = self.store.open()
                    try:
                        tokens.revoke(con, tid, by="gateway", reason="not collected")
                    except tokens.TokenError:
                        pass                    # revoked meanwhile in the console, or gone
                    db.add_event(con, "pair.uncollected", f"pairing: {r.name!r} did not collect its token in "
                                 f"{pairing.UNCOLLECTED_S / 60:.0f} minutes; revoked", actor="gateway", source=r.ip,
                                 level="warn", details={"token_id": tid, "request": r.id})
                await self.store.call(revoke)
            if uncollected:
                await self.reload()
        except Exception:
            log.exception("recording the end of a pairing failed")
        self._pair_publish()

    async def _pair_refuse(self, send, rid: str, ip: str, listener: str, method: str, path: str, ua: str, app: str,
                           now: float, status_: int, code: str, message: str, retry_after: float | None = None) -> None:
        """A pairing request refused: counted, logged and told to the console like any refused request (an address
        trying pairing shows on the Access page), and answered without CORS headers whatever the settings allow."""
        self.counts["denied"] += 1
        reason = f"pairing: {code}"
        self.hub.publish("auth.fail", rid=rid, ip=ip, app=app, path=path, listener=listener, status=status_, reason=reason,
                         token=None, bad_credential=False)
        if self.denylog.allow(ip, now):
            self.recorder.add({"rid": rid, "started_at": now, "ended_at": now, "listener": listener, "client_ip": ip,
                               "user_agent": ua[:300], "app": app, "token_id": None, "auth": "denied",
                               "auth_reason": reason, "method": method, "path": path[:300], "route_class": PAIR,
                               "status": status_, "outcome": "denied"}, want_match=False)
        extra = [(b"cache-control", b"no-store")]
        if retry_after:
            extra.append((b"retry-after", str(max(1, math.ceil(retry_after))).encode()))
        await self._plain(send, status_, error_body(policy.D_OPENAI, status_, message, code), rid, extra)

    async def _pair_body(self, receive, h: dict) -> dict | tuple[int, str, str]:
        """The request's JSON object, 1 KiB at most, or (status, code, message)."""
        return await self._small_body(receive, h, pairing.BODY_MAX)

    async def _small_body(self, receive, h: dict, limit: int) -> dict | tuple[int, str, str]:
        """A small request's JSON object, `limit` bytes at most, or (status, code, message)."""
        cl = h.get("content-length")
        if cl is not None:
            try:
                if int(cl) > limit:
                    return 413, "body_too_large", f"the body is over {limit} bytes"
            except ValueError:
                return 400, "invalid_request", "invalid Content-Length"
        data = b""
        deadline = time.monotonic() + BODY_IDLE_S
        while True:
            try:
                m = await asyncio.wait_for(receive(), max(0.1, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return 408, "timeout", "the request body did not arrive in time"
            if m["type"] == "http.disconnect":
                raise ClientGone()
            data += m.get("body", b"")
            if len(data) > limit:
                return 413, "body_too_large", f"the body is over {limit} bytes"
            if not m.get("more_body"):
                break
        try:
            body = json.loads(data or b"{}")
        except (ValueError, RecursionError):
            return 400, "invalid_request", "send a JSON object"
        if not isinstance(body, dict):
            return 400, "invalid_request", "send a JSON object"
        return body

    async def _pair(self, route: policy.Route, receive, send, h: dict, ip: str, rid: str, now: float, local_ip: str,
                    listener: str, method: str, raw_path: str, proxied: bool) -> None:
        """POST /v1/outcrop/pair and /v1/outcrop/pair/collect (docs/CHAT-API.md, "Pairing"): answered here, never held,
        never passed on.  A browser can neither start nor collect a pairing: any Origin or Sec-Fetch-Site header, or a
        Host that is not one of this server's names, is refused, and no CORS preflight is answered."""
        path = raw_path.split("?")[0]
        ua = h.get("user-agent", "")
        app = apps.recognize(ua, h)

        async def refuse(status_: int, code: str, message: str, retry_after: float | None = None):
            await self._pair_refuse(send, rid, ip, listener, method, path, ua, app, now, status_, code, message,
                                    retry_after)

        if route.kind == "preflight":
            return await refuse(403, "browser_refused", "pairing does not answer web pages")
        if "origin" in h or "sec-fetch-site" in h:
            return await refuse(403, "browser_refused", "pairing does not answer web pages: send no Origin or "
                                "Sec-Fetch-Site header")
        host = policy.host_of(h.get("host"))
        # one form per name, as /health compares them (config.host_key): [2001:DB8:0::20] is 2001:db8::20
        host = config.host_key(host) if host else host
        if not host or host not in {config.host_key(n) for n in (self.names | {local_ip} if local_ip else self.names)}:
            return await refuse(403, "host_refused", "this server does not answer to that host name (add it to the "
                                "gateway's hosts if it is yours)")
        ask = route.kind == "pair-ask"
        if ask and not self.pairing.is_open(now):
            return await refuse(403, "pairing_closed", "pairing is not open on this server: in the Outcrop console "
                                "choose Connect, then Pair a device (or run outcrop pair open on the server)")
        if not ask and not self.pairing.answers(now):
            # a computer collecting: nothing waits for it any more (the window closed, its request ended, the gateway
            # restarted); opening pairing again would not bring its request back
            return await refuse(403, "pairing_closed", "nothing is waiting to be collected on this server (the window "
                                "closed, the request ended or the server restarted): start pairing again")
        body = await self._pair_body(receive, h)
        now = time.time()               # the body may have taken a while: the window and the limits are judged now
        if isinstance(body, tuple):
            return await refuse(*body)
        try:
            if ask:
                out_status, out = await self._pair_ask(body, ip, host, app, proxied, now)
            else:
                out_status, out = await self._pair_collect(body, ip, now)
        except pairing.PairError as e:
            return await refuse(e.status, e.code, str(e), e.retry_after)
        extra = [(b"cache-control", b"no-store")]
        if out_status == 503:
            extra.append((b"retry-after", b"5"))
        await self._plain(send, out_status, json_dumps(out), rid, extra)

    async def _pair_ask(self, body: dict, ip: str, host: str, app: str, proxied: bool, now: float) -> tuple[int, dict]:
        subnet = pairing.lan_subnet(ip, self._lan_nets, proxied=proxied, trusted=self.trusted_proxies,
                                    startos=self.startos)
        async with self._pair_lock:
            r, secret = self.pairing.ask(now, ip, body, subnet=subnet, app=app, host=host)
            try:
                await self._audit("pair.ask", f"pairing: {r.name!r} asks from {ip} ({', '.join(r.wants)})", source=ip,
                                  details={"request": r.id, "name": r.name, "wants": r.wants, "app": app,
                                           "subnet": subnet, "code": r.code[:4]})
            except Exception:
                self.pairing.forget(r)
                log.exception("recording a pairing request failed")
                return 503, {"error": {"message": "the server cannot write its audit log right now; try again shortly",
                                       "type": "server_error", "code": "unavailable"}}
        self._pair_publish()
        w = self.pairing.window
        return 201, {"id": r.id, "code": f"{r.code[:4]}-{r.code[4:]}", "secret": secret, "name": r.name,
                     "wants": r.wants, "expires_at": w.until, "expires_in": max(0, round(w.until - now)),
                     "poll_s": pairing.POLL_S}

    async def _pair_collect(self, body: dict, ip: str, now: float) -> tuple[int, dict]:
        async with self._pair_lock:
            r = self.pairing.collect(now, ip, body)
            if r.state == "waiting":
                w = self.pairing.window
                until = w.until if w else now
                return 202, {"status": "waiting", "expires_at": until, "expires_in": max(0, round(until - now)),
                             "poll_s": pairing.POLL_S}
            if r.state in ("rejected", "expired"):
                self.pairing.forget(r)
                msg = ("the request was rejected in the console" if r.state == "rejected"
                       else "the request ended before its token was collected (the window closed first, or the "
                       "approved token was not collected in time): start pairing again")
                return 410, {"status": r.state, "error": {"message": msg, "type": "invalid_request_error",
                                                          "code": f"pairing_{r.state}"}}
            a = r.approval

            # the expiry chosen counts from now, the collection, not from the approval
            expires_at = now + a.expires_s if a.expires_s is not None else a.expires_on

            def finish():
                con = self.store.open()
                tok, old = tokens.finish_pairing(con, a.token_id, name=a.name, expires_at=expires_at,
                                                 replace_id=a.replace_id, by="pairing", source=ip)
                db.add_event(con, "pair.collect", f"pairing: {tok['name']!r} collected its token from {ip}"
                             + (f"; token {old['name']!r} it replaces revoked" if old else ""), actor="gateway",
                             source=ip, details={"token_id": tok["id"], "request": r.id,
                                                 "replaced": old["id"] if old else None})
                return tok, old
            try:
                tok, old = await self.store.call(finish)
            except tokens.TokenError:
                self.pairing.forget(r)
                return 410, {"status": "expired", "error": {"message": "the approved token is no longer waiting (revoked "
                                                            "in the console, or not collected in time)",
                                                            "type": "invalid_request_error", "code": "pairing_expired"}}
            except Exception:
                log.exception("finishing a pairing failed")
                return 503, {"error": {"message": "the server cannot write its database right now; ask again shortly",
                                       "type": "server_error", "code": "unavailable"}}
            self.pairing.forget(r)
            if old is not None:
                self.tokens.mark_revoked(old["id"], old["revoked_at"])
                self.cancel(token_id=old["id"], reason="the token was replaced by pairing", by="the gateway")
            await self.reload()
        self._pair_publish()
        return 200, {"status": "approved", "token": a.plaintext, "token_id": tok["id"], "name": tok["name"],
                     "scopes": tok["scopes"], "networks": tok["cidrs"], "listeners": tok["listeners"],
                     "expires_at": tok["expires_at"], "replaced": old["name"] if old else None,
                     "https": self._https_for(r.host)}

    async def pair_control(self, method: str, path: str, req: dict) -> tuple[int, dict]:
        """The control socket's /pair routes (the console, outcrop pair): the list, open, close, approve, reject."""
        now = time.time()
        by, source = str(req.get("by") or "console")[:64], str(req.get("source") or "")[:64]
        if method == "GET" and path == "/pair":
            return 200, {**self.pairing.public(now), "https": self.https_details()}
        if method != "POST":
            return 404, {"error": "not found"}
        async with self._pair_lock:
            if path == "/pair/open":
                try:
                    seconds = float(req.get("seconds") or pairing.WINDOW_MAX_S)
                except (TypeError, ValueError):
                    return 400, {"error": "seconds must be a number"}
                if not 0 < seconds <= pairing.WINDOW_MAX_S:
                    return 400, {"error": f"a pairing window lasts {pairing.WINDOW_MAX_S / 60:.0f} minutes at most"}
                multi = bool(req.get("multi"))
                w = self.pairing.open(now, seconds, by, multi)
                await self._audit("pair.open", f"pairing opened for {seconds / 60:.0f} min "
                                  f"({'several computers' if multi else 'one computer'})", actor=by, source=source,
                                  details={"until": w.until, "multi": multi})
                out = (200, self.pairing.public(now))
            elif path == "/pair/close":
                dropped = self.pairing.close(now)
                await self._audit("pair.close", "pairing closed", actor=by, source=source, details={"reason": "closed"})
                for r in dropped:
                    await self._audit("pair.expire", f"pairing: the request from {r.name!r} ({r.ip}) ended with the "
                                      "window, not approved", source=r.ip, details={"request": r.id, "name": r.name})
                out = (200, self.pairing.public(now))
            elif path == "/pair/reject":
                r = self.pairing.find(str(req.get("id") or req.get("code") or ""))
                if r is None or r.state != "waiting":
                    return 404, {"error": "no such waiting request"}
                r.state, r.gone_at = "rejected", now
                await self._audit("pair.reject", f"pairing: the request from {r.name!r} ({r.ip}) rejected", actor=by,
                                  source=source, details={"request": r.id, "name": r.name, "ip": r.ip})
                out = (200, self.pairing.public(now))
            elif path == "/pair/approve":
                out = await self._pair_approve(req, by, source, now)
            else:
                return 404, {"error": "not found"}
        self._pair_publish()
        return out

    async def _pair_approve(self, req: dict, by: str, source: str, now: float) -> tuple[int, dict]:
        """Approve a waiting request: by its id and the last four characters of its code (the console), or by its whole
        code (outcrop pair approve, on the server).  The token is made now, valid for two minutes; collecting it sets the
        expiry chosen here, and revokes the token it replaces."""
        if not self.pairing.is_open(now):
            return 404, {"error": "pairing is closed: its waiting requests ended with it"}
        if req.get("id"):
            r = self.pairing.requests.get(str(req["id"]))
            if r is None or r.state != "waiting":
                return 404, {"error": "no such waiting request"}
            if not pairing.Pairing.code_matches(r, str(req.get("last4") or "")):
                return 400, {"error": "those are not the last four characters of the code on the computer's screen",
                             "field": "code"}
        else:
            code = pairing.norm_code(req.get("code"))
            r = next((x for x in self.pairing.requests.values() if x.code == code), None)
            if r is None or r.state != "waiting":
                return 404, {"error": "no waiting request has that code (give the whole code the computer shows)"}
        scopes = req.get("scopes") or list(r.wants)
        if not isinstance(scopes, list) or not scopes or any(s not in r.wants for s in scopes):
            return 400, {"error": f"scopes: what it asked for ({', '.join(r.wants)}) or less", "field": "scopes"}
        scopes = [s for s in pairing.WANTS if s in scopes]
        network = req.get("network") or ("subnet" if r.subnet else "address")
        if network == "subnet" and r.subnet:
            cidrs = [r.subnet]
        elif network == "address":
            cidrs = [pairing.host_network(r.ip)]
        else:
            return 400, {"error": "network: subnet (only for a request from this server's LAN) or address",
                         "field": "network"}
        expires_text = str(req.get("expires") or "90d").strip()
        try:
            expires_at = tokens.parse_expiry(expires_text, now)
            name = tokens.check_name(str(req.get("name") or r.name))
        except tokens.TokenError as e:
            return 400, {"error": str(e)}
        # a duration (90d) counts from the collection; a date (2030-01-31) stays that date
        on_date = expires_at is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", expires_text) is not None
        expires_s = None if expires_at is None or on_date else expires_at - now
        expires_on = expires_at if on_date else None
        if expires_at is not None and expires_at - now < pairing.EXPIRY_MIN_S:
            return 400, {"error": "a paired token expires an hour after it is collected at the soonest",
                         "field": "expires"}
        replace = bool(req.get("replace"))
        held = "a computer approved a moment ago is about to take the name {!r}: wait until it has collected its token " \
               "(two minutes at most), or choose another name"
        # another approval waiting to be collected takes this name (with replace, its token still has a stand-in name):
        # two approvals never both replace one token, the second is refused until the first is collected or ends
        if any(x.state == "approved" and x.approval and x.approval.name == name for x in self.pairing.requests.values()):
            return 400, {"error": held.format(name), "field": "name"}

        def make():
            con = self.store.open()
            old = con.execute("SELECT id, kind FROM tokens WHERE name=? AND revoked_at IS NULL", (name,)).fetchone()
            if old is not None and old["kind"] == "pairing":
                raise tokens.TokenError(held.format(name))
            if old is not None and not replace:
                raise tokens.TokenError(f"a token named {name!r} already exists: replace it, or choose another name")
            if old is not None and old["kind"] != "user":
                raise tokens.TokenError(f"token {name!r} is one of the server's own; choose another name")
            if replace and old is None:
                raise tokens.TokenError(f"there is no token named {name!r} to replace")
            made_as = f"{name[:40]} pairing {secrets.token_hex(3)}" if old is not None else name
            tok, plain = tokens.create(con, self.pepper, made_as, scopes=scopes, listeners=pairing.LISTENERS,
                                       cidrs=cidrs, expires_at=now + pairing.UNCOLLECTED_S, kind="pairing",
                                       notes=f"paired from {r.ip}" + (f" ({r.app})" if r.app and r.app != "unknown" else ""),
                                       by=by, source=source)
            db.add_event(con, "pair.approve", f"pairing: {name!r} from {r.ip} approved ({', '.join(scopes)}; "
                         f"{cidrs[0]}" + (f"; replaces token {name!r} once collected" if old is not None else "") + ")",
                         actor=by, source=source, details={"request": r.id, "token_id": tok["id"], "scopes": scopes,
                                                           "cidrs": cidrs, "expires_s": expires_s,
                                                           "expires_on": expires_on, "ip": r.ip,
                                                           "replace": old["id"] if old is not None else None})
            return tok, plain, (old["id"] if old is not None else None)
        try:
            tok, plain, replace_id = await self.store.call(make)
        except tokens.TokenError as e:
            return 400, {"error": str(e), "field": "name"}
        except Exception:
            log.exception("approving a pairing failed")
            return 503, {"error": "the server cannot write its database right now; try again shortly"}
        r.state = "approved"
        r.approval = pairing.Approval(tok["id"], plain, name, scopes, cidrs, expires_s, network == "address", replace_id,
                                      by, now, now + pairing.UNCOLLECTED_S, expires_on)
        await self.reload()
        w = self.pairing.window
        if w is not None and not w.multi:
            dropped = self.pairing.close(now)
            await self._audit("pair.close", "pairing closed: its one computer was approved", actor=by, source=source,
                              details={"reason": "paired"})
            for d in dropped:
                await self._audit("pair.expire", f"pairing: the request from {d.name!r} ({d.ip}) ended with the "
                                  "window, not approved", source=d.ip, details={"request": d.id, "name": d.name})
        return 200, {"ok": True, "request": r.public(now), **self.pairing.public(now)}

    # ------------------------------------------------------------------------------------------------------- control
    def state(self) -> dict:
        w = self.settings.open
        now = time.time()
        return {
            "version": config.VERSION, "started_at": self.started_at, "db_ok": self.db_ok,
            "auth": {"mode": "open" if w is not None and now < w.until else "enforced",
                     "until": w.until if w else None, "addresses": [str(n) for n in w.addresses] if w else [],
                     "listeners": sorted(w.listeners) if w else [], "by": w.by if w else None},
            "tokenless": {"enabled": self.settings.tokenless,
                          "addresses": [str(n) for n in self.settings.tokenless_nets]},
            "strata": {"up": self.hold.strata_up, "loaded": self.hold.loaded, "preset": self.preset,
                       "model": (self.health or {}).get("model"), "images": (self.health or {}).get("images")},
            "hold": {"ready": self.hold.ready.is_set(), "reason": self.hold.reason(), "explicit": self.hold.active(),
                     "since": self.hold.since, "waiting": self.held},
            "inflight": [fl.public() for fl in self.inflight.values()],
            "counts": dict(self.counts), "tokens": len([t for t in self.tokens.by_id.values() if not t.revoked_at]),
            "capture": self.settings.capture, "listen": {"openai": self.net.openai_port, "ollama": self.net.ollama_port,
                                                         "https": self.net.https_port or None},
            "https": self.https_details(), "pairing": self.pairing.public(now),
        }

    def cancel(self, request_id: str | None = None, token_id: str | None = None, reason: str = "",
               by: str = "the server's administrator", secret: str | None = None) -> int:
        """End requests in flight: one by its ID, a token's, or those let in on one of its secrets (its HMAC)."""
        n = 0
        for f in list(self.inflight.values()):
            if ((request_id and f.rid == request_id) or (token_id and f.token_id == token_id)
                    or (secret and f.decision.secret == secret)):
                f.cancel_reason, f.cancel_by = reason, by
                f.cancel.set()
                n += 1
        return n

    def set_hold(self, reason: str, max_s: float) -> str:
        hid = "hold_" + secrets.token_hex(4)
        self.hold.explicit[hid] = {"id": hid, "reason": reason or "maintenance", "until": time.time() + max(1.0, max_s),
                                   "at": time.time()}
        if self.hold.update():
            self._publish_hold()
        return hid

    def release(self, hold_id: str | None) -> int:
        self._preset_stale = True               # a switch may have ended: the preset is learnt again before a check
        if hold_id:
            n = 1 if self.hold.explicit.pop(hold_id, None) else 0
        else:
            n = len(self.hold.explicit)
            self.hold.explicit.clear()
        if self.hold.update():
            self._publish_hold()
        return n


class Control:
    """The control API on the unix socket /run/outcrop/gateway.sock (0660): state, events, reload, hold, release, cancel."""

    def __init__(self, gw: Gateway):
        self.gw = gw

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        method, path = scope["method"], scope["path"].rstrip("/") or "/"
        body = b""
        while True:
            m = await receive()
            if m["type"] == "http.disconnect":
                return
            body += m.get("body", b"")
            if not m.get("more_body"):
                break
        try:
            req = json.loads(body) if body else {}
        except ValueError:
            return await self._json(send, 400, {"error": "send JSON"})
        if not isinstance(req, dict):
            return await self._json(send, 400, {"error": "send a JSON object"})
        gw = self.gw
        if method == "GET" and path == "/state":
            return await self._json(send, 200, gw.state())
        if method == "GET" and path == "/events":
            return await self._events(receive, send)
        if method == "POST" and path == "/reload":
            await gw.reload()
            return await self._json(send, 200, {"ok": True, "tokens": len(gw.tokens.by_id)})
        if method == "POST" and path == "/hold":
            try:
                max_s = float(req.get("max_s") or 300)
            except (TypeError, ValueError):
                return await self._json(send, 400, {"error": "max_s must be a number of seconds"})
            if not 0 < max_s <= 86400:
                return await self._json(send, 400, {"error": "max_s must be between 0 and 86400 seconds"})
            hid = gw.set_hold(str(req.get("reason") or "maintenance"), max_s)
            return await self._json(send, 200, {"hold_id": hid, "inflight": len(gw.inflight)})
        if method == "POST" and path == "/switch":
            gw.note_switch(req)
            return await self._json(send, 200, {"ok": True})
        if method == "POST" and path == "/switch/check":
            return await self._json(send, 200, await gw.switch_check(req))
        if method == "POST" and path == "/release":
            hid = req.get("hold_id")
            if not isinstance(hid, (str, type(None))):
                return await self._json(send, 400, {"error": "hold_id is a string"})
            return await self._json(send, 200, {"released": gw.release(hid)})
        if path == "/https" and method == "GET":
            return await self._json(send, 200, gw.https_details() or {"port": None})
        if path.startswith("/pair"):
            status_, out = await gw.pair_control(method, path, req)
            return await self._json(send, status_, out)
        if method == "POST" and path == "/cancel":
            rid, tid = req.get("request_id"), req.get("token_id")
            if not isinstance(rid, (str, type(None))) or not isinstance(tid, (str, type(None))):
                return await self._json(send, 400, {"error": "request_id and token_id are strings"})
            n = gw.cancel(rid, tid, str(req.get("reason") or ""))
            return await self._json(send, 200, {"cancelled": n})
        return await self._json(send, 404, {"error": "not found"})

    async def _json(self, send, status, obj):
        b = json_dumps(obj)
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(b)).encode())]})
        await send({"type": "http.response.body", "body": b})

    async def _events(self, receive, send):
        q = self.gw.hub.subscribe()
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/event-stream"), (b"cache-control", b"no-cache")]})
        gone = asyncio.create_task(self._gone(receive))
        try:
            await send({"type": "http.response.body", "body": b"data: " + json_dumps({"type": "hello",
                                                                                     **self.gw.state()}) + b"\n\n",
                        "more_body": True})
            while not gone.done():
                try:
                    ev = await asyncio.wait_for(q.get(), 15.0)
                    if ev is None:                   # the gateway is stopping (Hub.close)
                        await send({"type": "http.response.body", "body": b""})
                        return
                    chunk = b"data: " + json_dumps(ev) + b"\n\n"
                except asyncio.TimeoutError:
                    chunk = b": keep-alive\n\n"
                await asyncio.wait_for(send({"type": "http.response.body", "body": chunk, "more_body": True}), 30)
        except Exception:
            pass
        finally:
            self.gw.hub.unsubscribe(q)
            gone.cancel()

    async def _gone(self, receive):
        while True:
            m = await receive()
            if m["type"] == "http.disconnect":
                return
