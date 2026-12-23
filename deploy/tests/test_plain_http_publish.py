"""The plain-HTTP first screen: serve.sh turns the listener on, compose publishes
it on localhost, and both installers pick its host port deterministically.

The listener itself is tested in tools/dashboard/tests/test_plain_listener.py;
this file pins the deployment wiring around it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "docker-compose.yml"
SERVE = REPO_ROOT / "deploy" / "serve.sh"
QUICKSTART = REPO_ROOT / "deploy" / "quickstart.sh"
INSTALL = REPO_ROOT / "deploy" / "install-published.sh"


def _compose_config(extra_env: dict[str, str] | None = None) -> dict:
    if not shutil.which("docker"):
        pytest.skip("docker compose CLI not available")
    env = dict(os.environ)
    env.setdefault("AUTONOMY_HOST_HOME", str(Path.home()))
    env.setdefault("AUTONOMY_SUBNET", "172.16.0.0/24")
    env.update(extra_env or {})
    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "config", "--format", "json"],
        capture_output=True, text=True, cwd=str(REPO_ROOT), env=env, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _plain_publish(config: dict) -> dict:
    ports = config["services"]["dashboard"]["ports"]
    plain = [p for p in ports if int(p["target"]) == 8081]
    assert len(plain) == 1, ports
    return plain[0]


def test_compose_publishes_the_plain_listener_on_localhost_port_80_by_default():
    assert "DASHBOARD_HTTP_PORT" not in os.environ
    publish = _plain_publish(_compose_config())
    assert str(publish["published"]) == "80"
    assert publish["host_ip"] == "127.0.0.1"
    assert publish["protocol"] == "tcp"


def test_compose_honours_the_recorded_http_port():
    publish = _plain_publish(_compose_config({"DASHBOARD_HTTP_PORT": "8088"}))
    assert str(publish["published"]) == "8088"
    assert publish["host_ip"] == "127.0.0.1"


def test_serve_sh_turns_the_listener_on_at_8081_and_keeps_the_tls_bind():
    text = SERVE.read_text()
    assert re.search(r'^export DASHBOARD_PLAIN_PORT="\$\{DASHBOARD_PLAIN_PORT:-8081\}"$', text, re.M)
    assert '--port "${DASHBOARD_PORT:-8080}"' in text
    assert "$SSL_ARGS" in text
    # The export precedes the exec that inherits it.
    assert text.index("export DASHBOARD_PLAIN_PORT") < text.index("exec python3 -m tools.dashboard.reload_with_notice")


# ── the installers' port probe ────────────────────────────────────────────

def _functions(script: Path, names: tuple[str, ...]) -> str:
    """The named top-level bash functions, extracted verbatim from the script."""
    text = script.read_text()
    out = []
    for name in names:
        match = re.search(rf"^{name}\(\) \{{.*?^\}}$|^{name}\(\) \{{[^\n]*\}}$", text, re.M | re.S)
        assert match, f"{name} not found in {script.name}"
        out.append(match.group(0))
    return "\n".join(out)


def _choose(script: Path, workdir: Path, requested: str, *candidates: int) -> tuple[int, str]:
    names = ("set_env", "port_is_free", "choose_http_port") if script is INSTALL else ("port_is_free", "choose_http_port")
    body = _functions(script, names) + f'\nchoose_http_port "{requested}" ' + " ".join(map(str, candidates)) + "\n"
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=str(workdir),
                            capture_output=True, text=True, timeout=30)
    return result.returncode, result.stdout.strip()


def _busy_and_free_ports():
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    return holder, holder.getsockname()[1], free


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_probe_skips_a_busy_port_and_records_the_first_free_one_once(script, tmp_path):
    holder, busy, free = _busy_and_free_ports()
    env_file = tmp_path / ".env"
    env_file.write_text("DASHBOARD_PORT=8080\n")
    try:
        code, chosen = _choose(script, tmp_path, "", busy, free)
        assert (code, chosen) == (0, str(free))
        assert env_file.read_text() == f"DASHBOARD_PORT=8080\nDASHBOARD_HTTP_PORT={free}\n"

        # A second run keeps the recorded port even though the busy one is
        # now first and free would be chosen again: the record wins.
        holder.close()
        code, chosen = _choose(script, tmp_path, "", busy, free)
        assert (code, chosen) == (0, str(free))
        assert env_file.read_text().count("DASHBOARD_HTTP_PORT=") == 1
    finally:
        holder.close()


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_probe_fails_when_every_candidate_is_busy(script, tmp_path):
    holder, busy, _free = _busy_and_free_ports()
    (tmp_path / ".env").write_text("")
    try:
        code, chosen = _choose(script, tmp_path, "", busy, busy)
        assert code == 1 and chosen == ""
        assert "DASHBOARD_HTTP_PORT" not in (tmp_path / ".env").read_text()
    finally:
        holder.close()


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_an_explicit_http_port_is_recorded_without_probing(script, tmp_path):
    holder, busy, _free = _busy_and_free_ports()
    (tmp_path / ".env").write_text("DASHBOARD_HTTP_PORT=80\n")
    try:
        code, chosen = _choose(script, tmp_path, str(busy), busy)
        assert (code, chosen) == (0, str(busy))
        assert (tmp_path / ".env").read_text() == f"DASHBOARD_HTTP_PORT={busy}\n"
    finally:
        holder.close()


def test_installers_print_the_plain_url_as_the_first_screen():
    assert "http://localhost:${HTTP_PORT}" in QUICKSTART.read_text()
    assert 'open http://localhost:${HTTP_PORT}/' in INSTALL.read_text()
    for script in (QUICKSTART, INSTALL):
        assert "--http-port) HTTP_PORT=" in script.read_text()


# ── under WSL: the Windows side of localhost ──────────────────────────────

def _fake_powershell(bindir: Path, busy_port: int | None, ping_code: str) -> None:
    """A powershell.exe stand-in: reports the listener state for one port and
    a fixed status code for the Invoke-WebRequest check."""
    bindir.mkdir(exist_ok=True)
    script = bindir / "powershell.exe"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'cmd="$*"\n'
        f'if [[ "$cmd" == *Get-NetTCPConnection* ]]; then\n'
        f'  [[ "$cmd" == *"-LocalPort {busy_port} "* ]] && echo busy || echo free\n'
        f'elif [[ "$cmd" == *Invoke-WebRequest* ]]; then echo "{ping_code}"\n'
        f'fi\n'
    )
    script.chmod(0o755)


def _run_functions(script: Path, workdir: Path, body: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    names = ("is_wsl", "wsl_powershell", "port_is_free", "choose_http_port", "windows_first_screen_check")
    if script is INSTALL:
        names = ("set_env", *names)
    full = _functions(script, names) + "\n" + body + "\n"
    return subprocess.run(["bash", "-euo", "pipefail", "-c", full], cwd=str(workdir),
                          capture_output=True, text=True, timeout=30, env={**os.environ, **env})


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_under_wsl_a_port_windows_holds_is_busy_even_when_the_distro_is_free(script, tmp_path):
    _holder, _busy, free_a = _busy_and_free_ports()
    _holder.close()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_b = probe.getsockname()[1]
    (tmp_path / ".env").write_text("")
    _fake_powershell(tmp_path / "bin", busy_port=free_a, ping_code="200")
    env = {"WSL_DISTRO_NAME": "Ubuntu", "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}

    result = _run_functions(script, tmp_path, f'choose_http_port "" {free_a} {free_b}', env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(free_b)

    # Without WSL the same fake is never consulted: the first free port wins.
    elsewhere = tmp_path / "plain"
    elsewhere.mkdir()
    (elsewhere / ".env").write_text("")
    plain = _run_functions(script, elsewhere, f'choose_http_port "" {free_a} {free_b}',
                           {"PATH": env["PATH"], "WSL_OSRELEASE_FILE": "/dev/null"})
    assert plain.returncode == 0, plain.stderr
    assert plain.stdout.strip() == str(free_a)


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_under_wsl_the_final_check_runs_from_windows(script, tmp_path):
    env = {"WSL_DISTRO_NAME": "Ubuntu", "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    _fake_powershell(tmp_path / "bin", busy_port=None, ping_code="200")
    ok = _run_functions(script, tmp_path, "windows_first_screen_check 80 8080", env)
    assert ok.returncode == 0 and "Windows reaches http://localhost:80 (200)" in ok.stdout

    _fake_powershell(tmp_path / "bin", busy_port=None, ping_code="0")
    warned = _run_functions(script, tmp_path, "windows_first_screen_check 80 8080", env)
    assert warned.returncode == 0
    assert "WARNING: Windows could not reach http://localhost:80/api/ping" in warned.stderr
    assert "https://localhost:8080/" in warned.stderr

    quiet = _run_functions(script, tmp_path, "windows_first_screen_check 80 8080",
                           {"PATH": env["PATH"], "WSL_OSRELEASE_FILE": "/dev/null"})
    assert quiet.stdout == "" and quiet.stderr == ""


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_under_sudo_wsl_is_detected_from_the_kernel_release(script, tmp_path):
    """sudo's env_reset drops WSL_DISTRO_NAME and secure_path drops /mnt/c; the
    kernel release still says microsoft, and powershell is still consulted."""
    osrelease = tmp_path / "osrelease"
    osrelease.write_text("6.6.87.2-microsoft-standard-WSL2\n")
    _holder, _busy, free_a = _busy_and_free_ports()
    _holder.close()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_b = probe.getsockname()[1]
    (tmp_path / ".env").write_text("")
    _fake_powershell(tmp_path / "bin", busy_port=free_a, ping_code="200")
    env = {"WSL_OSRELEASE_FILE": str(osrelease), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    result = _run_functions(script, tmp_path, f'choose_http_port "" {free_a} {free_b}', env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(free_b)
    assert "WSL_DISTRO_NAME" not in env


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_wsl_without_reachable_powershell_says_the_checks_were_skipped_once(script, tmp_path):
    osrelease = tmp_path / "osrelease"
    osrelease.write_text("6.6.87.2-microsoft-standard-WSL2\n")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    (tmp_path / ".env").write_text("")
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    env = {"WSL_OSRELEASE_FILE": str(osrelease), "PATH": f"{empty_bin}:/usr/bin:/bin"}
    body = f'choose_http_port "" {free}; windows_first_screen_check {free} 8080'
    result = _run_functions(script, tmp_path, body, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(free)
    assert result.stderr.count("NOTE: this is WSL but powershell.exe was not found") == 1


# ── the Docker Engine API floor (volume subpath mounts, auto-8pohz) ──────

def _fake_docker(bindir: Path, api_version: str) -> None:
    bindir.mkdir(exist_ok=True)
    script = bindir / "docker"
    script.write_text("#!/usr/bin/env bash\n"
                      f'if [[ "$1" == version ]]; then echo "{api_version}"; exit 0; fi\n'
                      "exit 1\n")
    script.chmod(0o755)


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
@pytest.mark.parametrize("api, ok", [("1.44", False), ("1.45", True), ("1.47", True), ("1.52", True)])
def test_installers_name_the_engine_api_floor(script, tmp_path, api, ok):
    _fake_docker(tmp_path / "bin", api)
    body = _functions(script, ("docker_api_version", "require_docker_api")) + "\nrequire_docker_api 1.45\n"
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", body], capture_output=True, text=True,
                            timeout=30, env={**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"})
    assert (result.returncode == 0) is ok, result.stderr
    if not ok:
        assert "Docker Engine API 1.44 is too old" in result.stderr and "1.45" in result.stderr


def test_compose_mounts_of_the_code_volume_are_read_only():
    """The gateway is internet-facing and the dashboard hot-reloads from the
    same volume: neither Caddy nor certbot may write to it (reviewer)."""
    import yaml

    compose = yaml.safe_load(COMPOSE.read_text())
    for service in ("service-gateway", "service-certbot"):
        mounts = [v for v in compose["services"][service]["volumes"]
                  if isinstance(v, dict) and v.get("source") == "autonomy-code"]
        assert mounts, service
        assert all(m.get("read_only") is True and m.get("type") == "volume" for m in mounts), service


# ── who may set it up: the installers' part (tools/dashboard/first_setup.py) ──

BOTH = pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])


def _bash(body: str) -> str:
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", body], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout


@BOTH
@pytest.mark.parametrize("api,said", [("1.45", ""), ("1.47", ""), ("1.48", "checked"), ("1.51", "checked"),
                                      ("2.0", "checked"), ("", "")])
def test_the_local_door_is_checked_from_docker_28_on(script, api, said):
    body = (f"docker_api_version() {{ echo '{api}'; }}\nLOCAL_DOOR_API=1.48\n"
            + _functions(script, ("local_door",)) + "\nlocal_door\n")
    assert "\nLOCAL_DOOR_API=1.48\n" in script.read_text()
    assert _bash(body).strip() == said


@BOTH
@pytest.mark.parametrize("door", ["checked", ""])
def test_the_installer_prints_the_code_only_where_one_is_needed(script, door):
    body = (f"docker() {{ echo ABCD-EFGH-JKMN; }}\nLOCAL_DOOR='{door}' HTTP_PORT=8088 PORT=8080\n"
            + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    out = _bash(body)
    assert "https://<this-host>:8080/first-setup#code=ABCD-EFGH-JKMN" in out
    assert ("http://localhost:8088/first-setup#code=ABCD-EFGH-JKMN" in out) == (door == "")
    assert "http://localhost:8088/" in out
    assert not re.search(r"\?\S*ABCD", out)  # never where a server could log it


@BOTH
def test_a_machine_that_is_set_up_is_told_nothing_about_a_code(script):
    body = ("docker() { return 3; }\nLOCAL_DOOR='' HTTP_PORT=80 PORT=8080\n"
            + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    assert "code" not in _bash(body)


def test_compose_passes_on_what_the_installer_found():
    env = _compose_config({"AUTONOMY_LOCAL_DOOR": "checked"})["services"]["dashboard"]["environment"]
    assert env["AUTONOMY_LOCAL_DOOR"] == "checked"
    assert not _compose_config()["services"]["dashboard"]["environment"]["AUTONOMY_LOCAL_DOOR"]


def test_the_guides_send_the_first_visit_to_the_local_door():
    guide = (REPO_ROOT / "deploy" / "install" / "INSTALL.md").read_text()
    assert "Open `https://localhost:8080`" not in guide
    assert "-p 127.0.0.1:80:8081" in guide
    for text in (guide, (REPO_ROOT / "DEPLOY.md").read_text()):
        assert "# → https://localhost:8080" not in text
