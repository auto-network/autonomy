"""The ``graph vault`` verb layer over the two credential tiers.

The tier changes GATING, never SHAPE. The caller never types a set_id or a
policy class — ``seal`` resolves the destination from scope and tier (the
personal vault set of that tier), and ``read``/``remove``/``list`` locate a
name across EVERY ``@vaulted`` set the schema registry declares (auto-u0q28).
The secret never crosses argv or an environment value.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

from . import schemas
from .client import GraphHttpError, get_client
from .ops import CALLER_ORG
from .schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
    VAULT_CREDENTIAL_REVISION,
)
from .schemas.vault_definition import ACCESS
from .set_cmd import _read_secret_bytes
from .vault_release import print_release, release

#: The namespace a vault set declares when a bare name addresses
#: ``<org>:<name>`` in the operator's store.
_ORG_NAMESPACE = "org_slug:credential_name"


def _vaulted_sets() -> list[str]:
    """Every ``@vaulted`` set the schema registry declares, sorted."""
    return sorted(s for s in schemas.list_registered_set_ids()
                  if schemas.declared_vault_tier(s) is not None)


def _seal_set(tier: str) -> str:
    """The set ``seal`` writes a *tier* secret to: the personal vault set of
    that tier that addresses names by organization namespace."""
    found = [s for s in _vaulted_sets()
             if schemas.declared_vault_tier(s) == tier
             and schemas.declared_home(s) == "personal"
             and schemas.declared_org_writeback_key_strategy(s) == _ORG_NAMESPACE]
    if len(found) != 1:
        raise RuntimeError(f"no single personal {tier} vault set is registered: {found}")
    return found[0]


def _vault_org(args):
    """Resolve the scope to a client ``org``.

    ``--personal`` (the default) targets the operator's own store; ``--org`` with
    no slug uses this session's bearer org; ``--org SLUG`` names one. The server
    derives the writeback namespace from the bearer, so a plain slug is only a
    label here — never an explicit key prefix.
    """
    scope_org = getattr(args, "org", None)
    if scope_org is None:
        return "personal"
    if scope_org is _ORG_SENTINEL:
        return CALLER_ORG
    return scope_org


def _named_seal_org(args) -> "str | None":
    """The explicit ``--org SLUG`` slug, or ``None`` for ``--personal`` / bare
    ``--org``.

    Only a NAMED slug is forwarded to the secured seal endpoint, which lands
    the operator's write under ``<slug>:`` (auto-kx7uo) and refuses any other
    caller that cannot prove the org (auto-ha7se), without disturbing the
    bearer-derived routing of the default and own-session
    (``--org`` with no slug) paths — those send no ``X-Graph-Org`` and are
    scoped exactly as before.
    """
    scope_org = getattr(args, "org", None)
    if isinstance(scope_org, str) and scope_org not in ("personal", "machine"):
        return scope_org
    return None


#: ``--org`` given with no slug resolves to the caller's bearer org.
_ORG_SENTINEL = object()

#: ``read`` given neither ``--org`` nor ``--personal``: search the session's
#: organization first, then the operator's own store.
_UNSCOPED = object()


def _add_scope(parser, default=None) -> None:
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--personal", dest="org", action="store_const", const=None,
        help=("the operator's own store (the default)" if default is None
              else "only the operator's own store"),
    )
    scope.add_argument(
        "--org", dest="org", nargs="?", const=_ORG_SENTINEL, metavar="SLUG",
        help="this session's organization (org-isolated), or a named slug",
    )
    parser.set_defaults(org=default)


def _key_matches(stored_key: str, name: str) -> bool:
    """A bare name addresses its own row whether the store holds it bare (the
    operator's own store) or under the bearer-derived ``<org>:name`` prefix (an
    org session's row). The server has already filtered the listing to the
    caller's namespace, so the prefix is never another organization's."""
    return stored_key == name or stored_key.endswith(":" + name)


def _find_member(client, name, org):
    """The (set_id, member) a name resolves to across every vaulted set, or
    (None, None).

    In a set with the organization namespace a NAMED ``--org SLUG``
    addresses exactly ``SLUG:<name>`` (auto-kx7uo), and an exact key wins
    over a suffix match, so a bare name never resolves to another
    namespace's row of the same name. Any other set is addressed by its key."""
    named = isinstance(org, str) and org not in ("personal", "machine")
    fallback = None
    # The organization vault is searched before the personal vault
    # (operator 2026-10-23: "Arguably it should search the org vault first!").
    ordered = sorted(_vaulted_sets(),
                     key=lambda s: schemas.declared_home(s) != "organization")
    for set_id in ordered:
        namespaced = schemas.declared_org_writeback_key_strategy(set_id) == _ORG_NAMESPACE
        exact = f"{org}:{name}" if named and namespaced else name
        try:
            members = client.read_set(set_id, org=org)
        except Exception:  # noqa: BLE001 — a set the caller cannot read is "absent here"
            continue
        for m in members.members:
            if m.key == exact:
                return set_id, m
            if (fallback is None and namespaced and exact == name
                    and _key_matches(m.key, name)):
                fallback = (set_id, m)
    if fallback is not None:
        return fallback
    return None, None


def _group_secrets(client, org) -> list:
    """``(set_id, member)`` of each secret in a private group of *org* that
    this dashboard's member is in (``/api/orgs/{slug}/audiences``; names,
    tier and access only). The route's 403 to a caller without global
    authority is its answer that the caller sees no group (an organization
    session is told nothing of a private group, ruling Q3); any other
    failure surfaces."""
    if not isinstance(org, str) or org in ("personal", "machine") \
            or not hasattr(client, "org_audiences"):
        return []
    try:
        sections = client.org_audiences(org)
    except GraphHttpError as exc:
        if exc.status != 403:
            raise
        return []
    out = []
    for section in sections:
        audience = section.get("audience") or {}
        if audience.get("kind") != "group":
            continue
        for secret in section.get("secrets") or ():
            set_id = _organization_set(secret["tier"])
            out.append((set_id, SimpleNamespace(
                key=secret["name"], vault_access=secret.get("access"), vault_error=None,
                group=audience.get("name") or audience.get("id"))))
    return out


def _organization_set(tier: str) -> str:
    """The organization's own vault set of *tier* (where a group secret's
    rows are addressed, as ``vault_seal_central.ORGANIZATION_TIER_SET``)."""
    return {"audited": ORG_VAULT_AUDITED_SET_ID, "secured": ORG_VAULT_SECURED_SET_ID}[tier]


def _read_member(client, name, org):
    """:func:`_find_member`, then the member's private groups of *org* (B9:
    a secret moved into a group is read by name as before). A name held by
    the organization and a group, or by two groups, is ambiguous."""
    set_id, member = _find_member(client, name, org)
    grouped = [(s, m) for s, m in _group_secrets(client, org) if m.key == name]
    if grouped and (member is not None or len(grouped) > 1):
        print(f"Error: {name!r} is held by more than one audience of {org}", file=sys.stderr)
        sys.exit(1)
    return grouped[0] if grouped else (set_id, member)


def _read_secret_text(args) -> str:
    secret = _read_secret_bytes(args)
    try:
        if not secret:
            print("Error: refusing to vault an empty secret", file=sys.stderr)
            sys.exit(1)
        try:
            return secret.decode("utf-8")
        except UnicodeDecodeError:
            print(
                "Error: vault secrets are UTF-8 text; encode binary material "
                "before sealing",
                file=sys.stderr,
            )
            sys.exit(1)
    finally:
        secret[:] = b"\x00" * len(secret)


def cmd_vault_seal(args) -> None:
    if ":" in args.name:
        print(
            "Error: name the organization with --org SLUG; do not put an "
            "explicit prefix in the name",
            file=sys.stderr,
        )
        sys.exit(1)
    if args.audience is not None and args.tier == "audited" and args.org is None:
        print(
            "Error: --to names an audience, which only a secured secret has; an "
            "audited secret releases to the delegate, not a policy class",
            file=sys.stderr,
        )
        sys.exit(1)

    org = _vault_org(args)
    client = get_client()

    # Tier is immutable per name: refuse a name already at the other tier unless
    # --retier moves it, so a forgetful write cannot silently downgrade.
    other_set, other_member = _find_member(client, args.name, org)
    other_tier = schemas.declared_vault_tier(other_set) if other_set else None
    if other_member is not None and other_tier != args.tier:
        if not args.retier:
            print(
                f"Error: {args.name!r} already exists at the {other_tier} tier. "
                f"Re-run with --retier to move it to {args.tier}.",
                file=sys.stderr,
            )
            sys.exit(1)
        client.remove_vault_credential(other_set, args.name, org=org)
        print(
            f"  ⚠ --retier: removed {args.name!r} from the {other_tier} tier",
            file=sys.stderr,
        )

    value = _read_secret_text(args)

    # The server is the authority on whether the caller may seal into a named
    # org: the operator's host terminal may name any organization (auto-kx7uo);
    # any other caller that cannot prove the org is refused (non-2xx) rather
    # than silently sealed personal (auto-ha7se). Surface a refusal as a clean
    # error + non-zero exit instead of an uncaught traceback.
    try:
        if org != "personal":
            # An organization's secret lives in its own store, for the audience
            # --to names or the organization (auto-r2lpw.7, auto-r2lpw.10).
            sid = client.seal_org_setting(args.name, value, tier=args.tier,
                                          to=args.audience, org=org)
        elif args.tier == "secured":
            policy_class = args.audience or "personal-root"
            sid = client.seal_personal_setting(
                args.name, value, policy_class_id=policy_class,
                org=_named_seal_org(args),
            )
        else:
            sid = client.add_setting(
                _seal_set("audited"), VAULT_CREDENTIAL_REVISION,
                args.name, {"value": value}, org=org,
            )
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    named = _named_seal_org(args)
    landed = f"{named}:{args.name}" if named else args.name
    if isinstance(sid, dict) and sid.get("pending"):
        _print_awaiting_signature(landed, sid)
        return
    ident = sid[:11] if isinstance(sid, str) else str(sid)
    print(f"  ✓ {args.tier} secret sealed: {landed}  ({ident})")


def _print_awaiting_signature(landed: str, receipt: dict) -> None:
    """A sealed write that needs the member's persona signature waits in
    Central (auto-r2lpw.15); the decision wakes this session."""
    print(
        f"⧖ {landed} is sealed and awaits your signature — approval "
        f"{receipt['approval_id']}.\n"
        "  Open it in Central and unlock your personal root to store it; this "
        "session is notified when it is decided."
    )


def cmd_vault_request(args) -> None:
    """Ask the operator to vault a secret this session does not hold.

    The mirror of ``seal``: the value is never on this side. The request lands
    in Central with the description; the operator types the secret in the
    browser and it is sealed into the namespace derived from this session's
    bearer. Default is async-notify — post and return a pending receipt; the
    decision wakes this session by task-notification. ``--wait N`` opts into a
    bounded synchronous wait that degrades to the pending receipt.
    """
    if ":" in args.name:
        print(
            "Error: name the organization with --org SLUG; do not put an "
            "explicit prefix in the name",
            file=sys.stderr,
        )
        sys.exit(1)
    # Without --description the name must be defined in the organization's
    # well-known secret registry, whose definition supplies the prompt, the
    # tier and the destination; the dashboard refuses an undefined one.
    description = (args.description or "").strip() or None
    org = _vault_org(args)
    client = get_client()
    requester = getattr(client, "request_vault_seal", None)
    if requester is None:
        print(
            "Error: vault requests need the dashboard; retry without --force-host",
            file=sys.stderr,
        )
        sys.exit(1)
    try:
        receipt = requester(
            args.name, tier=args.tier, description=description, org=org,
            replace=args.replace, wait_seconds=getattr(args, "wait", 0) or 0,
        )
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if receipt.get("pending"):
        tier = f" ({args.tier})" if args.tier else ""
        print(
            f"⧖ Vault request pending — approval {receipt['approval_id']} "
            f"for {args.name!r}{tier}.\n"
            "  The operator will see it in Central; you will be notified when "
            "they decide.\n"
            f"  Once deposited, read it with: graph vault read {args.name}"
        )
        return
    if receipt.get("approved"):
        print(f"  ✓ {receipt.get('tier') or args.tier} secret vaulted: {args.name}")
        print(f"  read it with: graph vault read {args.name}")
        return
    print(
        f"Error: the operator did not vault {args.name!r} "
        f"({receipt.get('outcome') or 'outcome not reported'})",
        file=sys.stderr,
    )
    sys.exit(2)


def _asked_by_name(client, args, org):
    """The receipt of a secured secret that no list shows this caller, asked
    of the dashboard by its exact name, or None when it refuses. A session's
    lists hide every private group; the dashboard takes this request only
    from a session whose own workspace lives in the secret's group, and tells
    every other what it tells of a name nobody holds (ruling Q3)."""
    if org in ("personal", "machine") or not hasattr(client, "request_vault_open"):
        return None
    try:
        return release(client, ORG_VAULT_SECURED_SET_ID, args.name, org=org,
                       wait_seconds=getattr(args, "wait", 0) or 0)
    except ValueError:                  # the client's word for a refused request (400)
        return None
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


def cmd_vault_read(args) -> None:
    client = get_client()
    if getattr(args, "org", None) is _UNSCOPED:
        scopes = [CALLER_ORG, "personal"]
        where = "in this organization's vault or your personal vault"
    else:
        scopes = [_vault_org(args)]
        where = "in the --org vault" if args.org is not None else "in your personal vault"
    for org in scopes:
        set_id, member = _read_member(client, args.name, org)
        if member is not None:
            break
    else:
        receipt = _asked_by_name(client, args, scopes[0])
        if receipt is None:
            print(f"Error: no vault secret named {args.name!r} {where}", file=sys.stderr)
            sys.exit(1)
        print_release(receipt, args.name)
        return
    if member.vault_error is not None:
        print(f"Error: {member.vault_error.message}", file=sys.stderr)
        sys.exit(1)
    # A read is a delivery: only the path (or the pending approval) is
    # printed, never the value. Secured: async-notify by default, --wait N an
    # opt-in bounded wait; its absence must never hang the agent.
    key = args.name if set_id and schemas.declared_org_writeback_key_strategy(
        set_id) == _ORG_NAMESPACE else member.key
    try:
        receipt = release(client, set_id, key, org=org,
                          wait_seconds=getattr(args, "wait", 0) or 0)
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print_release(receipt, args.name)


def cmd_vault_remove(args) -> None:
    org = _vault_org(args)
    client = get_client()
    set_id, member = _find_member(client, args.name, org)
    if member is None:
        print(f"Error: no vault secret named {args.name!r}", file=sys.stderr)
        sys.exit(1)
    client.remove_vault_credential(set_id, args.name, org=org)
    print(f"  ✓ removed {member.key}  ({schemas.declared_vault_tier(set_id)})")


def cmd_vault_list(args) -> None:
    org = _vault_org(args)
    client = get_client()
    rows = []
    for set_id in _vaulted_sets():
        try:
            members = client.read_set(set_id, org=org)
        except Exception:  # noqa: BLE001
            continue
        for m in members.members:
            rows.append((m.key, schemas.declared_vault_tier(set_id), m.vault_access))
    for set_id, m in _group_secrets(client, org):
        rows.append((m.key, schemas.declared_vault_tier(set_id),
                     f"{m.vault_access}  (group {m.group})"))
    if not rows:
        print("(no vault secrets in this scope)")
        return
    width = max(len(name) for name, _, _ in rows)
    for name, tier, access in sorted(rows):
        print(f"  {name:<{width}}  {tier:<8}  {access}")


def cmd_vault_access(args) -> None:
    """Change who an audited secret is released to; the member signs it."""
    client = get_client()
    try:
        receipt = client.change_vault_access(
            args.name, args.access, org=_vault_org(args))
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if receipt.get("pending"):
        print(
            f"⧖ Changing who can read {args.name} to {args.access} waits for your "
            f"signature — approval {receipt['approval_id']}.\n"
            "  Open it in Central and unlock your personal root to sign the change; "
            "the secret itself is not changed."
        )
    elif receipt.get("approved") is False:
        print(f"Error: access of {args.name!r} not changed "
              f"({receipt.get('outcome') or 'outcome not reported'})", file=sys.stderr)
        sys.exit(2)
    else:
        print(f"  ✓ {args.name} access: {args.access}")


def cmd_vault_status(args) -> None:
    """Ask the LIVE dashboard process whether its vault is warm.

    The warm audited-delegate key is a per-process global set at unlock, so it
    can only be read from the running dashboard process — not a fresh CLI
    process, which is always cold. This hits the dashboard's public
    ``/api/vault/status`` so the answer is authoritative.
    """
    client = get_client()
    try:
        data = client._request("GET", "/api/vault/status")
    except Exception as exc:  # noqa: BLE001 — the reach failure is the message
        print(f"Error: could not reach the dashboard: {exc}", file=sys.stderr)
        sys.exit(1)
    warm = bool(data.get("audited_delegate_warm"))
    pid = data.get("pid")
    state = "WARM" if warm else "COLD"
    print(f"vault (audited delegate): {state}  [dashboard pid {pid}]")
    if getattr(args, "all", False):
        _print_per_org_state(client)
    sys.exit(0 if warm else 2)


def _print_per_org_state(client) -> None:
    """Print the per-organization warmth picture from the running dashboard.

    The audited-delegate bit above is only one factor. Serving actually
    working also needs, per org, a ready delegate, a held org-sync serving key
    and installed channel, a serve-cert and a serving connector — all
    per-process state in the same worker. ``/api/vault/organizations`` reports
    it authoritatively (a fresh CLI process would see all of it cold), so this
    is the single command that answers "is everything warm?".
    """
    try:
        report = client._request("GET", "/api/vault/organizations")
    except Exception as exc:  # noqa: BLE001 — the reach failure is the message
        print(f"  per-organization state: unknown ({exc})", file=sys.stderr)
        return
    orgs = report.get("organizations") or []
    print(f"per-organization  [dashboard pid {report.get('pid')}]")
    for o in orgs:
        parts = [f"serving={(o.get('connector') or {}).get('serving')}"]
        delegate = o.get("delegate")
        if delegate is not None:
            parts.append(f"delegate={delegate.get('status')}")
        if o.get("serve_cert") is not None:
            parts.append(f"serve_cert={o.get('serve_cert')}")
        org_sync = o.get("org_sync")
        if org_sync is not None:
            parts.append(
                f"org_sync(key_held={org_sync.get('key_held')},"
                f"channel={org_sync.get('channel')})"
            )
        gk = o.get("generation_keys")
        if gk:
            parts.append(f"gen_keys={gk.get('open_in_worker')}/{gk.get('recorded')}")
        print(f"  {str(o.get('org')):10s} " + "  ".join(parts))


def cmd_vault_share(args) -> None:
    """Share an audited secret into another organization's namespace."""
    if ":" in args.name:
        print(
            "Error: the source namespace is derived from your session; do not put "
            "an explicit prefix in the name",
            file=sys.stderr,
        )
        sys.exit(1)
    # The server derives the SOURCE namespace from the bearer; a named --org
    # slug is only a label. Never send "personal" as X-Graph-Org from an org
    # session (that is an organization mismatch).
    scope = getattr(args, "org", None)
    org = None if (scope is None or scope is _ORG_SENTINEL) else scope
    client = get_client()
    try:
        result = client.share_vault_credential(
            _seal_set("audited"), args.name, to_org=args.to_org, org=org,
            replace=args.replace,
        )
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    print(
        f"  ✓ shared {result.get('from_key')} → {result.get('to_key')} "
        f"(audited; setting {str(result.get('setting_id'))[:11]})"
    )
    print(
        f"  Reference it from a workspace as credential:{result.get('to_key')}; "
        "a NEW session of that workspace receives it as an environment variable."
    )


def cmd_vault_group(args) -> None:
    """Charter a secret group, add or remove a member (auto-bwfsh), or delete
    a whole private group (auto-2y17c). A charter, add or remove is signed
    by the operator's persona in Central after a root unlock, and the
    organization's ledger decides whether the signer may make it; a delete
    is approved in Central and run by the operator's dashboard, which must
    hold the group as a current manager or member."""
    if args.org is None:
        print("Error: a secret group belongs to an organization; pass --org",
              file=sys.stderr)
        sys.exit(1)
    if args.group_subcmd == "create":
        group = {"op": "charter", "name": args.name, "description": args.description or "",
                 "admins": list(args.admin), "members": list(args.member or [])}
    elif args.group_subcmd == "delete":
        group = {"op": "delete", "group": args.group}
    else:
        group = {"op": args.group_subcmd, "group": args.group, "subject": args.persona}
    client = get_client()
    try:
        receipt = client.request_vault_group(group, org=_vault_org(args))
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if group["op"] == "delete":
        print(f"⧖ Deleting secret group {args.group} awaits your approval — approval "
              f"{receipt['approval_id']}.\n"
              "  Approve it in Central; every row of the group is deleted, and this "
              "session is notified when it is decided.")
        return
    print(
        f"⧖ Secret group {group['op']} awaits your signature — approval "
        f"{receipt['approval_id']}.\n"
        "  Open it in Central and unlock your personal root to sign it; this "
        "session is notified when it is decided."
    )


def cmd_vault_group_list(args) -> None:
    """List the private secret groups this dashboard sees in an organization
    (auto-99oc2): only groups its member is in, or manages, are in its view."""
    org = args.org if isinstance(args.org, str) else None
    if not org:
        print("Error: name the organization: --org SLUG", file=sys.stderr)
        sys.exit(1)
    try:
        listed = get_client().list_vault_groups(org=org)
    except Exception as exc:  # the server's message is the useful part
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if not listed:
        print(f"No private secret groups visible in {org}.")
        return

    def names(people):
        return ", ".join(p.get("display_name") or p["short"] for p in people) or "none"

    for group in listed:
        admin = "  (you are an admin)" if group.get("viewer_is_admin") else ""
        print(f"{group['name']}  {group['group_id'][:12]}{admin}")
        if group.get("description"):
            print(f"  {group['description']}")
        print(f"  Admins:  {names(group['admins'])}")
        print(f"  Members: {names(group['members'])}")


def attach_vault_subparser(sub) -> None:
    """Wire up ``graph vault ...`` onto an existing subparsers object."""
    p_vault = sub.add_parser(
        "vault",
        help="Credentials: one verb layer over the audited and secured tiers",
        description=(
            "Credentials: one verb layer over the audited and secured tiers. "
            "Pick the verb by who holds the secret: 'seal' when this process "
            "already has the value (a file, a descriptor, or a terminal); "
            "'request' when the operator has it (for example a token they just "
            "created) -- it raises a Central prompt where they enter it, so "
            "the value never passes through this session."
        ),
    )
    vault_sub = p_vault.add_subparsers(dest="vault_subcmd", required=True)

    p_seal = vault_sub.add_parser(
        "seal",
        help="Seal a secret; the tier is a single flag, the secret never on argv",
        description=(
            "Seal a secret this process already holds; the tier is a single "
            "flag and the secret is never on argv. If the operator holds the "
            "value instead (for example a token they just created), use "
            "'graph vault request <name>': it raises a Central prompt where "
            "they enter it. --prompt needs an interactive terminal."
        ),
    )
    p_seal.add_argument("name", help="Stable credential name (no org prefix)")
    _add_scope(p_seal)
    p_seal.add_argument(
        "--tier", choices=("secured", "audited"), default="secured",
        help="secured (human factor) or audited (unattended). Default: secured",
    )
    p_seal.add_argument(
        "--to", dest="audience", default=None, metavar="AUDIENCE",
        help="with --org: the secret group (name or id); default the organization. "
             "Without --org: the personal policy class (secured only; default personal-root)",
    )
    p_seal.add_argument(
        "--retier", action="store_true",
        help="move a name that exists at the other tier (a loud remove+seal)",
    )
    secret = p_seal.add_mutually_exclusive_group()
    secret.add_argument(
        "--from-file", dest="secret_file", metavar="PATH",
        help="read exact bytes from PATH ('-' means stdin)",
    )
    secret.add_argument(
        "--from-fd", dest="secret_fd", type=int, metavar="N",
        help="read exact bytes from an already-open file descriptor",
    )
    secret.add_argument(
        "--prompt", dest="secret_prompt", action="store_true",
        help="read one hidden line interactively (needs a terminal; for the "
             "operator to enter a value, use 'graph vault request')",
    )
    p_seal.set_defaults(func=cmd_vault_seal)

    p_group = vault_sub.add_parser(
        "group",
        help="Secret groups: charter one, add or remove a member (signed in Central), "
             "or delete one (approved in Central)",
    )
    group_sub = p_group.add_subparsers(dest="group_subcmd", required=True)
    p_create = group_sub.add_parser("create", help="Charter a secret group")
    p_create.add_argument("name", help="The group's name (seen by its members and admins only)")
    p_create.add_argument("--admin", action="append", required=True, metavar="PERSONA",
                          help="an admin's persona key (repeatable)")
    p_create.add_argument("--member", action="append", metavar="PERSONA",
                          help="an initial member's persona key (repeatable)")
    p_create.add_argument("--description", metavar="TEXT",
                          help="the group's description (seen by its members and admins only)")
    for op in ("add", "remove"):
        p_op = group_sub.add_parser(op, help=f"{op.capitalize()} a member")
        p_op.add_argument("group", help="the group's name or id")
        p_op.add_argument("persona", help="the member's persona key")
    p_delete = group_sub.add_parser("delete", help="Delete a whole private group (approved in Central)")
    p_delete.add_argument("group", help="the group's name or id")
    for p_g in (p_create, *(group_sub.choices[o] for o in ("add", "remove", "delete"))):
        p_g.add_argument("--org", dest="org", nargs="?", const=_ORG_SENTINEL, default=None,
                         metavar="SLUG", help="the organization (this session's, or a slug)")
        p_g.set_defaults(func=cmd_vault_group)
    p_list = group_sub.add_parser("list", help="List the private groups this dashboard sees")
    p_list.add_argument("--org", dest="org", nargs="?", const=_ORG_SENTINEL, default=None,
                        metavar="SLUG", help="the organization's slug")
    p_list.set_defaults(func=cmd_vault_group_list)

    p_request = vault_sub.add_parser(
        "request",
        help="Ask the operator to vault a secret you do not have; Central "
             "tracks the request and you are notified when they decide",
    )
    p_request.add_argument("name", help="Stable credential name (no org prefix)")
    _add_scope(p_request)
    p_request.add_argument(
        "--tier", choices=("secured", "audited"), default=None,
        help="secured (human factor on every read) or audited (unattended "
             "release). Default: the name's registry definition, else secured",
    )
    p_request.add_argument(
        "-m", "--description", metavar="TEXT",
        help="what the secret is and why you need it — the operator decides "
             "from this text (line breaks are joined with ' · '). Omit it for "
             "a name defined in the organization's well-known secret registry "
             "(autonomy.vault.definition), whose description is shown instead. "
             "MUST: Read graph://9451355b-790 before requesting GitHub access "
             "tokens.",
    )
    p_request.add_argument(
        "--replace", action="store_true",
        help="allow the operator to rotate a name that already exists at this tier",
    )
    p_request.add_argument(
        "--wait", type=int, default=0, metavar="N",
        help="opt-in bounded wait (seconds) for the operator's decision",
    )
    p_request.set_defaults(func=cmd_vault_request)

    p_read = vault_sub.add_parser(
        "read", help="Release a secret to /run/secrets/<name> (path only, never the value)",
    )
    p_read.add_argument("name")
    _add_scope(p_read, default=_UNSCOPED)
    p_read.add_argument(
        "--wait", type=int, default=0, metavar="N",
        help="opt-in bounded wait (seconds) for a secured approval",
    )
    p_read.set_defaults(func=cmd_vault_read)

    p_share = vault_sub.add_parser(
        "share",
        help="Re-seal an AUDITED secret into another organization's namespace "
             "(no human factor; secured secrets need the operator's ceremony)",
    )
    _add_scope(p_share)
    p_share.add_argument("name", help="Stable credential name in your namespace (no prefix)")
    p_share.add_argument("--to-org", required=True, dest="to_org", help="Destination organization slug")
    p_share.add_argument("--replace", action="store_true", help="Overwrite an existing destination row")
    p_share.set_defaults(func=cmd_vault_share)
    p_access = vault_sub.add_parser(
        "access", help="Change who an audited secret is released to; you sign it in Central",
    )
    p_access.add_argument("name", help="Stable credential name (no org prefix)")
    p_access.add_argument("access", choices=ACCESS)
    _add_scope(p_access)
    p_access.set_defaults(func=cmd_vault_access)
    p_remove = vault_sub.add_parser("remove", help="Remove a secret by name (either tier)")
    p_remove.add_argument("name")
    _add_scope(p_remove)
    p_remove.set_defaults(func=cmd_vault_remove)

    p_list = vault_sub.add_parser(
        "list", help="List names, tier, and scope — never values",
    )
    _add_scope(p_list)
    p_list.set_defaults(func=cmd_vault_list)

    p_status = vault_sub.add_parser(
        "status",
        help="Is the LIVE dashboard vault warm? Reads the per-process warm "
             "flag from the running dashboard, not a cold CLI process",
    )
    p_status.add_argument(
        "--all",
        action="store_true",
        help="Also print per-organization delegate, org-sync key/channel, "
             "serve-cert and connector-serving state, read from the running "
             "dashboard's /api/vault/organizations — the full warmth picture "
             "in one command",
    )
    p_status.set_defaults(func=cmd_vault_status)
