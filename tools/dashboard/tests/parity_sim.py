"""The parity simulator: one session, viewed here and from another machine.

The operator's rule (2026-10-04): there is no reason anyone should know or
care where a session runs. This harness proves it the cheapest way there is.
The REAL dashboard app plays both machines in one process, and only the
transport between them is replaced (``remote_loopback``, the T5a helper; the
transport itself is proven over a live relay in test_remote_api_streamed).

* **Home** is this process's own identity (``local_machine``).
* **SJC** is a second ACTIVE roster machine whose every remote call loops
  back into the same app, as the session:control handshake would prove it.

So a session ``X`` that lives in this app's database can be viewed two ways:
as ``X`` (a local session) and as ``X@<SJC>`` (a session on another
machine, reached through ``remote_api``, run there by the same route). Both
views read the SAME underlying session, so after the address itself is
normalized away, **any difference between the two answers is a parity bug**
-- in the forwarder, in a route that is not ``@remote``, in a field the far
side drops, in a viewer path that branches on the address.

Use it from a test::

    async def test_mine(parity):            # fixture in test_session_parity.py
        local, remote = await parity.both("PUT", "/api/session/{s}/label",
                                          body={"label": "x"})
        assert parity.same(local, remote)

``{s}`` is the session address (bare for the local view, ``name@SJC_PUB``
for the remote one); ``{p}`` is its project; ``{n}`` the bare name and
``{m}`` an explicit ``_machine=`` target for the remote view only. ``parity.calls`` records every
call that crossed to SJC, so a test can also assert that the remote view
really went remote.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from tools.dashboard import session_control_client as scc
from tools.dashboard import session_presence

#: The two machines. Home is "this" process; SJC is the far one.
HOME_PUB, HOME_ID = "a0" * 32, "machine-home"
SJC_PUB, SJC_ID = "5c" * 32, "machine-sjc"
NAMES = {HOME_ID: "Home", SJC_ID: "SJC"}

#: The session every row is exercised against (seeded by conftest.test_db
#: with a transcript), and its project.
SESSION = "auto-test-designer"
PROJECT = "autonomy"

#: Fields that legitimately differ between the two views: they describe
#: where the session runs, not what it is.
LOCATION_FIELDS = frozenset({
    "machine", "machine_pub", "machine_id", "machine_label", "local", "remote",
    "is_remote", "reachable", "unreachable_since", "machine_unreachable",
    "machine_not_enabled", "machine_timed_out", "home_machine", "launched_by",
    # The remote tail's viewer fields (remote_view): where, and how reached.
    "machine_address", "machine_reachable", "live_updates",
    # Clocks and fresh ids: two calls a few milliseconds apart.
    "last_input_at", "ids", "created_at", "updated_at", "resolved_at",
    "timings_ms",
})


@dataclass
class Answer:
    """One HTTP answer, as the browser sees it."""

    status: int | None
    headers: dict
    body: bytes

    @property
    def json(self):
        try:
            return json.loads(self.body or b"null")
        except ValueError:
            return None

    def __repr__(self):  # pragma: no cover - diagnostics only
        text = self.body[:300].decode("utf-8", "replace")
        return f"Answer({self.status}, {text!r})"


@dataclass
class ParitySim:
    app: object
    monkeypatch: object
    calls: list = field(default_factory=list)
    session: str = SESSION
    project: str = PROJECT

    # ── setup ──────────────────────────────────────────────────────────────

    def install(self) -> "ParitySim":
        mp = self.monkeypatch
        roster = {HOME_PUB: HOME_ID, SJC_PUB: SJC_ID}
        mp.setattr(session_presence, "local_machine",
                   lambda: session_presence.LocalMachine(HOME_PUB, HOME_ID))
        mp.setattr(session_presence, "_active_roster", lambda: dict(roster))
        mp.setattr(session_presence, "_machine_names", lambda: dict(NAMES))
        mp.setattr(session_presence, "read_presence", self._presence)
        _install_loopback(mp, self.app, self.calls)
        self.tmux = FakeTmux().install(mp)
        self._signed_in(mp)
        return self

    @staticmethod
    def _signed_in(monkeypatch) -> None:
        """The browser is the operator, signed in to this dashboard (a
        dashboard-session cookie); routes that need a credential get it.
        A remote call keeps the principal its handshake proved."""
        from tools.dashboard import api_auth

        real = api_auth.principal_from_request
        operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                         subject="operator")

        def principal(request):
            got = real(request)
            return operator if got.kind is api_auth.ApiPrincipalKind.COMPATIBILITY else got

        monkeypatch.setattr(api_auth, "principal_from_request", principal)

    def _presence(self, **_kwargs) -> list[dict]:
        """Every live local session, as SJC's presence rows would list it:
        built by the real row builder, so what crosses is what is checked."""
        from tools.dashboard.dao import dashboard_db

        live = dashboard_db.get_live_sessions()
        out = []
        for name, payload in session_presence.desired_rows(SJC_ID, live).items():
            out.append({**payload, "tmux_name": name, "machine_pub": SJC_PUB,
                        "machine": NAMES[SJC_ID], "local": False, "reachable": True,
                        "unreachable_since": None})
        return out

    # ── addressing ─────────────────────────────────────────────────────────

    def address(self, where: str, name: str | None = None) -> str:
        """``local``: the bare name; ``remote``: name@SJC; ``own``: name@Home
        -- this machine's own address, as a crosstalk sender link from
        another machine's transcript names a session here."""
        name = name or self.session
        if where == "local":
            return name
        return f"{name}@{HOME_PUB}" if where == "own" else f"{name}@{SJC_PUB}"

    def path(self, template: str, where: str, name: str | None = None) -> str:
        """``{s}`` the address, ``{p}`` the project, ``{n}`` the bare name,
        ``{m}`` the explicit target (``_machine=<SJC>`` remotely, nothing
        locally) -- the form any @remote route takes, beside the
        name@machine form the viewer uses."""
        return (template.replace("{s}", self.address(where, name))
                .replace("{p}", self.project)
                .replace("{n}", name or self.session)
                .replace("{m}", "" if where == "local" else f"_machine={SJC_PUB}"))

    # ── calls ──────────────────────────────────────────────────────────────

    async def call(self, method: str, template: str, where: str, *, body=None,
                   form: dict | None = None, headers: dict | None = None,
                   name: str | None = None) -> Answer:
        """One browser request. *body* is JSON; *form* is multipart
        (``{field: str}`` or ``{field: (filename, bytes)}``). ``{s}`` in
        either becomes the address."""
        from tools.dashboard.tests import remote_loopback

        address = self.address(where, name)
        path = self.path(template, where, name)
        if form is not None:
            raw, ctype = _multipart(form, address)
            status, hdrs, out = await _raw_http(self.app, method, path, raw,
                                                {**(headers or {}), "content-type": ctype})
            return Answer(status, hdrs, out)
        if body is not None:
            body = json.loads(json.dumps(body).replace("{s}", address)
                              .replace("{n}", name or self.session))
        status, hdrs, out = await remote_loopback.http(
            self.app, method, path, body=body, headers=headers)
        return Answer(status, hdrs, out)

    async def open_stream(self, template: str, where: str, *, name: str | None = None):
        """A GET whose response streams (server-sent events): a
        :class:`Stream` to read events from as they arrive and close."""
        return await Stream.open(self.app, self.path(template, where, name))

    async def both(self, method: str, template: str, *, before=None,
                   **kw) -> tuple[Answer, Answer]:
        """The same call, local view first, then the remote view. Each
        answer carries ``effects``: what reached the session's terminal
        (FakeTmux) while it ran. The remote one carries ``crossed``: whether
        it actually went to SJC. Both views act on the SAME session, so a
        call that changes state passes *before*, run ahead of each view to
        put the state back."""
        if before is not None:
            before()
        self.tmux.log.clear()
        local = await self.call(method, template, "local", **kw)
        local.effects, local.crossed = list(self.tmux.log), False
        if before is not None:
            before()
        self.tmux.log.clear()
        sent = len(self.calls)
        remote = await self.call(method, template, "remote", **kw)
        remote.effects, remote.crossed = list(self.tmux.log), len(self.calls) > sent
        return local, remote

    # ── comparison ─────────────────────────────────────────────────────────

    def normalize(self, value):
        """An answer with where-it-runs removed: the remote address becomes
        the bare name, location fields go."""
        text = json.dumps(value) if not isinstance(value, (bytes, str)) else (
            value.decode("utf-8", "replace") if isinstance(value, bytes) else value)
        text = re.sub(rf"@(?:{SJC_PUB}|SJC)\b", "", text)
        try:
            data = json.loads(text)
        except ValueError:
            return text
        return _drop(data)

    def differences(self, local: Answer, remote: Answer) -> list[str]:
        """What differs, as short readable lines (empty when at parity). A
        remote view that never left this machine is a difference however
        alike the answers look: it acted on a session named ``X@SJC`` here,
        which does not exist."""
        out = []
        if not getattr(remote, "crossed", True):
            out.append("remote view never reached SJC (ran here, on the address)")
        if getattr(local, "effects", None) != getattr(remote, "effects", None):
            out.append(f"terminal effects {local.effects} != {remote.effects}")
        ltype = (local.headers or {}).get("content-type", "")
        rtype = (remote.headers or {}).get("content-type", "")
        if ltype.split(";")[0] != rtype.split(";")[0]:
            # The browser acts on the type: a page in a frame, an image, a
            # download. Same bytes with another type is another result.
            out.append(f"content-type {ltype or '-'} != {rtype or '-'}")
        if local.status != remote.status:
            out.append(f"status {local.status} != {remote.status}: "
                       f"{remote.body[:200].decode('utf-8', 'replace')}")
            return out
        a = self.normalize(local.json if local.json is not None else local.body)
        b = self.normalize(remote.json if remote.json is not None else remote.body)
        out.extend(_diff(a, b))
        return out

    def same(self, local: Answer, remote: Answer) -> bool:
        return not self.differences(local, remote)


class Stream:
    """One streamed HTTP response read as it is produced, like a browser's
    EventSource; ``close()`` is the browser going away."""

    def __init__(self):
        import asyncio

        self.status = None
        self.chunks: asyncio.Queue = asyncio.Queue()
        self.gone = asyncio.Event()
        self.task = None
        self._text = ""

    @classmethod
    async def open(cls, app, path: str) -> "Stream":
        import asyncio
        from urllib.parse import urlsplit

        self = cls()
        started = asyncio.get_running_loop().create_future()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self.gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                self.status = message["status"]
                if not started.done():
                    started.set_result(None)
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    self.chunks.put_nowait(message["body"])
                if not message.get("more_body"):
                    self.chunks.put_nowait(None)

        parts = urlsplit(path)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "GET", "scheme": "https", "path": parts.path,
                 "raw_path": parts.path.encode(), "root_path": "",
                 "query_string": parts.query.encode(),
                 "headers": [(b"host", b"localhost"), (b"accept", b"text/event-stream")],
                 "client": ("127.0.0.1", 1), "server": ("localhost", 443)}
        self.task = asyncio.get_running_loop().create_task(app(scope, receive, send))
        await asyncio.wait_for(started, 10)
        return self

    async def event(self, timeout: float = 5.0) -> tuple[str, str] | None:
        """The next server-sent event as (name, data); None at the end."""
        import asyncio

        while "\n\n" not in self._text:
            chunk = await asyncio.wait_for(self.chunks.get(), timeout)
            if chunk is None:
                return None
            self._text += chunk.decode("utf-8", "replace")
        block, self._text = self._text.split("\n\n", 1)
        name, data = "message", []
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
            elif line.startswith(":"):
                return await self.event(timeout)      # a keepalive comment
        return name, "\n".join(data)

    async def close(self) -> None:
        import asyncio

        self.gone.set()
        if self.task is not None:
            try:
                await asyncio.wait_for(self.task, 5)
            except Exception:
                self.task.cancel()


def _multipart(form: dict, address: str) -> tuple[bytes, str]:
    boundary = "parity-sim-boundary"
    out = bytearray()
    for field, value in form.items():
        out += f"--{boundary}\r\n".encode()
        if isinstance(value, tuple):
            filename, data = value
            out += (f'Content-Disposition: form-data; name="{field}"; '
                    f'filename="{filename}"\r\nContent-Type: application/octet-stream'
                    "\r\n\r\n").encode() + data + b"\r\n"
        else:
            text = str(value).replace("{s}", address)
            out += (f'Content-Disposition: form-data; name="{field}"\r\n\r\n'
                    f"{text}\r\n").encode()
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


async def _raw_http(app, method: str, path: str, raw: bytes, headers: dict):
    """remote_loopback.http for a body that is not JSON."""
    import asyncio
    from urllib.parse import urlsplit

    parts = urlsplit(path)
    sent, out, finished = False, {"body": bytearray()}, asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
            out["headers"] = {k.decode(): v.decode() for k, v in message.get("headers") or []}
        elif message["type"] == "http.response.body":
            out["body"] += message.get("body") or b""
            if not message.get("more_body"):
                finished.set()

    hdrs = [(b"host", b"localhost")] + [(k.lower().encode(), v.encode())
                                        for k, v in headers.items()]
    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": method, "scheme": "https", "path": parts.path,
               "raw_path": parts.path.encode(), "root_path": "",
               "query_string": parts.query.encode(), "headers": hdrs,
               "client": ("127.0.0.1", 1), "server": ("localhost", 443)}, receive, send)
    return out.get("status"), out.get("headers") or {}, bytes(out["body"])


def _drop(data):
    if isinstance(data, dict):
        return {k: _drop(v) for k, v in data.items() if k not in LOCATION_FIELDS}
    if isinstance(data, list):
        return [_drop(v) for v in data]
    return data


def _diff(a, b, at: str = "$") -> list[str]:
    if type(a) is not type(b):
        return [f"{at}: {_short(a)} != {_short(b)}"]
    if isinstance(a, dict):
        out = []
        for key in sorted(set(a) | set(b), key=str):
            if key not in b:
                out.append(f"{at}.{key}: missing remotely ({_short(a[key])})")
            elif key not in a:
                out.append(f"{at}.{key}: only remote ({_short(b[key])})")
            else:
                out.extend(_diff(a[key], b[key], f"{at}.{key}"))
        return out
    if isinstance(a, list):
        if len(a) != len(b):
            return [f"{at}: {len(a)} items != {len(b)} items"]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(_diff(x, y, f"{at}[{i}]"))
        return out
    return [] if a == b else [f"{at}: {_short(a)} != {_short(b)}"]


def _short(value) -> str:
    text = json.dumps(value) if not isinstance(value, str) else repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


# ── live events ────────────────────────────────────────────────────────────


class EventLeg:
    """What one live event about a session becomes in a viewer on another
    machine. Local view: the viewer's own bus delivers the event as
    published. Remote view: the event is published on SJC's bus and crosses
    by the path production uses -- Home holding a streamed remote-API call to
    SJC's ``/api/events`` (remote_sessions.RemoteEvents, graph://9642ab99-bae
    T5b), with only the transport replaced (remote_loopback). What Home's bus
    then carries is what a Home viewer can show."""

    def __init__(self):
        from tools.dashboard import server
        from tools.dashboard.event_bus import EventBus

        # SJC is the app's own bus: its /api/events streams from it.
        self.sjc, self.home = server.event_bus, EventBus()

    async def cross(self, topic: str, data, *, cached: bool = False) -> list[tuple[str, object]]:
        """Publish (*topic*, *data*) on SJC; the events Home's bus carries.
        *cached*: the event is SJC's current state from BEFORE Home
        subscribed (Home's dashboard just restarted) -- what a viewer
        opened now must still see.

        Deterministic under any load: SJC's stream delivers in order, so a
        marker event published on SJC and seen arriving at Home bounds what
        came before it. The first marker ends the stream's opening replay;
        a marker published after the event under test ends its crossing."""
        import asyncio

        from tools.dashboard import remote_sessions

        remote = remote_sessions.RemoteEvents(self.home)
        remote._names = {SJC_PUB: NAMES[SJC_ID]}
        home_q = self.home.subscribe()
        if cached:
            self.sjc.update_cache(topic, data)
        holder = asyncio.get_running_loop().create_task(remote._hold(SJC_PUB))
        try:
            await _until(lambda: remote.connected(SJC_PUB), "the event stream to open")
            opened = await self._through_marker(home_q)       # the opening replay
            if cached:
                return opened
            await self.sjc.broadcast(topic, data, dedup=False)
            return await self._through_marker(home_q)
        finally:
            holder.cancel()
            await asyncio.gather(holder, return_exceptions=True)
            self.home.unsubscribe(home_q)

    async def _through_marker(self, home_q, timeout: float = 30.0) -> list[tuple[str, object]]:
        """Publish a marker on SJC; every event Home's bus carried before
        the marker came back (markers and machine-state changes left out)."""
        import asyncio
        import uuid

        from tools.dashboard import remote_sessions

        marker = f"parity-marker-{uuid.uuid4().hex[:12]}"
        await self.sjc.broadcast("session:messages", {"session_id": marker, "entries": []},
                                 dedup=False)
        out = []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise AssertionError(f"the marker {marker} never crossed (got {out})")
            got_topic, got, seq = await asyncio.wait_for(home_q.get(), remaining)
            if seq == 0 or got_topic == remote_sessions.REMOTE_MACHINES_TOPIC:
                continue
            session = got.get("session_id") if isinstance(got, dict) else None
            if isinstance(session, str) and session.startswith("parity-marker-"):
                if session.startswith(marker):
                    return out
                continue                      # an earlier marker
            out.append((got_topic, got))


async def _until(check, what: str, timeout: float = 30.0) -> None:
    import asyncio

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not check():
        if loop.time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.005)


# ── the terminal ───────────────────────────────────────────────────────────


class FakeTmux:
    """The sessions' terminals: every live session row exists, and what is
    typed or pasted into one is logged as ``(op, session, data)``. Anything
    that is not tmux still runs for real."""

    def __init__(self):
        self.log: list[tuple] = []

    def install(self, monkeypatch) -> "FakeTmux":
        import subprocess as real
        import types

        from tools.dashboard import server
        from tools.dashboard.dao import dashboard_db

        def exists(name):
            return dashboard_db.get_session(name) is not None

        def run(argv, *args, **kwargs):
            if not argv or argv[0] != "tmux":
                return real.run(argv, *args, **kwargs)
            words = [w for w in argv[1:] if w != "-S"]
            if "send-keys" in words:
                target = words[words.index("-t") + 1]
                self.log.append(("keys", target, tuple(words[words.index("-t") + 2:])))
                return real.CompletedProcess(argv, 0, b"", b"")
            if "has-session" in words:
                target = words[words.index("-t") + 1]
                return real.CompletedProcess(argv, 0 if exists(target) else 1, b"", b"")
            return real.CompletedProcess(argv, 0, b"", b"")

        async def paste(name, message, *args, **kwargs):
            # A CrossTalk envelope carries the second it was built.
            self.log.append(("paste", name, re.sub(r'timestamp="[^"]*"', 'timestamp=""',
                                                   str(message))))

        shim = types.SimpleNamespace(**{k: getattr(real, k) for k in dir(real)
                                        if not k.startswith("__")})
        shim.run = run
        monkeypatch.setattr(server, "subprocess", shim)
        monkeypatch.setattr(server, "_tmux_session_exists", exists)
        monkeypatch.setattr(server, "tmux_send", paste)
        return self


# ── the transport seam ─────────────────────────────────────────────────────


#: A request crosses as ONE message on the peer connection, and peer messages
#: are bounded (fleet_stream_wire.FLEET_STREAM_MAX_MESSAGE); replies stream in
#: pieces, requests do not. The loopback has no wire, so it enforces the bound
#: itself -- without it a 1 MB attachment "worked" here and failed in
#: production (operator, 2026-10-04).
#: The real envelope (sealing, record framing, the connector's request
#: wrapper) is larger than the {op, body} JSON measured here; this margin
#: keeps the simulator from passing a request the wire would refuse (review
#: of 59ac29f3e).
ENVELOPE_MARGIN_BYTES = 4096


def _max_request_bytes() -> int:
    from tools.network.relaykit.fleet_stream_wire import FLEET_STREAM_MAX_MESSAGE

    return FLEET_STREAM_MAX_MESSAGE - ENVELOPE_MARGIN_BYTES


def _bound_requests(monkeypatch) -> None:
    from tools.dashboard import member_message_client as mmc

    for module in (scc, mmc):
        inner = module.request_streamed

        async def bounded(where, op, body=None, *, timeout=15.0, request_body=None,
                          _inner=inner):
            # The request record is one peer message, so it keeps the bound;
            # a request body streams after it as chunks and has none.
            size = len(json.dumps({"op": op, "body": body or {}}).encode())
            if size > _max_request_bytes():
                return scc.refusal(scc.CONNECTOR_REFUSED,
                                   f"request of {size} bytes exceeds the peer message bound "
                                   f"of {_max_request_bytes()}", at="local"), None
            return await _inner(where, op, body, timeout=timeout, request_body=request_body)

        monkeypatch.setattr(module, "request_streamed", bounded)


def _install_loopback(monkeypatch, app, calls: list) -> None:
    """Every remote call loops back into *app* as SJC answering.

    The ``api`` op goes through remote_loopback (T5a's helper: the caller's
    remote_api and the target's streamed dispatch both real). Before T5a
    merges, the per-op legacy path (``session_control_client.peer_request``
    with ``send``/``stop``/``tail``) is looped into the legacy inbound
    handlers too, so the simulator reads what production does today; T5a
    deletes that path and with it this branch."""
    from tools.dashboard.tests import remote_loopback

    remote_loopback.install(monkeypatch, app, calls=calls)
    _bound_requests(monkeypatch)
    if not hasattr(scc, "peer_request"):
        return
    from tools.dashboard import server

    legacy = {"send": "_inbound_session_send", "stop": "_inbound_session_stop",
              "tail": "_inbound_session_tail"}

    async def peer_request(scope, args, *, timeout):
        op = args.get("op")
        calls.append(("fleet-legacy", args.get("machine_pub"), op, ""))
        handler = getattr(server, legacy.get(op, ""), None)
        if handler is None:
            return scc.refusal(scc.UNKNOWN_OP, f"{op!r} is not simulated")
        return await handler(args.get("body") or {}, remote_loopback.CALLER_MACHINE)

    monkeypatch.setattr(scc, "peer_request", peer_request)
