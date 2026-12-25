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
from pathlib import Path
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
    # A microVM session's placement (its record, §10.1): where it runs.
    "backend", "host", "host_machine_pub", "host_label",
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
        another machine's transcript names a session here; ``vm``: the bare
        name, the session recorded as a microVM (:func:`install_host`)."""
        name = name or self.session
        if where in ("local", "vm"):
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
                .replace("{m}", "" if where in ("local", "vm") else f"_machine={SJC_PUB}"))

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
                target = re.sub(r"^=(.*):$", r"\1", words[words.index("-t") + 1])       # tmux_route.exact: the session's whole name
                self.log.append(("keys", target, tuple(words[words.index("-t") + 2:])))
                return real.CompletedProcess(argv, 0, b"", b"")
            if "has-session" in words:
                target = words[words.index("-t") + 1]
                return real.CompletedProcess(argv, 0 if exists(target) else 1, b"", b"")
            return real.CompletedProcess(argv, 0, b"", b"")

        async def paste(name, message, *args, **kwargs):
            # A microvm session has no pane here: tmux_send's own path sends
            # its text through its host (tools/dashboard/tmux_send.py), run
            # for real and awaited so the call's effect is complete when it
            # answers. Only a pane on this machine is faked.
            from tools.dashboard import tmux_route
            from tools.dashboard import tmux_send as real_send

            if tmux_route.runtime_host(name) is not None:
                await real_send.tmux_send_awaited(name, message)
                return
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


# ── a microVM session's host (graph://11b8d0f1-4b0 §10.1, auto-6r4x0) ──────

#: The Firecracker host service the VM view's session runs on, and its
#: persona in the session's organization (as fleet_machines.org_hosts names
#: it).
HOST_PUB = "f3" * 32
HOST_PERSONA = "d3" * 32
HOST_LABEL = "SJC-3"
GRANT_SIZE = {"vcpu": 16, "mem_mib": 16384}
GRANT_DISK = {"session_gib": 16, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01",
              "scratch_gib": 64}


#: The simulated guest's tmux: logs each command (with a load-buffer's
#: stdin) as a JSON line, then runs the real tmux.
TMUX_SHIM = """#!/usr/bin/env python3
import json, os, subprocess, sys
argv = sys.argv[1:]
data = sys.stdin.buffer.read() if "load-buffer" in argv and argv[-1:] == ["-"] else None
with open(os.environ["FC_SIM_TMUX_LOG"], "a") as log:
    log.write(json.dumps({"argv": argv, "stdin": data.decode("utf-8", "replace")
                          if data is not None else None}) + "\\n")
sys.exit(subprocess.run([os.environ["FC_SIM_REAL_TMUX"], *argv], input=data).returncode)
"""


class SimHost:
    """The host service a microVM session runs on, played by its REAL app
    (``session_api.make_app``: the session routes and the runtime routes that
    call the guest agent), its VM lifecycle the S1 harness's
    (``microvm_harness.guest_life``: the host tests' FakeLife whose start
    boots the REAL guest agent, ``GuestVM``, its vsock ports as Unix sockets,
    auto-c08ol). The session is created on it through
    ``POST /api/session/create`` with a real grant, by this dashboard's
    serving key and persona in the session's organization: every later call
    arrives as that member's dashboard, as production's organization channel
    proves it.

    ``calls`` receives ``(method, path, query, request body bytes)`` for
    each call that reached it."""

    def __init__(self, tmp_path, session: str, org: str, repos_for=None):
        self.tmp, self.session, self.org = tmp_path / "simhost", session, org
        #: ``repos_for(guest dirs) -> launch.json repos``: the session's clones
        #: in its guest, as the host's worktree routes read them.
        self.repos_for = repos_for
        self.calls: list[tuple[str, str, str, int]] = []

    # the host service, its VM the real guest agent (microvm_harness) ----

    def start(self) -> "SimHost":
        import asyncio
        import hashlib
        import shutil
        import time

        from tools.dashboard import microvm_launch, remote_api
        from tools.dashboard.tests import microvm_harness
        from tools.fleet.hostsvc import guest_link, session_api
        from tools.fleet.hostsvc.tests.test_session_api import capacity_for
        from tools.network import session_grant
        from tools.network.idkit import KeyPair, Subject, issue_cert

        # The guest's tmux, through a shim that logs each command: what the
        # guest typed into its terminal (effects_since), as FakeTmux logs
        # this machine's.
        self.tmp.mkdir(parents=True)
        shim_dir = self.tmp / "shim"
        shim_dir.mkdir()
        (shim_dir / "tmux").write_text(TMUX_SHIM)
        (shim_dir / "tmux").chmod(0o755)
        self.tmux_log = self.tmp / "tmux-commands.jsonl"
        self.tmux_log.touch()
        import os

        env = {"PATH": f"{shim_dir}:{os.environ.get('PATH', '')}",
               "FC_SIM_TMUX_LOG": str(self.tmux_log), "FC_SIM_REAL_TMUX": shutil.which("tmux")}
        self.links_connector = guest_link.UnixDirConnector({})
        # A short base, as the S1 tests use: a socket path is bounded.
        import tempfile

        self.vms = Path(tempfile.mkdtemp(prefix="pb-", dir="/tmp"))
        # The board delivers no secrets, so its guest needs no ramfs and no
        # user namespace: it runs wherever the gate runs.
        self.life = microvm_harness.guest_life(self.vms, self.links_connector, env,
                                               namespace=False)

        self.persona, self.serving = KeyPair.generate(), KeyPair.generate()
        now = int(time.time())
        cert = issue_cert(self.persona, self.serving.public_hex, scope=("fleet:sync",),
                          org=self.org, subject=Subject("persona", self.persona.public_hex),
                          not_before=now - 60, not_after=now + 7 * 86_400)
        self.grant = session_grant.build(
            self.serving, cert, session=self.session, host_machine_pub=HOST_PUB,
            workspace="autonomy-developer", image="autonomy/autonomy-developer",
            size=GRANT_SIZE, disk=GRANT_DISK)
        self.caller = remote_api.RemoteCaller(remote_api.ORG, machine_pub=self.serving.public_hex,
                                              persona=self.persona.public_hex, org=self.org)
        self.service = session_api.SessionService(self.life, host_machine_pub=HOST_PUB,
                                                  state_dir=str(self.tmp / "state"),
                                                  capacity=capacity_for(self.tmp))
        self.links = guest_link.GuestLinks(self.links_connector)
        self.vm = self.life.guest(self.session)
        self.app = session_api.make_app(self.service, self.links,
                                        guest_output=str(self.vm.dirs["output"]))
        bundle = self._bundle(self.repos_for(self.vm.dirs) if self.repos_for else [])
        launch = {"session": self.session, "project": "autonomy-developer", "harness": "claude",
                  "operation_id": "0f" * 16, "size": GRANT_SIZE, "grant": self.grant,
                  "bundle_sha256": hashlib.sha256(bundle).hexdigest()}
        content_type, pieces = microvm_launch.multipart(launch, bundle)

        async def create():
            reply = await remote_api.dispatch(
                self.app, {"method": "POST", "path": "/api/session/create", "query": "",
                           "headers": {"content-type": content_type}}, self.caller, pieces())
            return json.loads([m async for m in reply][0])["result"]["status"]

        status = asyncio.run(create())
        if status != 202:
            raise RuntimeError(f"the simulated host refused the session: {status}")
        # The harness in its tmux session, as the start sequence leaves it.
        self.links.request(self.session, "harness.start", {"argv": ["sh"], "env": {"PS1": "$ "}})
        return self

    def effects_mark(self) -> int:
        return len(self.tmux_log.read_text().splitlines())

    def effects_since(self, mark: int) -> list[tuple]:
        """What the guest typed into its harness terminal since *mark*, as
        FakeTmux logs this machine's: ``("paste", session, text)`` for a
        pasted buffer (its Enter keys belong to it), ``("keys", session,
        keys)`` for keys sent."""
        out, buffers = [], {}
        for line in self.tmux_log.read_text().splitlines()[mark:]:
            rec = json.loads(line)
            words = rec["argv"][2:] if rec["argv"][:1] == ["-S"] else rec["argv"]
            if not words:
                continue
            if words[0] == "load-buffer" and "-b" in words:
                buffers[words[words.index("-b") + 1]] = rec.get("stdin") or ""
            elif words[0] == "paste-buffer" and "-b" in words:
                text = buffers.get(words[words.index("-b") + 1], "")
                out.append(("paste", self.session,
                            re.sub(r'timestamp="[^"]*"', 'timestamp=""', text)))
            elif words[0] == "send-keys" and "-t" in words:
                keys = tuple(words[words.index("-t") + 2:])
                if keys == ("\r",) and out and out[-1][0] == "paste":
                    continue
                out.append(("keys", self.session, keys))
        return out

    @staticmethod
    def _bundle(repos: list) -> bytes:
        """The launch bundle: a tar holding .autonomy/launch.json."""
        import io
        import tarfile

        doc = json.dumps({"v": 1, "repos": repos}).encode()
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tar:
            info = tarfile.TarInfo(".autonomy/launch.json")
            info.size = len(doc)
            tar.addfile(info, io.BytesIO(doc))
        return out.getvalue()

    async def request(self, body: dict, request_body):
        """One ``api`` call reaching the host, as the member's dashboard."""
        from tools.dashboard import remote_api
        from tools.dashboard.tests import remote_loopback

        entry = [body["method"], body["path"], body.get("query", ""), 0]
        if isinstance(request_body, (bytes, bytearray)):
            entry[3] = len(request_body)
            request_body = remote_loopback._chunks(request_body)
        elif request_body is not None:
            inner = request_body

            async def counted():
                async for chunk in inner:
                    entry[3] += len(chunk)
                    yield chunk

            request_body = remote_loopback._chunks(counted())
        self.calls.append(entry)
        reply = await remote_api.dispatch(self.app, body, self.caller, request_body)
        self.calls[self.calls.index(entry)] = tuple(entry)
        return await remote_loopback.as_relayed(reply)

    def close(self) -> None:
        import shutil

        for ctl in list(self.links.controls.values()):
            ctl.sock.close()
        self.life.halt_all()
        shutil.rmtree(self.vms)


def install_host(sim: "ParitySim", monkeypatch, tmp_path, repos_for=None) -> SimHost:
    """Give *sim* a microVM view: the simulated host service, its
    organization listing it, and the transport sending the host's calls to
    it (every other call still loops back as SJC). ``sim.vm(True)`` records
    the session as a microVM on that host, ``sim.vm(False)`` as a container
    again; the record is the only thing that differs (record-derived
    placement: the address stays bare)."""
    from tools.dashboard import fleet_machines
    from tools.dashboard import member_message_client as mmc
    from tools.dashboard.dao import dashboard_db
    from tools.fleet.hostsvc import session_api

    # The host's stop asks the guest to shut down and waits up to its grace
    # (10 s) for the power-off; under a loaded test run the sim guest can
    # take that long, so the kill row would measure load (auto-x4jid).
    monkeypatch.setattr(session_api, "SHUTDOWN_GRACE_S", 1)
    org = session_presence.session_org(dashboard_db.get_session(sim.session) or {})
    if not org:
        raise RuntimeError(f"{sim.session} belongs to no organization")
    host = SimHost(tmp_path, sim.session, org, repos_for).start()
    listed = {"org": org, "persona_pub": HOST_PERSONA, "machine_pub": HOST_PUB,
              "machine_id": "e3" * 32, "invite_id": "inv-host"}
    real_hosts = fleet_machines.org_hosts
    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: (
        [dict(listed)] if orgs is None or org in orgs else []) + list(real_hosts(orgs) or []))
    inner = mmc.request_streamed

    async def org_call(target, op, body=None, *, timeout=15.0, request_body=None):
        if isinstance(target, dict) and target.get("machine_pub") == HOST_PUB:
            assert op == "api"
            return await host.request(body, request_body)
        return await inner(target, op, body, timeout=timeout, request_body=request_body)

    monkeypatch.setattr(mmc, "request_streamed", org_call)
    _bound_requests(monkeypatch)          # a host call is one peer message too
    # The simulated host's stream is up. A send to a microvm session is
    # deliverable only while it is (tmux_route.deliverable, auto-q92rg). An
    # earlier test in the same worker that started the app leaves the app's
    # RemoteEvents.connected installed (set_host_connected), which has no
    # stream to this host and answers False: identity refresh then answered
    # "target session not found" under parallel runs.
    from tools.dashboard import tmux_route
    real_connected = tmux_route._host_connected
    monkeypatch.setattr(tmux_route, "_host_connected", lambda pub: pub == HOST_PUB or bool(
        real_connected is not None and real_connected(pub)))

    def vm(on: bool) -> None:
        if on:
            dashboard_db.set_session_placement(
                sim.session, backend=dashboard_db.BACKEND_MICROVM, host=HOST_LABEL,
                host_machine_pub=HOST_PUB, grant_id=host.grant["grant_id"],
                host_persona_pub=HOST_PERSONA)
        else:
            dashboard_db.set_session_placement(sim.session, backend=dashboard_db.BACKEND_CONTAINER)

    sim.host, sim.vm = host, vm
    return host


def route_rule(app, method: str, path: str):
    """The ``@remote`` rule of the route *method* *path* reaches in *app*
    (None when it has none or no route matches)."""
    from urllib.parse import urlsplit

    from starlette.routing import Match, Mount

    from tools.dashboard import remote_api

    scope = {"type": "http", "method": method, "path": urlsplit(path).path,
             "root_path": "", "path_params": {}}

    def walk(routes, scope):
        for route in routes:
            match, child = route.matches(scope)
            if match is Match.FULL:
                inner = getattr(route, "routes", None)
                if isinstance(route, Mount) and inner is not None:
                    found = walk(inner, {**scope, **child})
                    if found is not None:
                        return found
                    continue
                return route
        return None

    route = walk(app.router.routes, scope)
    return remote_api.rule_of(getattr(route, "endpoint", None)) if route is not None else None
