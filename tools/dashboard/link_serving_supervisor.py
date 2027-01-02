"""Managed lifecycle for the auto.network serving connector (§5.1).

The serving connector (``tools/dashboard/link_serving`` → the B2
``TunnelConnector``) is an UNATTENDED subprocess: it dials out to the relay
and serves grant-gated targets over E2E channels, with no human present. This
module owns its lifecycle so a publish's promise — "the link actually serves"
— holds without the operator babysitting a process.

The rule, from the operator's model: *if a valid serve-cert is provisioned AND
any artifact grant or bound Service publication is live, the connector should
be running.* So :meth:`ServingSupervisor.ensure`
is an idempotent reconciler — given an org, it brings the world to match that
rule (start if it should run and isn't; stop if it shouldn't and is) — driven
from three triggers:

* **dashboard startup** — ``ensure_all()`` over the orgs it manages, so a
  restart with a provisioned cert + live grants brings serving back up on its
  own;
* **after a publish** — the publish executor calls ``ensure(org)`` once it has
  cached a new grant, so the first publish that provisions a cert also starts
  serving;
* **a watchdog** — a daemon thread re-runs ``ensure_all()`` on an interval, so
  a connector that dies (crash, OOM) is restarted and an expired cert or a
  fully-revoked org is torn down, with no operator involvement.

The signing key never leaves its mode-0600 file (see the ``serve-cert``
schema): the supervisor reads both context-specific certs from the settings
row, VERIFIES the on-disk key matches their shared ``child_pub`` before
launching, and hands them to the connector separately. ``--cert-file`` is
registry admission; ``--channel-cert-file`` is the identity-neutral viewer
handshake.

The subprocess ``spawn`` is a seam so the reconciliation logic is testable
without real processes; the default spawns ``python -m
tools.dashboard.link_serving``.

Several workers of one dashboard installation may share one org store.  A
non-blocking file lock beside the control descriptor elects exactly one
connector owner per org; the other local workers use that owner's loopback
listener and never touch its descriptor or create a competing relay tunnel.
Mock dashboards do not start this supervisor at all; isolated containers do
not share this lock and must carry their own mock or node identity boundary.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import fcntl
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from tools.data_paths import resolve_store
from tools.dashboard import link_rows, link_serving
from tools.dashboard.link_approvals import _load_binding
from tools.dashboard.link_probe import registry_to_relay_ws
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_SERVE_CERT_REVISION,
    NETWORK_SERVE_CERT_SET_ID,
    SERVE_CERT_SCOPE,
)

from tools.network.relaykit.close_codes import CAPACITY_RETRY_S, CLOSE_RELAY_CAPACITY

logger = logging.getLogger(__name__)


_PERSONA_PUB_RE = re.compile(r"^[0-9a-f]{64}$")
CONNECTOR_STARTUP_TIMEOUT_S = 60.0

#: A serving scope is a STORE NAME: ``"personal"`` for the operator's own
#: store, an organization slug otherwise. The personal store used to be
#: spelled ``None`` here as well (the scopeless slot from before 2026-08-19,
#: when it lived in the org namespace); once the store inventory started
#: listing it by name, the supervisor enumerated BOTH spellings and ran two
#: connectors for one credential, which replaced each other at the relay
#: (4409) until nothing served (live 2026-09-15, home, org 02d833fd). There is
#: one name now, and a caller that still passes ``None`` is refused loudly so
#: the mistake is found at the call site rather than at the relay.
PERSONAL_SCOPE = "personal"


def _require_scope(org: object) -> str:
    if not isinstance(org, str) or not org:
        raise TypeError(
            f"serving scope must be a store name (the personal store is "
            f"{PERSONAL_SCOPE!r}), got {org!r}"
        )
    return org

#: How long a connector that HAS served may stay unreachable before the
#: supervisor replaces it. A connector owns its own reconnect loop, so a
#: brief gap is normal and restarting into it would fight that loop --
#: hence a bound far longer than startup rather than the same one. But a
#: child that served once and then wedged used to be trusted forever:
#: the startup deadline only ever applied to one that had NEVER served,
#: so the single failure that leaves a process alive and permanently
#: unable to serve was the single failure nothing reaped.
CONNECTOR_RECONNECT_TIMEOUT_S = 600.0

#: How long a STALE incumbent adopted mid-stream (a lame duck) may keep
#: serving while its streams drain before it is replaced regardless. Bounds
#: how long superseded code can serve: new streams landing on the duck can
#: keep active_streams above zero indefinitely, so the deadline — not the
#: stream count — is the staleness guarantee.
LAME_DUCK_DRAIN_DEADLINE_S = 600.0

#: A lame duck is honored only while its connector reports stream activity
#: this recent. active_streams alone kept a stale-code connector alive for
#: 5+ minutes with NO stream (a generator abandoned mid-yield never ran its
#: finally, live 2026-09-06); activity age is the liveness proof, the count
#: is not.
LAME_DUCK_ACTIVITY_WINDOW_S = 60.0

#: Control-socket probe timeout. Generous on purpose: the probe is a health
#: signal, and a slow answer from a busy connector must not become a kill.
CTL_PROBE_TIMEOUT_S = 3.0


def _status_is_streaming(status: dict | None) -> bool:
    """True iff a connector-status reply proves a stream is genuinely in
    flight: a positive active_streams AND recent frame activity."""
    if not status:
        return False
    streams = status.get("active_streams")
    if not (isinstance(streams, int) and streams > 0):
        return False
    age = status.get("stream_activity_age_s")
    return (
        isinstance(age, (int, float)) and not isinstance(age, bool)
        and 0 <= age <= LAME_DUCK_ACTIVITY_WINDOW_S
    )

_log = logging.getLogger(__name__)

#: ``prctl`` option number (``linux/prctl.h``): send a signal when the parent
#: DIES, however it dies. This is the lifeline ``stop_all()`` cannot be — that
#: only runs on a graceful shutdown, and a crash/SIGKILL/reload-without-cleanup
#: is exactly the case that orphaned five generations of connectors onto
#: systemd. Set in the child at spawn so the kernel reaps it with its dashboard.
_PR_SET_PDEATHSIG = 1

#: The libc handle is opened ONCE at import, never inside the post-fork
#: ``preexec_fn``: ``dlopen`` after ``fork()`` in a threaded process can deadlock
#: on the loader's own locks. Only the two syscalls below run in the child.
try:
    _LIBC = ctypes.CDLL(
        ctypes.util.find_library("c") or "libc.so.6", use_errno=True
    )
except OSError:  # pragma: no cover - libc is always present on Linux
    _LIBC = None

#: The connector's module invocation, matched in ``/proc/<pid>/cmdline`` when
#: reaping strays. A leaked connector is ``python -m tools.dashboard.link_serving
#: --org <uuid> ...`` reparented to systemd — the supervisor cannot see it in
#: ``self._procs`` (it is not its child), so it finds it by this signature.
_CONNECTOR_MODULE = "tools.dashboard.link_serving"


# ── provisioning state (also the enrich precondition) ─────────


def _binding_org_uuid(org: str | None) -> str | None:
    """The registry org_uuid of *org*'s binding, or None when unbound."""
    try:
        binding, err = _load_binding(org)
    except Exception:
        return None
    if err or not isinstance(binding, dict):
        return None
    value = binding.get("org_uuid")
    return value if isinstance(value, str) and value else None


def machine_serve_cert_row(org_uuid: str) -> dict | None:
    """THIS machine's serving credential for *org_uuid*, from the machine-homed
    set ``autonomy.machine.serve-cert`` (graph://67d0aa5f-885 D5), or None.

    There is no ownership question any more: the machine store holds only
    this machine's rows and never replicates, so a peer's credential cannot
    appear here. The organization-homed ``autonomy.network.serve-cert`` set
    is deprecated and not read.
    """
    from tools.graph.schemas.machine_serve_cert import MACHINE_SERVE_CERT_SET_ID

    try:
        members = settings_ops.read_set(MACHINE_SERVE_CERT_SET_ID, org="machine")
    except Exception:
        return None
    for member in members:
        if member.key == org_uuid and isinstance(member.payload, dict):
            return member.payload
    return None


def serving_work_base(org_uuid: str, child_pub: str) -> str:
    """The base path, in the connector working directory, from which this
    connector's NON-SECRET files are named: ``<base>.cert``, ``.viewer.cert``,
    ``.log``, ``.ctl`` and ``.ctl.lock``. The private key is never here: it is
    a machine-vault row, released into ramfs at launch
    (:func:`_release_serving_key`)."""
    return str(resolve_store("serving_keys") / f"serve-{org_uuid}-{child_pub}")


def serving_key_present(vault_key: str) -> bool:
    """Whether the machine vault holds a row under *vault_key*. Row presence
    is visible while the vault is cold; whether it can be OPENED is not, and
    is asked only at launch."""
    from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID

    try:
        members = settings_ops.read_set(MACHINE_VAULT_AUDITED_SET_ID, org="machine")
    except Exception:
        return False
    return any(member.key == vault_key for member in members)


class ServingKeyLocked(RuntimeError):
    """The machine vault holds the serving key and can't open it now."""


def serving_key_hex(state: dict) -> str:
    """Open the serving key named by an ``ok`` serve-cert *state* from the
    machine vault and return its private hex. Raises ``RuntimeError`` naming
    the vault's own refusal when the row cannot be opened in this process,
    or when it is absent."""
    from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID

    vault_key = state.get("vault_key")
    members = settings_ops.read_set(
        MACHINE_VAULT_AUDITED_SET_ID, org="machine", key_equals=vault_key,
    )
    for member in members:
        if member.key != vault_key:
            continue
        if member.vault_error is not None or member.payload is None:
            message = member.vault_error.message if member.vault_error else "no payload"
            raise ServingKeyLocked(f"serving key {vault_key} cannot be opened: {message}")
        value = member.payload.get("value")
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(f"serving key {vault_key} is empty")
        return value.strip()
    raise RuntimeError(f"serving key {vault_key} is not in the machine vault")


def _serving_key_ramfs_dir():
    from pathlib import Path
    from tools.network.fleet_relay_sync import _keycache_dir

    return Path(_keycache_dir()) / "serving"


def serving_key_release_path(org_uuid: str, child_pub: str):
    """Where :func:`_release_serving_key` materializes one connector's key for
    its launch: ``<keycache>/serving/serve-<org_uuid>-<child_pub>.key`` --
    mode 0600, in the ramfs mount, gone at reboot."""
    return _serving_key_ramfs_dir() / f"serve-{org_uuid}-{child_pub}.key"


def _release_serving_key(state: dict) -> tuple[str | None, str | None]:
    """Materialize the serving key for an ``ok`` *state* into a mode-0600
    ramfs file the connector reads as ``--key-file`` (graph://67d0aa5f-885
    D4 as corrected): :func:`serving_key_release_path`. Returns
    ``(path, None)`` or ``(None, reason)``; a cold vault is a reason, not an
    exception, so the supervisor reports it and retries next tick.

    One serving key per organization: a release left behind by a rotated-out
    child is dead material (the connector reads its key once, at launch), so
    the organization's other release files are removed once the new one is
    in place.

    While the vault is locked, the release an earlier launch left in ramfs is
    used: a dashboard that starts again after a crash keeps its address. The
    vault counts whenever it opens, and the caller launches only with the key
    its certificate names."""
    try:
        key_hex = serving_key_hex(state)
    except ServingKeyLocked as exc:
        held = serving_key_release_path(state["org_uuid"], state["child_pub"])
        try:
            whole = _PERSONA_PUB_RE.fullmatch(held.read_text().strip()) is not None
        except OSError:
            whole = False
        return (str(held), None) if whole else (None, str(exc))
    except Exception as exc:
        return None, str(exc)
    directory = _serving_key_ramfs_dir()
    path = serving_key_release_path(state["org_uuid"], state["child_pub"])
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".key.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(key_hex)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        os.replace(tmp, path)
    except Exception as exc:
        return None, f"serving key could not be released into ramfs: {exc}"
    for stale in directory.glob(f"serve-{state['org_uuid']}-*.key"):
        if stale != path:
            with contextlib.suppress(OSError):
                stale.unlink()
    return str(path), None


def serve_cert_state(org: str | None, *, now: float | None = None) -> dict:
    """The org's serve-cert provisioning state → ``{status, ...}``.

    Owning-scope read (P2): a peer's serve-cert must never make this org look
    provisioned. ``status`` is one of:

    * ``ok`` — a non-expired cert whose serving key is in the machine vault
      (the browser need NOT mint; the connector CAN run once the vault is
      warm enough to release the key);
    * ``missing`` — no serve-cert row at all;
    * ``expired`` — a row whose delegate has passed ``not_after``;
    * ``key-unvaulted`` — a row whose serving key is not in the machine vault
      (autonomy.machine.vault.audited, row ``vault_key``);
    * ``legacy-root-signed`` — a collaborative org still holding a root-signed
      revision-2 cert, which the relay cannot accept from a v3 hello. Repair
      is a sign-in; see the branch below.

This is the cheap pre-unlock check: every organization-root sign-on mints a
fresh serving credential iff the status is anything but ``ok``.
    """
    now = time.time() if now is None else now
    org_uuid = _binding_org_uuid(org)
    if org_uuid is None:
        return {"status": "missing"}
    row = machine_serve_cert_row(org_uuid)
    if row is None:
        return {"status": "missing"}
    not_after = row.get("not_after")
    if not isinstance(not_after, int) or now >= not_after:
        return {"status": "expired", "row": row}

    if isinstance(row.get("persona_pub"), str):
        # Revision 3: persona-signed, no viewer certificate by design.
        try:
            from tools.network.idkit import DelegationCert
            cert = DelegationCert.from_json(row.get("cert"))
        except Exception as exc:
            return {"status": "identity-invalid", "row": row,
                    "error": f"serve cert does not parse: {exc}"}
        if (
            tuple(cert.scope) != (SERVE_CERT_SCOPE,)
            or cert.parent_cert is not None
            or cert.subject.kind != "persona"
            or cert.subject.id != row.get("persona_pub")
        ):
            return {"status": "identity-invalid", "row": row,
                    "error": ("serve cert must be a direct persona-signed "
                              "tunnel:serve delegate; reprovision serving")}
        return _ok_state(row, org_uuid, not_after, viewer_cert=None)

    # REVISION 2 — root-signed. For a COLLABORATIVE org this is now obsolete,
    # and reporting it "ok" is what kept it alive: the relay anchors a v3 hello
    # at the cert's subject PERSONA and a v2 hello at the org root, so a
    # root-signed org cert can only ever be served by a v2 hello. Rather than
    # branch the connector on which cert it happens to hold — a compatibility
    # shim that would keep the legacy mint alive indefinitely — the cert itself
    # is declared out of date. Consequences, all of them wanted:
    #
    #   * the Certificate flag lights and names the org;
    #   * serve_cert_ok is False, so the supervisor stops launching a connector
    #     that can only be refused (on home 2026-09-10 that was three
    #     connectors dialling, being rejected, and being replaced every 60s);
    #   * the next sign-on re-mints it PERSONA-signed through the repair path
    #     that already exists (_serveCredentialRepairState -> the persona mint,
    #     which needs no org root), and the connector serves for the first time.
    #
    # The PERSONAL scope is deliberately excluded: the personal org has no
    # adopted membership checkpoint at the registry, so it cannot present a v3
    # hello at all, and its root-signed cert is correct until auto-tmers seeds
    # that checkpoint. Excluding it is not a shim — it is the one scope for
    # which revision 2 is still the right answer.
    if org is not None and org != "personal":
        return {
            "status": "legacy-root-signed",
            "row": row,
            "error": (
                "this organization's serving certificate is root-signed "
                "(the retired mint) and the relay cannot accept it; sign in "
                "again to issue the persona-signed one"
            ),
        }

    if not isinstance(row.get("viewer_cert"), str):
        return {
            "status": "identity-invalid",
            "row": row,
            "error": (
                "serving credential lacks the required identity-neutral "
                "viewer certificate; reprovision serving"
            ),
        }
    try:
        from tools.network.idkit import DelegationCert

        cert = DelegationCert.from_json(row.get("cert"))
        viewer_cert = DelegationCert.from_json(row.get("viewer_cert"))
    except Exception as exc:
        return {
            "status": "identity-invalid",
            "row": row,
            "error": f"serve cert does not parse: {exc}",
        }
    if (
        tuple(cert.scope) != (SERVE_CERT_SCOPE,)
        or cert.parent_cert is not None
        or cert.subject.kind != "persona"
        or _PERSONA_PUB_RE.fullmatch(cert.subject.id) is None
    ):
        return {
            "status": "identity-invalid",
            "row": row,
            "error": (
                "serve cert must be a direct root-issued, persona-scoped "
                "tunnel:serve delegate; reprovision serving"
            ),
        }
    if (
        tuple(viewer_cert.scope) != (SERVE_CERT_SCOPE,)
        or viewer_cert.parent_cert is not None
        or viewer_cert.subject.kind != "operator"
        or viewer_cert.subject.id != viewer_cert.child_pub
        or viewer_cert.child_pub != cert.child_pub
        or viewer_cert.org != cert.org
        or viewer_cert.not_before != cert.not_before
        or viewer_cert.not_after != cert.not_after
    ):
        return {
            "status": "identity-invalid",
            "row": row,
            "error": (
                "viewer cert must be a direct root-issued, identity-neutral "
                "certificate over the same serving child, org, and lifetime; "
                "reprovision serving"
            ),
        }
    state = _ok_state(row, org_uuid, not_after, viewer_cert=row.get("viewer_cert"))
    if state["status"] == "ok" and (org is None or org == PERSONAL_SCOPE):
        # auto-8sdrr: personal Services are reserved under the personal
        # scope's persona (the root) and the registry binds their labels to
        # the tunnel's subject. A delegate naming anything else keeps fleet
        # sync alive (so it stays "ok" and the connector keeps running) but
        # cannot register a personal host; the next sign-on re-mints it.
        persona = personal_persona_pub()
        if persona and cert.subject.id != persona:
            state["remint_required"] = True
            state["remint_reason"] = (
                "the personal serving delegate does not name the personal "
                "root; personal Services need it to")
    return state


def personal_persona_pub() -> str | None:
    """The persona the personal scope publishes under: the personal ROOT pub
    (decision 2026-09-27, auto-4urxx/auto-8sdrr: deterministic across every
    machine of one identity, no ledger, no ceremony), or None before an
    identity exists. Never raises."""
    try:
        from tools.network import fleet_tunnel_server

        root_pub = fleet_tunnel_server._personal_root_pub()
        return root_pub if isinstance(root_pub, str) and root_pub else None
    except Exception:
        _log.debug("personal root unavailable", exc_info=True)
        return None


def _ok_state(row: dict, org_uuid: str, not_after: int, *, viewer_cert) -> dict:
    """The ``ok`` (or ``key-unvaulted``) state for a validated row."""
    vault_key = row.get("vault_key")
    child_pub = row.get("child_pub")
    if not isinstance(vault_key, str) or not isinstance(child_pub, str):
        return {"status": "identity-invalid", "row": row,
                "error": "serve cert row names no vault_key or child_pub"}
    if not serving_key_present(vault_key):
        return {"status": "key-unvaulted", "row": row}
    return {
        "status": "ok",
        "row": row,
        "cert": row.get("cert"),
        "viewer_cert": viewer_cert,
        "child_pub": child_pub,
        "org_uuid": org_uuid,
        "vault_key": vault_key,
        "work_base": serving_work_base(org_uuid, child_pub),
        "not_after": not_after,
    }


def serve_cert_ok(org: str | None, *, now: float | None = None) -> bool:
    """True iff a usable serve-cert is provisioned — the enrich precondition."""
    return serve_cert_state(org, now=now)["status"] == "ok"


#: Renew BEFORE it dies, not after: the one rule, shared with a host that
#: renews its own (tools/network/org_serving_certs, auto-yhsbs.3).
from tools.network.org_serving_certs import (  # noqa: E402
    SERVE_CERT_RENEW_BELOW_DAYS,
    renewal_due,
)


def serve_cert_requirement(org: str | None, *, now: float | None = None) -> dict:
    """THE definition of "should this unlock mint a serving credential?" →
    ``{required, status, days_remaining}``.

    There is exactly one of these on purpose. Both callers — the pre-unlock
    status route and the unlock plan the ceremony gates its serve-cert step on
    — resolve it here, because a second, simpler copy of this rule (e.g.
    ``status != "ok"``) silently drops the two cases that are not about
    expiry: a row with no ``dns01_cert`` (a pre-narrowing credential the
    ceremony must upgrade) and a still-valid credential inside the renewal
    window. A gate built on that copy would skip a renewal that is genuinely
    due and let the credential die.

    ``status`` is reported untouched: the connector and the supervisor gate
    serving on it being ``ok``, and reporting a still-valid certificate as
    anything else would stop serving — a worse outage than the one renewal
    prevents.
    """
    now = time.time() if now is None else now
    state = serve_cert_state(org, now=now)
    status = state.get("status", "missing")
    required = status != "ok"
    row = state.get("row") or {}
    if not isinstance(row.get("dns01_cert"), str):
        # Existing tunnel credentials remain usable while the ordinary unlock
        # ceremony upgrades them. Do not take the live connector down merely
        # because its new, narrower DNS authority has not been minted yet.
        required = True
    days_remaining = None
    not_after = row.get("not_after")
    if isinstance(not_after, int):
        days_remaining = (not_after - int(now)) / 86400.0
        if renewal_due(not_after, now=now):
            required = True
    if state.get("remint_required"):
        # auto-8sdrr: a personal delegate that names the root serves fleet
        # sync but cannot register a personal Service's host; the next
        # sign-on re-mints it for the personal persona.
        required = True
    return {
        "required": required,
        "status": status,
        **({"remint_required": True, "remint_reason": state.get("remint_reason")}
           if state.get("remint_required") else {}),
        # Reported whether or not a renewal is due, so the caller can say how
        # long a credential has left instead of only that it is fine for now.
        "days_remaining": (
            None if days_remaining is None else round(days_remaining, 1)
        ),
    }


def _has_live_grant(org: str, now: float) -> bool:
    """Any non-expired grant in the org's own cache — the 'links are live'
    half of the run condition (reuses the I9 validity check)."""
    try:
        members = link_rows.grants(org)
    except Exception:
        return False
    for m in members:
        if link_serving._grant_valid(m.payload, m.key, now) is not None:
            return True
    return False


def _has_live_service_publication(org: str) -> bool:
    """True when *org* has an active/paused Service with a bound target.

    Services deliberately have no visitor-grant layer: application HTTP auth
    remains the application's responsibility.  Consequently their connector
    lifecycle cannot be inferred from ``network.link-grant``.  The durable
    reservation plus target Settings are the existing publication authority.

    The personal scope counts like any organization (auto-4urxx): the
    operator's own Services, the dashboard's relay route first among them,
    are served under the personal persona label, so a personal publication
    must keep the personal connector serving even on a fleet of one machine.
    """
    try:
        from tools.dashboard import service_publication

        target_ids = {
            row.get("reservation_id")
            for row in service_publication.list_service_targets(org)
            if isinstance(row, dict)
        }
        return any(
            isinstance(row, dict)
            and row.get("state") in {"active", "paused"}
            and row.get("reservation_id") in target_ids
            for row in service_publication.list_reservations(org)
        )
    except Exception:
        # Settings read failures remain fail-closed: do not keep a public
        # connector alive based on state we could not establish. Said out
        # loud: a read that fails here keeps a published scope's connector
        # down with no other trace (Windows run 5).
        _log.warning("live service publication read failed for org=%s", org, exc_info=True)
        return False


def _is_member_scope(org: str) -> bool:
    """True when this machine holds a persona in collaborative org *org*
    (its ledger has a genesis and ``autonomy.network.persona`` names this
    node's persona for it). Never raises."""
    if org == PERSONAL_SCOPE:
        return False
    try:
        from tools.graph import org_ops
        from tools.network.ledger import LedgerStore, org_ledger_db_path

        path = org_ledger_db_path(org)
        if not path.exists():
            return False
        with LedgerStore(path) as store:
            genesis_id = store.ledger.genesis_id
        return bool(genesis_id) and bool(org_ops.persona_pub_for_org(genesis_id))
    except Exception:
        return False


def _is_personal_fleet_scope(org: str) -> bool:
    """True when *org* is the personal fleet's own serving scope.

    The personal fleet serves under the personal store (``"personal"``) and,
    once the personal root is registered as its own org, the deterministic
    ``personal_org_uuid`` (both stable, both never change). A collaborative
    org — a real slug/uuid — is never matched, so its serving still requires
    a genuine published grant.
    """
    if org == PERSONAL_SCOPE:
        return True
    try:
        from tools.network import fleet_runtime, fleet_tunnel_server

        root_pub = fleet_tunnel_server._personal_root_pub()
        return bool(root_pub) and org == fleet_runtime.personal_org_uuid(root_pub)
    except Exception:
        return False


# ── key/cert materialization for the subprocess ───────────────


def _verify_key_matches(cert_wire: str, viewer_cert_wire: str,
                        key_path: str) -> tuple[bool, str]:
    """The on-disk key must be the one the cert delegates to, or we do not
    launch — the schema validator could not see the file, so the check lives
    here, at the layer that holds the key."""
    from tools.network.idkit import DelegationCert, KeyPair
    try:
        with open(key_path) as fh:
            key = KeyPair.from_private_hex(fh.read().strip())
    except Exception as e:
        return False, f"serve key file unreadable ({key_path}): {e}"
    try:
        cert = DelegationCert.from_json(cert_wire)
        viewer_cert = (None if viewer_cert_wire is None
                       else DelegationCert.from_json(viewer_cert_wire))
    except Exception as e:
        return False, f"serve cert does not parse: {e}"
    if tuple(cert.scope) != (SERVE_CERT_SCOPE,):
        return False, f"serve cert scope is not exactly {SERVE_CERT_SCOPE}"
    if cert.parent_cert is not None:
        return False, "serve cert is not issued directly by the org root"
    if (
        cert.subject.kind != "persona"
        or _PERSONA_PUB_RE.fullmatch(cert.subject.id) is None
    ):
        return False, "serve cert does not carry a canonical persona subject"
    if key.public_hex != cert.child_pub:
        return False, "serve key does not match the cert's child_pub"
    if viewer_cert is None:
        return True, "ok"   # revision 3: no viewer certificate by design
    if (
        viewer_cert.child_pub != cert.child_pub
        or tuple(viewer_cert.scope) != (SERVE_CERT_SCOPE,)
        or viewer_cert.parent_cert is not None
        or viewer_cert.org != cert.org
        or viewer_cert.not_before != cert.not_before
        or viewer_cert.not_after != cert.not_after
        or viewer_cert.subject.kind != "operator"
        or viewer_cert.subject.id != viewer_cert.child_pub
    ):
        return False, (
            "viewer cert is not the identity-neutral direct-root certificate "
            "for the same serving key, org, and lifetime"
        )
    return True, "ok"


def _cert_path_for(work_base: str) -> str:
    return os.path.splitext(work_base)[0] + ".cert"


def _viewer_cert_path_for(work_base: str) -> str:
    return os.path.splitext(work_base)[0] + ".viewer.cert"


def _log_path_for(work_base: str) -> str:
    return os.path.splitext(work_base)[0] + ".log"


def _link_connector_log(org: str, log_path: str, logs_dir=None) -> None:
    """Point ``<dashboard log dir>/connector-<org>.log`` at the connector's
    own log, which stays in the connector's working directory (fleet_doctor
    reads it there). Its lines -- every ``fleet.session_control`` request
    served, with its timing -- come from the connector process, never
    through the dashboard's log channels, so without this link a search of
    the log directory found none of them."""
    from tools.dashboard import log_channels

    logs = Path(logs_dir) if logs_dir is not None else log_channels.log_dir()
    link = logs / f"connector-{org}.log"
    tmp = logs / f".connector-{org}.log.tmp"
    try:
        logs.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        tmp.symlink_to(os.path.relpath(os.path.abspath(log_path), logs))
        os.replace(tmp, link)
    except OSError:
        _log.debug("could not link %s to %s", link, log_path, exc_info=True)


def _control_path_for(work_base: str) -> str:
    """The loopback control-listener descriptor file the connector writes
    ({port, auth}) so the dashboard can drive D19 control ops on its
    tunnel. In the connector working directory, same convention as
    .cert/.log; the serving key itself is a machine-vault row released into
    ramfs at launch and never sits here (graph://67d0aa5f-885 D4)."""
    return os.path.splitext(work_base)[0] + ".ctl"


def _lock_path_for(work_base: str) -> str:
    """Cross-process ownership lock for one org's serving connector."""
    return _control_path_for(work_base) + ".lock"


class TunnelUnavailable(RuntimeError):
    """No live serving tunnel to carry a control op — names the remedy.

    ``kind`` classifies WHERE the op failed so a caller can safely retry only
    the pre-write cases (the connector/tunnel is still coming up and no control
    frame ever reached the registry): ``no-listener``, ``unreachable``, and
    ``no-tunnel`` are pre-write and retryable; ``no-delegate`` and ``closed``
    are not (``closed`` is ambiguous — the frame may have been sent)."""

    def __init__(self, message: str, *, kind: str | None = None):
        super().__init__(message)
        self.kind = kind


#: scope -> its connector's ``.ctl`` descriptor path. Deriving it runs
#: serve_cert_state() -- six SQLite opens, 22 executes, the Settings ledger:
#: 18-20 ms of CPU per control call on SJC-2 and 10 ms on Home (cProfile,
#: 2026-09-30), 95% of a control call, and once paid by every session-control
#: poll and reply. The path is resolved once and again only when it stops
#: working; the descriptor itself is read on every call, so a new port (or
#: local-stream socket) is seen at once.
_ctl_paths: dict[str, str] = {}


def _resolve_ctl_path(org: str) -> str:
    state = serve_cert_state(org)
    work_base = state.get("work_base")
    if not work_base:
        _ctl_paths.pop(org, None)
        raise TunnelUnavailable(
            "no serving delegate is provisioned for this org — provision "
            "serving, then retry", kind="no-delegate")
    path = _ctl_paths[org] = _control_path_for(work_base)
    return path


class _NotDelivered(TunnelUnavailable):
    """The op never reached a connector: no readable descriptor at the path,
    or nothing accepted the connection. Safe to resolve the path again and
    retry; a failure after the op was sent never is (it may have run)."""


def _control_exchange(ctl_path: str, op: str, args: dict, timeout: float) -> bytes:
    try:
        with open(ctl_path) as fh:
            descriptor = json.load(fh)
        port = int(descriptor["port"])
        auth = descriptor["auth"]
    except (OSError, ValueError, KeyError) as exc:
        raise _NotDelivered(
            "the serving connector is not running (no control listener) — "
            f"start serving and retry ({exc})", kind="no-listener") from exc

    request = json.dumps({"auth": auth, "op": op, "args": args}) + "\n"
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError as exc:
        raise _NotDelivered(
            f"could not reach the serving connector's control listener ({exc})",
            kind="unreachable") from exc
    try:
        with sock:
            sock.sendall(request.encode("utf-8"))
            sock.settimeout(timeout)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError as exc:
        raise TunnelUnavailable(
            f"could not reach the serving connector's control listener ({exc})",
            kind="unreachable") from exc
    return buf


def control(org: str, op: str, args: dict, *, timeout: float = 12.0) -> dict:
    """Drive one D19 control op on *org*'s serving tunnel (register §3/§4).

    Reads the connector's ``.ctl`` descriptor, opens the loopback control
    listener, and returns the connector's reply. Raises
    :class:`TunnelUnavailable` when no connector/tunnel is up — the caller
    (the publish executor) turns that into ``ensure(org)`` + a retry."""
    _require_scope(org)
    cached = _ctl_paths.get(org)
    if cached is None:
        buf = _control_exchange(_resolve_ctl_path(org), op, args, timeout)
    else:
        try:
            buf = _control_exchange(cached, op, args, timeout)
        except _NotDelivered:
            # The connector moved (a new serving key, a new working
            # directory) or is gone, and the op never reached it: resolve
            # the path once more and try there.
            buf = _control_exchange(_resolve_ctl_path(org), op, args, timeout)
    if b"\n" not in buf:
        raise TunnelUnavailable("serving connector closed the control connection",
                               kind="closed")
    reply = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    if reply.get("error_kind") == "no-tunnel":
        raise TunnelUnavailable(reply.get("error", "no live tunnel"), kind="no-tunnel")
    return reply


def _read_stream_endpoint(ctl_path: str) -> tuple[str, str]:
    try:
        with open(ctl_path) as fh:
            descriptor = json.load(fh)
        return str(descriptor["stream"]), str(descriptor["auth"])
    except (OSError, ValueError, KeyError) as exc:
        raise _NotDelivered(
            "the serving connector is not running (no local stream) — "
            f"start serving and retry ({exc})", kind="no-listener") from exc


def local_stream_endpoint(org: str) -> tuple[str, str]:
    """``(socket path, auth secret)`` of *org*'s connector local stream
    (relaykit.local_stream, graph://9642ab99-bae T8), from its ``.ctl``
    descriptor. Raises :class:`TunnelUnavailable` when no connector is
    running for it."""
    _require_scope(org)
    cached = _ctl_paths.get(org)
    if cached is not None:
        try:
            return _read_stream_endpoint(cached)
        except _NotDelivered:
            pass    # the connector moved or is gone: resolve the path again
    return _read_stream_endpoint(_resolve_ctl_path(org))


def _materialize_cert(work_base: str, cert_wire: str) -> str:
    """Write the (public) cert into the connector working directory for
    ``--cert-file``. Atomic replace so a concurrent launch never reads a
    half-written cert."""
    cert_path = _cert_path_for(work_base)
    # The connector working directory may not exist yet: nothing else writes
    # there since the serving key left the disk, and a restored volume carries
    # only the files the source node actually had.
    os.makedirs(os.path.dirname(cert_path), mode=0o700, exist_ok=True)
    tmp = cert_path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(cert_wire)
    os.replace(tmp, cert_path)
    return cert_path


def _connector_command(binding: dict, org: str, key_path: str,
                       cert_path: str,
                       viewer_cert_path: "str | None",
                       owns_inbound_listener: bool = False,
                       *, ctl_path: str) -> tuple[list, dict]:
    """The argv + env to launch the serving connector against *binding*.

    *key_path* is the serving key RELEASED from the machine vault into ramfs
    for this launch; *ctl_path* is the control descriptor in the connector
    working directory. *viewer_cert_path* is None for a persona-signed
    credential: viewers verify the per-link channel key, so no channel
    certificate file exists and the connector serves per-link links only."""
    argv = [
        sys.executable, "-m", "tools.dashboard.link_serving",
        "--relay", registry_to_relay_ws(binding["registry_url"]),
        "--org", binding["org_uuid"],
        "--key-file", key_path,
        "--cert-file", cert_path,
        "--control-file", ctl_path,
    ]
    if viewer_cert_path is not None:
        argv += ["--channel-cert-file", viewer_cert_path]
    argv += ["--graph-org", org]
    if owns_inbound_listener:
        argv += ["--inbound-listener"]
    # Inherit the environment so the subprocess reads the SAME GRAPH_DB (its
    # grant cache) and PYTHONPATH as the dashboard.
    return argv, dict(os.environ)


# ── the managed subprocess ────────────────────────────────────


def _probe_ctl_status(ctl_path: str, args: dict | None = None) -> dict | None:
    """One authenticated connector-status round-trip via the control
    descriptor. The full reply dict, or None on any failure — never raises.
    ``{"code_files": True}`` also asks for the loaded-code fingerprint."""
    try:
        with open(ctl_path) as fh:
            descriptor = json.load(fh)
        request = json.dumps({
            "auth": descriptor["auth"],
            "op": "connector-status",
            "args": args or {},
        }) + "\n"
        # A connector under heavy serve load pegs the GIL and answers slowly;
        # 0.5s misread a busy, healthy process as unreachable (2026-09-06).
        with socket.create_connection(
            ("127.0.0.1", int(descriptor["port"])), timeout=CTL_PROBE_TIMEOUT_S
        ) as sock:
            sock.sendall(request.encode("utf-8"))
            sock.settimeout(CTL_PROBE_TIMEOUT_S)
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        reply = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
        return reply if isinstance(reply, dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _code_changed(status: dict | None) -> list[str] | None:
    """What changed in the code a connector loaded, from a status reply that
    asked for ``code_files``: ``[]`` when nothing it loaded changed, the
    changed repository paths otherwise, ``None`` when unknown (no reply or no
    fingerprint — stale by definition). A commit that touches nothing a
    connector loaded no longer restarts it (auto-j6ssc)."""
    from tools.dashboard import connector_code

    if status is None:
        return None
    return connector_code.changed_files(status.get("code_files"))


def _probe_ctl_serving(ctl_path: str) -> bool:
    reply = _probe_ctl_status(ctl_path)
    return bool(reply) and reply.get("ok") is True \
        and reply.get("serving") is True


class _AdoptedProc:
    """A healthy connector inherited from a previous dashboard incarnation.

    Hot reloads replace the dashboard process but deliberately no longer kill
    the connector (see ``_default_spawn``); the successor supervisor adopts the
    survivor through its control descriptor instead of reaping it and severing
    every in-flight fleet-sync stream. Same duck-type as ``_Proc``; liveness by
    signal-0, teardown by the shared terminate helper."""

    def __init__(self, pid: int, ctl_path: str | None = None):
        self._pid = pid
        self._ctl_path = ctl_path

    def pid(self) -> int | None:
        return self._pid

    def alive(self) -> bool:
        try:
            os.kill(self._pid, 0)
            return True
        except OSError:
            return False

    def serving(self) -> bool:
        if not self.alive() or not self._ctl_path:
            return False
        return _probe_ctl_serving(self._ctl_path)

    def stop(self) -> None:
        with contextlib.suppress(Exception):
            _terminate_pid(self._pid)
        _retire_connector_credential(self._pid)
        if self._ctl_path:
            with contextlib.suppress(OSError):
                os.remove(self._ctl_path)


class _Proc:
    """A spawned connector process plus its authenticated serving readiness.

    The connector self-reconnects after it has served successfully.  A PID
    which never completes its first tunnel hello is different: without the
    local readiness probe it can remain alive forever while publishing is
    impossible.
    """

    def __init__(self, popen, ctl_path: str | None = None):
        self._p = popen
        self._ctl_path = ctl_path

    def pid(self) -> int | None:
        return getattr(self._p, "pid", None)

    def alive(self) -> bool:
        return self._p.poll() is None

    def exit_code(self) -> int | None:
        return self._p.poll()

    def serving(self) -> bool:
        """True only when the child reports a completed tunnel handshake."""
        if not self.alive() or not self._ctl_path:
            return False
        return _probe_ctl_serving(self._ctl_path)

    def stop(self) -> None:
        try:
            if self._p.poll() is None:
                self._p.terminate()
                try:
                    self._p.wait(timeout=5)
                except Exception:
                    self._p.kill()
        finally:
            _retire_connector_credential(self.pid())
            # The connector removes its own .ctl on a clean exit; on a kill
            # it cannot, so the supervisor sweeps it — a stale descriptor
            # would otherwise point control() at a dead listener.
            if self._ctl_path:
                with contextlib.suppress(OSError):
                    os.remove(self._ctl_path)


def _make_pdeathsig_preexec(expected_ppid: int):
    """Build the child's ``preexec_fn`` that ties its life to the dashboard.

    Runs in the forked child *before* exec, so ``PR_SET_PDEATHSIG`` survives
    into the connector image (the disposition is cleared on ``fork`` but
    preserved across ``execve``). Two things it must get right:

    * **The kernel watches the forking THREAD, not the process.** If a
      short-lived thread spawns the connector, its exit would fire the death
      signal prematurely. The supervisor only ever spawns from long-lived
      threads (the watchdog, or the asyncio default executor's persistent
      workers), which keeps that disposition tied to the dashboard's lifetime.
    * **The parent can die between ``fork`` and this call.** Then the death
      signal is armed against an already-dead thread and never arrives, leaving
      the very orphan this exists to prevent. Re-check ``getppid()`` against the
      pid we forked from and exit immediately if we were already reparented.
    """

    def _preexec() -> None:  # pragma: no cover - runs only in the forked child
        if _LIBC is not None:
            _LIBC.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
        if os.getppid() != expected_ppid:
            os._exit(0)

    return _preexec


def _retire_connector_credential(pid):
    from tools.dashboard.connector_key_resolution import retire
    with contextlib.suppress(Exception):
        retire(pid)


def _adopt_connector_credential(org_uuid, org, pid):
    from tools.dashboard.connector_key_resolution import adopt
    return adopt(org_uuid, org, pid)


def _default_spawn(argv: list, env: dict, *, log_path: str | None = None,
                   ctl_path: str | None = None):
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL
    child_env = dict(env)
    # A supervised connector's diagnostics must reach its file immediately;
    # otherwise a crash/reconnect loop looks like a frozen healthy process.
    child_env["PYTHONUNBUFFERED"] = "1"
    argv = list(argv)
    key_pipe = None
    popen = None
    if "--org" in argv and "--cert-file" in argv:
        key_pipe = os.pipe()
        argv.extend(["--link-key-fd", str(key_pipe[0])])
    try:
        popen = subprocess.Popen(
            argv, env=child_env, stdout=out, stderr=out,
            # DELIBERATELY DETACHED — the connector must SURVIVE dashboard
            # worker deaths. The previous PR_SET_PDEATHSIG tie meant every
            # hot reload (uvicorn --reload fires on every code merge) SIGTERMed
            # the serving connector MID-STREAM: a fleet member pulling a large
            # bootstrap lost its transfer on every merge and re-pulled from
            # scratch, forever (observed live 2026-09-05: repeated connector
            # instances, 3.7GB transferred for a 217MB database, sync never
            # completing during active development). Orphan protection moves to
            # where it already exists: the per-org ownership lock + adoption of
            # a healthy incumbent in _launch, with _reap_strays for the sick.
            start_new_session=True,
            pass_fds=(key_pipe[0],) if key_pipe else (),
        )
        if key_pipe:
            from tools.dashboard.connector_key_resolution import register
            from tools.network import build_version
            org_uuid = argv[argv.index("--org") + 1]
            org = argv[argv.index("--graph-org") + 1] if "--graph-org" in argv else None
            bootstrap = register(popen.pid, org_uuid, org, build_version.disk_head())
            os.write(key_pipe[1], json.dumps(bootstrap).encode() + b"\n")
    except Exception:
        if popen is not None:
            _Proc(popen, ctl_path=ctl_path).stop()
        raise
    finally:
        if key_pipe:
            os.close(key_pipe[0])
            os.close(key_pipe[1])
        if out is not subprocess.DEVNULL:
            out.close()  # the child retains its duplicated descriptor
    return _Proc(popen, ctl_path=ctl_path)


def _iter_connector_pids(org_uuid: str):
    """Yield pids of running serving connectors for *org_uuid* — ours or not.

    Scans ``/proc`` for ``python -m tools.dashboard.link_serving --org
    <org_uuid>``. This is how the supervisor finds the leaked generations it
    did not spawn (reparented to systemd, invisible in ``self._procs``); the
    caller filters out the pids it owns before terminating the rest.
    """
    proc_root = "/proc"
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"{proc_root}/{entry}/cmdline", "rb") as fh:
                parts = fh.read().split(b"\0")
        except OSError:
            continue  # the process exited mid-scan, or is not ours to read
        args = [p.decode("utf-8", "replace") for p in parts if p]
        if _CONNECTOR_MODULE not in args:
            continue
        try:
            org_at = args.index("--org")
            if args[org_at + 1] != org_uuid:
                continue
        except (ValueError, IndexError):
            continue
        try:
            yield int(entry)
        except ValueError:
            continue


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, just not signalable by us
    return True


def _terminate_pid(pid: int) -> None:
    """SIGTERM a stray connector, escalating to SIGKILL if it lingers.

    Bounded so a wedged orphan cannot stall reconciliation: a short poll after
    the term, then a kill. A stray that already exited is a no-op.
    """
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        _log.warning("cannot terminate stray serving connector pid=%s "
                     "(not permitted)", pid)
        return
    deadline = time.time() + 3.0
    while time.time() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.05)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


class ServingSupervisor:
    """Reconciles serving connectors to the "valid cert + live grants" rule.

    Thread-safe: ``ensure``/``ensure_all`` take a lock, so the watchdog thread
    and the post-publish call cannot race a double-spawn. *spawn* is the
    subprocess seam (``spawn(argv, env, log_path=...)`` → handle with
    ``alive()``/``serving()``/``stop()``); *now* is the injectable clock.
    """

    def __init__(self, *, spawn=None, now=None):
        self._spawn = spawn or _default_spawn
        self._now = now or time.time
        self._procs: dict = {}       # org -> handle
        self._credentials: dict = {} # org -> exact (both cert wires, key path) launched
        self._listener_owner_launched: dict = {}  # org -> launched owning the inbound listener
        #: org -> {count, since, last_exit_at, last_exit_code}: consecutive
        #: launches that exited before ever serving. A connector that cannot
        #: find its key exits at startup (link_serving.py, UNARMED) and the
        #: watchdog relaunches it every interval; without this tally the
        #: hundredth exit looked exactly like the first launch ("starting").
        #: Cleared the moment the scope is observed serving.
        #: Design: graph://1418ca10-588 D2.
        self._launch_exits: dict = {}
        self._managed: set = set()   # orgs seen via ensure(), re-checked by the watchdog
        self._started_at: dict = {}  # org -> launch time; fresh-tunnel grace
        self._last_outcome: dict = {}  # org -> (running, reason) of the last reconcile
        self._last_detail: dict = {}   # org -> which run gates were cold, when refused
        self._last_logged_detail: dict = {}
        self._grace_s: float = CONNECTOR_STARTUP_TIMEOUT_S
        self._last_served: dict = {}  # org -> last time observed serving
        # org -> when a STALE incumbent was adopted mid-stream to drain; the
        # watchdog replaces it at zero active streams or the drain deadline.
        self._lame_duck_since: dict = {}
        # org -> the code generation (disk head) the running connector booted
        # on. The watchdog re-checks it against the current disk head every
        # pass: a merge touching only tools/network never hot-reloads the
        # dashboard, so adoption-time currency alone left connectors on stale
        # code indefinitely (live 2026-09-06, twelve minutes on a fix).
        self._boot_commit: dict = {}
        self._locks: dict = {}       # org -> open file holding flock ownership
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # Set by detach_all: this dashboard has handed its connectors on, so a
        # reconcile still in flight (the watchdog, or a request) must neither
        # retake an ownership lock nor spawn one.
        self._detached = False
        self._watchdog: threading.Thread | None = None

    def ensure(self, org: str) -> dict:
        """Bring serving for *org* to match the rule. Idempotent; returns
        ``{running, reason}``."""
        _require_scope(org)
        with self._lock:
            self._managed.add(org)
            return self._reconcile(org)

    def ensure_all(self) -> None:
        with self._lock:
            for org in list(self._managed):
                try:
                    self._reconcile(org)
                    self._report_failure(org, None)
                except Exception as exc:
                    # One org's failure must not stall the others, but it
                    # must be seen: a silent failure here is a connector that
                    # never comes back.
                    self._report_failure(org, exc)

    def catch_up_checkpoints(self) -> None:
        """Publish, from this worker process (its vault warm), any managed
        organization's membership checkpoint that a change made elsewhere
        left behind: a host admitted over the join channel is admitted in the
        connector subprocess, where the vault is cold and the publish is
        skipped (auto-qltqc). Outside the supervisor lock: a publish is a
        registry round trip. membership_checkpoint.catch_up reads only the
        ledger heads in steady state."""
        from tools.dashboard import membership_checkpoint

        with self._lock:
            orgs = [org for org in self._managed if org and org not in ("personal", "machine")]
        for org in orgs:
            # The watchdog's own failure report: logged once per distinct
            # error, and its recovery once (_report_failure).
            report = f"{org} membership checkpoint"
            try:
                membership_checkpoint.catch_up(org)
            except Exception as exc:
                self._report_failure(report, exc)
                continue
            self._report_failure(report, None)

    def _report_failure(self, org: str, exc: BaseException | None) -> None:
        """Log a reconcile failure for *org* once per distinct error, and its
        recovery once, so the 20 s watchdog neither hides nor floods it."""
        failures = self.__dict__.setdefault("_failures", {})
        key = None if exc is None else f"{type(exc).__name__}: {exc}"
        if failures.get(org) == key:
            return
        failures[org] = key
        if exc is None:
            logger.warning("serving supervisor: %s reconciles again", org or "personal")
        else:
            logger.error("serving supervisor: reconcile failed for %s", org or "personal",
                         exc_info=exc)

    def start(self, org: str) -> dict:
        """Launch serving for an imminent first publish WITHOUT requiring a live
        grant — on a first publish the grant is created BY riding this tunnel,
        so it cannot pre-exist. The watchdog stays the only teardown: the
        fresh-tunnel grace keeps it from reaping a connector during the one
        interval it takes the publish to cache its grant. Idempotent."""
        _require_scope(org)
        with self._lock:
            self._managed.add(org)
            permitted, why = self._serving_permitted()
            if not permitted:
                return self._stop_for_fleet_assignment(
                    org, self._fleet_eligibility(), reason=why)
            proc = self._procs.get(org)
            if proc is not None and proc.alive():
                state = serve_cert_state(org, now=self._now())
                if (
                    state["status"] == "ok"
                    and self._credentials.get(org)
                    == (state["cert"], state["viewer_cert"], state["child_pub"])
                ):
                    current = self._live_process_state(org, proc)
                    if current is not None:
                        return current
                    why = "live-state judged it replaceable (see preceding line)"
                else:
                    why = (
                        f"serve-cert status={state['status']}"
                        if state["status"] != "ok"
                        else "credential rotated"
                    )
                # Every stop is a decision and every decision is logged: this
                # path stopped connectors silently (2026-09-06).
                _log.warning(
                    "stopping serving connector for org=%s in start(): %s",
                    org, why,
                )
                proc.stop()
                self._procs.pop(org, None)
                self._credentials.pop(org, None)
                self._last_served.pop(org, None)
                self._lame_duck_since.pop(org, None)
                self._boot_commit.pop(org, None)
            self._procs.pop(org, None)
            state = serve_cert_state(org, now=self._now())
            if state["status"] != "ok":
                return {"running": False, "reason": state["status"]}
            return self._launch(org, state)

    @staticmethod
    def _scope_should_run(org: str, state: dict, now: float,
                          fleet_has_members: bool) -> bool:
        """THE rule for whether a scope's connector runs: a usable serving
        credential, and a live grant, a live service publication, or the
        personal fleet having members (operator directive 2026-08-23)."""
        return state["status"] == "ok" and (
            _has_live_grant(org, now)
            or _has_live_service_publication(org)
            or (fleet_has_members and _is_personal_fleet_scope(org))
            # A member's machine serves every organization it belongs to:
            # org-scope sync rides that tunnel (relay pulls between
            # co-members, the org's live slot list), so membership keeps
            # it online the way the personal directive keeps a fleet's.
            or _is_member_scope(org)
        )

    def _inbound_listener_owner(self, now: float, fleet_has_members: bool,
                                launching: str | None = "<none>"):
        """Which scope's connector binds the machine-wide inbound direct
        listener: the personal connector when it runs, otherwise the first
        (lexically) organization connector that runs. One listener per
        machine, owned by a connector that exists, rather than by a scope
        that may never run here.

        "Runs" means: its process is alive, it is the scope being launched
        right now (*launching*), or the connector rule would start it. The
        first two keep ownership stable across the moments a running
        connector's own gate is transiently cold (a fresh tunnel whose grant
        has not landed yet), so ownership never flaps a live connector."""
        candidates: list = [PERSONAL_SCOPE]
        try:
            candidates += sorted(
                slug for slug in _discover_startup_orgs() if slug != PERSONAL_SCOPE
            )
        except Exception:
            pass
        for scope in candidates:
            proc = self._procs.get(scope)
            if scope == launching or (proc is not None and proc.alive()):
                return scope
            try:
                state = serve_cert_state(scope, now=now)
            except Exception:
                continue
            if self._scope_should_run(scope, state, now, fleet_has_members):
                return scope
        return None

    def _reconcile(self, org: str) -> dict:
        """Reconcile one scope and record the outcome: a change of reason is
        logged at WARNING, so a connector that stays down behind a live
        publication names its refusal once (Windows run 5, 2026-09-27: the
        personal connector did not start for eight minutes and the log
        carried nothing about it)."""
        result = self._reconcile_scope(org)
        reason = str(result.get("reason"))
        running = bool(result.get("running"))
        detail = self._last_detail.get(org)
        previous = self._last_outcome.get(org)
        self._last_outcome[org] = (running, reason)
        if previous != (running, reason) or self._last_logged_detail.get(org) != detail:
            self._last_logged_detail[org] = detail
            (_log.info if running else _log.warning)(
                "serving connector for org=%s: running=%s reason=%s%s",
                org, running, reason, f" ({detail})" if detail else "",
            )
        return result

    def last_outcome(self, org: str) -> dict | None:
        """The last reconcile outcome for *org* ({running, reason}), or None
        before its first reconcile."""
        outcome = self._last_outcome.get(org)
        if outcome is None:
            return None
        result = {"running": outcome[0], "reason": outcome[1]}
        detail = self._last_detail.get(org)
        if detail:
            result["detail"] = detail
        return result

    def _reconcile_scope(self, org: str) -> dict:
        now = self._now()
        # `eligibility` is still needed below for active_machine_count, and it
        # remains the singular-ownership election. Only the SERVING GATE moves
        # to the narrower predicate.
        eligibility = self._fleet_eligibility()
        permitted, why = self._serving_permitted()
        if not permitted:
            return self._stop_for_fleet_assignment(org, eligibility, reason=why)
        state = serve_cert_state(org, now=now)
        proc = self._procs.get(org)
        # The personal fleet's tunnel must stay online whenever the fleet has
        # members, independent of any transient invite grant: fleet sync rides
        # the STABLE personal_org_uuid + machine_id, and the invite link is only
        # the bootstrap (it expires and is torn down). Operator directive
        # 2026-08-23 — a personal fleet with members always serves. Collaborative
        # orgs are unaffected: _is_personal_fleet_scope excludes them, so they
        # still require a genuine live grant.
        fleet_has_members = (eligibility.active_machine_count or 0) >= 2
        should_run = self._scope_should_run(org, state, now, fleet_has_members)
        self._last_detail.pop(org, None)
        if not should_run and state["status"] == "ok":
            # Which gates were cold, for the outcome log: "no-live-grants"
            # alone sent a Windows operator after grants when the cold gate
            # was the publication read.
            self._last_detail[org] = (
                f"grant={_has_live_grant(org, now)} "
                f"publication={_has_live_service_publication(org)} "
                f"fleet_members={fleet_has_members} member={_is_member_scope(org)}"
            )

        if not should_run:
            # Fresh-tunnel grace: a connector just launched for a first publish
            # has no live grant YET — the grant is created by riding it. Skip
            # the "no live links" teardown for one watchdog interval so the
            # publish can cache that grant first. Pure in-memory launch-time
            # comparison; a bad/expired cert is torn down immediately regardless.
            if (proc is not None and proc.alive() and state["status"] == "ok"
                    and now - self._started_at.get(org, 0.0) < self._grace_s):
                return {"running": True, "reason": "fresh-grace"}
            if proc is not None:
                _log.warning(
                    "stopping serving connector for org=%s: should_run false "
                    "(cert=%s, live_grant/publication/fleet gates all cold)",
                    org, state["status"],
                )
                proc.stop()
                self._procs.pop(org, None)
                self._credentials.pop(org, None)
            # While we still hold the ownership lock, sweep any orphan for this
            # org: a connector left serving on a revoked/expired org keeps
            # displacing everyone else's relay slot exactly like the leaked
            # generations. Only when we own the lock — otherwise a live sibling
            # dashboard's connector is not ours to kill.
            if org in self._locks:
                self._reap_strays(org)
            self._started_at.pop(org, None)
            self._last_served.pop(org, None)
            self._lame_duck_since.pop(org, None)
            self._boot_commit.pop(org, None)
            self._release_lock(org)
            reason = state["status"] if state["status"] != "ok" else "no-live-grants"
            return {"running": False, "reason": reason}

        if proc is not None and proc.alive():
            wanted_owner = self._inbound_listener_owner(now, fleet_has_members) == org
            launched_owner = self._listener_owner_launched.get(org)
            # Only a connector THIS supervisor launched carries a recorded
            # ownership; an adopted incumbent keeps running as it is and
            # takes the current assignment at its natural replacement.
            if launched_owner is not None and launched_owner != wanted_owner:
                _log.warning(
                    "replacing serving connector for org=%s: inbound listener "
                    "ownership changed (%s -> %s)", org, launched_owner, wanted_owner,
                )
                proc.stop()
                self._procs.pop(org, None)
                self._credentials.pop(org, None)
                proc = None
        if proc is not None and proc.alive():
            if self._credentials.get(org) == (
                state["cert"], state["viewer_cert"], state["child_pub"]
            ):
                # CODE CURRENCY, every pass — not only at adoption. A merge
                # that touches only tools/network never hot-reloads the
                # dashboard, so without this a connector served stale code
                # until some unrelated merge happened to reload (live
                # 2026-09-06: twelve minutes on the prune fix). Same
                # treatment as a stale incumbent: drain if mid-stream,
                # otherwise replace now.
                booted = self._boot_commit.get(org)
                if booted is not None and org not in self._lame_duck_since:
                    from tools.network import build_version
                    disk = build_version.disk_head()
                    if disk is not None and disk != booted:
                        # The commit moved. Replace only if a file this
                        # connector loaded changed (auto-j6ssc): most commits
                        # touch nothing it runs, and each restart took the
                        # org's public serving down for tens of seconds.
                        status = _probe_ctl_status(
                            _control_path_for(state["work_base"]),
                            {"code_files": True})
                        changed = _code_changed(status)
                        if changed == []:
                            _log.info(
                                "serving connector for org=%s keeps running: "
                                "commit %s changed no code it loaded",
                                org, disk[:12],
                            )
                            self._boot_commit[org] = disk
                        else:
                            streams = (status or {}).get("active_streams")
                            what = (", ".join(changed[:5]) if changed
                                    else "no code fingerprint")
                            # A failed probe is UNKNOWN, not idle: drain it
                            # (bounded by the deadline) rather than kill a
                            # possibly-busy connector.
                            if status is None or _status_is_streaming(status):
                                self._lame_duck_since[org] = now
                                _log.warning(
                                    "serving connector for org=%s is on stale "
                                    "code (%s; boot=%s, disk=%s) but "
                                    "mid-stream (active_streams=%s) — "
                                    "draining as a lame duck before "
                                    "replacement",
                                    org, what, booted[:12], disk[:12], streams,
                                )
                                return {"running": True,
                                        "reason": "lame-duck-draining"}
                            _log.warning(
                                "replacing serving connector for org=%s: stale "
                                "code (%s; boot=%s, disk=%s), idle",
                                org, what, booted[:12], disk[:12],
                            )
                            proc.stop()
                            self._procs.pop(org, None)
                            self._credentials.pop(org, None)
                            self._last_served.pop(org, None)
                            self._boot_commit.pop(org, None)
                            return self._launch(org, state)
                ducked = self._lame_duck_since.get(org)
                if ducked is not None:
                    # A stale incumbent adopted mid-stream: replace it the
                    # moment its streams drain, or when the drain deadline
                    # bounds how long stale code may keep serving.
                    ctl_path = (getattr(proc, "_ctl_path", None)
                                or _control_path_for(state["work_base"]))
                    status = _probe_ctl_status(ctl_path)
                    streams = (status or {}).get("active_streams")
                    # Unknown (probe timed out under load) is NOT drained;
                    # only a reachable connector reporting no live stream
                    # is. The deadline still bounds the unreachable case.
                    drained = status is not None and not _status_is_streaming(status)
                    expired = now - ducked > LAME_DUCK_DRAIN_DEADLINE_S
                    if drained or expired:
                        _log.warning(
                            "replacing lame-duck connector for org=%s "
                            "(drained=%s, deadline_expired=%s, "
                            "active_streams=%s)",
                            org, drained, expired, streams,
                        )
                        proc.stop()
                        self._procs.pop(org, None)
                        self._credentials.pop(org, None)
                        self._last_served.pop(org, None)
                        self._lame_duck_since.pop(org, None)
                        self._boot_commit.pop(org, None)
                        return self._launch(org, state)
                    return {"running": True, "reason": "lame-duck-draining"}
                current = self._live_process_state(org, proc)
                if current is not None:
                    return current
                # The child stayed alive but never completed its first hello
                # before the startup deadline.  Replace this genuinely wedged
                # process; a connector observed serving once owns its normal
                # reconnect lifecycle and is not churned here.
                _log.warning(
                    "replacing wedged serving connector for org=%s "
                    "(alive but never served / unreachable past deadline)",
                    org,
                )
                proc.stop()
                self._procs.pop(org, None)
                self._credentials.pop(org, None)
                self._last_served.pop(org, None)
                self._lame_duck_since.pop(org, None)
                self._boot_commit.pop(org, None)
                return self._launch(org, state)
            # Provisioning replaced this org's credential. Keeping the old
            # process alive would leave it presenting the superseded cert
            # forever, because ensure() otherwise treats any live PID as
            # healthy. Stop and relaunch on the exact new credential.
            _log.warning(
                "restarting serving connector for org=%s: credential rotated",
                org,
            )
            proc.stop()
            self._procs.pop(org, None)
            self._credentials.pop(org, None)
            self._last_served.pop(org, None)
            self._lame_duck_since.pop(org, None)
            self._boot_commit.pop(org, None)
        # A dead handle: drop it and relaunch below. One that died before it
        # ever served is a LAUNCH exit, tallied so the state reads UNARMED
        # after the second one rather than "starting" forever.
        if proc is not None and self._last_served.get(org) is None:
            self._record_launch_exit(org, proc)
        self._procs.pop(org, None)
        self._credentials.pop(org, None)
        return self._launch(org, state)

    def _record_launch_exit(self, org: str, proc) -> None:
        now = self._now()
        code = None
        exit_code = getattr(proc, "exit_code", None)
        if callable(exit_code):
            with contextlib.suppress(Exception):
                code = exit_code()
        entry = self._launch_exits.get(org) or {"count": 0, "since": now}
        entry["count"] += 1
        entry["last_exit_at"] = now
        entry["last_exit_code"] = code
        self._launch_exits[org] = entry

    def launch_exit_state(self, org: str) -> dict | None:
        """``{count, since, last_exit_at, last_exit_code}`` of consecutive
        launches of *org*'s connector that exited before serving, or None."""
        entry = self._launch_exits.get(org)
        return dict(entry) if entry else None

    @staticmethod
    def _serving_permitted():
        """Whether THIS machine may run a connector at all.

        Narrower than :func:`_fleet_eligibility`, which reports the fleet's
        SINGULAR-OWNERSHIP election and is still what every non-tunnel consumer
        gates on. Designation alone no longer withholds serving; every safety
        reason still does.
        """
        from tools.network import fleet_tunnel_server

        return fleet_tunnel_server.tunnel_serving_permitted()

    @staticmethod
    def _fleet_eligibility():
        """Read the temporary personal Fleet assignment at reconciliation.

        Kept behind one lazy import so deleting the compatibility mechanism in
        ``auto-clune.7`` is a literal removal of this seam rather than a
        permanent dependency hidden across the supervisor.
        """
        from tools.network import fleet_tunnel_server

        return fleet_tunnel_server.state()

    def _stop_for_fleet_assignment(self, org, eligibility, reason=None) -> dict:
        """Stop local ownership when this machine may not serve.

        *reason* overrides ``eligibility.reason`` when the refusal came from the
        serving predicate rather than the election. They can differ, and the
        election's reason is the misleading one: ``state()`` returns
        ``tunnel-server-unassigned`` BEFORE it validates identity or roster
        membership, so a machine refused for NOT BEING ROSTERED would otherwise
        report a missing assignment and send an operator after the wrong thing.

        ONE effective reason serves the log and the return value. The log is the
        likelier path for an operator asking why a connector is not running, so
        it must not be the one carrying the misleading reason, and it names
        SERVING ELIGIBILITY rather than assignment alone — assignment is only
        one of the things that can refuse.
        """
        effective_reason = reason or eligibility.reason
        proc = self._procs.pop(org, None)
        if proc is not None:
            _log.warning(
                "stopping serving connector for org=%s: not eligible to serve "
                "(%s, selected=%s)", org, effective_reason,
                eligibility.selected_machine_id,
            )
            with contextlib.suppress(Exception):
                proc.stop()
        self._credentials.pop(org, None)
        self._started_at.pop(org, None)
        self._last_served.pop(org, None)
        self._lame_duck_since.pop(org, None)
        self._boot_commit.pop(org, None)
        self._release_lock(org)
        result = {"running": False, "reason": effective_reason}
        if eligibility.selected_machine_id is not None:
            result["selected_machine_id"] = eligibility.selected_machine_id
        return result

    def _live_process_state(self, org, proc) -> dict | None:
        """Classify an alive, correctly credentialed child.

        ``None`` means the caller must replace it, for either of the two ways
        a live PID can be useless: it never served and is past the startup
        deadline, or it served once and has now been unreachable past the
        reconnect deadline.

        Between those, a child that has served owns its own reconnect loop and
        is left alone -- restarting into a reconnect would fight it with a
        second competing retry loop. That deference is why the bound exists:
        unbounded, it made "alive and permanently unable to serve" the one
        state nothing recovered from.
        """
        # Tri-state, not a bool: UNREACHABLE (probe timed out — a busy
        # connector mid-build) is not "not serving". Only a reachable reply
        # that says serving=False counts against it; an unreachable one is
        # kept within the same bounds and logged when those run out.
        ctl_path = getattr(proc, "_ctl_path", None)
        if ctl_path:
            status = _probe_ctl_status(ctl_path)
            reachable = status is not None
            serving_now = bool(
                reachable and status.get("ok") is True
                and status.get("serving") is True
            )
        else:
            # Handles without a control path (test doubles) keep the
            # boolean contract; a real connector always has one.
            reachable = True
            serving_now = bool(proc.serving())
        if serving_now:
            self._last_served[org] = self._now()
            self._launch_exits.pop(org, None)
            return {"running": True, "reason": "already-running"}
        # A deliberate capacity pause can outlast the startup watchdog.
        # Honor only a current local status with a bounded next dial time.
        if ctl_path and reachable and status.get("ok") is True:
            tunnel = status.get("tunnel")
            if isinstance(tunnel, dict):
                last_disconnect = tunnel.get("last_disconnect")
                retry_at = tunnel.get("next_retry_at")
                if (
                    isinstance(last_disconnect, dict)
                    and last_disconnect.get("close_code") == CLOSE_RELAY_CAPACITY
                    and type(retry_at) in (int, float)
                    and -15 <= retry_at - self._now() <= CAPACITY_RETRY_S * 1.25
                ):
                    return {"running": True, "reason": "relay-at-capacity"}
        last_served = self._last_served.get(org)
        if last_served is not None:
            if self._now() - last_served < CONNECTOR_RECONNECT_TIMEOUT_S:
                return {"running": True,
                        "reason": "reconnecting" if reachable else "unreachable"}
            # Served once, then stopped (or stayed unreachable) past every
            # window its own reconnect loop should have needed: wedged.
            _log.warning(
                "serving connector for org=%s judged wedged: %s for %.0fs "
                "since it last served", org,
                "not serving" if reachable else "control probe unreachable",
                self._now() - last_served,
            )
            return None
        if self._now() - self._started_at.get(org, 0.0) < self._grace_s:
            return {"running": True, "reason": "starting"}
        _log.warning(
            "serving connector for org=%s never served within the %.0fs "
            "startup deadline (%s)", org, self._grace_s,
            "reachable, not serving" if reachable else "control probe unreachable",
        )
        return None

    def _adopt_incumbent(self, org: str, state: dict) -> dict | None:
        """Adopt a live, serving connector left by a previous dashboard
        incarnation instead of killing it. None -> no healthy incumbent.

        Trade accepted: the incumbent's cert cannot be interrogated, so we
        record the CURRENT tuple; a rotation that happened during the exact
        reload window is served stale until the next real rotation event.
        Rotations are rare (hours-stable) and reloads are constant (every code
        merge) — severing every in-flight fleet-sync stream on every merge was
        the far worse trade (observed live 2026-09-05)."""
        try:
            binding, binding_error = _load_binding(org)
            if binding_error or not binding:
                return None
            org_uuid = binding.get("org_uuid")
            if not org_uuid:
                return None
            ctl_path = _control_path_for(state["work_base"])
            status = _probe_ctl_status(ctl_path, {"code_files": True})
            if status is None and not os.path.exists(ctl_path):
                # No control descriptor at all: an unmanageable orphan (a
                # dead dashboard's leftover) — the reap path is right.
                return None
            if status is None:
                # UNREACHABLE is not DEAD. A busy connector pegs the GIL
                # and misses the probe; reaping it here (as this did) killed
                # the 1.5GB autonomy-scope serve nine times in one
                # night. Adopt it provisionally as a lame duck: the watchdog
                # keeps probing, and the drain deadline bounds a truly wedged
                # process.
                pid = None
                for candidate in _iter_connector_pids(org_uuid):
                    if candidate != os.getpid() and _pid_alive(candidate):
                        pid = candidate
                        break
                if pid is None or not _adopt_connector_credential(org_uuid, org, pid):
                    return None
                self._procs[org] = _AdoptedProc(pid, ctl_path=ctl_path)
                self._boot_commit[org] = None
                self._credentials[org] = (
                    state["cert"], state["viewer_cert"], state["child_pub"])
                self._started_at[org] = self._now()
                self._last_served[org] = self._now()
                self._lame_duck_since[org] = self._now()
                _log.warning(
                    "adopting UNREACHABLE incumbent connector pid=%s for "
                    "org=%s provisionally as a lame duck (control probe timed "
                    "out — likely busy, e.g. a bootstrap sweep); not reaping",
                    pid, org_uuid,
                )
                return {"running": True, "reason": "lame-duck-unreachable"}
            if status.get("ok") is not True or status.get("serving") is not True:
                return None
            # CODE CURRENCY GATE. A serving incumbent running a stale code
            # generation must be REPLACED, not adopted — observed live
            # 2026-09-06: a pre-fix connector kept crashing every fleet stream
            # while answering serving=True, and adoption immortalised it.
            # boot_commit is captured at the connector's main() entry (the
            # honest generation marker; process_commit can postdate stale
            # imports). Absent boot_commit = a pre-gate connector = stale by
            # definition; falling through to _reap_strays retires it.
            from tools.network import build_version

            disk = build_version.disk_head()
            boot = status.get("boot_commit")
            # Stale means code it LOADED changed, not merely a new commit
            # (auto-j6ssc). No fingerprint (a connector from before this
            # check) is stale by definition.
            stale = (disk is not None and boot != disk
                     and _code_changed(status) != [])
            active_streams = status.get("active_streams")
            if stale and not _status_is_streaming(status):
                _log.warning(
                    "not adopting incumbent connector for org=%s: stale code "
                    "generation (boot_commit=%s, disk=%s) — replacing",
                    org, (boot or "unknown")[:12], disk[:12],
                )
                return None
            pid = None
            for candidate in _iter_connector_pids(org_uuid):
                if candidate != os.getpid():
                    pid = candidate
                    break
            if pid is None or not _adopt_connector_credential(org_uuid, org, pid):
                return None
            self._procs[org] = _AdoptedProc(pid, ctl_path=ctl_path)
            # A current incumbent is stamped with the commit it was verified
            # against, so the per-pass check does not re-verify it.
            self._boot_commit[org] = boot if stale or disk is None else disk
            self._credentials[org] = (
                state["cert"], state["viewer_cert"], state["child_pub"])
            self._started_at[org] = self._now()
            self._last_served[org] = self._now()
            if stale:
                # DRAIN, don't sever: a stale incumbent that is mid-stream
                # keeps serving as a lame duck until its streams hit zero or
                # the drain deadline passes (watchdog enforces both in
                # _reconcile). A first-contact fleet pull needs minutes in
                # ONE connector generation; recycling on every /app commit
                # killed every transfer during active development (observed
                # live 2026-09-06: ~66s generations vs a 325MiB transfer).
                self._lame_duck_since[org] = self._now()
                _log.warning(
                    "adopting STALE incumbent connector pid=%s for org=%s as "
                    "a lame duck (boot_commit=%s, disk=%s, active_streams=%s)"
                    " — draining before replacement",
                    pid, org_uuid, (boot or "unknown")[:12], disk[:12],
                    active_streams,
                )
                return {"running": True, "reason": "lame-duck-draining"}
            _log.info(
                "adopted surviving serving connector pid=%s for org=%s "
                "(previous dashboard incarnation; streams preserved)",
                pid, org_uuid,
            )
            return {"running": True, "reason": "adopted"}
        except Exception:
            _log.warning("incumbent adoption failed for org=%s", org,
                         exc_info=True)
            return None

    def _launch(self, org: str, state: dict) -> dict:
        """Spawn the connector for *org* (``state`` must be an ``ok``
        serve-cert state) and record its launch time for the fresh-tunnel
        grace. Callers hold the lock.

        The serving key is a machine-vault row (graph://67d0aa5f-885 D4):
        it is released into a mode-0600 ramfs file for this launch and the
        connector reads it as ``--key-file``. A vault that cannot open it yet
        is a reason to wait, not a fault: the watchdog retries after the
        restore or the sign-on that warms it."""
        if self._detached:
            return {"running": False, "reason": "handed-to-next-dashboard"}
        key_path, release_error = _release_serving_key(state)
        if release_error is not None:
            return {"running": False, "reason": release_error}
        ok, detail = _verify_key_matches(
            state["cert"], state["viewer_cert"], key_path)
        if not ok:
            return {"running": False, "reason": detail}
        binding, binding_error = _load_binding(org)
        if binding_error:
            return {"running": False, "reason": binding_error}
        work_base = state["work_base"]
        # The connector working directory (certificate, log, control and
        # lock files) is made here: since the key left the disk
        # (graph://67d0aa5f-885 D4) nothing writes there before the launch,
        # and a fresh node has no such directory yet.
        os.makedirs(os.path.dirname(work_base), mode=0o700, exist_ok=True)
        if not self._acquire_lock(org, work_base):
            return {"running": True, "reason": "owned-by-other-dashboard"}
        adopted = self._adopt_incumbent(org, state)
        if adopted is not None:
            return adopted
        self._reap_strays(org)
        try:
            cert_path = _materialize_cert(work_base, state["cert"])
            viewer_cert_path = None
            if state.get("viewer_cert"):
                viewer_cert_path = _viewer_cert_path_for(work_base)
                viewer_tmp = viewer_cert_path + ".tmp"
                with open(viewer_tmp, "w") as fh:
                    fh.write(state["viewer_cert"])
                os.replace(viewer_tmp, viewer_cert_path)
            ctl_path = _control_path_for(work_base)
            with contextlib.suppress(OSError):
                os.remove(ctl_path)
            launch_now = self._now()
            launch_fleet_has_members = (
                (self._fleet_eligibility().active_machine_count or 0) >= 2
            )
            owns_listener = self._inbound_listener_owner(
                launch_now, launch_fleet_has_members, launching=org) == org
            argv, env = _connector_command(
                binding, org, key_path, cert_path, viewer_cert_path,
                owns_inbound_listener=owns_listener, ctl_path=ctl_path)
            self._listener_owner_launched[org] = owns_listener
            self._procs[org] = self._spawn(
                argv, env, log_path=_log_path_for(work_base),
                ctl_path=ctl_path,
            )
            _link_connector_log(org, _log_path_for(work_base))
            # A new connector (possibly a new serving key, so a new working
            # directory): control() resolves its descriptor afresh.
            _ctl_paths.pop(org, None)
        except Exception:
            self._release_lock(org)
            raise
        self._credentials[org] = (
            state["cert"], state["viewer_cert"], state["child_pub"])
        self._started_at[org] = self._now()
        self._last_served.pop(org, None)
        self._lame_duck_since.pop(org, None)
        self._boot_commit.pop(org, None)
        from tools.network import build_version
        self._boot_commit[org] = build_version.disk_head()
        return {"running": True, "reason": "launched"}

    def _owned_pids(self) -> set[int]:
        """The pids of connectors THIS supervisor spawned — the reap exclusion
        set. Includes our own pid so a same-node command line never matches."""
        owned = {os.getpid()}
        for handle in self._procs.values():
            pid = None
            with contextlib.suppress(Exception):
                pid = handle.pid()
            if isinstance(pid, int):
                owned.add(pid)
        return owned

    def _reap_strays(self, org: str) -> None:
        """Terminate serving connectors for *org* that this supervisor does not
        own — the leaked generations reparented to systemd when a previous
        dashboard died.

        ``PR_SET_PDEATHSIG`` (see :func:`_default_spawn`) covers future spawns
        but cannot touch a process that already leaked, nor the race where the
        parent died before the child armed the signal. This is that backstop:
        it also self-heals a node that inherited orphans from an earlier crash,
        with no operator involved. Callers hold the lock; best-effort — a scan
        or signal failure must never block reconciliation.
        """
        try:
            binding, binding_error = _load_binding(org)
            if binding_error or not binding:
                return
            org_uuid = binding.get("org_uuid")
            if not org_uuid:
                return
            owned = self._owned_pids()
            for pid in _iter_connector_pids(org_uuid):
                if pid in owned:
                    continue
                _log.warning(
                    "reaping stray serving connector pid=%s for org=%s "
                    "(not owned by this dashboard — a leaked generation)",
                    pid, org_uuid,
                )
                _terminate_pid(pid)
                _retire_connector_credential(pid)
        except Exception:
            _log.warning("stray-connector reap failed for org=%s",
                         org, exc_info=True)

    def _acquire_lock(self, org: str, work_base: str) -> bool:
        if org in self._locks:
            return True
        lock_path = _lock_path_for(work_base)
        lock = open(lock_path, "a+")
        os.chmod(lock_path, 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return False
        self._locks[org] = lock
        return True

    def _release_lock(self, org: str) -> None:
        lock = self._locks.pop(org, None)
        if lock is None:
            return
        with contextlib.suppress(OSError):
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()

    def start_watchdog(self, interval: float = 20.0) -> None:
        """Periodically re-reconcile every managed org — restart the dead,
        tear down the expired/revoked. No-op if already running."""
        # Startup is an observed process property, not a watchdog scheduling
        # property.  Keep a real deadline even when tests/operators choose a
        # shorter reconciliation interval.
        self._grace_s = max(CONNECTOR_STARTUP_TIMEOUT_S, interval)
        if self._watchdog is not None:
            return
        self._stop.clear()
        self._detached = False

        def loop():
            while not self._stop.wait(interval):
                self.ensure_all()
                self.catch_up_checkpoints()

        self._watchdog = threading.Thread(
            target=loop, name="serving-supervisor", daemon=True)
        self._watchdog.start()

    def stop_all(self) -> None:
        """Stop the watchdog and every managed connector (dashboard shutdown)."""
        self._stop.set()
        watchdog = self._watchdog
        with self._lock:
            for proc in self._procs.values():
                try:
                    proc.stop()
                except Exception:
                    pass
            self._procs.clear()
            self._credentials.clear()
            self._managed.clear()
            self._started_at.clear()
            self._last_served.clear()
            for org in list(self._locks):
                self._release_lock(org)
        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=2)
        self._watchdog = None

    def detach_all(self) -> None:
        """Stop the watchdog and hand every connector to the next dashboard.

        The dashboard's shutdown path. Connectors are spawned detached so they
        survive the worker (``_default_spawn``); terminating them here undid
        that on every graceful shutdown, and every landing is one: the old
        worker's watchdog replaced its stale connectors with current ones,
        then its shutdown killed those, and the successor started them all a
        second time (auto-2am2l, SJC-2 2026-09-29). Now the connectors keep
        running and their .ctl stays in place; releasing the ownership lock
        lets the successor's ``_launch`` adopt a current one or replace a stale
        one through ``_adopt_incumbent``. Credentials are not retired: the
        connector still holds them, and adoption re-registers its pid."""
        self._stop.set()
        watchdog = self._watchdog
        with self._lock:
            self._detached = True
            for org, proc in self._procs.items():
                pid = None
                with contextlib.suppress(Exception):
                    pid = proc.pid()
                _log.info(
                    "leaving serving connector pid=%s for org=%s running for "
                    "the next dashboard to adopt", pid, org,
                )
            self._procs.clear()
            self._credentials.clear()
            self._managed.clear()
            self._started_at.clear()
            self._last_served.clear()
            for org in list(self._locks):
                self._release_lock(org)
        if watchdog is not None and watchdog is not threading.current_thread():
            watchdog.join(timeout=2)
        self._watchdog = None

    def serving(self, scope: str = PERSONAL_SCOPE) -> bool:
        """Deterministic serving liveness for one scope (personal by default).

        True ONLY when the scope's connector answers its control socket and
        reports a completed tunnel handshake (``ok`` + ``serving``). Uses the
        authoritative ``control`` probe, never ``self._procs``: a connector
        reparented across a supervisor restart is invisible to ``_procs`` yet
        still answers its ``.ctl`` listener, and an orphan ``.ctl`` descriptor
        with no process behind it (the port refuses the connection) is
        correctly False. Every unavailable or negative state — no serving
        delegate, orphan descriptor, refused/timed-out/closed socket, no live
        tunnel, or a reply that is not ``ok`` + ``serving`` — returns False.

        NEVER raises. A liveness probe that can throw is exactly the defect
        this method exists to remove: both callers did
        ``bool(get_supervisor().serving())`` against a method that did not
        exist on this class, so the ``AttributeError`` was swallowed by their
        ``except`` and the tunnel indicator degraded to permanently silent —
        the flag tray to "unavailable"/dim and the fleet page to a
        fall-through green "Serving". A real connector-down state now reads as
        Down on both surfaces.
        """
        try:
            reply = control(scope, "connector-status", {}, timeout=1.0)
        except Exception:
            return False
        return reply.get("ok") is True and reply.get("serving") is True

    def running_orgs(self) -> list:
        with self._lock:
            return [org for org, p in self._procs.items() if p.alive()]

    def restart(self, org: str) -> dict:
        """Stop *org*'s connector (if any) and reconcile it back up.

        A running connector holds its Fleet serving credential ONLY in memory
        and it dies with the process; it also keeps running whatever code it
        imported at launch. Restarting is therefore how the tray's "sync" flag
        clears a stale-code process — a fresh subprocess re-imports the code on
        disk — and the precondition for re-arming it, since the credential must
        be re-installed AFTER the new process is up. Idempotent; returns
        ``{running, reason}`` from the relaunch."""
        _require_scope(org)
        with self._lock:
            proc = self._procs.pop(org, None)
            if proc is not None:
                proc.stop()
            self._credentials.pop(org, None)
            self._last_served.pop(org, None)
            self._lame_duck_since.pop(org, None)
            self._boot_commit.pop(org, None)
            self._started_at.pop(org, None)
            self._managed.add(org)
            return self._reconcile(org)


# ── process-wide singleton ────────────────────────────────────
#
# One supervisor per dashboard process: the startup hook, the post-publish
# ensure, and the watchdog all reconcile the SAME set of connectors.

_SINGLETON: ServingSupervisor | None = None
_SINGLETON_LOCK = threading.Lock()


def get_supervisor() -> ServingSupervisor:
    global _SINGLETON
    if _SINGLETON is None:
        with _SINGLETON_LOCK:
            if _SINGLETON is None:
                _SINGLETON = ServingSupervisor()
    return _SINGLETON


def provisioned_serving_scopes() -> list:
    """Every scope this machine is PROVISIONED to serve, as (scope, label).

    Provisioned means it holds a serve certificate row. A scope with no row was
    never set up to serve, which is a quiet fact and never a fault (auto-sdrsa)
    — reporting it as down raises an alarm on a machine behaving exactly as
    intended.

    Shared so the two surfaces that answer "is this dashboard reachable" cannot
    drift: the profile tray's Tunnel tile and the fleet page's machine card.
    They drifted once already — both asked ``serving()`` with no argument,
    which means personal, and on sjc-2 2026-09-09 three dead org connectors
    read as fully green on both for over an hour.
    """
    scopes = []
    try:
        discovered = _discover_startup_orgs()
    except Exception:
        return scopes
    for scope in discovered:
        try:
            if serve_cert_state(scope).get("status", "missing") == "missing":
                continue
        except Exception:
            continue
        scopes.append((scope, scope))
    return scopes


def scope_states(provisioned=None) -> list:
    """One record per provisioned scope, the facts a card or a doctor needs to
    name the failing rung (graph://1418ca10-588 section 4):

    ``state`` is ``serving`` (connector answers and reports a live tunnel),
    ``unarmed`` (its launches keep exiting before serving and its warm-cache
    key file is absent), or ``down`` (anything else). ``launch_exits`` is the
    supervisor's tally for the scope, ``cache_present`` whether the file the
    connector reads at launch exists. Never raises.
    """
    checked = list(provisioned if provisioned is not None
                   else provisioned_serving_scopes())
    if not checked:
        checked = [(PERSONAL_SCOPE, PERSONAL_SCOPE)]
    supervisor = get_supervisor()
    out = []
    for scope, label in checked:
        serving = bool(supervisor.serving(scope))
        exits = supervisor.launch_exit_state(scope)
        cache_present = None
        try:
            from tools.network.fleet_relay_sync import FleetRuntimeWarmCache

            binding, err = _load_binding(scope)
            if not err and binding and binding.get("org_uuid"):
                cache_present = FleetRuntimeWarmCache(binding["org_uuid"]).exists()
        except Exception:
            cache_present = None
        if serving:
            state = "serving"
        elif exits and exits.get("count", 0) >= 2 and cache_present is False:
            state = "unarmed"
        elif exits and exits.get("count", 0) >= 2:
            state = "launch-failing"
        else:
            state = "down"
        out.append({
            "scope": scope, "label": label, "serving": serving, "state": state,
            "launch_exits": exits, "cache_present": cache_present,
        })
    return out


def scopes_not_serving(provisioned=None) -> list:
    """The labels of every provisioned scope whose connector is not serving.

    ``serving()`` is contractually non-raising, so it is called OUTSIDE any
    blanket except: wrapping it is how a missing method once read as a green
    tile for weeks. Falls back to the personal scope alone when nothing is
    provisioned, so a machine with no cert rows still answers the question it
    was asked rather than silently reporting health.
    """
    checked = list(provisioned if provisioned is not None
                   else provisioned_serving_scopes())
    if not checked:
        checked = [(PERSONAL_SCOPE, PERSONAL_SCOPE)]
    supervisor = get_supervisor()
    return [label for scope, label in checked
            if not bool(supervisor.serving(scope))]


def _discover_startup_orgs() -> list[str]:
    """Return every local Settings scope that may own serving state.

    A test-pinned ``GRAPH_DB`` is one physical database, so only its resolved
    scope is meaningful. A real dashboard owns multiple per-org databases and
    must reconcile all of them after a reload; limiting startup to the caller
    org strands every other org's connector outside the watchdog.
    """
    if os.environ.get("GRAPH_DB"):
        # A pinned GRAPH_DB is the single-database test world; per-org DBs
        # alongside it mean a mis-shaped deployment whose org connectors can
        # never reconcile (auto-sb0g8) — say so instead of failing silently.
        try:
            from tools.graph import org_ops as _org_ops
            if _org_ops.list_orgs():
                logging.getLogger(__name__).warning(
                    "GRAPH_DB is pinned but per-org databases exist under the "
                    "orgs dir; serving reconciles ONLY the pinned database — "
                    "org connectors will not start (unset GRAPH_DB on "
                    "multi-org nodes)",
                )
        except Exception:
            pass
        return [PERSONAL_SCOPE]

    from tools.graph import org_ops
    from tools.graph.db import LOCAL_STORE_SLUGS

    # org-scope: enumerate — the personal store, then one connector per
    # local organization database; nothing ambient can add or hide a scope.
    # The inventory lists the operator's local stores by name beside the
    # organizations: personal is already listed, and the machine store never
    # serves.
    discovered: list[str] = [PERSONAL_SCOPE]
    discovered.extend(
        ref.slug for ref in org_ops.list_orgs()
        # A copy of what another organization published, or of the guides that
        # come with this software, is nobody's organization here: it serves
        # nothing and has no members.
        if ref.slug not in LOCAL_STORE_SLUGS and ref.type != "followed"
    )
    return discovered


def reconcile_after_publication(org: str) -> dict | None:
    """A live Service publication is one of the connector rule's reasons to
    serve (ServingSupervisor._scope_should_run): reconcile *org* the moment a
    publication goes live rather than at the next watchdog tick. Blocking
    (reads the sealed serving key; run it off the event loop), best-effort
    (the watchdog retries), and its outcome is logged either way, so a scope
    that does not start behind a live publication says why (Windows run 5,
    2026-09-27: the personal connector never started and nothing said why).
    """
    try:
        result = get_supervisor().ensure(org)
    except Exception:
        _log.warning("serving reconcile after publication failed: org=%s", org, exc_info=True)
        return None
    _log.info("serving reconcile after publication: org=%s %s", org, result)
    return result


#: Tasks scheduled by schedule_reconcile_after_publication, kept until done
#: so they are never garbage-collected mid-flight.
_publication_tasks: set = set()


def schedule_reconcile_after_publication(org: str) -> "asyncio.Task | None":
    """reconcile_after_publication(org) as a kept background task, for a
    request handler that must not wait on the connector launch (it is best
    effort: the watchdog retries and status reports the outcome). Returns
    the task, or None when no event loop is running."""
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(asyncio.to_thread(reconcile_after_publication, org))
    _publication_tasks.add(task)
    task.add_done_callback(_publication_tasks.discard)
    return task


def bootstrap(orgs=None) -> ServingSupervisor:
    """Dashboard-startup entry: reconcile serving for each org, then arm the
    watchdog. So a restart with a provisioned cert + live grants brings serving
    back up on its own, and the watchdog keeps it reconciled thereafter.

    *orgs* defaults to the personal store plus every local org database.
    Never raises: startup must not be held hostage by a serving hiccup.
    """
    supervisor = get_supervisor()
    if orgs is None:
        orgs = _discover_startup_orgs()
    for org in orgs:
        try:
            supervisor.ensure(org)
            supervisor._report_failure(org, None)
        except Exception as exc:
            supervisor._report_failure(org, exc)
    supervisor.start_watchdog()
    return supervisor
