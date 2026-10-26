"""Verify OpenPGP commit signatures against an organization's registered key.

The verifier is ``sqv`` (Sequoia's signature verifier, pinned in
deploy/Dockerfile; research auto-fvnpn). The trusted key is the organization's
row in ``autonomy.commit.signing-key#1``: the armored, passphrase-ENCRYPTED
secret key. sqv reads that blob directly as its keyring and uses only its
public half, so no passphrase is needed and no separate fingerprint is stored;
sqv reports the signer's fingerprint when a signature verifies.

A commit's signed payload is the raw commit object with its signature headers
removed, exactly as git builds it (commit.c parse_signed_commit): every
``gpgsig`` / ``gpgsig-sha256`` header line and its space-prefixed continuation
lines are dropped; the signature is the header's value with the continuation
prefix stripped.

Key material is never logged: only the commit, the reason and the signer
fingerprint leave this module.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import TypedDict

UNSIGNED = "unsigned"
UNKNOWN_KEY = "unknown_key"
BAD_SIGNATURE = "bad_signature"
OK = "ok"

SQV = "sqv"
_TIMEOUT_S = 30
_SIG_HEADERS = (b"gpgsig", b"gpgsig-sha256")
_FPR_RE = re.compile(r"\b([0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})\b")


class VerifyResult(TypedDict):
    sha: str
    ok: bool
    reason: str
    signer_fingerprint: str | None


class NoTrustedKey(LookupError):
    """No signing key is registered for the organization on this machine."""


def trusted_key(org: str) -> str:
    """The organization's registered (encrypted) signing key, armored."""
    from tools.graph import settings_ops
    from tools.graph.schemas.commit_signing_key import SIGN_KEY_SET_ID
    row = settings_ops.read_set_key(SIGN_KEY_SET_ID, org, org="personal", peers=[])
    armored = ((row or {}).get("payload") or {}).get("armored_private_key")
    if not armored:
        raise NoTrustedKey(f"no commit-signing key is registered for {org!r} on this machine")
    return armored


def split_signed_commit(raw: bytes, *, sha256: bool = False) -> tuple[bytes, str | None]:
    """``(payload, signature)`` of a raw commit object; signature None if unsigned."""
    head, sep, body = raw.partition(b"\n\n")
    want = b"gpgsig-sha256" if sha256 else b"gpgsig"
    kept: list[bytes] = []
    sig: list[bytes] = []
    in_sig = drop = False
    for line in head.split(b"\n"):
        if line.startswith(b" ") and drop:
            if in_sig:
                sig.append(line[1:])
            continue
        name = line.split(b" ", 1)[0]
        drop = name in _SIG_HEADERS
        in_sig = drop and name == want and not sig
        if in_sig:
            sig.append(line[len(want) + 1:])
        elif not drop:
            kept.append(line)
    payload = b"\n".join(kept) + sep + body
    if not sig:
        return payload, None
    return payload, (b"\n".join(sig) + b"\n").decode("utf-8", "replace")


def verify_signature(payload: bytes, signature: str, key: str) -> tuple[str, str | None]:
    """``(reason, signer_fingerprint)`` for a detached *signature* over
    *payload*, trusting only *key*. reason is ``ok``, ``unknown_key`` or
    ``bad_signature``."""
    with tempfile.TemporaryDirectory(prefix="commit-verify-") as tmp:
        d = Path(tmp)
        (d / "key.asc").write_text(key)
        (d / "payload").write_bytes(payload)
        (d / "sig.asc").write_text(signature)
        # The positional (sig, data) form is accepted by sqv 1.x through 1.3.
        proc = subprocess.run(
            [SQV, "--keyring", str(d / "key.asc"), str(d / "sig.asc"), str(d / "payload")],
            capture_output=True, text=True, timeout=_TIMEOUT_S, check=False)
    if proc.returncode == 0:
        m = _FPR_RE.search(proc.stdout)
        return OK, (m.group(1).upper() if m else None)
    if "missing key" in proc.stderr.lower():
        return UNKNOWN_KEY, None
    return BAD_SIGNATURE, None


def _git(repo: str | Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          check=True, timeout=_TIMEOUT_S).stdout


def _verify(repo: str | Path, sha: str, key: str) -> VerifyResult:
    raw = _git(repo, "cat-file", "commit", sha)
    payload, signature = split_signed_commit(raw, sha256=len(sha) == 64)
    if signature is None:
        return {"sha": sha, "ok": False, "reason": UNSIGNED, "signer_fingerprint": None}
    reason, fpr = verify_signature(payload, signature, key)
    return {"sha": sha, "ok": reason == OK, "reason": reason, "signer_fingerprint": fpr}


def verify_commit(repo_path: str | Path, sha: str, org: str) -> VerifyResult:
    """Verify one commit against *org*'s registered key."""
    sha = _git(repo_path, "rev-parse", "--verify", f"{sha}^{{commit}}").decode().strip()
    return _verify(repo_path, sha, trusted_key(org))


def verify_commits(repo_path: str | Path, shas: list[str], org: str) -> list[VerifyResult]:
    """Verify each of *shas* (full commit ids) against *org*'s key."""
    key = trusted_key(org)
    return [_verify(repo_path, sha, key) for sha in shas]


def verify_range(repo_path: str | Path, base: str, head: str, org: str) -> list[VerifyResult]:
    """Verify every commit in ``base..head`` (oldest first) against *org*'s key."""
    shas = _git(repo_path, "rev-list", "--reverse", f"{base}..{head}").decode().split()
    return verify_commits(repo_path, shas, org)


__all__ = [
    "BAD_SIGNATURE", "NoTrustedKey", "OK", "UNKNOWN_KEY", "UNSIGNED", "VerifyResult",
    "split_signed_commit", "trusted_key", "verify_commit", "verify_commits", "verify_range", "verify_signature",
]
