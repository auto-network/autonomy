"""git-fetch (auto-pthzr): a session's git, configured by git-read-config,
fetches a mapped owner's GitHub repository through the dashboard over TLS with
a pinned key, served from the managed clone, which the dashboard refreshes with
the owner's token. A local bare repository stands in for GitHub; a real git
client fetches through a real TLS server running the route."""
from __future__ import annotations

import datetime
import functools
import os
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Route

from agents.capabilities.github.service import GithubCredentialError
from tools.dashboard import api_auth, git_fetch, server

TOKEN = "test-token-value-not-a-github-token"
BEARER = "session-bearer-value"
TOOL = Path(__file__).resolve().parents[3] / "agents/capabilities/github/bin/git-read-config"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
       "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}


def git(cwd, *args, env=None, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=check, env=env or ENV, timeout=60)


def _cert(tmp: Path, name: str) -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    (tmp / f"{name}.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    (tmp / f"{name}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(tmp / f"{name}.crt"), str(tmp / f"{name}.key")


class World:
    """Stand-in GitHub, the dashboard's repos dir, and the route on TLS."""

    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        self.github = tmp / "github.git"
        self.seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(self.seed))
        git(self.seed, "commit", "-q", "--allow-empty", "-m", "base")
        self.inner = git(self.seed, "rev-parse", "HEAD").stdout.strip()
        git(self.seed, "commit", "-q", "--allow-empty", "-m", "second")
        git(self.seed, "tag", "v1.0.0")
        git(self.seed, "branch", "feature")
        git(tmp, "clone", "-q", "--bare", str(self.seed), str(self.github))
        git(self.seed, "remote", "add", "origin", str(self.github))
        self.repos = tmp / "repos"
        self.tokens_asked: list[tuple[str, str]] = []
        self.requests: list[tuple[str, str, str | None]] = []
        real = subprocess.Popen  # subprocess.run goes through it too

        def dashboards_github(argv, *a, **kw):
            env = dict(kw.get("env") or os.environ)
            if env.get("GIT_CONFIG_KEY_0", "").endswith(".extraHeader"):
                # the dashboard's own authenticated git reaches the stand-in GitHub
                n = int(env["GIT_CONFIG_COUNT"])
                env[f"GIT_CONFIG_KEY_{n}"] = f"url.{self.github}.insteadOf"
                env[f"GIT_CONFIG_VALUE_{n}"] = "https://github.com/acme/app.git"
                env["GIT_CONFIG_COUNT"] = str(n + 1)
                env["GIT_CONFIG_GLOBAL"], env["GIT_CONFIG_NOSYSTEM"] = "/dev/null", "1"
                kw["env"] = env
            return real(argv, *a, **kw)

        monkeypatch.setattr(subprocess, "Popen", dashboards_github)
        monkeypatch.setattr(git_fetch, "clone_for", functools.partial(
            git_fetch.clone_for, token_for=self.token_for, repos_dir=self.repos))

    def token_for(self, owner, *, org):
        self.tokens_asked.append((owner, org))
        if owner != "acme":
            raise GithubCredentialError(f"no GitHub credential is mapped for {owner!r}", owner=owner)
        return TOKEN

    @property
    def clone(self) -> Path:
        return self.repos / "github.com" / "acme" / "app.git"

    def app(self):
        async def principal(request, call_next):
            auth = request.headers.get("authorization")
            self.requests.append((request.method, request.url.path, auth))
            if auth == f"Bearer {BEARER}":
                request.state.api_principal = api_auth.ApiPrincipal(
                    api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1031-000001", org="acme-org")
            return await call_next(request)

        return Starlette(routes=[Route("/api/git/github.com/{owner}/{repo}/{service:path}",
                                       server.api_git_github, methods=["GET", "POST"])],
                         middleware=[Middleware(BaseHTTPMiddleware, dispatch=principal)])

    def serve(self):
        # the server listens where the session resolves the dashboard's name
        family, *_, sockaddr = socket.getaddrinfo("localhost", 0, type=socket.SOCK_STREAM)[0]
        self.ip = sockaddr[0]
        with socket.socket(family) as s:
            s.bind((self.ip, 0))
            self.port = s.getsockname()[1]
        cert, key = _cert(self.tmp, "dashboard")
        self.server = uvicorn.Server(uvicorn.Config(self.app(), host=self.ip, port=self.port,
                                                    log_level="error", ssl_certfile=cert,
                                                    ssl_keyfile=key))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.02)
        assert self.server.started

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)

    def write_config(self, *owners: str) -> Path:
        conf = self.tmp / "gitconfig"
        env = {**ENV, "GRAPH_API": f"https://localhost:{self.port}", "CROSSTALK_TOKEN": BEARER}
        subprocess.run(["/usr/bin/python3", str(TOOL), str(conf), *owners], env=env, check=True,
                       capture_output=True, timeout=30)
        return conf

    def client(self, conf: Path, *args, cwd=None, check=True):
        """The build's git: the config file is its only configuration."""
        return git(cwd or self.tmp, *args, env={**ENV, "GIT_CONFIG_GLOBAL": str(conf)}, check=check)

    def get(self, path: str, bearer: str | None = BEARER) -> int:
        req = urllib.request.Request(f"https://localhost:{self.port}{path}",
                                     headers={"Authorization": f"Bearer {bearer}"} if bearer else {})
        try:
            with urllib.request.urlopen(req, context=ssl._create_unverified_context(), timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.serve()
    yield world
    world.stop()


@pytest.mark.parametrize("url", ["https://github.com/acme/app.git", "git@github.com:acme/app.git"])
def test_a_build_clones_a_mapped_owners_repository_through_the_dashboard(w, url):
    conf = w.write_config("acme")
    w.client(conf, "clone", "-q", url, "out")
    out = w.tmp / "out"
    assert git(out, "rev-parse", "HEAD").stdout == git(w.seed, "rev-parse", "main").stdout
    assert git(out, "rev-parse", "origin/feature").stdout == git(w.seed, "rev-parse", "feature").stdout
    assert git(out, "rev-parse", "v1.0.0").stdout == git(w.seed, "rev-parse", "v1.0.0").stdout
    assert git(out, "symbolic-ref", "refs/remotes/origin/HEAD").stdout.strip() == \
        "refs/remotes/origin/main"
    assert w.tokens_asked and set(w.tokens_asked) == {("acme", "acme-org")}
    assert all(auth == f"Bearer {BEARER}" for _, _, auth in w.requests)
    assert TOKEN not in conf.read_text()


def test_a_commit_by_hash_and_a_new_github_commit_are_fetched(w):
    conf = w.write_config("acme")
    w.client(conf, "clone", "-q", "https://github.com/acme/app.git", "out")
    git(w.seed, "commit", "-q", "--allow-empty", "-m", "landed after the first fetch")
    git(w.seed, "push", "-q", "origin", "main")
    fresh = git(w.seed, "rev-parse", "HEAD").stdout.strip()

    w.client(conf, "fetch", "-q", "origin", cwd=w.tmp / "out")
    assert git(w.tmp / "out", "rev-parse", "origin/main").stdout.strip() == fresh

    git(w.tmp, "init", "-q", "bare-want")
    w.client(conf, "fetch", "-q", "https://github.com/acme/app.git", w.inner, cwd=w.tmp / "bare-want")
    assert git(w.tmp / "bare-want", "cat-file", "-t", w.inner).stdout.strip() == "commit"


def test_the_clones_own_branches_are_not_listed(w):
    conf = w.write_config("acme")
    w.client(conf, "ls-remote", "https://github.com/acme/app.git")      # creates the clone
    git(w.clone, "checkout", "-q", "-b", "session/auto-other")
    git(w.clone, "commit", "-q", "--allow-empty", "-m", "another session's unpushed work")
    private = git(w.clone, "rev-parse", "HEAD").stdout.strip()

    refs = w.client(conf, "ls-remote", "https://github.com/acme/app.git").stdout
    assert "session/" not in refs and "refs/remotes/" not in refs and private not in refs
    assert {line.split("\t")[1] for line in refs.splitlines()} >= \
        {"HEAD", "refs/heads/main", "refs/heads/feature", "refs/tags/v1.0.0"}


def test_push_is_refused_and_github_is_unchanged(w):
    conf = w.write_config("acme")
    w.client(conf, "clone", "-q", "https://github.com/acme/app.git", "out")
    git(w.tmp / "out", "commit", "-q", "--allow-empty", "-m", "an attempted push")
    before = git(w.github, "for-each-ref").stdout

    r = w.client(conf, "push", "origin", "HEAD:refs/heads/pushed", cwd=w.tmp / "out", check=False)
    assert r.returncode != 0
    assert git(w.github, "for-each-ref").stdout == before
    assert w.get("/api/git/github.com/acme/app.git/info/refs?service=git-receive-pack") == 403
    assert w.get("/api/git/github.com/acme/app.git/info/refs") == 403


def test_an_unmapped_owner_is_refused(w):
    conf = w.write_config("acme", "other")
    r = w.client(conf, "ls-remote", "https://github.com/other/app.git", check=False)
    assert r.returncode != 0 and "403" in r.stderr
    assert ("other", "acme-org") in w.tokens_asked and not (w.repos / "github.com" / "other").exists()


@pytest.mark.parametrize("problem", ["absent", "locked"])
def test_without_a_token_nothing_is_served_from_the_copy_here(w, monkeypatch, problem):
    """The copies are one per repository for the whole computer: one that is
    here says nothing about what this organization may read."""
    conf = w.write_config("acme")
    w.client(conf, "ls-remote", "https://github.com/acme/app.git")   # fetched with a token
    assert w.clone.is_dir()

    def token_for(owner, *, org):
        raise GithubCredentialError("no token", owner=owner, credential="acme-org:github.token", problem=problem)

    for refresh in (True, False):
        with pytest.raises(git_fetch.Refused):
            git_fetch.clone_for.func("acme", "app", "acme-org", refresh=refresh, token_for=token_for,
                                     repos_dir=w.repos)


def test_a_request_without_the_bearer_is_refused(w):
    conf = w.write_config("acme")
    conf.write_text("\n".join(l for l in conf.read_text().splitlines() if "extraHeader" not in l))
    r = w.client(conf, "ls-remote", "https://github.com/acme/app.git", check=False)
    assert r.returncode != 0
    assert w.get("/api/git/github.com/acme/app.git/info/refs?service=git-upload-pack",
                 bearer=None) == 403
    assert w.get("/api/git/github.com/acme/app.git/info/refs?service=git-upload-pack",
                 bearer="not-a-session") == 403
    assert w.tokens_asked == []


def test_a_build_without_dns_for_the_dashboard_reaches_it_by_the_resolved_address(w):
    conf = w.write_config("acme")
    text = conf.read_text()
    addr = f"[{w.ip}]" if ":" in w.ip else w.ip
    assert f"curloptResolve = localhost:{w.port}:{addr}" in text
    assert "pinnedPubkey" not in text
    # A name no resolver answers: only the config's mapping reaches the dashboard.
    conf.write_text(text.replace("localhost", "dashboard.invalid"))
    w.client(conf, "clone", "-q", "https://github.com/acme/app.git", "out")
    assert git(w.tmp / "out", "rev-parse", "HEAD").stdout == git(w.seed, "rev-parse", "main").stdout
