"""read_secret_file: a session's own delivered credential, read back from its
private ramfs for a child it launches on this runner. The read runs as the
session uid and takes only a regular file, bounded, so a session that
replaced an entry with a symlink, FIFO or device gets nothing it could not
already read itself."""

from __future__ import annotations

import subprocess

import pytest

from agents import secret_ramfs


def _helper(monkeypatch, *, returncode=0, stdout=b"", stderr=b""):
    seen = {}

    def fake_run(cmd, *, capture_output=None, text=None, timeout=None):
        if cmd[:2] == ["docker", "inspect"]:                    # on which runtime it is
            return subprocess.CompletedProcess(cmd, 0, "runc\n", "")
        seen.update(cmd=cmd, timeout=timeout)

        class R:
            pass

        r = R()
        r.returncode, r.stdout, r.stderr = returncode, stdout, stderr
        return r

    monkeypatch.setattr(secret_ramfs.subprocess, "run", fake_run)
    monkeypatch.setattr(secret_ramfs, "_container_pid", lambda c: 77)
    monkeypatch.setattr(secret_ramfs, "_container_image", lambda c: "img")
    return seen


@pytest.mark.parametrize("container, filename", [
    ("../x", "env.GH_TOKEN"), ("auto-x", "../etc/shadow"), ("auto-x", "a b"),
    ("auto-x", ".."), ("auto-x", "x;rm -rf /")])
def test_unsafe_names_are_refused(monkeypatch, container, filename):
    _helper(monkeypatch)
    with pytest.raises(secret_ramfs.ProvisionError):
        secret_ramfs.read_secret_file(container, filename)


def test_a_gone_container_or_an_absent_file_reads_nothing(monkeypatch):
    def gone(c):
        raise secret_ramfs.ProvisionError("not running")

    ran = []
    monkeypatch.setattr(secret_ramfs, "_container_pid", gone)
    monkeypatch.setattr(secret_ramfs.subprocess, "run", lambda *a, **k: ran.append(a))
    assert secret_ramfs.read_secret_file("auto-x", "env.GH_TOKEN") is None and ran == []
    _helper(monkeypatch, returncode=2)
    assert secret_ramfs.read_secret_file("auto-x", "env.GH_TOKEN") is None


def test_the_read_drops_to_the_session_uid_and_takes_one_bounded_regular_file(monkeypatch):
    seen = _helper(monkeypatch, stdout=b"ghp_X")
    assert secret_ramfs.read_secret_file("auto-x", "env.GH_TOKEN", uid=1000) == b"ghp_X"
    cmd = seen["cmd"]
    # Root only to enter the namespace; the read itself is the session's.
    assert cmd[cmd.index("-S") + 1] == "1000" and cmd[cmd.index("-G") + 1] == "1000"
    assert cmd.index("-S") < cmd.index("--") and "77" in cmd
    script = cmd[-1]
    assert '[ -f "$f" ] && [ ! -L "$f" ] || exit 5' in script
    assert f"head -c {secret_ramfs.MAX_SECRET_READ_BYTES + 1}" in script
    assert "/run/secrets/env.GH_TOKEN" in script
    # Exact file only: never mounts, never lists the directory.
    assert "mount" not in script and "ls " not in script and "*" not in script
    assert seen["timeout"] == 10


@pytest.mark.parametrize("returncode, stdout", [
    (5, b"SECRET-FROM-ELSEWHERE"),                                    # symlink, FIFO, device
    (0, b"S" * (secret_ramfs.MAX_SECRET_READ_BYTES + 1)),             # /dev/zero-style
    (1, b"SECRET-PARTIAL"),                                          # helper failed
])
def test_refusals_return_no_bytes_and_name_no_content(monkeypatch, returncode, stdout):
    _helper(monkeypatch, returncode=returncode, stdout=stdout, stderr=b"head: error")
    with pytest.raises(secret_ramfs.ProvisionError) as exc:
        secret_ramfs.read_secret_file("auto-x", "claude-credentials.json")
    assert "SECRET" not in str(exc.value) and "SSSS" not in str(exc.value)


@pytest.mark.parametrize("hangs", ["inspect", "run"])
def test_a_hung_read_is_a_refusal(monkeypatch, hangs):
    _helper(monkeypatch)
    answers = secret_ramfs.subprocess.run

    def hung(cmd, **kwargs):
        if cmd[1] == hangs:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return answers(cmd, **kwargs)

    monkeypatch.setattr(secret_ramfs.subprocess, "run", hung)
    with pytest.raises(secret_ramfs.ProvisionError, match="timed out"):
        secret_ramfs.read_secret_file("auto-x", "env.GH_TOKEN")
