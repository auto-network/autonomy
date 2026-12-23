"""From a reported address to the organization, without telling more."""

from __future__ import annotations

import io
import json

import pytest

from tools.network.registry import admin
from tools.network.registry.tests import test_host_leases as hosts
from tools.network.registry.tests.conftest import NOW, ORG, mint_link, register, revoke_link
from tools.network.registry.whose import whose


@pytest.fixture
def reported(client, app, clock, root, tmp_path):
    """A page and two links of one organization, in a database file."""
    register(client, clock, root)
    with hosts._tunnel(client, clock, root) as (ws, *_rest):
        assert hosts._ctrl(ws, "host-register", {
            "reservation": hosts._reservation(hosts.PERSONA_A, "page"),
            "host": hosts._host("page", hosts.PERSONA_A)})["ok"] is True
    link, gone = (mint_link(client, clock, root, target_type=kind,
                            meta={"label": "a private title"})["token"] for kind in ("note", "design"))
    revoke_link(client, clock, root, gone)
    app.state.store.set_org_block(ORG, True, by_whom="a", reason="b", now=NOW)
    path = tmp_path / "registry.db"
    app.state.store._conn.execute("VACUUM INTO ?", (str(path),))
    return path, hosts._host("page", hosts.PERSONA_A), link, gone


def test_a_page_by_any_way_of_writing_it(reported):
    path, host, *_links = reported
    for address in (f"https://{host}/some/where?x=1#y", host, host.upper() + ".", f"http://{host}:443/"):
        found = whose(path, address, now=NOW)
        assert (found["organization"], found["it_is"]) == (ORG, "a page, or its owner's own dashboard")
    assert (found["blocked"], found["has_grant"], found["its_pages"], found["its_links"]) == (
        True, False, 1, 2)


def test_a_link_and_it_is_never_printed(reported):
    path, _host, link, gone = reported
    found = whose(path, f"https://relay.auto.network/l/{link}#k=abc", now=NOW)
    assert (found["organization"], found["kind"], found["open"]) == (ORG, "note", True)
    assert link not in json.dumps(found) and "private title" not in json.dumps(found)
    assert whose(path, f"https://relay.auto.network/l/{gone}", now=NOW)["open"] is False


@pytest.mark.parametrize("address, says", [
    ("https://somebody.example/", "no page"), ("", "isn't an address"),
    ("https://relay.auto.network/l/" + "0" * 32, "no such link"),
])
def test_what_is_not_ours_is_said_plainly(reported, address, says):
    with pytest.raises(ValueError, match=says):
        whose(reported[0], address, now=NOW)


def _ask(path, monkeypatch, text):
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-1")
    monkeypatch.setattr(admin.sys, "stdin", io.StringIO(text))
    return admin.main(["--db", str(path), "whose"])


def test_the_command_asks_for_the_address_and_may_run_in_a_session(reported, monkeypatch, capsys):
    path, host, link, _gone = reported
    before = path.read_bytes()
    assert _ask(path, monkeypatch, f"{host}\n") == 0
    assert _ask(path, monkeypatch, f"  https://relay.auto.network/l/{link}#k=x\n") == 0
    first, second = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert first["organization"] == second["organization"] == ORG
    assert path.read_bytes() == before


def test_it_takes_no_address_on_the_command_line(reported):
    with pytest.raises(SystemExit):
        admin.main(["--db", str(reported[0]), "whose", "https://page.example/"])


HIDDEN = ["$(touch {f})", "`touch {f}`", "\"; touch {f}; \"", "' ; touch {f} ; '", "\x1b]0;title\x07",
          "\x1b[2J", "|touch {f}", "\u202egro.elpmaxe"]


@pytest.mark.parametrize("hidden", HIDDEN)
def test_hidden_commands_are_only_text_here_and_on_the_way(reported, monkeypatch, capsys, tmp_path, hidden):
    path, host, *_links = reported
    touched = tmp_path / "touched"
    text = hidden.replace("{f}", str(touched))
    _ask(path, monkeypatch, f"https://{host}/{text}\nsecond line {text}\n")
    out = capsys.readouterr()
    # To the server it goes as input; the command that ssh carries stays the same.
    sent = []
    monkeypatch.setattr(admin.subprocess, "run", lambda cmd, **kw:
                        sent.append((cmd, kw)) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(admin.sys, "stdin", io.StringIO(f"https://{host}/{text}\n"))
    admin.main(["--target", "root@registry.auto.network", "whose"])
    out_2 = capsys.readouterr()
    for command, how in sent:
        assert command[-1].endswith(" whose") and "touch" not in " ".join(command)
        assert "\n" not in how["input"][:-1]
    for printed in (out.out, out.err, out_2.out, out_2.err):
        assert "touch" not in printed and "\x1b" not in printed and "\u202e" not in printed
    assert not touched.exists()


def test_a_link_stands_in_no_command_and_no_log_on_either_hop(reported, monkeypatch):
    path, _host, link, _gone = reported
    pasted, calls = f"https://relay.auto.network/l/{link}#k=the-key\n", []
    monkeypatch.setattr(admin.subprocess, "run", lambda cmd, **kw:
                        calls.append((cmd, kw)) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(admin.sys, "stdin", io.StringIO(pasted))
    assert admin.main(["--target", "root@registry.auto.network", "whose"]) == 0
    ((ssh, how),) = calls
    assert link not in " ".join(ssh) and how["input"] == f"https://relay.auto.network/l/{link}\n"

    # On the server, as root: the same program again as the service's user.
    monkeypatch.setattr(admin.os, "geteuid", lambda: 0)
    original = admin.Path.stat
    monkeypatch.setattr(admin.Path, "stat", lambda self, **kw: type(
        "S", (), {"st_uid": 63703, "st_mode": original(self, **kw).st_mode})())
    left = io.StringIO(how["input"])
    monkeypatch.setattr(admin.sys, "stdin", left)
    assert admin.main(["--db", str(path), "whose"]) == 0
    unit, how = calls[-1]
    assert unit[0] == "systemd-run" and "--pipe" in unit and "input" not in how
    assert "--description=registry admin whose" in unit and link not in " ".join(unit)
    assert left.read() == f"https://relay.auto.network/l/{link}\n"      # left for the program


def test_an_endless_line_is_refused(reported, monkeypatch, capsys):
    path, host, *_links = reported
    assert _ask(path, monkeypatch, f"https://{host}/" + "a" * 100_000) == 2
    assert _ask(path, monkeypatch, f"https://{host}/" + "a" * 1000 + "\n") == 0
    assert len(capsys.readouterr().err) < 200


def test_what_is_pasted_behind_the_first_line_never_reaches_the_shell(reported):
    """The real thing: a terminal, a shell, and a paste of two lines."""
    import os
    import pty
    import select
    import sys
    import time
    from pathlib import Path

    path, host, *_links = reported
    touched, repo = path.parent / "touched", Path(admin.__file__).resolve().parents[3]
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execvp("sh", ["sh"])
    seen = b""

    def until(what, seconds=20):
        nonlocal seen
        end = time.monotonic() + seconds
        while what not in seen and time.monotonic() < end:
            if select.select([terminal], [], [], 0.1)[0]:
                seen += os.read(terminal, 4096)
        assert what in seen, seen[-800:]

    try:
        os.write(terminal, f"{sys.executable} -m tools.network.registry.admin --db {path} whose; echo do''ne\n".encode())
        until(b"then Enter: ")
        os.write(terminal, f"https://{host}/x\ntouch {touched}\n".encode())
        until(b"done\r\n")
        os.write(terminal, b"echo sti''ll here\n")
        until(b"still here")
        assert ORG.encode() in seen and not touched.exists()
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        os.close(terminal)
