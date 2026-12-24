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
import signal
import socket
import subprocess
import time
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


def _tls_publish(config: dict) -> list[dict]:
    return [p for p in config["services"]["dashboard"]["ports"] if int(p["target"]) == 8080]


@pytest.mark.parametrize("env, host_ip, port", [
    ({}, None, "8080"),                                      # an existing node: as it always was
    ({"DASHBOARD_PORT": "9443"}, None, "9443"),
    ({"DASHBOARD_PORT": "127.0.0.1:8080"}, "127.0.0.1", "8080"),  # a node closed by hand before
    ({"DASHBOARD_BIND": ""}, None, "8080"),                  # opened again
    ({"DASHBOARD_BIND": "127.0.0.1"}, "127.0.0.1", "8080"),  # what a new install records
    ({"DASHBOARD_BIND": "127.0.0.1", "DASHBOARD_PORT": "9443"}, "127.0.0.1", "9443"),
])
def test_compose_publishes_the_dashboard_where_the_node_says(env, host_ip, port):
    [publish] = _tls_publish(_compose_config(env))
    # No host_ip at all keeps Docker's own default: every interface, IPv6 too.
    assert publish.get("host_ip") == host_ip
    assert str(publish["published"]) == port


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
    names = ("run_windows", "ask_windows", "port_is_free", "choose_http_port")
    if script is INSTALL:
        names = ("set_env", *names)
    body = _functions(script, names) + f'\nchoose_http_port "{requested}" ' + " ".join(map(str, candidates)) + "\n"
    result = subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=str(workdir),
                            capture_output=True, text=True, timeout=30)
    return result.returncode, result.stdout.strip()


def _busy_and_free_ports():
    holder = socket.socket()
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0))
    holder.listen(64)  # nobody accepts here: with 1 the third caller hangs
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
    a fixed status code for the check with Windows' own curl."""
    bindir.mkdir(exist_ok=True)
    script = bindir / "powershell.exe"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'cmd="$*"\n'
        f'if [[ "$cmd" == *Get-NetTCPConnection* ]]; then\n'
        f'  [[ "$cmd" == *"-LocalPort {busy_port} "* ]] && echo busy || echo free\n'
        f'elif [[ "$cmd" == *"curl.exe "*"/api/ping"* ]]; then echo "{ping_code}"\n'
        f'fi\n'
    )
    script.chmod(0o755)


def _run_functions(script: Path, workdir: Path, body: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    names = ("is_wsl", "wsl_powershell", "run_windows", "ask_windows", "port_is_free", "choose_http_port", "windows_first_screen_check")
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
    assert "WARNING: Windows does not see the page yet. Open http://localhost:80/" in warned.stderr
    assert "https://localhost:8080/" in warned.stderr
    # The first web request of a new PowerShell can take half a minute (seen).
    assert "Invoke-WebRequest" not in script.read_text() and "1..5" in script.read_text()

    quiet = _run_functions(script, tmp_path, "windows_first_screen_check 80 8080",
                           {"PATH": env["PATH"], "WSL_OSRELEASE_FILE": "/dev/null"})
    assert quiet.stdout == "" and quiet.stderr == ""


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_a_windows_that_never_answers_holds_nothing_up(script, tmp_path):
    """With a busy disk a PowerShell hung for minutes, and the installation with it."""
    (tmp_path / "bin").mkdir()
    shell = tmp_path / "bin" / "powershell.exe"
    shell.write_text("#!/usr/bin/env bash\nexec sleep 300\n")
    shell.chmod(0o755)
    env = {"WSL_DISTRO_NAME": "Ubuntu", "PATH": f"{shell.parent}:{os.environ['PATH']}", "WINDOWS_LIMIT": "1"}
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    began = time.monotonic()
    out = _run_functions(script, tmp_path, f'choose_http_port "" {free}; windows_first_screen_check {free} 8080', env)
    assert time.monotonic() - began < 10  # two questions, one second each
    assert out.returncode == 0 and str(free) in out.stdout
    assert "Windows was too busy to answer, so whether it sees the page was not checked" in out.stderr
    assert "WARNING" not in out.stderr


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_a_page_windows_gets_no_connection_to_is_warned_of(script, tmp_path):
    """Swallowed by a firewall, every try takes its whole time; played at a tenth of it."""
    (tmp_path / "bin").mkdir()
    shell = tmp_path / "bin" / "powershell.exe"
    shell.write_text(
        "#!/usr/bin/env bash\n"
        '[[ "$*" =~ 1\\.\\.([0-9]+).*-m\\ ([0-9]+).*Start-Sleep\\ ([0-9]+) ]] || exit 9\n'
        "tenths=$(( BASH_REMATCH[1] * (BASH_REMATCH[2] + BASH_REMATCH[3]) ))\n"
        'sleep "$((tenths / 10)).$((tenths % 10))"; echo 000\n')
    shell.chmod(0o755)
    limit = int(re.search(r'WINDOWS_LIMIT="\$\{WINDOWS_LIMIT:-(\d+)\}" ask_windows', script.read_text()).group(1))
    env = {"WSL_DISTRO_NAME": "Ubuntu", "PATH": f"{shell.parent}:{os.environ['PATH']}", "WINDOWS_LIMIT": str(limit / 10)}
    out = _run_functions(script, tmp_path, "windows_first_screen_check 80 8080", env)
    assert "WARNING: Windows does not see the page yet" in out.stderr
    assert "open https://localhost:8080/ there and accept the certificate once" in out.stderr
    assert "too busy" not in out.stderr


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_ctrl_c_ends_a_question_to_windows_at_once(script, tmp_path):
    shell = tmp_path / "powershell.exe"
    shell.write_text("#!/usr/bin/env bash\necho asked >&3\nexec sleep 20\n")
    shell.chmod(0o755)
    trap = re.search(r"^trap '.*' INT$", script.read_text(), re.M).group(0)
    body = f'{_functions(script, ("run_windows", "ask_windows"))}\n{trap}\nx="$(ask_windows "{shell}" question)"\necho went on\n'
    asked, tell = os.pipe()
    began = time.monotonic()
    # The keyboard's Ctrl-C goes to the whole group in front, and to no other.
    run = subprocess.Popen(["bash", "-c", f"exec 3>&{tell}\n{body}"], stdout=subprocess.PIPE, text=True,
                           start_new_session=True, pass_fds=(tell,))
    os.close(tell)
    assert os.read(asked, 5) == b"asked"
    os.killpg(run.pid, signal.SIGINT)
    said = run.communicate(timeout=30)[0]
    os.close(asked)
    assert time.monotonic() - began < 10
    assert run.returncode == 130 and said == "\nStopped. Run the same line again to go on.\n"


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_ctrl_c_says_how_to_go_on(script):
    trap = re.search(r"^trap '.*' INT$", script.read_text(), re.M).group(0)
    out = subprocess.run(["bash", "-c", trap + "\nkill -INT $$\necho went on"], capture_output=True, text=True, timeout=30)
    assert out.returncode == 130 and out.stdout == "\nStopped. Run the same line again to go on.\n"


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


NOT_WINDOWS = "is_wsl() { return 1; }\n"


@BOTH
@pytest.mark.parametrize("path", ["/", "/first-setup#code=ABCD-EFGH-JKMN"])
def test_the_installer_prints_the_code_only_where_one_is_needed(script, path):
    body = (f"docker() {{ [[ \"$*\" == *--installer ]] && echo 'ABCD-EFGH-JKMN {path}'; }}\nHTTP_PORT=8088 PORT=8080\n"
            + NOT_WINDOWS + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    out = _bash(body)
    assert "https://<this-host>:8080/first-setup#code=ABCD-EFGH-JKMN" in out
    assert f"http://localhost:8088{path}\n" in out
    assert not re.search(r"\?\S*ABCD", out)  # never where a server could log it


@BOTH
def test_an_older_image_answers_with_the_code_alone(script):
    body = ("docker() { echo ABCD-EFGH-JKMN; }\nHTTP_PORT=80 PORT=8080\n"
            + NOT_WINDOWS + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    assert "http://localhost:80/first-setup#code=ABCD-EFGH-JKMN\n" in _bash(body)


@BOTH
def test_a_machine_that_is_set_up_is_told_nothing_about_a_code(script):
    body = ("docker() { return 3; }\nHTTP_PORT=80 PORT=8080\n"
            + NOT_WINDOWS + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    assert "code" not in _bash(body)


@BOTH
@pytest.mark.parametrize("path", ["/", "/first-setup#code=ABCD-EFGH-JKMN"])
def test_a_closed_dashboard_is_opened_from_another_device_through_ssh(script, path):
    """Published on this computer only, https://<this-host>:8080 would be a
    closed door: the installer prints the way that works instead."""
    body = (f"docker() {{ [[ \"$*\" == *--installer ]] && echo 'ABCD-EFGH-JKMN {path}'; }}\n"
            "id() { echo sam; }\nHTTP_PORT=80 PORT=8080 BIND=127.0.0.1 SSH_CONNECTION='10.0.0.9 5555 10.0.0.4 22'\n"
            + NOT_WINDOWS + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    out = _bash(body)
    assert "<this-host>:8080" not in out
    assert "ssh -L 8088:localhost:80 sam@10.0.0.4\n" in out
    assert "http://localhost:8088/first-setup#code=ABCD-EFGH-JKMN\n" in out
    assert "--open-to-network" in out


@BOTH
@pytest.mark.parametrize("bind", ["BIND=127.0.0.1", "BIND="])
def test_under_windows_no_way_is_printed_that_does_not_work_there(script, bind):
    """Ubuntu in WSL has no ssh server, and Windows passes its ports to nobody else."""
    body = ("docker() { [[ \"$*\" == *--installer ]] && echo 'ABCD-EFGH-JKMN /'; }\nis_wsl() { return 0; }\n"
            f"HTTP_PORT=80 PORT=8080 {bind}\n"
            + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    out = _bash(body)
    assert "on this computer:    http://localhost:80/\n" in out
    assert "Only this computer reaches it. For your phone or another computer, choose" in out
    assert "ssh -L" not in out and "<this-host>" not in out and "--open-to-network" not in out


@BOTH
def test_a_closed_dashboard_that_is_set_up_says_nothing_about_a_code(script):
    body = ("docker() { return 3; }\nid() { echo sam; }\nunset SSH_CONNECTION\nHTTP_PORT=8088 PORT=8080 BIND=127.0.0.1\n"
            + NOT_WINDOWS + _functions(script, ("first_visit",)) + "\nfirst_visit autonomy-dashboard-1\n")
    out = _bash(body)
    assert "code" not in out and "ssh -L 8088:localhost:8088 sam@<this-host>\n" in out


@BOTH
def test_an_address_in_the_port_decides_and_the_installer_says_so(script, tmp_path):
    (tmp_path / ".env").write_text("DASHBOARD_PORT=127.0.0.1:8080\nDASHBOARD_BIND=\n")
    body = ("docker() { return 3; }\nid() { echo sam; }\nunset SSH_CONNECTION\nHTTP_PORT=8088 PORT=127.0.0.1:8080 BIND=\n"
            + NOT_WINDOWS + _functions(script, ("port_address", "first_visit"))
            + '\nPORT_ADDRESS="$(port_address)"\nfirst_visit autonomy-dashboard-1\n')
    out = subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=tmp_path, check=True,
                         capture_output=True, text=True, timeout=30).stdout
    assert "https://<this-host>" not in out and "ssh -L 8088:localhost:8088 sam@<this-host>\n" in out
    assert "DASHBOARD_PORT in this node's .env names the address 127.0.0.1" in out
    (tmp_path / ".env").write_text("DASHBOARD_PORT=8080\n")
    out = subprocess.run(["bash", "-euo", "pipefail", "-c", body.replace("PORT=127.0.0.1:8080", "PORT=8080")],
                         cwd=tmp_path, check=True, capture_output=True, text=True, timeout=30).stdout
    assert "https://<this-host>:8080/" in out and "DASHBOARD_PORT" not in out


@BOTH
@pytest.mark.parametrize("before, flag, after", [
    ("", "", "127.0.0.1"),                               # a new install: this computer only
    ("", "1", ""),                                       # opened by the person
    ("DASHBOARD_PORT=8080\n", "", None),                 # an existing node: untouched
    ("DASHBOARD_PORT=127.0.0.1:8080\n", "", None),
    ("DASHBOARD_PORT=8080\nDASHBOARD_BIND=127.0.0.1\n", "", "127.0.0.1"),
    ("DASHBOARD_PORT=8080\nDASHBOARD_BIND=127.0.0.1\n", "1", ""),
    ("DASHBOARD_PORT=8080\nDASHBOARD_BIND=\n", "", ""),   # opened once, stays open
    ("DASHBOARD_PORT=8080\nDASHBOARD_BIND=\n", "0", "127.0.0.1"),       # closed again by the person
    ("DASHBOARD_PORT=8080\n", "0", "127.0.0.1"),
    ("DASHBOARD_PORT=100.64.0.1:8080\n", "0", None),     # an address decides; it says so
])
def test_only_a_new_install_is_closed_and_only_the_person_opens_it(script, tmp_path, before, flag, after):
    env = tmp_path / ".env"
    env.write_text(before)
    said = subprocess.run(["bash", "-euo", "pipefail", "-c",
                           _functions(script, ("record_bind",)) + f'\nrecord_bind "{flag}"\n'],
                          cwd=tmp_path, check=True, timeout=30, capture_output=True, text=True).stdout
    assert ("names an address" in said) is (flag == "0" and after is None)
    lines = [l for l in env.read_text().splitlines() if l.startswith("DASHBOARD_BIND=")]
    assert lines == ([] if after is None else [f"DASHBOARD_BIND={after}"])
    assert [l for l in env.read_text().splitlines() if l.startswith("DASHBOARD_PORT=")] == \
        [l for l in before.splitlines() if l.startswith("DASHBOARD_PORT=")]


def test_compose_passes_on_what_the_installer_found():
    env = _compose_config({"AUTONOMY_LOCAL_DOOR": "checked"})["services"]["dashboard"]["environment"]
    assert env["AUTONOMY_LOCAL_DOOR"] == "checked"
    assert not _compose_config()["services"]["dashboard"]["environment"]["AUTONOMY_LOCAL_DOOR"]


def test_the_guides_send_the_first_visit_to_the_local_door():
    guide = (REPO_ROOT / "deploy" / "install" / "INSTALL.md").read_text()
    assert "Open `https://localhost:8080`" not in guide
    assert guide.count("# → http://localhost  (or :8088 / :8089") == 2      # after each installer
    guides = [REPO_ROOT / "README.md", REPO_ROOT / "DEPLOY.md", *(REPO_ROOT / "deploy" / "install").rglob("*.md")]
    for path in guides:
        text = path.read_text()
        assert "# → https://localhost:8080" not in text, path
        # A container started by hand opens the local door as well.
        for block in re.findall(r"```.*?```", text, re.S):
            if re.search(r"docker run\b", block) and re.search(r"(-p|--publish)[ =]\S*:8080\b", block):
                assert re.search(r"(-p|--publish)[ =]127\.0\.0\.1:\d+:8081\b", block), path


@BOTH
@pytest.mark.parametrize("kind,answer,said", [("fleet", "echo 'It was not used.'", True), ("fleet", "return 1", False), ("bare", "echo 'It was not used.'", False)])
def test_an_unused_install_code_is_the_installers_last_word(script, kind, answer, said):
    text = script.read_text()
    start = text.index('if [[ "$ROLE_KIND" == fleet ]]' if script is not INSTALL else 'if [[ -n "${AUTONOMY_FLEET_INVITE:-}" ]]')
    body = (f"docker() {{ {answer}; }}\nROLE_KIND={kind} DASHBOARD=autonomy-dashboard-1\n"
            + ("AUTONOMY_FLEET_INVITE=code\n" if kind == "fleet" else "")
            + _functions(script, ("unused_code",)) + "\n" + text[start:text.index("\nfi\n", start) + 4] + "echo after\n")
    out = _bash(body)
    assert ("It was not used." in out) is said
    # The quickstart's next steps speak of a comparison code: not after this.
    assert ("after" in out) is (not said or script is INSTALL)


@pytest.mark.parametrize("script", [QUICKSTART, INSTALL], ids=["quickstart", "install-published"])
def test_the_dashboards_port_is_looked_at_first(script):
    """SEEN: with 8080 in use the installer built everything and ended in Docker's
    raw words, and --port was not taken over what that run had written down."""
    names = ("is_wsl", "wsl_powershell", "run_windows", "ask_windows", "port_is_free", "check_port")
    holder, busy, free = _busy_and_free_ports()

    def check(asked, recorded, ours=""):
        body = (_functions(script, names) + f"\ndocker() {{ [[ -z '{ours}' ]] || echo '{ours}'; }}\n"
                f"check_port '{asked}' '{recorded}' && echo goes on")
        run = subprocess.run(["bash", "-c", "set -euo pipefail\n" + body], capture_output=True, text=True, timeout=30,
                             env={**os.environ, "WSL_OSRELEASE_FILE": "/dev/null", "WSL_DISTRO_NAME": ""})
        return "goes on" in run.stdout, run.stderr

    try:
        for asked, recorded in ((busy, ""), ("", busy), (busy, free)):
            goes_on, said = check(asked, recorded)
            assert not goes_on
            named = re.fullmatch(rf"Port {busy} is in use on this computer. Nothing was changed. "
                                 r"Run the same command again with --port (\d+)\.\n", said)
            assert named and int(named[1]) != busy, said
        # None of the ones it would name is free: then no number, never a taken one.
        none_free = ("\nport_is_free() { return 1; }\ndocker() { :; }\ncheck_port 8080 ''")
        run = subprocess.run(["bash", "-euc", _functions(script, names) + none_free], capture_output=True, text=True, timeout=30)
        assert run.returncode == 1 and run.stderr.endswith("again with --port and a free number.\n")
        assert check(free, busy) == (True, "")                         # --port counts, also the second time
        assert check("", busy, ours=f"127.0.0.1:{busy}") == (True, "")   # held by our own running node
        assert check("", f"100.64.0.1:{busy}") == (True, "")           # not this computer's own address: can't be asked
        assert check("", f"127.0.0.1:{busy}")[0] is False
    finally:
        holder.close()
    # One who holds the port and takes no call: in use as well, and soon.
    with socket.socket() as stuck:
        stuck.bind(("127.0.0.1", 0))
        stuck.listen(0)
        callers = [socket.socket() for _ in range(4)]
        for caller in callers:
            caller.setblocking(False)
            caller.connect_ex(stuck.getsockname())
        try:
            goes_on, said = check(stuck.getsockname()[1], "")
        finally:
            for caller in callers:
                caller.close()
    assert not goes_on and "is in use on this computer" in said
    text = script.read_text()
    first = text.index('check_port "$PORT" "$(recorded_port)" || exit 1')
    work = "docker compose --project-directory" if script is QUICKSTART else "# ── 4. Verify every signature"
    assert max(text.index(f"\n{name}() {{") for name in names) < first < text.index(work)


# A Docker whose volumes are files: the file is there while the volume is, and holds its label.
_RESTORE_DOCKER = """
docker() {
    echo "docker $*" >> calls
    case "$1 $2 $*" in
        "volume ls "*) echo "$VOLUMES" ;;
        "volume inspect "*Labels*) [[ ! -f "${@: -1}" ]] || cat "${@: -1}" ;;
        "volume inspect "*) [[ -f "$3" && -z "$BLIND" ]] ;;
        "volume create "*) [[ -f "${@: -1}" ]] || { sed 's/.*autonomy.restore=\\([^ ]*\\).*/\\1/' <<<"$*" > "${@: -1}"; } ;;
        "volume rm "*) rm "$3" ;;
        "run --rm "*"ls /v/*/.restore-unfinished"*) [[ -n "$MARK" && "$*" == *" -v $MARK:/v/$MARK:nocopy "* ]] ;;
        "run --rm "*" --name autonomy-restore"*) case "$FILL" in
            refused) echo "portability: torn" >&2; return 1 ;;
            INT|TERM|HUP) kill -s "$FILL" $$ ;;
        esac ;;
    esac
}
"""
_RESTORE = ("declined", "restore_ask", "restore_refused", "restore_unfinished", "restore_undo", "restore_fill")


def _restore(script, workdir, line, answer="restore", **env):
    body = _RESTORE_DOCKER + _functions(script, _RESTORE) + "\nRESTORE_RUN=this-run; RESTORE='/home/me/my, copy.tar.gz'\n" + line
    run = subprocess.run(["bash", "-euo", "pipefail", "-c", body], cwd=workdir, input=answer + "\n", capture_output=True, text=True,
                         timeout=30, env={**os.environ, "VOLUMES": "", "BLIND": "", "MARK": "", "FILL": "", **env})
    calls = workdir / "calls"
    return run, calls.read_text().splitlines() if calls.exists() else []


@BOTH
@pytest.mark.parametrize("copy, volumes, label, answer, code, says", [
    ("none", "", "", "restore", 2, "There is no file"),
    ("closed", "", "", "restore", 2, "You may not read"),
    ("good", "autonomy-data", "", "restore", 2, "never overwrites one"),
    ("good", "autonomy-code", "", "restore", 2, "never overwrites one"),
    ("good", "autonomy-orgs", "", "restore", 2, "never overwrites one"),
    ("good", "autonomy-orgs", "earlier-run", "restore", 0, "goes on with"),
    ("good", "", "", "yes", 1, "Nothing was changed."),
    ("good", "", "", "", 1, "Nothing was changed."),
    ("good", "autonomy-data-of-somebody", "", "restore", 0, "Only go on if the old computer won't be used any more."),
    # A restore the power cut off: looked into once the image is there. With the code volume, an installed one.
    ("good", "autonomy-data", "earlier-run", "restore", 0, "goes on with"),
    ("good", "autonomy-data\nautonomy-code", "earlier-run", "restore", 2, "never overwrites one"),
])
def test_a_copy_is_brought_back_only_to_an_empty_computer_and_on_the_persons_word(
        script, tmp_path, copy, volumes, label, answer, code, says):
    file = tmp_path / "my copy.tar.gz"
    if copy != "none":
        file.write_bytes(b"x")
    if copy == "closed":
        file.chmod(0)
        if os.geteuid() == 0:
            pytest.skip("root may read everything")
    for volume in volumes.split():
        (tmp_path / volume).write_text(label)
    run, done = _restore(script, tmp_path, 'restore_ask "my copy.tar.gz"; echo "goes on with $RESTORE"', answer, VOLUMES=volumes)
    assert run.returncode == code and says in run.stdout + run.stderr, run.stderr
    assert ("goes on with " + str(file) in run.stdout) is (code == 0)
    assert all(call.startswith(("docker volume ls", "docker volume inspect")) for call in done)
    # Asked before anything is fetched, built or created.
    text = script.read_text()
    work = "docker compose --project-directory" if script is QUICKSTART else "# ── 4. Verify every signature"
    assert text.index('[[ -z "$RESTORE" ]] || restore_ask "$RESTORE"') < text.index(work)


@BOTH
@pytest.mark.parametrize("fill, code, says", [
    ("", 0, ""), ("refused", 1, "Nothing was installed."),
    ("INT", 130, "Broken off."), ("TERM", 130, "Broken off."), ("HUP", 130, "Broken off."),
])
def test_a_restore_that_does_not_finish_leaves_no_volume(script, tmp_path, fill, code, says):
    run, calls = _restore(script, tmp_path, "restore_fill image; echo filled", FILL=fill)
    assert run.returncode == code and says in run.stderr, run.stderr
    assert ("filled" in run.stdout) is (not fill)
    assert all((tmp_path / volume).exists() is (not fill) for volume in ("autonomy-data", "autonomy-orgs"))
    filled = (tmp_path / "calls").read_text().split("docker run --rm --name", 1)[1]
    assert "--network none" in filled and "autonomy-data:/v:nocopy" in filled and "autonomy-orgs:/o:nocopy" in filled
    # As the volume's owner, after it is given to them; a failure is said and breaks nothing off.
    given, forgot = filled.index("chown -hR 1000:1000 /v /o"), filled.index("--forget-record /v")
    assert given < filled.index("setpriv --reuid=1000 --regid=1000 --clear-groups") < forgot
    assert filled[forgot:].split("\n")[1].strip().startswith("|| echo ")
    # The mark goes only when nobody broke it off: Docker finishes the filling after a TERM.
    assert any("--entrypoint rm image /o/.restore-unfinished /v/.restore-unfinished" in call for call in calls) is (not fill)
    assert '--mount type=bind,"source=/home/me/my, copy.tar.gz",target=/copy,readonly' in filled
    # Filled before the services are made and before the code volume is there.
    text = script.read_text()
    called = re.search(r'^ +restore_fill "', text, re.M).start()
    assert called < text.index('--label com.docker.compose.volume="$CODE_VOLUME"')


@BOTH
@pytest.mark.parametrize("blind", ["", "1"])
@pytest.mark.parametrize("volume", ["autonomy-data", "autonomy-orgs"])
def test_a_volume_this_run_did_not_make_is_never_removed(script, tmp_path, volume, blind):
    """Somebody's stopped Autonomy, also where every look for it fails."""
    (tmp_path / volume).write_text("")
    run, calls = _restore(script, tmp_path, "restore_fill image; echo filled", BLIND=blind, FILL="refused")
    assert run.returncode == (1 if blind else 2) and "filled" not in run.stdout
    assert (tmp_path / volume).exists() and not any("volume rm " + volume in call for call in calls)
    assert not any("-delete" in call and f"-v {volume}:" in call for call in calls)


@BOTH
def test_no_installer_starts_on_half_a_restore(script, tmp_path):
    for there in (["autonomy-data"], ["autonomy-orgs"], ["autonomy-data", "autonomy-orgs"]):
        for volume in ("autonomy-data", "autonomy-orgs"):
            (tmp_path / volume).unlink(missing_ok=True)
        for volume in there:
            (tmp_path / volume).write_text("earlier-run")
        run, calls = _restore(script, tmp_path, "restore_unfinished image; echo goes on", MARK=there[-1])
        assert run.returncode == 2 and "goes on" not in run.stdout
        assert f"\n    docker volume rm {' '.join(there)}\n" in run.stderr         # what is there, and no more
        assert not any("volume rm" in call for call in calls)            # said, not done
    # Broken off AFTER the filling: whole, and the installer goes on with it.
    run, _ = _restore(script, tmp_path, "restore_unfinished image; echo goes on")
    assert run.returncode == 0 and "goes on" in run.stdout
    # The volumes are taken away, the person's own folder (--data-root) still holds the files.
    (tmp_path / "autonomy-data").unlink()
    (tmp_path / "autonomy-orgs").unlink()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / ".restore-unfinished").write_text("earlier-run")
    run, _ = _restore(script, tmp_path, 'restore_unfinished image "$PWD"; echo goes on')
    assert run.returncode == 2 and f"Empty the folders {tmp_path}/data and {tmp_path}/orgs" in run.stderr
    text = script.read_text()
    asked = re.search(r'^restore_unfinished "', text, re.M).start()
    assert asked < re.search(r'^ +restore_fill "', text, re.M).start()


@BOTH
def test_a_no_is_answered_and_a_restore_asks_once(script):
    text = script.read_text()
    questions = re.findall(r"^.*\bconfirm \"(?!Add it).*$", text, re.M)
    assert len(questions) == 2 and all(line.endswith("|| declined") for line in questions)
    assert questions[1].startswith('[[ -n "$RESTORE" ]] || confirm ')      # "restore" was the yes
    asked = _functions(script, ("confirm", "declined")) + "\n" + questions[1] + "\necho goes on\n"
    for answer, restore, docker, goes_on, says in [
        ("", "", "", False, "Nothing was changed."), ("n", "", "", False, "Nothing was changed."),
        ("", "", "1", False, "Docker is installed now. Nothing else was changed."),
        ("y", "", "", True, ""), ("", "/copy", "", True, ""),
    ]:
        run = subprocess.run(["bash", "-euo", "pipefail", "-c", asked], input=answer + "\n", capture_output=True, text=True, timeout=30,
                             env={**os.environ, "YES": "0", "RESTORE": restore, "AUTONOMY_DOCKER_INSTALLED": docker})
        assert ("goes on" in run.stdout) is goes_on and says in run.stdout, (answer, restore, run)
        assert run.returncode == (0 if goes_on else 1)


@BOTH
def test_a_restore_into_the_persons_own_folders(script, tmp_path):
    """--data-root: each volume in the folder docker-compose.host-data.yml names for it."""
    root = tmp_path / "my data"
    run, calls = _restore(script, tmp_path, 'restore_fill image "$PWD/my data"; echo filled')
    assert "filled" in run.stdout, run.stderr
    assert (root / "data").is_dir() and (root / "orgs").is_dir()
    for name in ("data", "orgs"):
        made = next(call for call in calls if call.startswith("docker volume create") and call.endswith(f" autonomy-{name}"))
        assert f"device={root}/{name} " in made


@pytest.mark.parametrize("have", ["old", "newest", "foreign", ""])
def test_run_again_it_builds_the_version_the_computer_keeps(tmp_path, have):
    """SEEN on Windows: with a newer source the image was new and the code stayed old,
    without a word. The code volume is moved by the menu's update only."""
    source = tmp_path / "src"
    git = lambda *a: subprocess.run(["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@x", *a],
                                    check=True, capture_output=True, text=True).stdout.strip()
    source.mkdir()
    git("init", "-q")
    commits = {}
    for name in ("old", "newest"):
        git("commit", "-q", "--allow-empty", "-m", name)
        commits[name] = git("rev-parse", "HEAD")
    kept = {**commits, "foreign": "f" * 40, "": ""}[have]
    text = QUICKSTART.read_text()
    block = text[text.index("kept_version() {"):text.index("INVITED_WORDS='Set")]
    fake = """docker() { case "$1 $2" in
        "volume inspect") [[ -n "$KEPT" ]] ;;
        "inspect -f") echo autonomy-node:local ;;
        "run --rm") [[ "$*" == *"-v autonomy-code:/app --entrypoint git autonomy-node:local"* ]] && echo "$KEPT" ;;
    esac; }
"""
    run = subprocess.run(["bash", "-euo", "pipefail", "-c", fake + block + '\necho "last word: ${NEWER:-none}"'], capture_output=True, text=True,
                         timeout=30, env={**os.environ, "KEPT": kept, "SRC": str(source)})
    assert run.returncode == 0, run.stderr
    assert git("rev-parse", "HEAD") == (commits["old"] if have == "old" else commits["newest"])
    assert ("has Autonomy already: building the version it has, " + kept[:9] in run.stdout) is (have == "old")
    assert ("this source doesn't have the version" in run.stderr) is (have == "foreign")
    assert f"last word: {'1' if have in ('old', 'foreign') else 'none'}" in run.stdout
    # Looked at before the build, and said once more at the end.
    assert text.index('KEEPS="$(kept_version)"') < text.index("build dashboard service-gateway")
    assert text.index('echo "Autonomy is running') < text.index("This computer keeps the version it has. Update from the menu.")
