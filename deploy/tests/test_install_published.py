"""Published-image installer: embedded trust root, refusal before any pull."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "deploy" / "install-published.sh"
PUBLIC_KEY = ROOT / "deploy" / "cosign.pub"
GOOD = "a" * 64
BAD = "0" * 64
PRIVATE = "b" * 64  # the fake registry refuses the anonymous pull of this digest


def _exe(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _lock(tmp_path: Path, node_digest: str = GOOD, node_ref: str | None = None,
          platforms: str = "linux/amd64") -> Path:
    node = node_ref or f"ghcr.io/example/autonomy-node@sha256:{node_digest}"
    lock = tmp_path / "image-lock.env"
    lock.write_text(
        "AUTONOMY_IMAGE_LOCK_VERSION=1\n"
        "AUTONOMY_RELEASE_TAG=test\n"
        f"AUTONOMY_PLATFORMS={platforms}\n"
        f"AUTONOMY_NODE_IMAGE={node}\n"
        f"AUTONOMY_SERVICE_GATEWAY_IMAGE=ghcr.io/example/autonomy-service-gateway@sha256:{GOOD}\n",
        encoding="utf-8",
    )
    return lock


def _run(tmp_path: Path, lock: Path, *extra: str,
         env_extra: dict | None = None) -> tuple[subprocess.CompletedProcess, str]:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    # The stand-in daemon answers the engine API floor check (auto-8pohz) and
    # records every other call; see _FAKE_DOCKER for the volumes.
    _exe(fake / "docker", _FAKE_DOCKER.replace("PYTHON", sys.executable))
    _exe(
        fake / "cosign",
        f'#!/usr/bin/env bash\necho "cosign $*" >>"$T_LOG"\n'
        f'[[ "$*" == *@sha256:{BAD}* ]] && {{ echo "Error: no matching signatures: signature not found" >&2; exit 1; }}\n'
        f'[[ "$*" == *@sha256:{PRIVATE}* ]] && {{ echo "Error: GET https://ghcr.io/token?scope=repository:example/autonomy-node:pull: UNAUTHORIZED" >&2; exit 1; }}\n'
        'exit 0\n',
    )
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", T_LOG=str(log),
               AUTONOMY_COSIGN_BIN=str(fake / "cosign"), HOME=str(tmp_path),
               AUTONOMY_READY_TIMEOUT="1", T_CODE_VOLUME=str(_code_volume(tmp_path)))
    env.update(env_extra or {})
    result = subprocess.run(
        ["bash", str(INSTALL), "--lock", str(lock), "--yes", *extra],
        capture_output=True, text=True, env=env, timeout=60,
    )
    return result, log.read_text(encoding="utf-8") if log.exists() else ""


def _code_volume(tmp_path: Path) -> Path:
    return tmp_path / "code-volume"


# The volumes of the stand-in daemon are directories named by the environment:
# T_CODE_VOLUME is the autonomy-code volume (a missing directory: it does not
# exist yet, a first install; `docker volume create` makes it), T_RELEASE the
# node image's /app, T_DATA_VOLUME autonomy-data. A one-shot `docker run`
# against a volume runs the installer's own shell script with those
# directories in place of the container paths, so the git rules and the
# settings files are exercised on real directories.
_FAKE_DOCKER = r"""#!PYTHON
import os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["T_LOG"], "a") as log:
    log.write("docker " + " ".join(args).replace("\n", " ") + "\n")
if args[:1] == ["port"]:  # the test machine's own 8080 may be in use: then it is this node's
    print("127.0.0.1:8080")
if args[:1] == ["version"]:
    print(os.environ.get("T_PLATFORM", "linux/amd64") if "Arch" in args[-1] else "1.47")
if args[:1] == ["info"]:
    print(os.environ.get("T_DOCKER_OS", "Ubuntu 24.04 LTS"))
code = os.environ["T_CODE_VOLUME"]
if args[:2] == ["volume", "inspect"]:
    sys.exit(0 if os.path.isdir(code) else 1)
if args[:2] == ["volume", "create"]:
    os.makedirs(code)
if args[:1] == ["ps"] and os.path.isdir(code):  # the running node: its dashboard, and the terminals
    print("7e57ab1e" if "label=com.docker.compose.service=tmux" in args else "c0ffee\n7e57ab1e")
if args[:1] == ["exec"] and "list-sessions" in args:
    if os.environ.get("T_SESSIONS") == "?": sys.exit("no answer")
    print(os.environ.get("T_SESSIONS", ""))
if args[:1] == ["run"] and any("/.restore-unfinished ||" in a for a in args):  # did a restore break off here?
    sys.exit(0 if os.path.exists(os.path.join(os.environ.get("T_DATA_VOLUME", "/nonexistent"), ".restore-unfinished")) else 1)
if args[:1] == ["run"] and "--entrypoint" in args and "sh" in args:
    env = dict(os.environ)
    for i, a in enumerate(args):
        if a == "-e":
            k, _, v = args[i + 1].partition("=")
            env[k] = v
    if "autonomy-code:/volume" in args:
        script = sys.stdin.read().replace(
            "release=/app code=/volume",
            f"release={env['T_RELEASE']} code={env['T_CODE_VOLUME']}")
        sys.exit(subprocess.run(["sh", "-s"], input=script, text=True, env=env).returncode)
    if "autonomy-code:/app" in args and "-c" in args:
        script = args[args.index("-c") + 1].replace("/app/", code + "/")
        sys.exit(subprocess.run(["sh", "-c", script], env=env).returncode)
    if "autonomy-data:/data" in args:
        script = args[args.index("-c") + 1].replace("/data/", env["T_DATA_VOLUME"] + "/")
        sys.exit(subprocess.run(["sh", "-c", script], env=env).returncode)
"""


def test_embedded_key_is_the_committed_project_key():
    body = INSTALL.read_text(encoding="utf-8")
    embedded = re.search(r"PROJECT_PUBLIC_KEY='(.*?)'", body, re.S).group(1)
    assert embedded.strip() == PUBLIC_KEY.read_text(encoding="utf-8").strip()


def test_unsigned_image_is_refused_before_any_pull(tmp_path):
    result, calls = _run(tmp_path, _lock(tmp_path, node_digest=BAD))
    assert result.returncode == 4, result.stderr
    assert "SIGNATURE CHECK FAILED" in result.stderr
    assert "docker pull" not in calls
    assert "compose up" not in calls


def test_a_private_package_is_named_as_unreachable_not_as_a_bad_signature(tmp_path):
    """Windows run 6 (2026-09-27): GHCR created the new gateway package
    private, cosign could not fetch its signature, and the installer said
    SIGNATURE CHECK FAILED. A registry refusal is named as such."""
    result, calls = _run(tmp_path, _lock(tmp_path, node_digest=PRIVATE))
    assert result.returncode == 9, result.stderr
    assert "IMAGE UNREACHABLE" in result.stderr
    assert "cannot be pulled anonymously" in result.stderr
    assert "SIGNATURE CHECK FAILED" not in result.stderr
    assert "docker pull" not in calls


def test_floating_tag_in_lock_is_refused(tmp_path):
    result, calls = _run(tmp_path, _lock(tmp_path, node_ref="ghcr.io/example/autonomy-node:latest"))
    assert result.returncode == 2
    assert "refusing non-digest lock entry" in result.stderr
    assert "cosign verify" not in calls


def test_every_image_is_verified_with_the_embedded_key(tmp_path):
    result, calls = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5  # fakes never answer /api/ping
    verifies = [line for line in calls.splitlines() if line.startswith("cosign verify")]
    assert len(verifies) == 2
    assert all("--key" in line for line in verifies)
    lines = calls.splitlines()
    last_verify = max(i for i, line in enumerate(lines) if line.startswith("cosign verify"))
    first_pull = min(i for i, line in enumerate(lines) if line.startswith("docker pull"))
    assert last_verify < first_pull
    assert any(_starts_the_node(line) for line in lines)


def test_the_machines_own_session_images_are_left_alone(tmp_path):
    """Session images are not published (deploy/publish-images.sh): the
    dashboard builds them on the machine. The installer pulls the two images
    there are and tags or removes none."""
    result, calls = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr  # fakes never answer /api/ping
    lines = calls.splitlines()
    assert sum(line.startswith("docker pull") for line in lines) == 2
    assert not any(line.startswith(("docker tag", "docker rmi")) for line in lines)


@pytest.mark.parametrize("platforms,platform,runs", [
    ("linux/amd64", "linux/arm64", False),
    ("linux/amd64 linux/arm64", "linux/arm64", True),
])
def test_a_release_for_another_processor_is_refused_before_anything_is_pulled(tmp_path, platforms, platform, runs):
    result, calls = _run(tmp_path, _lock(tmp_path, platforms=platforms), env_extra={"T_PLATFORM": platform})
    if runs:
        assert result.returncode == 5, result.stderr  # fakes never answer /api/ping
        assert "docker pull" in calls
    else:
        assert result.returncode == 11
        assert "it is for linux/amd64, and Docker here is linux/arm64. Autonomy was not installed." in result.stderr
        assert not any(word in calls for word in ("docker pull", "docker run", "docker volume", "cosign verify"))


@pytest.mark.parametrize("name", ["AUTONOMY_NODE_IMAGE", "AUTONOMY_PLATFORMS"])
def test_a_lock_without_what_the_installer_needs_is_refused(tmp_path, name):
    lock = _lock(tmp_path)
    lock.write_text("\n".join(line for line in lock.read_text(encoding="utf-8").splitlines()
                              if not line.startswith(name)) + "\n", encoding="utf-8")
    result, calls = _run(tmp_path, lock)
    assert result.returncode == 2 and name in result.stderr
    assert "docker pull" not in calls


def test_a_free_threaded_release_lock_installs_and_names_its_python(tmp_path):
    """publish-images.sh records AUTONOMY_PYTHON=3.14t in a free-threaded
    release's lock (auto-d8jf5.2). It is not an image: the installer verifies
    the same images and says which Python the node runs."""
    lock = _lock(tmp_path)
    lock.write_text(lock.read_text(encoding="utf-8").replace(
        "AUTONOMY_RELEASE_TAG=test\n", "AUTONOMY_RELEASE_TAG=test\nAUTONOMY_PYTHON=3.14t\n"), encoding="utf-8")
    result, calls = _run(tmp_path, lock)
    assert result.returncode == 5, result.stderr  # fakes never answer /api/ping
    assert "release test (Python 3.14t)" in result.stdout
    assert sum(line.startswith("cosign verify") for line in calls.splitlines()) == 2


def test_the_service_gateway_image_is_verified_pulled_and_recorded_for_the_dashboard(tmp_path):
    """The dashboard starts the gateway from its own Compose run, where .env
    is not read: the pinned reference is recorded in .env, which
    docker-compose.yml passes into the dashboard's environment (Windows run 5:
    "No such image: autonomy-service-gateway:local")."""
    result, calls = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    ref = f"ghcr.io/example/autonomy-service-gateway@sha256:{GOOD}"
    lines = calls.splitlines()
    assert f"cosign verify --insecure-ignore-tlog --key {tmp_path / 'node' / 'tools' / 'cosign.pub'} {ref}" in lines \
        or any(line.startswith("cosign verify") and line.endswith(ref) for line in lines)
    assert any(line.startswith("docker pull") and line.endswith(ref) for line in lines)
    assert _env_file(tmp_path)["AUTONOMY_SERVICE_GATEWAY_IMAGE"] == ref


def _starts_the_node(line: str) -> bool:
    """The node is started by the code volume's own recreate command."""
    return (line.startswith("docker run ") and "-v autonomy-code:/app" in line
            and line.endswith("/app/deploy/recreate.sh --quiet-pull"))


def _env_file(tmp_path: Path) -> dict[str, str]:
    lines = (_code_volume(tmp_path) / ".env").read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def test_a_first_install_writes_its_settings_into_the_seeded_code_volume(tmp_path):
    """auto-87pkr: the code volume is the node's only Compose project
    directory. A first install creates it with Compose's labels, seeds it from
    the node image, writes .env into it, and starts the node from it; nothing
    is written on the host."""
    lock = _lock(tmp_path)
    before = {p for p in tmp_path.rglob("*")}
    result, calls = _run(tmp_path, lock)
    assert result.returncode == 5, result.stderr
    lines = calls.splitlines()
    create = next(i for i, line in enumerate(lines) if line.startswith("docker volume create"))
    assert "--label com.docker.compose.project=autonomy" in lines[create]
    seed = next(i for i, line in enumerate(lines) if "-v autonomy-code:/app" in line)
    write = next(i for i, line in enumerate(lines) if "cat >/app/.env.new" in line)
    start = next(i for i, line in enumerate(lines) if _starts_the_node(line))
    assert create < seed < write < start
    assert "--user 1000:1000" in lines[write]
    assert _env_file(tmp_path)["DASHBOARD_PORT"] == "8080"
    assert _env_file(tmp_path)["DASHBOARD_BIND"] == "127.0.0.1"
    # Nothing is copied into the node, and out of it only the settings an earlier run left.
    assert {line for line in calls.splitlines() if "docker cp" in line} <= {"docker cp autonomy-dashboard-1:/app/.env -"}
    written = {p for p in tmp_path.rglob("*")} - before
    outside = [p for p in written
               if _code_volume(tmp_path) not in (p, *p.parents)
               and tmp_path / "bin" not in (p, p.parent) and p.name != "calls.log"]
    assert outside == []


def test_a_founding_role_in_the_environment_reaches_the_first_start(tmp_path):
    """INSTALL.md Path B: AUTONOMY_FIRST_ORG=myorg install-published.sh ...
    founds the organization; Compose runs in a one-shot container, so the
    variable is passed into it."""
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra={"AUTONOMY_FIRST_ORG": "myorg"})
    assert result.returncode == 5, result.stderr
    start = next(line for line in calls.splitlines() if _starts_the_node(line))
    assert "-e AUTONOMY_FIRST_ORG " in start and "-e AUTONOMY_FLEET_INVITE " in start


def test_a_subnet_named_in_the_environment_is_taken_and_none_is_looked_for(tmp_path):
    """The way on that the installer names where it finds no free subnet, for
    instance because a company's VPN takes the whole range it looks in."""
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra={"AUTONOMY_SUBNET": "10.213.7.0/24"})
    assert result.returncode == 5, result.stderr
    assert _env_file(tmp_path)["AUTONOMY_SUBNET"] == "10.213.7.0/24"
    assert "network_preflight" not in calls


@pytest.mark.parametrize("script", ["install-published.sh", "quickstart.sh"])
@pytest.mark.parametrize("named, code, kept", [("10.213.7.0/24", 0, "10.213.7.0/24"), ("10.213.7.5/24", 6, None), (None, 6, None)])
def test_both_installers_take_a_named_subnet_only_when_docker_does(tmp_path, script, named, code, kept):
    """No free one was found: the way on is said. One that Docker refuses is
    not written down, or the next run would keep it over a better one."""
    text = (INSTALL.parent / script).read_text(encoding="utf-8")
    start = text.index("named_subnet_works() {")
    block = text[start:text.index("\nfi\n", start) + 4]
    fakes = tmp_path / "bin"
    fakes.mkdir()
    (fakes / "docker").write_text(
        '#!/bin/sh\n[ "$1" = network ] || exit 1\n[ "$2" != create ] || [ "$4" = 10.213.7.0/24 ]\n', encoding="utf-8")
    (fakes / "python3").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    for fake in fakes.iterdir():
        fake.chmod(0o755)
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    env = {"PATH": f"{fakes}:/usr/bin:/bin", "SRC": str(tmp_path), **({"AUTONOMY_SUBNET": named} if named else {})}
    result = subprocess.run(["bash", "-c", "set -euo pipefail\nstep() { :; }\nimg() { :; }\n" + block],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == code, result.stderr
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\n" + (f"AUTONOMY_SUBNET={kept}\n" if kept else "")
    assert code == 0 or ("Name another one" if named else "pass AUTONOMY_SUBNET=<cidr>") in result.stderr


def _function(script: str, name: str) -> str:
    text = (INSTALL.parent / script).read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


@pytest.mark.parametrize("script", ["install-published.sh", "quickstart.sh"])
@pytest.mark.parametrize("typed, said", [("", True), ("n\n", False), ("y", None), ("y\n", None)])
def test_a_question_nobody_can_answer_names_the_way_on(script, typed, said):
    """An assistant runs the installer without a terminal: the question isn't
    even printed there, and "Nothing was changed." alone doesn't say why."""
    body = _function(script, "confirm") + _function(script, "declined") + 'confirm "Start it now?" || declined\necho on\n'
    result = subprocess.run(["bash", "-c", "set -euo pipefail\nYES=0\n" + body], input=typed, capture_output=True, text=True, timeout=10)
    if said is None:
        assert (result.returncode, result.stdout) == (0, "on\n")
    else:
        assert result.returncode == 1 and "Nothing was changed." in result.stdout
        assert ('Nobody answered "Start it now?" To go on without questions, add --yes.' in result.stdout) is said


@pytest.mark.parametrize("script", ["install-published.sh", "quickstart.sh"])
@pytest.mark.parametrize("there, says", [("0", True), ("1", False)])
def test_the_end_says_that_the_session_images_are_still_built(tmp_path, script, there, says):
    fake = tmp_path / "docker"
    fake.write_text(f"#!/bin/sh\n[ {there} = 1 ]\n", encoding="utf-8")
    fake.chmod(0o755)
    result = subprocess.run(["bash", "-c", "set -euo pipefail\n" + _function(script, "still_preparing") + "still_preparing\n"],
                            env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert ("about ten minutes" in result.stdout) is says and result.stdout.count("docker images") == int(says)


def test_docker_desktop_gets_a_key_cache_path_on_a_shared_mount(tmp_path):
    """Docker Desktop's VM has a private /run, which the key cache's rslave
    bind refuses (macOS run, 2026-12-03); the installer names a path under the
    VM's shared /var/lib/docker instead."""
    result, _ = _run(tmp_path, _lock(tmp_path), env_extra={"T_DOCKER_OS": "Docker Desktop"})
    assert result.returncode == 5, result.stderr
    assert _env_file(tmp_path)["AUTONOMY_KEYCACHE_HOST"] == "/var/lib/docker/autonomy-keycache"


def test_the_computer_name_is_recorded_for_the_dashboards_address(tmp_path):
    result, _ = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    import socket
    recorded = _env_file(tmp_path).get("AUTONOMY_HOST_NAME", "")
    assert recorded and recorded.split()[0] in socket.gethostname()


def test_an_owners_first_name_never_reaches_the_dashboards_address(tmp_path):
    """Merge-coordinator review of 4762f6b7e: a Mac's default name is
    "<First>’s MacBook …"; the installer folded the apostrophe away before the
    dashboard could drop the possessive, so the first name became the public
    address's first label. Installer and dashboard, tested together."""
    from tools.dashboard import remote_access

    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    _exe(fake / "hostname", "#!/usr/bin/env bash\nprintf 'Alex\\xe2\\x80\\x99s MacBook Air (3)\\n'\n")
    result, _ = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    recorded = _env_file(tmp_path)["AUTONOMY_HOST_NAME"]
    assert "Alex" not in recorded
    assert remote_access.machine_label(recorded) == "macbook-air"


def test_a_linux_daemon_keeps_the_default_key_cache_path(tmp_path):
    result, _ = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    assert "AUTONOMY_KEYCACHE_HOST" not in _env_file(tmp_path)


def test_host_home_defaults_to_the_invoking_user(tmp_path):
    result, _ = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    assert _env_file(tmp_path)["AUTONOMY_HOST_HOME"] == str(tmp_path)


def test_host_home_under_sudo_is_the_sudo_users_home_not_root(tmp_path):
    """Windows walkthrough, 2026-09-26: run as root, the node was pointed at
    /root, which holds none of the operator's sign-ins and which the
    dashboard (uid 1000) cannot read. Under sudo the invoking user's home is
    used. ``id`` and ``getent`` are faked so the test needs no root."""
    alice = tmp_path / "home-alice"
    alice.mkdir()
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    _exe(fake / "id", '#!/usr/bin/env bash\n[[ "$1" == -u ]] && { echo 0; exit 0; }\n'
                      'exec /usr/bin/id "$@"\n')
    _exe(fake / "getent", f'#!/usr/bin/env bash\necho "alice:x:1000:1000::{alice}:/bin/bash"\n')
    result, _ = _run(tmp_path, _lock(tmp_path), env_extra={"SUDO_USER": "alice"})
    assert result.returncode == 5, result.stderr
    assert _env_file(tmp_path)["AUTONOMY_HOST_HOME"] == str(alice)


def test_host_home_option_wins(tmp_path):
    chosen = tmp_path / "elsewhere"
    chosen.mkdir()
    result, _ = _run(tmp_path, _lock(tmp_path), "--host-home", str(chosen))
    assert result.returncode == 5, result.stderr
    assert _env_file(tmp_path)["AUTONOMY_HOST_HOME"] == str(chosen)


def test_missing_host_home_is_refused_before_any_pull(tmp_path):
    result, calls = _run(tmp_path, _lock(tmp_path), "--host-home", str(tmp_path / "nope"))
    assert result.returncode == 2
    assert "does not exist" in result.stderr
    assert "docker pull" not in calls


# ── upgrade: an existing node moves to a new release (auto-d8jf5.1) ─────────
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example", "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


def _node(tmp_path: Path) -> dict:
    """A node installed from release N, with the image of release N+1.

    The release image's /app is a repository at the new commit with /app/VERSION
    naming it; the code volume is a clone of it at the previous commit, the
    shape a node seeded from the older image has."""
    release = tmp_path / "release-app"
    release.mkdir()
    _git(release, "init", "-q")
    old = _commit(release, "app.py", "old\n")
    new = _commit(release, "app.py", "new\n")
    (release / "VERSION").write_text(f"commit={new}\ncommit_date=2026-10-02\n", encoding="utf-8")
    code = tmp_path / "code-volume"
    subprocess.run(["git", "clone", "-q", str(release), str(code)], check=True)
    _git(code, "reset", "-q", "--hard", old)
    (code / "VERSION").write_text(f"commit={old}\n", encoding="utf-8")  # untracked, as seeded
    data = tmp_path / "data-volume"
    data.mkdir()
    node = code  # the node's settings live in its code volume, gitignored
    (node / ".env").write_text(
        "AUTONOMY_IMAGE=ghcr.io/example/autonomy-node@sha256:" + "c" * 64 + "\n"
        f"AUTONOMY_HOST_HOME={tmp_path}\n"
        "DASHBOARD_PORT=9443\n"
        "DASHBOARD_HTTP_PORT=8099\n"
        "AUTONOMY_SUBNET=10.213.0.0/24\n"
        "TZ=America/Los_Angeles\n", encoding="utf-8")
    (node / "docker-compose.override.yml").write_text("services: {dashboard: {}}\n", encoding="utf-8")
    return {"release": release, "code": code, "data": data, "node": node, "old": old, "new": new,
            "env": {"T_RELEASE": str(release), "T_CODE_VOLUME": str(code), "T_DATA_VOLUME": str(data)}}


def _ping_ok(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir(exist_ok=True)
    _exe(tmp_path / "bin" / "curl", '#!/usr/bin/env bash\necho "curl $*" >>"$T_LOG"\necho 200\n')


def test_an_upgrade_keeps_the_nodes_values_and_override_and_updates_the_images(tmp_path):
    n = _node(tmp_path)
    override = (n["node"] / "docker-compose.override.yml").read_text(encoding="utf-8")
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra=n["env"])
    assert result.returncode == 5, result.stderr  # fakes never answer /api/ping
    env = _env_file(tmp_path)
    assert env["AUTONOMY_IMAGE"] == f"ghcr.io/example/autonomy-node@sha256:{GOOD}"
    assert env["AUTONOMY_SERVICE_GATEWAY_IMAGE"] == f"ghcr.io/example/autonomy-service-gateway@sha256:{GOOD}"
    assert env["DASHBOARD_PORT"] == "9443"
    assert "DASHBOARD_BIND" not in env
    assert env["DASHBOARD_HTTP_PORT"] == "8099"
    assert env["AUTONOMY_SUBNET"] == "10.213.0.0/24"
    assert env["AUTONOMY_HOST_HOME"] == str(tmp_path)
    assert env["TZ"] == "America/Los_Angeles"
    assert (n["node"] / "docker-compose.override.yml").read_text(encoding="utf-8") == override
    assert "network_preflight" not in calls


def test_an_explicit_flag_still_replaces_the_kept_value(tmp_path):
    n = _node(tmp_path)
    home = tmp_path / "other-home"
    home.mkdir()
    result, _ = _run(tmp_path, _lock(tmp_path), "--port", "9555", "--host-home", str(home),
                     env_extra=n["env"])
    assert result.returncode == 5, result.stderr
    env = _env_file(tmp_path)
    assert env["DASHBOARD_PORT"] == "9555"
    assert env["AUTONOMY_HOST_HOME"] == str(home)


@pytest.mark.parametrize("before, args, after, said", [
    ("127.0.0.1:8080", (), "127.0.0.1:8080", "8080"),
    ("127.0.0.1:8080", ("--port", "9000"), "127.0.0.1:9000", "9000"),   # a new port, the door stays closed
    ("127.0.0.1:8080", ("--port", "10.0.0.4:9000"), "10.0.0.4:9000", "9000"),   # an address the person names
    ("8080", ("--port", "9000"), "9000", "9000"),
])
def test_a_new_port_never_opens_a_closed_door(tmp_path, before, args, after, said):
    n = _node(tmp_path)
    env_file = n["node"] / ".env"
    env_file.write_text(env_file.read_text().replace("DASHBOARD_PORT=9443", f"DASHBOARD_PORT={before}"))
    _ping_ok(tmp_path)
    _result, calls = _run(tmp_path, _lock(tmp_path), *args, env_extra=n["env"])
    env = _env_file(tmp_path)
    assert env["DASHBOARD_PORT"] == after and "DASHBOARD_BIND" not in env
    # The check asks where the port is published, never https://localhost:<address>:<port>.
    asked = [line for line in calls.splitlines() if "/api/ping" in line and "https://" in line]
    host = after.rpartition(":")[0] or "localhost"
    assert asked and all(f"https://{host}:{said}/api/ping" in line for line in asked), asked


def test_an_upgrade_moves_the_code_volume_to_the_release_commit_before_compose_up(tmp_path):
    n = _node(tmp_path)
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra=n["env"])
    assert result.returncode == 5, result.stderr
    assert _git(n["code"], "rev-parse", "HEAD") == n["new"]
    assert (n["code"] / "app.py").read_text(encoding="utf-8") == "new\n"
    assert (n["code"] / "VERSION").read_text(encoding="utf-8") == (n["release"] / "VERSION").read_text(encoding="utf-8")
    lines = calls.splitlines()

    def at(pred) -> int:
        return next(i for i, line in enumerate(lines) if pred(line))
    check = at(lambda line: "AUTONOMY_CODE_STEP=check" in line)
    stop = at(lambda line: line == "docker stop c0ffee 7e57ab1e")
    move = at(lambda line: "AUTONOMY_CODE_STEP=move" in line)
    compose_up = at(_starts_the_node)
    # Checked before anything the node uses changes; moved only once the node
    # is stopped, so its code never changes under a running container.
    assert check < stop < move < compose_up
    assert "label=com.docker.compose.project=autonomy" in lines[stop - 1]
    # As the volume's owner, never root, and from the image just verified.
    for i in (check, move):
        assert "--user 1000:1000" in lines[i]
        assert f"autonomy-node@sha256:{GOOD}" in lines[i]
    assert f"code volume: {n['old']} -> {n['new']}" in result.stdout
    # The fakes never answer /api/ping: a failure after the move says how to finish.
    assert "rerun this same command to finish the upgrade" in result.stderr


@pytest.mark.parametrize("sessions,stopped", [
    ("", "docker stop c0ffee 7e57ab1e"),       # nobody at work: the terminals are renewed with the rest
    ("auto-1\nauto-2", "docker stop c0ffee"),  # at work: every session would end with them
    ("?", "docker stop c0ffee"),               # no answer counts as at work
])
def test_an_upgrade_leaves_the_terminals_while_a_session_is_at_work(tmp_path, sessions, stopped):
    n = _node(tmp_path)
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra={**n["env"], "T_SESSIONS": sessions})
    assert [line for line in calls.splitlines() if line.startswith("docker stop")] == [stopped]
    assert _git(n["code"], "rev-parse", "HEAD") == n["new"]
    assert ("not the terminals: sessions are at work" in result.stdout) == bool(sessions)


def _refused(tmp_path: Path, n: dict, result, calls: str) -> None:
    assert result.returncode == 10, result.stderr
    # Nothing the running node uses has changed: not its containers, not
    # its code, not its settings.
    assert "docker stop" not in calls
    assert "recreate.sh" not in calls
    assert "cat >/app/.env.new" not in calls
    assert _env_file(tmp_path)["AUTONOMY_IMAGE"].endswith("c" * 64)  # .env untouched
    assert _git(n["code"], "rev-parse", "HEAD") != n["new"]


def test_a_dirty_code_volume_is_refused_and_nothing_is_recreated(tmp_path):
    n = _node(tmp_path)
    (n["code"] / "app.py").write_text("a hand edit on the node\n", encoding="utf-8")
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra=n["env"])
    _refused(tmp_path, n, result, calls)
    assert "uncommitted changes" in result.stderr
    assert (n["code"] / "app.py").read_text(encoding="utf-8") == "a hand edit on the node\n"


def test_a_code_volume_with_local_commits_is_refused_and_nothing_is_recreated(tmp_path):
    n = _node(tmp_path)
    local = _commit(n["code"], "local.py", "a developer node's own commit\n")
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra=n["env"])
    _refused(tmp_path, n, result, calls)
    assert "is not an ancestor of release commit" in result.stderr
    assert "finish the upgrade" not in result.stderr
    assert "--allow-downgrade" in result.stderr
    assert _git(n["code"], "rev-parse", "HEAD") == local


def test_a_downgrade_is_refused_unless_allowed(tmp_path):
    n = _node(tmp_path)
    newer = _commit(n["code"], "app.py", "newer than the release\n")
    result, calls = _run(tmp_path, _lock(tmp_path), env_extra=n["env"])
    _refused(tmp_path, n, result, calls)
    assert _git(n["code"], "rev-parse", "HEAD") == newer
    result, calls = _run(tmp_path, _lock(tmp_path), "--allow-downgrade", env_extra=n["env"])
    assert result.returncode == 5, result.stderr
    assert _git(n["code"], "rev-parse", "HEAD") == n["new"]


def test_a_first_install_has_no_code_step(tmp_path):
    result, calls = _run(tmp_path, _lock(tmp_path))
    assert result.returncode == 5, result.stderr
    assert "autonomy-code:/volume" not in calls
    assert "finish the upgrade" not in result.stderr
    assert _env_file(tmp_path)["DASHBOARD_PORT"] == "8080"


def test_the_installed_release_is_recorded_with_its_predecessor_kept(tmp_path):
    n = _node(tmp_path)
    _ping_ok(tmp_path)
    first = _lock(tmp_path)
    result, calls = _run(tmp_path, first, env_extra=n["env"])
    assert result.returncode == 0, result.stderr
    assert "https://localhost:9443/api/ping" in calls  # the kept port is the one waited on
    installed = n["data"] / "release" / "installed.env"
    body = installed.read_text(encoding="utf-8")
    assert body.startswith(first.read_text(encoding="utf-8"))
    assert re.search(r"^AUTONOMY_INSTALLED_AT=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", body, re.M)

    later = tmp_path / "later"
    later.mkdir()
    second = _lock(later)
    second.write_text(second.read_text(encoding="utf-8").replace("RELEASE_TAG=test", "RELEASE_TAG=next"),
                      encoding="utf-8")
    result, _ = _run(tmp_path, second, env_extra=n["env"])
    assert result.returncode == 0, result.stderr
    assert "AUTONOMY_RELEASE_TAG=next" in installed.read_text(encoding="utf-8")
    history = list((n["data"] / "release" / "history").iterdir())
    assert [h.read_text(encoding="utf-8") for h in history] == [body]
