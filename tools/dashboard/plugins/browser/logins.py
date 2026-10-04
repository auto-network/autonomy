"""The sealed sign-in store: which login function signs in at an origin.

Operator rulings 2026-10-04 (graph://a4df6fcd-5f8):

- A login is a FUNCTION plus its arguments (``form-fill-submit`` or
  ``form-fill-submit-steps``, parsed by ``lease_agent.parse_login_request``),
  keyed by the ORIGIN the browser is on, read from the page.
- No site map in the clear: records live in a sealed store
  (``tools/graph/sealed_settings``) — blind-index row keys, sealed values, an
  opaque store tag. A record is ``{function, args, workspaces}``.
- The password is the only secret: an ``autonomy.vault.audited`` row named
  ``k<blind index of the origin>`` (each reveal audited), provisioned by the
  operator through ``graph vault request`` (one masked prompt in Central).
- The store's sealed index is a SECURED credential: the browser capability
  requests the operator's approval once per agent session and holds the
  release for that session (``grants``); the agent never handles it.

The store is the operator's personal store (option A of the
destination-integrity question): org=None scope, unprefixed keys. A record
lists the ``<org>/<workspace>`` pairs allowed to use it.
"""

from __future__ import annotations

import secrets

from tools.dashboard.plugins.browser import grants

STORE_NAME = "browser.logins"


class GrantNeeded(Exception):
    """This session holds no release of the store's sealed index yet."""

    def __init__(self, address: str):
        super().__init__("the sign-in store needs the operator's approval for this session")
        self.address = address


def canonical_origin(origin: str) -> str | None:
    """``https://host:port`` for an https origin, else None."""
    from tools.browser_broker.lease_agent import exact_origin

    parsed = exact_origin(origin)
    if parsed is None or parsed[0] != "https":
        return None
    return f"https://{parsed[1]}:{parsed[2]}"


def store_address() -> str:
    """The store's opaque address: where its sealed index lives, and the tag
    on every one of its rows."""
    from tools.graph.sealed_settings import OpsBackend, hidden_address

    return hidden_address(OpsBackend(None).read_pepper(), STORE_NAME)


def ensure_sealed_index(address: str) -> bool:
    """Create the store's sealed index on first use (a public-key seal under
    the operator's personal-root policy; opening it needs the operator).
    Returns True when it was created."""
    from tools.dashboard.vault_routes import resolve_personal_root_class_id
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import (
        VAULT_CREDENTIAL_REVISION,
        VAULT_SECURED_SET_ID,
    )

    members = settings_ops.read_set(VAULT_SECURED_SET_ID, org=None, peers=[],
                                    key_equals=address).members
    if any(m.key == address for m in members):
        return False
    settings_ops.write_by_key(
        VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, address,
        {"value": secrets.token_bytes(32).hex()},
        org=None, state="raw",
        vault_policy_class_id=resolve_personal_root_class_id("personal-root"),
    )
    return True


def open_store(session: str):
    """The sign-in store, unlocked with this session's held release, or
    GrantNeeded naming the address the operator must approve."""
    from tools.graph.sealed_settings import OpsBackend, SealedSettings

    address = store_address()
    ensure_sealed_index(address)
    held = grants.held(session, address)
    if held is None:
        raise GrantNeeded(address)
    index = bytes.fromhex(held.strip())
    return SealedSettings(STORE_NAME, OpsBackend(None, sealed_index=index))


def password_name(store, origin: str) -> str:
    """The audited vault row holding the origin's password: ``k`` + the
    origin's blind index (a letter first, as vault names require)."""
    return "k" + store.blind_index(origin).split(".", 1)[-1]  # <tag>.<blind>; neither half has a dot


def secret_name(store, origin: str, secret: str) -> str:
    """The audited vault row for one of an origin's secrets: the password's
    row, or that name plus ``-username`` for a vaulted username."""
    name = password_name(store, origin)
    return name if secret == "password" else f"{name}-{secret}"


def referenced_secrets(record: dict) -> list:
    """The secrets a stored login types, password first."""
    args = record.get("args") if isinstance(record, dict) else None
    steps = (args or {}).get("steps") or [args or {}]
    found = {f.get("value", {}).get("secret") for step in steps if isinstance(step, dict)
             for f in step.get("fields") or [] if isinstance(f, dict) and isinstance(f.get("value"), dict)}
    return [s for s in ("password", "username") if s in found]


def read_password(name: str) -> str | None:
    """The password, released by the warm audited delegate (an audited
    reveal), or None when none is stored. Raises when the vault is cold."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

    row = settings_ops.read_set_key(VAULT_AUDITED_SET_ID, name, org=None, peers=[])
    if row is None:
        return None
    if row.get("vault_error") is not None:
        raise RuntimeError("the vault is cold")
    value = (row.get("payload") or {}).get("value")
    return value if isinstance(value, str) and value else None


def allowed(record: dict, org: str, workspace: str) -> bool:
    workspaces = record.get("workspaces") if isinstance(record, dict) else None
    return isinstance(workspaces, list) and f"{org}/{workspace}" in workspaces
