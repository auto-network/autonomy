"""Commit signatures verify against the organization's registered key (auto-qbowq).

Throwaway keys are generated here with gpg; the registered key is the armored,
passphrase-ENCRYPTED secret key exactly as autonomy.commit.signing-key#1 stores
it, and the verifier (sqv) reads it without the passphrase. The matrix is the
epic's S2 set: good, unsigned, wrong key, tampered message, tampered tree,
plus a signature made by the dashboard's real signer (OpenPGP.js).
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.dashboard import commit_sign_central as cs
from tools.dashboard import commit_verify as cv

pytestmark = pytest.mark.skipif(
    not (shutil.which("sqv") and shutil.which("gpg")), reason="needs sqv and gpg")

PASS = "throwaway"
OPENPGP_JS = Path(__file__).resolve().parents[1] / "static/vendor/openpgp-6.3.1.min.js"


def _run(*args, cwd=None, env=None, input=None) -> bytes:
    return subprocess.run(args, cwd=cwd, env=env, input=input, capture_output=True,
                          check=True).stdout


def _gpg_home(tmp: Path, name: str) -> tuple[dict, str, str]:
    """``(env, fingerprint, encrypted armored secret key)`` for a fresh key."""
    home = tmp / f"gnupg-{name}"
    home.mkdir(mode=0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}
    gpg = ["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", PASS]
    _run(*gpg, "--quick-gen-key", f"{name} <{name}@example.test>", "ed25519", "sign", "never",
         env=env)
    fpr = next(line.split(":")[9] for line in
               _run("gpg", "--batch", "--with-colons", "--list-keys", env=env).decode().splitlines()
               if line.startswith("fpr:"))
    secret = _run(*gpg, "--armor", "--export-secret-keys", fpr, env=env).decode()
    return env, fpr, secret


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("verify")
    env_a, fpr_a, key_a = _gpg_home(tmp, "a")
    env_b, _fpr_b, _key_b = _gpg_home(tmp, "b")
    assert key_a.startswith("-----BEGIN PGP PRIVATE KEY BLOCK-----")
    repo = tmp / "repo"
    repo.mkdir()
    git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.test",
           "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]
    _run(*git, "init", "-q", cwd=repo)
    (repo / "f").write_text("base\n")
    _run(*git, "add", "f", cwd=repo)
    _run(*git, "commit", "-q", "-m", "base", cwd=repo)
    base = _run("git", "rev-parse", "HEAD", cwd=repo).decode().strip()

    def commit(msg, env=None, key=None):
        (repo / "f").write_text(msg + "\n")
        _run(*git, "add", "f", cwd=repo)
        sign = ["-c", "gpg.program=gpg", "-c", f"user.signingkey={key}", "commit", "-S"] \
            if key else ["commit"]
        _run(*git, *sign, "-q", "-m", msg, cwd=repo,
             env={**(env or os.environ), "GIT_COMMITTER_DATE": "1700000000 +0000"})
        return _run("git", "rev-parse", "HEAD", cwd=repo).decode().strip()

    def forge(sha, old, new):
        raw = _run("git", "cat-file", "commit", sha, cwd=repo)
        assert old in raw
        out = _run("git", "hash-object", "-t", "commit", "-w", "--stdin",
                   cwd=repo, input=raw.replace(old, new, 1)).decode().strip()
        _run("git", "update-ref", "HEAD", out, cwd=repo)
        return out

    # Signing through gpg uses gpg-agent with a loopback passphrase preset.
    for env in (env_a, env_b):
        Path(env["GNUPGHOME"], "gpg-agent.conf").write_text("allow-loopback-pinentry\n")
        Path(env["GNUPGHOME"], "gpg.conf").write_text(
            f"pinentry-mode loopback\npassphrase {PASS}\n")
    shas = {}
    shas["good"] = commit("good", env_a, fpr_a)
    shas["unsigned"] = commit("unsigned")
    shas["other"] = commit("signed by b", env_b, "b@example.test")
    signed = commit("to tamper", env_a, fpr_a)
    shas["msg"] = forge(signed, b"to tamper", b"tampered!")
    tree_of_base = _run("git", "rev-parse", f"{base}^{{tree}}", cwd=repo).strip()
    signed = commit("tree tamper", env_a, fpr_a)
    tree = _run("git", "rev-parse", f"{signed}^{{tree}}", cwd=repo).strip()
    shas["tree"] = forge(signed, b"tree " + tree, b"tree " + tree_of_base)
    yield {"repo": repo, "base": base, "shas": shas, "fpr_a": fpr_a, "key_a": key_a,
           "env_a": env_a}
    for env in (env_a, env_b):
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=env, check=False)


@pytest.fixture
def registered(world, monkeypatch):
    keys = {"acme": world["key_a"]}

    def trusted_key(org):
        if org not in keys:
            raise cv.NoTrustedKey(org)
        return keys[org]

    monkeypatch.setattr(cv, "trusted_key", trusted_key)
    return keys


def test_the_range_reports_each_bad_commit_with_its_reason(world, registered):
    results = cv.verify_range(world["repo"], world["base"], "HEAD", "acme")
    by_sha = {r["sha"]: r for r in results}
    s = world["shas"]
    assert [r["sha"] for r in results][0] == s["good"]
    assert by_sha[s["good"]] == {"sha": s["good"], "ok": True, "reason": cv.OK,
                                 "signer_fingerprint": world["fpr_a"]}
    assert by_sha[s["unsigned"]]["reason"] == cv.UNSIGNED
    assert by_sha[s["other"]]["reason"] == cv.UNKNOWN_KEY
    assert by_sha[s["msg"]]["reason"] == cv.BAD_SIGNATURE
    assert by_sha[s["tree"]]["reason"] == cv.BAD_SIGNATURE
    assert [r for r in results if r["ok"]] == [by_sha[s["good"]]]


def test_one_commit_verifies_and_the_payload_is_gits(world, registered):
    assert cv.verify_commit(world["repo"], world["shas"]["good"], "acme")["ok"]
    # git's own verifier agrees on what was signed
    _run("git", "-c", "gpg.program=gpg", "verify-commit", world["shas"]["good"],
         cwd=world["repo"], env=world["env_a"])


def test_no_registered_key_is_a_refusal_not_a_pass(world, registered):
    with pytest.raises(cv.NoTrustedKey):
        cv.verify_range(world["repo"], world["base"], "HEAD", "other-org")


def test_split_drops_the_signature_and_its_continuation_lines(world):
    raw = _run("git", "cat-file", "commit", world["shas"]["good"], cwd=world["repo"])
    payload, sig = cv.split_signed_commit(raw)
    assert b"gpgsig" not in payload and b"PGP SIGNATURE" not in payload
    assert sig.startswith("-----BEGIN PGP SIGNATURE-----\n")
    assert sig.endswith("-----END PGP SIGNATURE-----\n")
    unsigned = _run("git", "cat-file", "commit", world["shas"]["unsigned"], cwd=world["repo"])
    assert cv.split_signed_commit(unsigned) == (unsigned, None)


# ── the commit_sign grant ────────────────────────────────────────────


def _detached(world, payload: bytes) -> str:
    return _run("gpg", "--batch", "--armor", "--detach-sign", "--local-user", world["fpr_a"],
                env=world["env_a"], input=payload).decode()


def _request(payload: bytes, org="acme"):
    encoded = base64.b64encode(payload).decode()
    return {"request": {"repo": "repo", "org": org, "payload_chunks": [encoded]}}


STAGED = (b"tree " + b"a" * 40 + b"\nauthor A <a@x> 0 +0000\n"
          b"committer A <a@x> 0 +0000\n\nsign me\n")


def test_a_grant_whose_signature_verifies_is_accepted(world, registered):
    sig = _detached(world, STAGED)
    out = cs._validate_decision(None, _request(STAGED), {"signature": sig}, True)
    assert out == {"signature_lines": sig.rstrip("\n").split("\n")}


def test_a_grant_whose_signature_does_not_verify_is_refused(world, registered):
    sig = _detached(world, STAGED + b"x")
    with pytest.raises(ValueError):
        cs._validate_decision(None, _request(STAGED, "acme"), {"signature": sig}, True)


def test_a_grant_for_an_org_with_no_key_here_is_not_refused(world, registered):
    """Grant time refuses only a definite failure; push-signed is the strict gate."""
    sig = _detached(world, STAGED)
    out = cs._validate_decision(None, _request(STAGED, "nope"), {"signature": sig}, True)
    assert out["signature_lines"]


def test_an_openpgp_js_signature_verifies(world, registered):
    """The dashboard's real signer: worktrees.js _doSign's calls, same bundle."""
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node")
    script = r"""
const fs = require('fs'), vm = require('vm');
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
const [armoredKey, passphrase, data] = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const encPriv = await openpgp.readPrivateKey({ armoredKey });
  const priv = await openpgp.decryptKey({ privateKey: encPriv, passphrase });
  const message = await openpgp.createMessage({ binary: Buffer.from(data, 'base64') });
  process.stdout.write(await openpgp.sign({ message, signingKeys: priv, detached: true,
                                            format: 'armored' }));
})().catch(e => { console.error(e); process.exit(1); });
"""
    import json
    sig = _run(node, "-e", script, str(OPENPGP_JS), input=json.dumps(
        [world["key_a"], PASS, base64.b64encode(STAGED).decode()]).encode()).decode()
    out = cs._validate_decision(None, _request(STAGED), {"signature": sig}, True)
    assert out["signature_lines"][0] == "-----BEGIN PGP SIGNATURE-----"
    with pytest.raises(ValueError):
        cs._validate_decision(None, _request(STAGED + b"!"), {"signature": sig}, True)
