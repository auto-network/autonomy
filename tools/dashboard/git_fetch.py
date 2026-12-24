"""git-fetch: the dashboard answers a session's ``git fetch`` of a private
GitHub repository whose owner the session's organization maps
(``autonomy.github.credential``) -- smart HTTP, upload-pack only (auto-pthzr).

The session holds no GitHub credential; ``git-read-config`` writes a git
config that sends its fetches of the mapped owners' repositories here. Each
ref advertisement refreshes the managed clone of that repository through the
launch-time fetch (``workspace_manager._ensure_managed_clone_locked``) with
the owner's token, as fetch-origin does, then serves it as GitHub would:
``refs/remotes/origin/*`` advertised as ``refs/heads/*``, origin's HEAD as
HEAD, tags as they are; the clone's other refs (session branches, the local
default branch) are left out of the advertisement. A wanted commit may be any
commit the clone's refs reach, so a session can fetch another session's
unpushed commit by id. Push is never served.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from pathlib import Path

from agents import git_safe, workspace_manager as wm
from tools.dashboard.push_signed import Refused, _git, _NET_TIMEOUT_S
from tools.dashboard.fetch_origin import FetchError

ORIGIN = b"refs/remotes/origin/"
#: A wanted commit may be any commit the clone's refs reach, not only a tip.
SERVE = ("-c", "uploadpack.allowReachableSHA1InWant=true")


def clone_for(owner: str, repo: str, org: str | None, *, refresh: bool, token_for=None,
              repos_dir: Path = wm.REPOS_DIR) -> Path:
    """The managed clone of github.com/*owner*/*repo*, refreshed from GitHub with
    *org*'s token for *owner* when *refresh*; raises Refused or FetchError."""
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError

    repo = repo.removesuffix(".git")
    if not org:
        raise Refused("the organization of this session could not be determined")
    try:
        token = token_for(owner, org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc
    url = f"https://github.com/{owner}/{repo}.git"
    clone = wm.managed_clone_path(url, repos_dir=repos_dir)
    if not refresh:
        if not clone.is_dir():
            raise Refused(f"no copy of {owner}/{repo}; fetch its refs first")
        return clone
    with wm._clone_lock(clone):
        try:
            wm._ensure_managed_clone_locked(url, clone, git_timeout=_NET_TIMEOUT_S, limit=_NET_TIMEOUT_S,
                                            auth=wm._token_git_auth("github.com", token))
        except wm.WorkspaceError as exc:
            raise FetchError(str(exc)) from exc
    return clone


def _pkt(data: bytes) -> bytes:
    return b"%04x" % (len(data) + 4) + data


def _lines(raw: bytes):
    """The pkt-lines of *raw* up to its first flush."""
    i = 0
    while i + 4 <= len(raw) and (n := int(raw[i:i + 4], 16)):
        yield raw[i + 4:i + n].rstrip(b"\n")
        i += n


def advertisement(clone: Path) -> bytes:
    """The ``info/refs?service=git-upload-pack`` body for *clone*, as GitHub's."""
    with git_safe.lent(clone) as place:
        raw = subprocess.run(["git", *SERVE, "upload-pack", "--stateless-rpc", "--advertise-refs",
                              place], capture_output=True, check=True, timeout=60).stdout
    head = _git(clone, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")[1].encode()
    refs, caps = [], b""
    for pkt in _lines(raw):
        line, _, c = pkt.partition(b"\0")
        caps = caps or c
        sha, _, ref = line.partition(b" ")
        if ref == ORIGIN + b"HEAD":
            ref = b"HEAD"
        elif ref.startswith(ORIGIN):
            ref = b"refs/heads/" + ref[len(ORIGIN):]
        elif not ref.startswith(b"refs/tags/"):
            continue
        refs.append((sha, ref))
    refs.sort(key=lambda r: r[1] != b"HEAD")
    caps = b" ".join(c for c in caps.split() if not c.startswith(b"symref="))
    if head.startswith(ORIGIN):
        caps += b" symref=HEAD:refs/heads/" + head[len(ORIGIN):]
    out = [_pkt(b"# service=git-upload-pack\n"), b"0000"]
    out += [_pkt(sha + b" " + ref + (b"\0" + caps if not k else b"") + b"\n")
            for k, (sha, ref) in enumerate(refs)]
    return b"".join(out) + b"0000"


async def upload_pack(clone: Path, body: bytes):
    """Stream upload-pack's answer to one stateless request *body*."""
    with git_safe.lent(clone) as place:
        async for chunk in _upload_pack(place, body):
            yield chunk


async def _upload_pack(place: str, body: bytes):
    proc = await asyncio.create_subprocess_exec(
        "git", *SERVE, "upload-pack", "--stateless-rpc", place,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)

    async def feed():
        proc.stdin.write(body)
        await proc.stdin.drain()
        proc.stdin.close()

    feeder = asyncio.create_task(feed())
    try:
        while chunk := await proc.stdout.read(65536):
            yield chunk
    finally:
        feeder.cancel()
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
