"""Release-pipeline contract: immutable refs, project key, sovereign fallback."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
PUBLISH = ROOT / "deploy" / "publish-images.sh"
SIGN = ROOT / "deploy" / "sign-image-lock.sh"
VERIFY = ROOT / "deploy" / "verify-image.sh"
DIGEST = "a" * 64


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def release_env(tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "calls.log"
    public_key = tmp_path / "cosign.pub"
    public_key.write_text("temporary test public key\n", encoding="utf-8")
    private_key = tmp_path / "cosign.key"
    private_key.write_text("temporary test armored key\n", encoding="utf-8")

    _write_executable(
        fake_bin / "docker",
        f"""#!/usr/bin/env bash
set -euo pipefail
[[ "${{1:-}}" == version ]] && {{ echo "${{T_PLATFORM:-linux/amd64}}"; exit 0; }}
printf 'docker' >>"$RELEASE_TEST_LOG"
printf ' %q' "$@" >>"$RELEASE_TEST_LOG"
printf '\\n' >>"$RELEASE_TEST_LOG"
for word in "$@"; do
    case "$word" in type=oci,dest=*)
        dest="${{word#type=oci,dest=}}"; mkdir -p "${{dest%%,*}}"
        echo '{{"manifests": [{{"digest": "sha256:base"}}]}}' >"${{dest%%,*}}/index.json" ;;
    esac
done
if [[ "$*" == *'{{{{.Os}}}}/{{{{.Architecture}}}}'* ]]; then
    echo "${{T_IMAGE_PLATFORM:-${{T_PLATFORM:-linux/amd64}}}}"
elif [[ "${{1:-}}" == image && "${{2:-}}" == inspect ]]; then
    ref="${{@: -1}}"
    printf '%s@sha256:{DIGEST}\\n' "${{ref%:*}}"
fi
""",
    )
    _write_executable(
        fake_bin / "cosign",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'cosign' >>"$RELEASE_TEST_LOG"
printf ' %q' "$@" >>"$RELEASE_TEST_LOG"
printf '\\n' >>"$RELEASE_TEST_LOG"
if [[ "${1:-}" == verify && "${*: -1}" == *@sha256:0000000000000000000000000000000000000000000000000000000000000000 ]]; then
    exit 1
fi
""",
    )
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin}:{env['PATH']}",
            "RELEASE_TEST_LOG": str(log),
            "AUTONOMY_REGISTRY": "registry.test:5000",
            "AUTONOMY_IMAGE_NAMESPACE": "operator/project",
            "AUTONOMY_RELEASE_TAG": "v1.2.3",
            "AUTONOMY_COSIGN_PUBLIC_KEY": str(public_key),
            "AUTONOMY_COSIGN_PRIVATE_KEY": str(private_key),
            "AUTONOMY_IMAGE_LOCK": str(tmp_path / "image-lock.env"),
        }
    )
    return env, log, tmp_path / "image-lock.env", public_key


def test_publish_builds_pushes_and_records_exact_digests_without_signing(release_env):
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)

    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0].startswith("docker build --pull ")
    # The version stamp is NOT a build arg: the Dockerfile builder stage reads
    # the commit hash + date from the checkout's .git itself (auto-m7vh7). So the
    # release build passes no AUTONOMY_VERSION/AUTONOMY_BUILD_TIME.
    node_build = calls[0]
    assert "AUTONOMY_VERSION" not in node_build, node_build
    assert "AUTONOMY_BUILD_TIME" not in node_build, node_build
    # Built from a throwaway clone, NOT the repo/worktree directly — so a release
    # run from a linked worktree (this suite runs from one) still self-stamps the
    # committed HEAD. The build context is the clone dir, never ROOT (auto-m7vh7).
    ctx = node_build.split()[-1]
    assert ctx != str(ROOT), f"publish must build from a temp clone, not {ROOT}"
    assert ctx.endswith("/repo"), f"expected a clone context dir, got {ctx}"
    # The Service gateway is built from the same clone and published with the
    # rest: the dashboard starts it on a published node (Windows run 5).
    gateway_build = next(line for line in calls if "Dockerfile.service-gateway" in line)
    assert gateway_build.startswith("docker build --pull ")
    assert gateway_build.split()[-1] == ctx
    assert sum(line.startswith("docker push ") for line in calls) == 2
    assert not any(line.startswith("cosign ") for line in calls)

    lock = lock_file.read_text(encoding="utf-8").splitlines()
    assert lock[:3] == [
        "AUTONOMY_IMAGE_LOCK_VERSION=1",
        "AUTONOMY_RELEASE_TAG=v1.2.3",
        "AUTONOMY_PLATFORMS=linux/amd64",
    ]
    image_lines = [line for line in lock if line.startswith("AUTONOMY_")][3:]
    assert len(image_lines) == 2
    assert image_lines[0].startswith(
        "AUTONOMY_NODE_IMAGE=registry.test:5000/operator/project/autonomy-node@sha256:"
    )
    assert image_lines[-1].startswith(
        "AUTONOMY_SERVICE_GATEWAY_IMAGE=registry.test:5000/operator/project/"
        "autonomy-service-gateway@sha256:"
    )
    assert all(f"@sha256:{DIGEST}" in line for line in image_lines)


def test_nothing_is_published_that_only_its_maker_may_distribute(release_env):
    """The session images hold Claude Code and Google Chrome, and av's wheel
    holds GPL codecs (operator, 2026-12-22 and 2026-08-13): no session image is
    built, tagged or pushed, and the node is built without av on any Python."""
    env, log, lock_file, _ = release_env
    for python in ({}, {"AUTONOMY_PYTHON": "3.14t"}):
        log.unlink(missing_ok=True)
        subprocess.run(["bash", str(PUBLISH)], env={**env, **python}, check=True)
        assert "autonomy-session" not in log.read_text() + lock_file.read_text()
        assert "host-terminal" not in log.read_text() + lock_file.read_text()
        assert "--build-arg WEBRTC=0" in _node_build(_builds(log))
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    step = next(part for part in dockerfile.split("\nRUN ") if "requirements.webrtc.txt; " in part)
    assert re.search(r'&& if \[ "\$WEBRTC" = 1 \] && python3 .*; then \\\n +pip install --no-cache-dir -r /app/deploy/requirements\.webrtc\.txt;', step)
    assert step.count("requirements.webrtc.txt") == 1

    def pins(name: str) -> set[str]:
        lines = (ROOT / "deploy" / name).read_text(encoding="utf-8").splitlines()
        return {line.split("==")[0].lower() for line in lines if re.match(r"[A-Za-z]", line)}
    assert not pins("requirements.txt") & {"av", "aiortc"}
    assert {"av", "aiortc"} <= pins("requirements.webrtc.txt")


def test_the_image_carries_the_whole_history_and_a_cut_off_checkout_is_refused(release_env, tmp_path):
    """An upgrade joins the installed commit to the release's; git can't join
    two cut-off histories (deploy/publish-images.sh)."""
    env, log, _lock_file, _ = release_env
    # The context is a temporary clone, gone after the build: look during it.
    docker = tmp_path / "bin" / "docker"
    docker.write_text(docker.read_text() + """
if [[ "${1:-}" == build && "$*" == *deploy/Dockerfile\\ * ]]; then
    ctx="${@: -1}"
    echo "shallow=$(git -C "$ctx" rev-parse --is-shallow-repository) commits=$(git -C "$ctx" cat-file --batch-all-objects --batch-check='%(objecttype)' | grep -c ^commit)" "refs=$(git -C "$ctx" for-each-ref --format='%(refname)' | tr '\\n' ' ')" >>"$RELEASE_TEST_LOG"
fi
""", encoding="utf-8")
    repo = tmp_path / "checkout"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(PUBLISH, repo / "deploy" / PUBLISH.name)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for n in range(3):
        (repo / "n").write_text(str(n))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", str(n)], check=True)
    # What is not in the release's own history stays out: another branch, a
    # tag on it, a stash.
    released = subprocess.run([*git, "branch", "--show-current"], check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run([*git, "checkout", "-qb", "session/private"], check=True)
    (repo / "n").write_text("private")
    subprocess.run([*git, "commit", "-qam", "private"], check=True)
    subprocess.run([*git, "tag", "private-tag"], check=True)
    subprocess.run([*git, "checkout", "-q", released], check=True)
    (repo / "n").write_text("stashed")
    subprocess.run([*git, "stash", "-q"], check=True)
    subprocess.run(["bash", str(repo / "deploy" / PUBLISH.name)], env=env, check=True)
    line = next(line for line in log.read_text().splitlines() if line.startswith("shallow="))
    assert line.startswith("shallow=false commits=3 ")
    assert set(line.split("refs=")[1].split()) == {
        f"refs/heads/{released}", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{released}"}

    log.unlink()
    cut = tmp_path / "cut-off"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(cut)], check=True)
    refused = subprocess.run(["bash", str(cut / "deploy" / PUBLISH.name)], env=env, capture_output=True, text=True)
    assert refused.returncode == 2 and "cut-off history" in refused.stderr
    assert not log.exists()


def test_publish_stamps_the_source_repository_on_every_image_it_builds(release_env):
    """GHCR attaches a package to its repository by
    org.opencontainers.image.source, and a first-time package then inherits
    the repository's visibility (Windows run 6: a private gateway package)."""
    env, log, _lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    assert not any("image.source" in line for line in log.read_text().splitlines())
    log.write_text("")
    env = dict(env, AUTONOMY_IMAGE_SOURCE="https://github.com/auto-network/autonomy")
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    builds = [line for line in log.read_text().splitlines() if line.startswith("docker build ")]
    assert len(builds) == 2
    assert all("--label org.opencontainers.image.source=https://github.com/auto-network/autonomy" in line
               for line in builds), builds
    refused = subprocess.run(["bash", str(PUBLISH)], env=dict(env, AUTONOMY_IMAGE_SOURCE="git@github.com:x/y"),
                             capture_output=True, text=True)
    assert refused.returncode == 2 and "https URL" in refused.stderr


def test_publish_names_the_ghcr_packages_an_installer_cannot_pull(release_env, tmp_path):
    """GHCR creates a first-time package private and offers no visibility API
    (Windows run 6, 2026-09-27: autonomy-service-gateway). The release run
    probes anonymous pull for every pushed repository and names the private
    ones with the operator's remedy."""
    env, log, _lock_file, _ = release_env
    _write_executable(
        tmp_path / "bin" / "curl",
        """#!/usr/bin/env bash
set -euo pipefail
url="${@: -1}"
if [[ "$url" == *autonomy-service-gateway* ]]; then printf '401'; else printf '200'; fi
""",
    )
    env = dict(env, AUTONOMY_REGISTRY="ghcr.io", AUTONOMY_IMAGE_NAMESPACE="auto-network")
    result = subprocess.run(["bash", str(PUBLISH)], env=env, check=True, capture_output=True, text=True)
    assert "cannot be pulled anonymously" in result.stderr
    assert "auto-network/autonomy-service-gateway (401)" in result.stderr
    assert "autonomy-node" not in result.stderr.split("cannot be pulled anonymously", 1)[1].split("Make each public")[0]
    assert "https://github.com/orgs/auto-network/packages/container/<package>/settings" in result.stderr


def test_operator_signing_requires_confirmation_and_signs_exact_digests(release_env):
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    log.unlink()

    cancelled = subprocess.run(
        ["bash", str(SIGN), str(lock_file)],
        env=env,
        input="no\n",
        text=True,
        capture_output=True,
        check=False,
    )
    assert cancelled.returncode == 2
    assert not log.exists()

    subprocess.run(
        ["bash", str(SIGN), str(lock_file)],
        env=env,
        input="SIGN v1.2.3\n",
        text=True,
        check=True,
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    signed = [line for line in calls if line.startswith("cosign sign ")]
    verified = [line for line in calls if line.startswith("cosign verify ")]
    assert len(signed) == len(verified) == 2
    for line in signed + verified:
        assert f"@sha256:{DIGEST}" in line
        assert ":v1.2.3" not in line
    assert all("--signing-config" in line for line in signed)
    assert all("--insecure-ignore-tlog" in line for line in verified)
    for sign_line in signed:
        digest_ref = sign_line.split()[-1]
        sign_index = calls.index(sign_line)
        verify_index = next(
            i for i, line in enumerate(calls)
            if i > sign_index
            and line.startswith("cosign verify ")
            and line.split()[-1] == digest_ref
        )
        assert sign_index < verify_index


def test_operator_signing_fails_closed_without_public_key(release_env):
    env, log, lock_file, public_key = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    log.unlink()
    public_key.unlink()
    result = subprocess.run(
        ["bash", str(SIGN), str(lock_file)],
        env=env,
        input="SIGN v1.2.3\n",
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert "tracked cosign public key not found" in result.stderr
    assert not log.exists()


def test_operator_signing_refuses_environment_backed_or_hot_password(release_env):
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    log.unlink()
    env["AUTONOMY_COSIGN_PRIVATE_KEY"] = "env://COSIGN_PRIVATE_KEY"
    result = subprocess.run(
        ["bash", str(SIGN), str(lock_file)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert "refusing environment-backed signing key" in result.stderr
    assert not log.exists()

    env["AUTONOMY_COSIGN_PRIVATE_KEY"] = str(Path(env["AUTONOMY_COSIGN_PUBLIC_KEY"]).with_name("cosign.key"))
    env["COSIGN_PASSWORD"] = "hot-secret"
    result = subprocess.run(
        ["bash", str(SIGN), str(lock_file)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 2
    assert "refusing COSIGN_PASSWORD" in result.stderr
    assert not log.exists()


def test_verify_rejects_tags_and_propagates_tamper_failure(release_env):
    env, log, _, _ = release_env

    mutable = subprocess.run(
        ["bash", str(VERIFY), "registry.test/operator/autonomy-node:latest"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert mutable.returncode == 2
    assert "refusing mutable image reference" in mutable.stderr
    assert not log.exists()

    genuine = f"registry.test/operator/autonomy-node@sha256:{DIGEST}"
    subprocess.run(["bash", str(VERIFY), genuine], env=env, check=True)
    assert genuine in log.read_text(encoding="utf-8")

    tampered = "registry.test/operator/autonomy-node@sha256:" + ("0" * 64)
    refused = subprocess.run(
        ["bash", str(VERIFY), tampered],
        env=env,
        check=False,
    )
    assert refused.returncode != 0


def test_workflow_uses_project_key_not_keyless_identity():
    workflow = (ROOT / ".github/workflows/publish-images.yml").read_text(
        encoding="utf-8"
    )
    assert "COSIGN_PRIVATE_KEY" not in workflow
    assert "COSIGN_PASSWORD" not in workflow
    assert "deploy/publish-images.sh" in workflow
    assert "deploy/sign-image-lock.sh" not in workflow
    assert "id-token: write" not in workflow
    assert "certificate-identity" not in workflow
    assert "keyless" not in workflow.lower()


def test_compose_keeps_sovereign_source_build_and_digest_override():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "dockerfile: deploy/Dockerfile" in compose
    assert "${AUTONOMY_IMAGE:-autonomy-node:local}" in compose


@pytest.mark.skipif(shutil.which("cosign") is None, reason="cosign unavailable")
def test_real_cosign_ephemeral_key_rejects_tampered_blob(tmp_path):
    """The release runner executes this with cosign; no production key used."""
    env = os.environ.copy()
    env["COSIGN_PASSWORD"] = "ephemeral-test-password"
    prefix = tmp_path / "ephemeral"
    subprocess.run(
        ["cosign", "generate-key-pair", "--output-key-prefix", str(prefix)],
        env=env,
        check=True,
    )
    payload = tmp_path / "payload"
    bundle = tmp_path / "payload.sigstore.json"
    signing_config = tmp_path / "signing-config.json"
    signing_config.write_text(
        '{"mediaType":"application/vnd.dev.sigstore.signingconfig.v0.2+json"}\n',
        encoding="utf-8",
    )
    payload.write_bytes(b"exact release artifact")
    subprocess.run(
        [
            "cosign", "sign-blob", "--yes",
            "--signing-config", str(signing_config),
            "--key", str(prefix) + ".key",
            "--bundle", str(bundle),
            str(payload),
        ],
        env=env,
        check=True,
    )
    verify = [
        "cosign", "verify-blob",
        "--insecure-ignore-tlog",
        "--key", str(prefix) + ".pub",
        "--bundle", str(bundle),
        str(payload),
    ]
    subprocess.run(verify, env=env, check=True)
    payload.write_bytes(b"tampered release artifact")
    assert subprocess.run(verify, env=env, check=False).returncode != 0


def test_publish_removes_only_what_it_pushed_after_the_lock_is_written(release_env):
    """auto-ipq3l / D-D: after the push, the pushed release tags and unused
    build cache go."""
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)

    calls = log.read_text(encoding="utf-8").splitlines()
    last_push = max(i for i, line in enumerate(calls) if line.startswith("docker push "))
    rmi = [i for i, line in enumerate(calls) if line.startswith("docker rmi ")]
    assert len(rmi) == 1 and rmi[0] > last_push and lock_file.exists()
    removed = calls[rmi[0]].split()[2:]
    assert len(removed) == 2
    assert all(ref.startswith("registry.test:5000/operator/project/") and ref.endswith(":v1.2.3")
               for ref in removed)
    assert "docker image prune -f" in calls
    assert "docker builder prune -f" in calls
    assert not any(line.startswith("docker builder prune") and "-a" in line.split() for line in calls)


def test_publish_keeps_pushed_images_when_asked(release_env):
    env, log, _, _ = release_env
    env = {**env, "AUTONOMY_KEEP_PUSHED_IMAGES": "1"}
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    calls = log.read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith(("docker rmi", "docker image prune", "docker builder prune"))
                   for line in calls)


def _builds(log: Path) -> list[str]:
    return [line for line in log.read_text(encoding="utf-8").splitlines()
            if line.startswith("docker build ")]


def _node_build(builds: list[str]) -> str:
    return next(line for line in builds if line.split("-f ", 1)[1].split()[0].endswith("/deploy/Dockerfile"))


def test_default_release_builds_the_node_on_python_312_with_pull(release_env):
    """auto-d8jf5.2: the free-threaded mode is opt-in; the default release is
    unchanged: no base build, the node FROM python:3.12-slim with --pull, and
    no Python flavour in the lock."""
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env=env, check=True)
    builds = _builds(log)
    assert len(builds) == 2
    assert not any("Dockerfile.python-freethreaded" in line for line in builds)
    node = _node_build(builds)
    assert node.startswith("docker build --pull ")
    assert "--build-arg BASE_IMAGE=python:3.12-slim" in node
    assert not any(line.startswith("AUTONOMY_PYTHON=")
                   for line in lock_file.read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize("selector", [
    {"AUTONOMY_PYTHON": "3.14t"},
    {"AUTONOMY_BASE_IMAGE": "autonomy-python:3.14t-slim"},
    {"AUTONOMY_PYTHON": "3.14t", "AUTONOMY_BASE_IMAGE": "autonomy-python:3.14t-slim"},
])
def test_free_threaded_release_builds_the_base_first_then_the_node_from_it_without_pull(release_env, selector):
    """The free-threaded base exists only locally, so `docker build --pull`
    of the node fails with "pull access denied for autonomy-python". The base
    is built first (itself with --pull, so debian:trixie-slim is fresh) from
    the same clean clone, and the node build names it and does not pull."""
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env={**env, **selector}, check=True)
    builds = _builds(log)
    assert len(builds) == 3
    base = builds[0]
    assert "Dockerfile.python-freethreaded" in base
    assert base.startswith("docker build --pull ")
    assert "-t autonomy-python:3.14t-slim" in base
    node = _node_build(builds)
    assert builds.index(node) > 0
    assert "--pull" not in node.split()
    assert "--build-arg BASE_IMAGE=autonomy-python:3.14t-slim" in node
    assert base.split()[-1] == node.split()[-1]  # the same throwaway clone
    # Only the node depends on the local base; the gateway still pulls.
    gateway = next(line for line in builds if "Dockerfile.service-gateway" in line)
    assert gateway.startswith("docker build --pull ")
    calls = log.read_text(encoding="utf-8").splitlines()
    assert sum(line.startswith("docker push ") for line in calls) == 2
    assert not any("autonomy-python" in line for line in calls if line.startswith(("docker push", "docker rmi")))

    lock = lock_file.read_text(encoding="utf-8").splitlines()
    assert lock[:4] == [
        "AUTONOMY_IMAGE_LOCK_VERSION=1",
        "AUTONOMY_RELEASE_TAG=v1.2.3",
        "AUTONOMY_PLATFORMS=linux/amd64",
        "AUTONOMY_PYTHON=3.14t",
    ]
    images = [line for line in lock if line.split("=", 1)[0].endswith("_IMAGE")]
    assert len(images) == 2 and all(f"@sha256:{DIGEST}" in line for line in images)


def test_free_threaded_release_refuses_a_conflicting_or_unknown_python(release_env):
    env, log, _lock_file, _ = release_env
    conflict = subprocess.run(
        ["bash", str(PUBLISH)],
        env={**env, "AUTONOMY_PYTHON": "3.14t", "AUTONOMY_BASE_IMAGE": "python:3.12-slim"},
        capture_output=True, text=True,
    )
    assert conflict.returncode == 2 and "unset AUTONOMY_BASE_IMAGE" in conflict.stderr
    unknown = subprocess.run(["bash", str(PUBLISH)], env={**env, "AUTONOMY_PYTHON": "3.13"},
                             capture_output=True, text=True)
    assert unknown.returncode == 2 and "invalid AUTONOMY_PYTHON" in unknown.stderr
    assert not log.exists()


def test_signing_accepts_a_free_threaded_lock(release_env):
    """AUTONOMY_PYTHON is not an image entry: signing covers the same two."""
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], env={**env, "AUTONOMY_PYTHON": "3.14t"}, check=True)
    log.unlink()
    subprocess.run(["bash", str(SIGN), str(lock_file)], env=env, input="SIGN v1.2.3\n",
                   text=True, check=True, capture_output=True)
    calls = log.read_text(encoding="utf-8").splitlines()
    assert sum(line.startswith("cosign sign ") for line in calls) == 2


def test_free_threaded_base_pins_debian_uv_and_cpython():
    """The free-threaded base is a release input (auto-d8jf5.2, pre-push review
    finding 2): Debian by digest, uv as a release tarball checked with
    sha256sum -c (a mismatch fails the build), never its install script, and
    an exact CPython 3.14.x that the build asserts it got."""
    dockerfile = (ROOT / "deploy" / "Dockerfile.python-freethreaded").read_text(encoding="utf-8")
    instructions = "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#"))
    assert re.search(r"^ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:[0-9a-f]{64}$", instructions, re.M)
    assert re.search(r"^FROM \$\{DEBIAN_IMAGE\}$", instructions, re.M)
    assert re.search(r"^ARG UV_VERSION=\d+\.\d+\.\d+$", instructions, re.M)
    for arch in ("AMD64", "ARM64"):
        assert re.search(rf"^ARG UV_SHA256_{arch}=[0-9a-f]{{64}}$", instructions, re.M), arch
    assert 'echo "$sha  /tmp/uv.tgz" | sha256sum -c -' in instructions
    # The checksum is verified before the tarball is unpacked.
    assert instructions.index("sha256sum -c") < instructions.index("tar -xzf /tmp/uv.tgz")
    assert "install.sh" not in instructions
    assert not re.search(r"\|\s*(?:ba)?sh\b", instructions), "no script is piped into a shell"
    assert re.search(r"^ARG PYTHON_VERSION=3\.14\.\d+t$", instructions, re.M)
    assert 'uv python install "$PYTHON_VERSION"' in instructions
    assert "assert not sys._is_gil_enabled()" in instructions
    assert "sys.version_info[:3] ==" in instructions


def test_the_other_processors_half_is_built_by_buildx_and_loaded(release_env):
    env, log, lock_file, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], check=True, env=dict(
        env, AUTONOMY_PLATFORM="linux/arm64", AUTONOMY_PYTHON="3.14t", T_IMAGE_PLATFORM="linux/arm64"))
    calls = log.read_text(encoding="utf-8").splitlines()
    builds = [line for line in calls if " build " in line]
    assert len(builds) == 3
    assert all(line.startswith("docker buildx build --builder autonomy-release --platform linux/arm64 ")
               for line in builds)
    assert ["--load" in line for line in builds] == [False, True, True]
    assert "--build-context autonomy-python:3.14t-slim=oci-layout://" in builds[1]
    assert "AUTONOMY_PLATFORMS=linux/arm64" in lock_file.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("asked", [None, "linux/amd64"])
def test_this_processors_half_needs_no_buildx(release_env, asked):
    env, log, _, _ = release_env
    subprocess.run(["bash", str(PUBLISH)], check=True, env=dict(env, **({"AUTONOMY_PLATFORM": asked} if asked else {})))
    assert "buildx" not in log.read_text(encoding="utf-8")


def test_an_image_for_another_processor_than_asked_isnt_pushed(release_env):
    env, log, lock_file, _ = release_env
    refused = subprocess.run(["bash", str(PUBLISH)], capture_output=True, text=True,
                             env=dict(env, AUTONOMY_PLATFORM="linux/arm64", T_IMAGE_PLATFORM="linux/amd64"))
    assert refused.returncode == 1 and "is for linux/amd64, not for linux/arm64" in refused.stderr
    assert "docker push" not in log.read_text(encoding="utf-8") and not lock_file.exists()
