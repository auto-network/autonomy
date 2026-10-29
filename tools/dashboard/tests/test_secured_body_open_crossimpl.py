"""The browser openSecuredBody opens a Python-sealed secured body.

Vectors come from the real sealers — ``personal_object.seal_revision`` for a
personal envelope and ``storage_object._SecuredBody`` under an organization's
header context — and are driven through the production JS module
(static/js/ceremony/secured-body-open.js), so a drift in the body AAD
(object_header._body_aad) or in the fields secured_open_bundle supplies fails
here. Any suite other than chacha20-poly1305 is refused.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.network.idkit import KeyPair, canonical_json
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.storagekit import object_header, suites
from tools.vault import PASSWORD_POLICY, personal_object, policy_class as pc
from tools.vault import storage_object
from tools.vault.factors import create_password_factor, open_password_seed
from tools.vault.root_anchor import create_root_anchor


REPO_ROOT = Path(__file__).resolve().parents[3]
NODE_DRIVER = (
    REPO_ROOT
    / "tools/dashboard/static/js/ceremony/tests/secured-body-open-vector.mjs"
)
AT = "2026-10-29T00:00:00Z"
SET_ID = "autonomy.test.secured-body"
KEY = "default"
SETTING_ID = "setting-0001"
PAYLOAD = {"private_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----\nfake-only\n"}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _password_class():
    factor = create_password_factor("hunter2", factor_id="operator-password")
    root = KeyPair.from_private_hex(bytes(range(32)).hex())
    anchor, _seed = create_root_anchor(
        root, anchor_id="personal-root-default", display_name="t", created_at=AT,
    )
    record = pc.create_class(
        PASSWORD_POLICY, [factor.published],
        recovery=anchor.published_recipient(), created_at=AT,
    )
    seed = open_password_seed(factor.armor, "hunter2")
    return record, {factor.published.factor_id: seed.hex()}


def _run(tmp_path, vector, name):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(vector), "utf-8")
    result = subprocess.run(
        ["node", str(NODE_DRIVER), str(path)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    return json.loads(result.stdout)


def _personal_bundle():
    """A personal secured envelope, as secured_open_bundle serves it."""
    record, openers = _password_class()
    locator = personal_object.seal_revision(
        set_id=SET_ID, key=KEY, setting_id=SETTING_ID, payload=PAYLOAD,
        policy_class=record,
    )
    gated = personal_object.inspect_revision(locator, set_id=SET_ID, key=KEY)
    bundle = {
        "class_id": record.class_id,
        "policy": record.policy,
        "genesis_id": personal_object._GENESIS_ID,
        "setting_name": personal_object.object_id_for(SET_ID, KEY),
        "generation": record.current().to_dict(),
        "sealed_cek": gated.sealed_cek,
        "body": personal_object.secured_body(
            locator, set_id=SET_ID, key=KEY, setting_id=SETTING_ID,
        ),
    }
    return bundle, openers, record


def _organization_body():
    """An organization secured inner body under its real header context."""
    record, openers = _password_class()
    genesis_id = hashlib.sha256(b"test-organization-genesis").hexdigest()
    object_id = storage_object.object_id_for(genesis_id, SET_ID, KEY)
    context = {
        "genesis_id": genesis_id,
        "domain_id": organization_content_domain_id(genesis_id),
        "object_id": object_id,
        "revision_id": storage_object.revision_id_for(genesis_id, SETTING_ID),
        "storage_state_id": hashlib.sha256(b"test-storage-state").hexdigest(),
    }
    inner = storage_object._SecuredBody(record, object_id, genesis_id)
    envelope = json.loads(
        inner.wrap(canonical_json(PAYLOAD), **context)
    )
    content_key = pc.open_cek(
        record, {fid: bytes.fromhex(seed) for fid, seed in openers.items()},
        envelope["sealed_cek"], genesis_id=genesis_id,
        setting_name=object_id, required_policy=record.policy,
    )
    body = {
        "body_suite_id": envelope["body_suite_id"],
        "nonce": envelope["nonce"],
        "ciphertext": envelope["ciphertext"],
        "version": object_header.OBJECT_HEADER_VERSION,
        **context,
    }
    return body, bytes(content_key).hex()


def test_personal_envelope_opens_after_open_content_key(tmp_path):
    bundle, openers, _record = _personal_bundle()
    out = _run(tmp_path, {"bundle": bundle, "openers": openers}, "personal")
    assert out == {"ok": True, "plaintext": canonical_json(PAYLOAD).hex()}


def test_organization_header_body_opens(tmp_path):
    body, content_key = _organization_body()
    out = _run(tmp_path, {"body": body, "content_key": content_key}, "org")
    assert out == {"ok": True, "plaintext": canonical_json(PAYLOAD).hex()}


def _resealed_gcm_siv(body, content_key):
    """The same plaintext and context sealed under AES-256-GCM-SIV — a suite
    the secured sealers no longer write (auto-6czp0), built directly."""
    context = {name: body[name] for name in (
        "genesis_id", "domain_id", "object_id", "revision_id", "storage_state_id",
    )}
    nonce = bytes.fromhex(body["nonce"])
    ciphertext = object_header.seal_body(
        bytes.fromhex(content_key), canonical_json(PAYLOAD),
        body_suite_id=suites.BODY_SUITE_DEFAULT, body_nonce=nonce, **context,
    )
    return {**body, "body_suite_id": suites.BODY_SUITE_DEFAULT, "ciphertext": ciphertext.hex()}


@pytest.mark.parametrize("where", ["personal", "organization"])
def test_any_other_suite_is_refused(tmp_path, where):
    if where == "personal":
        bundle, openers, record = _personal_bundle()
        record_key = pc.open_cek(
            record, {fid: bytes.fromhex(seed) for fid, seed in openers.items()},
            bundle["sealed_cek"], genesis_id=bundle["genesis_id"],
            setting_name=bundle["setting_name"], required_policy=bundle["policy"],
        )
        body, key_hex = bundle["body"], bytes(record_key).hex()
    else:
        body, key_hex = _organization_body()
    vector = {"body": _resealed_gcm_siv(body, key_hex), "content_key": key_hex}
    out = _run(tmp_path, vector, f"{where}-siv")
    assert out["ok"] is False
    assert "unsupported secured body suite: aes-256-gcm-siv" in out["error"]


def test_relabelled_suite_does_not_open(tmp_path):
    """Claiming chacha20-poly1305 for an AES-GCM-SIV body still fails closed."""
    body, content_key = _organization_body()
    body = _resealed_gcm_siv(body, content_key)
    body["body_suite_id"] = suites.BODY_SUITE_LARGE
    out = _run(tmp_path, {"body": body, "content_key": content_key}, "relabel")
    assert out == {"ok": False, "error": "secured body does not open with this content key"}


@pytest.mark.parametrize(
    "field", ["genesis_id", "domain_id", "object_id", "revision_id", "storage_state_id"],
)
def test_every_aad_field_is_bound(tmp_path, field):
    body, content_key = _organization_body()
    body[field] = "00" * 32
    out = _run(tmp_path, {"body": body, "content_key": content_key}, f"aad-{field}")
    assert out == {"ok": False, "error": "secured body does not open with this content key"}


def test_wrong_content_key_fails_closed(tmp_path):
    body, _content_key = _organization_body()
    out = _run(tmp_path, {"body": body, "content_key": "11" * 32}, "wrong-key")
    assert out == {"ok": False, "error": "secured body does not open with this content key"}
