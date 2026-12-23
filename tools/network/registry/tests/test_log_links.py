"""No log line names a link by its token, and an older log can be checked."""

from __future__ import annotations

import ast
import io
import json
import logging

import pytest

from tools.network.registry import admin
from tools.network.registry.log_links import links_in_log, tokens_in
from tools.network.registry.relay import link_ref, viewer_endpoint, TunnelHub
from tools.network.registry.store import RegistryStore
from tools.network.registry.tests.conftest import (
    NOW, ORG, mint_link, register, revoke_link,
)


class _Client:
    host = "203.0.113.77"


class _Socket:
    client = _Client()

    def __init__(self):
        self.closed = None

    async def accept(self):
        pass

    async def close(self, code=1000, reason=""):
        self.closed = code


class _Limiter:
    def __init__(self, begin=object(), resolve=object()):
        self._begin, self._resolve = begin, resolve

    def begin(self, _host):
        return self._begin

    def resolve(self, *_args):
        return self._resolve


@pytest.mark.parametrize("limiter", [_Limiter(begin=None), _Limiter(resolve=None), None])
def test_a_refused_dial_names_the_link_by_reference_only(client, app, clock, root, caplog, limiter):
    import asyncio

    register(client, clock, root)
    token = mint_link(client, clock, root)["token"]
    socket = _Socket()
    with caplog.at_level(logging.DEBUG):
        asyncio.run(viewer_endpoint(
            socket, token, TunnelHub(), app.state.store, clock, abuse_limiter=limiter))
    assert socket.closed is not None
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert f"link={link_ref(token)}" in text
    assert token not in text and token[:8] not in text
    assert _Client.host not in text


def test_no_log_call_in_the_relay_passes_a_token():
    """Every value handed to a log call: a token only ever inside link_ref()."""
    from pathlib import Path
    from tools.network.registry import relay

    def bare_tokens(node):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "link_ref":
            return []
        name = getattr(node, "id", None) or getattr(node, "attr", None) or ""
        found = [name] if "token" in name.lower() else []
        return found + [t for child in ast.iter_child_nodes(node) for t in bare_tokens(child)]

    loggers = {"logger", "_OPS_LOGGER", "_AUDIT_LOGGER"}
    calls = [node for node in ast.walk(ast.parse(Path(relay.__file__).read_text("utf-8")))
             if isinstance(node, ast.Call) and (
                 getattr(getattr(node.func, "value", None), "id", None) in loggers
                 or getattr(node.func, "id", None) == "_ops")]
    assert len(calls) > 15
    for call in calls:
        values = [*call.args, *(keyword.value for keyword in call.keywords)]
        assert [t for value in values for t in bare_tokens(value)] == [], f"line {call.lineno}"


def test_the_log_is_counted_and_only_open_links_are_listed(client, app, clock, root, tmp_path):
    register(client, clock, root)
    open_link = mint_link(client, clock, root)["token"]
    dead_link = mint_link(client, clock, root)["token"]
    revoke_link(client, clock, root, dead_link)
    lines = [
        f"relay dial refused (4426): no tunnel parked for org, token={open_link} org={ORG}",
        f'{{"logger":"http.log.error","request":{{"uri":"/l/{dead_link}"}}}}',
        f'{{"request":{{"uri":"/v1/links/{open_link}/envelope"}}}}',
        "relay dial refused (4404): token=never-was-a-link-0001",
    ]
    assert tokens_in(lines) == {open_link, dead_link, "never-was-a-link-0001"}

    path = tmp_path / "registry.db"
    app.state.store._conn.execute("VACUUM INTO ?", (str(path),))
    result = links_in_log(path, lines, now=clock())
    assert (result["links_named"], result["still_open"]) == (2, 1)
    assert result["open"][0]["link"] == link_ref(open_link)
    assert result["open"][0]["org"] == ORG
    assert open_link not in json.dumps(result)
    # Past the organization's own expiry nothing opens.
    assert links_in_log(path, lines, now=NOW + 10 * 365 * 86400)["still_open"] == 0


def test_the_admin_command_reads_standard_input(tmp_path, monkeypatch, capsys):
    path = tmp_path / "registry.db"
    RegistryStore(str(path)).close()
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    monkeypatch.setattr(admin.sys, "stdin", io.StringIO("nothing here\n"))
    assert admin.main(["--db", str(path), "links", "in-log"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "links_named": 0, "still_open": 0, "open": []}
