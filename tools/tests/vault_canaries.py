"""One secret of every locked kind in a node's volume, sealed by the product's
own ways, and a search for them in the raw bytes of a copy."""
from __future__ import annotations

import base64
import json
import os
import urllib.parse
from pathlib import Path

PASSWORD = "canary-password-of-the-person"
AUDITED = "canary-audited-9f2c61d0b7e84a53"
SECURED = "canary-secured-41b8c7e20d9f4a66"
ASSISTANT = "canary-assistant-c05e9a7734d142bb"


def plant(volume: Path) -> dict[str, str]:
    """``{kind: secret}``. The volume is one of test_portability._seed_node."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB
    from tools.graph.schemas.harness_account import HARNESS_ACCOUNT_REVISION, HARNESS_CREDENTIAL_SET_ID
    from tools.graph.schemas.vault_credential import (
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, VAULT_SECURED_SET_ID)
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.network.idkit.keys import KeyPair
    from tools.vault import policy_class
    from tools.vault.factors import create_password_factor
    from tools.vault.key_holder import _scoped_db
    from tools.vault.root_anchor import create_root_anchor
    from tools.vault.store import VaultStore

    at = "2026-01-01T00:00:00Z"
    before = os.environ.get("AUTONOMY_DATA_ROOT")
    os.environ["AUTONOMY_DATA_ROOT"] = str(volume)
    try:
        GraphDB.close_all_pooled()
        root = KeyPair.from_private_hex("34" * 32)
        anchor, _seed = create_root_anchor(root, anchor_id="personal-root-default", display_name="t", created_at=at)
        factor = create_password_factor(PASSWORD, factor_id="pw-1")
        sealed_to = policy_class.create_class("password", [getattr(factor, "published", factor)],
                                              recovery=anchor.published_recipient(), created_at=at)
        with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
            store.put_root_anchor(anchor)
            store.put_class(sealed_to)
        settings_ops.write_by_key(VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, "canary.one", {"value": AUDITED}, org="personal")
        settings_ops.write_by_key(VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, "canary.two", {"value": SECURED},
                                   org="personal", vault_policy_class_id=sealed_to.class_id)
        settings_ops.write_by_key(HARNESS_CREDENTIAL_SET_ID, HARNESS_ACCOUNT_REVISION, "claude:canary",
                                   {"harness": "claude", "setup": ASSISTANT}, org="personal")
        GraphDB.close_all_pooled()
    finally:
        os.environ.pop("AUTONOMY_DATA_ROOT") if before is None else os.environ.__setitem__("AUTONOMY_DATA_ROOT", before)
    return {"audited": AUDITED, "secured": SECURED, "assistant": ASSISTANT, "password": PASSWORD}


def forms(secret: str) -> list[bytes]:
    """A secret as it might lie there: as text, in base64 at any of the three
    offsets, in hex, in UTF-16, in a URL; a hex key as its raw bytes too."""
    raw = [secret.encode()]
    try:
        raw.append(bytes.fromhex(secret))
    except ValueError:
        pass
    out = []
    for one in raw:
        out += [one, one.hex().encode(), one.hex().upper().encode()]
        for shift in range(3):
            text = base64.b64encode(b"\0" * shift + one)[4 if shift else 0:-4]
            out += [text, text.replace(b"+", b"-").replace(b"/", b"_")]
    out += [secret.encode("utf-16-le"), urllib.parse.quote(secret).encode(), json.dumps(secret)[1:-1].encode()]
    return [f for f in dict.fromkeys(out) if len(f) >= 12]


def found_in(tree: Path, secrets: dict[str, str]) -> list[tuple[str, str]]:
    """Which kinds lie open in which files, over every raw byte: a database's
    free pages as well."""
    hits = []
    for path in sorted(p for p in tree.rglob("*") if p.is_file() and not p.is_symlink()):
        body = path.read_bytes()
        hits += [(kind, path.relative_to(tree).as_posix()) for kind, secret in secrets.items()
                 if any(f in body for f in forms(secret))]
    return hits
