"""The ``graph vault`` verb layer over the two credential tiers.

One command shape drives both ``autonomy.vault.audited`` and
``autonomy.vault.secured``: the tier changes GATING, never SHAPE. The caller
never types a set_id or a policy class — ``seal`` resolves the destination from
scope and tier, and ``read``/``remove``/``list`` are tier-transparent, locating a
name across the two sets. The secret never crosses argv or an environment value.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .client import get_client
from .ops import CALLER_ORG
from .schemas.vault_credential import (
    VAULT_AUDITED_SET_ID,
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)
from .set_cmd import _read_secret_bytes

#: tier -> its set id, the only place the mapping lives.
_TIER_SET = {
    "secured": VAULT_SECURED_SET_ID,
    "audited": VAULT_AUDITED_SET_ID,
}
_SET_TIER = {v: k for k, v in _TIER_SET.items()}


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
    """The (tier, member) a name resolves to across both tiers, or (None, None).

    A NAMED ``--org SLUG`` addresses exactly ``SLUG:<name>`` (auto-kx7uo), and
    an exact key wins over a suffix match, so a bare name never resolves to
    another namespace's row of the same name."""
    exact = (f"{org}:{name}" if isinstance(org, str)
             and org not in ("personal", "machine") else name)
    fallback = None
    for tier, set_id in _TIER_SET.items():
        try:
            members = client.read_set(set_id, org=org)
        except Exception:  # noqa: BLE001 — a set the caller cannot read is "absent here"
            continue
        for m in members.members:
            if m.key == exact:
                return tier, m
            if fallback is None and exact == name and _key_matches(m.key, name):
                fallback = (tier, m)
    if fallback is not None:
        return fallback
    return None, None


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
    if args.audience is not None and args.tier == "audited":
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
    other_tier, other_member = _find_member(client, args.name, org)
    if other_member is not None and other_tier != args.tier:
        if not args.retier:
            print(
                f"Error: {args.name!r} already exists at the {other_tier} tier. "
                f"Re-run with --retier to move it to {args.tier}.",
                file=sys.stderr,
            )
            sys.exit(1)
        client.remove_vault_credential(_TIER_SET[other_tier], args.name, org=org)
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
        if args.tier == "secured":
            policy_class = args.audience or "personal-root"
            sid = client.seal_personal_setting(
                args.name, value, policy_class_id=policy_class,
                org=_named_seal_org(args),
            )
        else:
            sid = client.add_setting(
                VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION,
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
        f"({receipt.get('outcome') or 'declined'})",
        file=sys.stderr,
    )
    sys.exit(2)


def cmd_vault_read(args) -> None:
    client = get_client()
    if getattr(args, "org", None) is _UNSCOPED:
        scopes = [CALLER_ORG, "personal"]
        where = "in this organization's vault or your personal vault"
    else:
        scopes = [_vault_org(args)]
        where = "in the --org vault" if args.org is not None else "in your personal vault"
    for org in scopes:
        tier, member = _find_member(client, args.name, org)
        if member is not None:
            break
    else:
        print(f"Error: no vault secret named {args.name!r} {where}", file=sys.stderr)
        sys.exit(1)

    if tier == "audited":
        # Audited releases unattended: read_set already opened it with the warm
        # delegate, or failed closed.
        if member.vault_error is not None:
            print(f"Error: {member.vault_error.message}", file=sys.stderr)
            sys.exit(1)
        _emit_release(client, _TIER_SET[tier], args.name, org, member)
        return

    # Secured: the human-factor release rendezvous. Default is async-notify —
    # post the approval and return a pending receipt without polling; the
    # operator's decision wakes this session by task-notification and the
    # material lands at /run/secrets/<name> at decision time. --wait N is an
    # opt-in bounded synchronous mode; its absence must never hang the agent.
    opener = getattr(client, "request_vault_open", None)
    if opener is None:
        print(
            "Error: secured secrets require dashboard approval; retry without "
            "--force-host",
            file=sys.stderr,
        )
        sys.exit(1)
    receipt = opener(
        _TIER_SET[tier], args.name, org=org,
        wait_seconds=getattr(args, "wait", 0) or 0,
    )
    if receipt.get("pending"):
        print(
            f"⧖ Vault release pending — approval {receipt['approval_id']} "
            f"for {receipt['name']!r}.\n"
            "  You will be notified when the operator decides; on approval the "
            f"secret is placed at {receipt['path']}\n"
            "  (do not read it until the notification arrives)."
        )
        return
    print(receipt["path"])


def _emit_release(client, set_id, name, org, member):
    """A read result is a delivered release: print only the ramfs path, never the
    value, so the plaintext never enters the transcript."""
    sealed = getattr(member, "sealed_content_key", None)
    opener = getattr(client, "request_vault_open", None)
    if sealed is not None and opener is not None:
        print(opener(set_id, name, org=org)["path"])
        return
    deliver = getattr(client, "deliver_vault_credential", None)
    if deliver is not None:
        # Over HTTP this verb delivers a PATH, never the value: the dashboard
        # opens the audited row and its privileged helper writes it into this
        # session's private ramfs (created on first delivery), exactly as a
        # secured release does after the operator decides.
        receipt = deliver(set_id, name, org=org)
        print(receipt["path"])
        return
    # Direct-host recovery mode (--force-host, in-process client): there is
    # no session ramfs to deliver into, and the operator asked for it inline.
    payload = getattr(member, "payload", None)
    if isinstance(payload, dict) and isinstance(payload.get("value"), str):
        print(payload["value"])
        return
    print(f"Error: {name!r} did not open", file=sys.stderr)
    sys.exit(1)


def cmd_vault_remove(args) -> None:
    org = _vault_org(args)
    client = get_client()
    tier, member = _find_member(client, args.name, org)
    if member is None:
        print(f"Error: no vault secret named {args.name!r}", file=sys.stderr)
        sys.exit(1)
    client.remove_vault_credential(_TIER_SET[tier], args.name, org=org)
    print(f"  ✓ removed {member.key}  ({tier})")


def cmd_vault_list(args) -> None:
    org = _vault_org(args)
    client = get_client()
    rows = []
    for tier, set_id in _TIER_SET.items():
        try:
            members = client.read_set(set_id, org=org)
        except Exception:  # noqa: BLE001
            continue
        for m in members.members:
            rows.append((m.key, tier))
    if not rows:
        print("(no vault secrets in this scope)")
        return
    width = max(len(name) for name, _ in rows)
    for name, tier in sorted(rows):
        print(f"  {name:<{width}}  {tier}")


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
            VAULT_AUDITED_SET_ID, args.name, to_org=args.to_org, org=org,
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
        "--to", dest="audience", default=None, metavar="CLASS",
        help="audience policy class (secured only). Default: personal-root",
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
