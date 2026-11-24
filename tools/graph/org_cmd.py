"""``graph org`` subcommand group — org registry CLI.

Spec: graph://d970d946-f95. Thin layer over :mod:`tools.graph.org_ops`.
The argparse setup is wired into ``cli.py`` via :func:`attach_org_subparser`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import org_ops
from .org_ops import (
    OrgError, OrgExistsError, OrgNotFoundError, OrgReferencedError,
    VALID_ORG_TYPES,
)


# ── helpers ──────────────────────────────────────────────────


def _read_payload_file(path: str) -> dict:
    """Load a JSON or YAML object from disk.

    Mirrors set_cmd._read_payload_file so the seed-identity flag on
    ``graph org create`` accepts the same file shapes as ``graph set add``.
    """
    text = Path(path).read_text()
    p = path.lower()
    if p.endswith((".yaml", ".yml")):
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError:
            print(
                "Error: PyYAML not installed; pass a .json file or install pyyaml.",
                file=sys.stderr,
            )
            sys.exit(1)
        data = yaml.safe_load(text)
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            print(f"Error: invalid JSON in {path}: {e}", file=sys.stderr)
            sys.exit(1)
    if not isinstance(data, dict):
        print(
            f"Error: {path} must contain a JSON/YAML object",
            file=sys.stderr,
        )
        sys.exit(1)
    return data


def _print_table(rows: list[dict], cols: list[tuple[str, str, int]]) -> None:
    header = "  ".join(f"{h:<{w}}" for _, h, w in cols)
    sep = "  ".join("─" * w for _, _, w in cols)
    print(header)
    print(sep)
    for r in rows:
        print(
            "  ".join(
                f"{str(r.get(k, '') or '')[:w]:<{w}}" for k, _, w in cols
            )
        )


# ── commands ────────────────────────────────────────────────


def cmd_org_list(args) -> None:
    orgs = org_ops.list_orgs()
    if not orgs:
        print("(no orgs)")
        return
    rows = []
    for o in orgs:
        identity = org_ops.show_org(o.slug)
        name = ""
        if identity and identity.get("identity"):
            name = identity["identity"].get("payload", {}).get("name", "") or ""
        rows.append({
            "slug": o.slug,
            "type": o.type,
            "name": name,
            "created_at": (o.created_at or "")[:19],
            "id": o.id[:11],
        })
    _print_table(rows, [
        ("slug", "SLUG", 16),
        ("type", "TYPE", 9),
        ("name", "NAME", 28),
        ("created_at", "CREATED", 19),
        ("id", "ID", 12),
    ])


def cmd_org_show(args) -> None:
    detail = org_ops.show_org(args.slug)
    if detail is None:
        print(f"Error: org not found: {args.slug}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(detail, indent=2))


def _read_personal_password(args) -> str | None:
    """``--password-stdin`` / ``--password-fd`` / AUTONOMY_PERSONAL_PASSWORD."""
    if getattr(args, "password_stdin", False):
        return sys.stdin.readline().rstrip("\n")
    fd = getattr(args, "password_fd", None)
    if fd is not None:
        with os.fdopen(int(fd), "r", closefd=True) as handle:
            return handle.readline().rstrip("\n")
    return os.environ.get("AUTONOMY_PERSONAL_PASSWORD")


#: One held GET per iteration; the server caps the hold at 60 s.
_WAIT_SECONDS = 55


def _refusal(exc) -> str:
    """The dashboard's own reason for an HTTP refusal."""
    try:
        body = json.loads(exc.read() or b"{}")
    except Exception:
        body = {}
    return body.get("detail") or body.get("error") or f"HTTP {exc.code}"


def cmd_org_create(args) -> None:
    """Queue an ``org_create`` Central approval and wait for the organization.

    There is one way an organization is created: the operator approves this
    request in Central and their dashboard runs the creation path onboarding
    uses (founding.js ``createOrganization``) -- store, personal-root
    ceremony, founding, storage delegate, registration. No
    password reaches this command. It returns once the organization is on
    this machine (created here, or delivered by fleet sync from the
    dashboard that approved it), printing the founding.
    """
    import time
    import urllib.error

    from .link_cmd import _api_request, _dash_base

    request: dict = {"slug": args.slug, "type": args.type}
    if args.identity:
        request["identity"] = _read_payload_file(args.identity)
    try:
        created = _api_request("POST", "/api/approvals",
                               body={"kind": "org_create", "request": request})
    except urllib.error.HTTPError as exc:
        print(f"Error: the dashboard refused the request: {_refusal(exc)}",
              file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Error: cannot reach the dashboard at {_dash_base()}: {exc.reason}",
              file=sys.stderr)
        sys.exit(2)
    approval_id = created.get("id")
    if not approval_id:
        print("Error: the dashboard returned no approval id", file=sys.stderr)
        sys.exit(2)
    print(f"  approval {approval_id} queued — waiting for the operator to approve "
          f"creating {args.slug!r} in Central (Ctrl-C withdraws it)", file=sys.stderr)

    result = None
    try:
        while result is None:
            try:
                state = _api_request(
                    "GET", f"/api/approvals/{approval_id}?wait={_WAIT_SECONDS}")
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    print(f"Error: the dashboard refused the wait: {_refusal(exc)}",
                          file=sys.stderr)
                    sys.exit(2)
                time.sleep(2)  # a dashboard reloading answers 5xx for a moment
                continue
            except (urllib.error.URLError, OSError):
                time.sleep(2)
                continue
            result = state.get("result")
    except KeyboardInterrupt:
        try:
            _api_request("POST", f"/api/approvals/{approval_id}/cancel", body={})
            how = "the request was withdrawn"
        except urllib.error.HTTPError as exc:
            how = ("it was already approved; the organization is being created"
                   if exc.code == 409 else "the request could not be withdrawn")
        except Exception:
            how = "the request could not be withdrawn"
        print(f"  interrupted; {how}", file=sys.stderr)
        sys.exit(130)

    if not result.get("approved"):
        print(f"Error: the request was {result.get('outcome') or 'declined'}; "
              "nothing was created", file=sys.stderr)
        sys.exit(1)
    execution = result.get("execution") or {}
    if not execution.get("ok"):
        print(f"Error: {execution.get('error') or 'the organization was not created'}",
              file=sys.stderr)
        sys.exit(2)
    founding = {"org": execution["org"], "identity": execution["identity"]}
    print(json.dumps(founding, indent=2))
    ref, identity = founding["org"], founding["identity"]
    print(
        f"  ✓ Org founded: {ref['slug']}  id={ref['id'][:11]}  "
        f"genesis={identity['genesis_id'][:12]}  root={identity['root_pub'][:12]}"
    )


def cmd_org_retrofit_ledgers(args) -> None:
    password = _read_personal_password(args)
    if not password:
        print(
            "Error: the personal-identity password is required — pass "
            "--password-stdin, --password-fd <n>, or set "
            "AUTONOMY_PERSONAL_PASSWORD",
            file=sys.stderr,
        )
        sys.exit(2)
    from tools.network.idkit.armor import ArmorPassphraseError

    try:
        report = org_ops.retrofit_found_ledgers(password)
    except ArmorPassphraseError:
        print(
            "Error: the personal password is incorrect; nothing was founded",
            file=sys.stderr,
        )
        sys.exit(2)
    except OrgError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    for entry in report.outcomes:
        genesis = f"  genesis={entry['genesis_id'][:12]}" if entry["genesis_id"] else ""
        print(f"  {entry['slug']}: {entry['outcome']}{genesis}")


def cmd_org_rename(args) -> None:
    try:
        report = org_ops.rename_org(args.slug, args.new_slug)
    except OrgNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except OrgExistsError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except OrgError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    print(
        f"  ✓ Renamed: {report.old_slug} → {report.new_slug}  "
        f"id={report.org.id[:11]}  ({len(report.rewrites)} reference(s) rewritten)"
    )
    for ref in report.rewrites:
        print(
            f"    rewrote {ref.org}/{ref.set_id} key={ref.key} "
            f"reason={ref.reason}"
        )


def cmd_org_remove(args) -> None:
    """Forget an organization on this node, through the dashboard's
    DELETE /api/orgs/<slug> (auto-epr2e): only the dashboard holds the org's
    sync channel, which it disarms in the same request (auto-ozhzm). Prints the backup and every row outside the org's file that
    exists only for it — removed with ``--everywhere``, else left."""
    _forget(args)


def _forget(args) -> None:
    import urllib.error
    import urllib.parse

    from .link_cmd import _api_request, _dash_base

    query = urllib.parse.urlencode(
        {k: "1" for k, on in (("force", args.force), ("everywhere", args.everywhere)) if on})
    path = f"/api/orgs/{urllib.parse.quote(args.slug, safe='')}" + (f"?{query}" if query else "")
    try:
        report = _api_request("DELETE", path)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read() or b"{}")
        except ValueError:
            body = {}
        print(f"Error: {body.get('error') or f'HTTP {exc.code}'}", file=sys.stderr)
        for ref in body.get("references") or []:
            print(f"  {ref['org']}/{ref['set_id']} key={ref['key']} reason={ref['reason']}",
                  file=sys.stderr)
        if exc.code == 409:
            print("Re-run with --force to delete anyway.", file=sys.stderr)
        sys.exit(1 if exc.code in (404, 409) else 2)
    except urllib.error.URLError as exc:
        print(f"Error: cannot reach the dashboard at {_dash_base()}: {exc.reason}",
              file=sys.stderr)
        sys.exit(2)
    references = report.get("references") or []
    print(f"  ✓ Removed: {report['slug']}"
          + (f"  ({len(references)} reference(s) orphaned)" if references else ""))
    for ref in references:
        print(f"    orphaned: {ref['org']}/{ref['set_id']} key={ref['key']} "
              f"reason={ref['reason']}")
    print(f"    backup: {report['backup']}")
    if report.get("kicked"):
        # auto-5pafd: the Forget is fleet-wide; say so (auto-xlzsu).
        print(f"    kicked from the fleet org roster ({report['kicked'][:12]}): every "
              f"machine of your fleet forgets {report['slug']} at its next sync round")
    for row in report.get("leftovers") or []:
        state = ("removed" if row["removed"] else row.get("note")
                 or "left (pass --everywhere to remove)")
        print(f"    {row['store']}/{row['set_id']} key={row['key']}: {state}")


def cmd_org_retire(args) -> None:
    """Retire an organization this node founded (auto-epr2e): the registry
    binding is never deleted (the registry has no such route); it lapses
    unless renewed, and the only renewal is the sign-on step that runs for
    every org a node holds with its sealed root key. So retire checks this
    node holds that root, states when the binding lapses, and Forgets the
    org here, which ends this node's renewal."""
    import urllib.error
    import urllib.parse

    from .link_cmd import _api_request, _dash_base

    org = urllib.parse.quote(args.slug, safe="")
    try:
        binding = _api_request("GET", f"/api/network/binding?org={org}")
        key = _api_request("GET", f"/api/network/org-key?org={org}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print(f"Error: {args.slug} is not a registered organization this node "
                  f"founded ({_refusal(exc)}). To forget it here: graph org remove "
                  f"{args.slug}", file=sys.stderr)
            sys.exit(1)
        print(f"Error: the dashboard refused: {_refusal(exc)}", file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Error: cannot reach the dashboard at {_dash_base()}: {exc.reason}",
              file=sys.stderr)
        sys.exit(2)
    if not key.get("sealed_root_key") or key.get("root_pub") != binding.get("root_pub"):
        print(f"Error: this node does not hold {args.slug}'s sealed org root "
              f"(the binding's root {binding.get('root_pub')}); only its founder "
              f"retires it. To forget it here: graph org remove {args.slug}",
              file=sys.stderr)
        sys.exit(1)
    print(f"  Retiring {args.slug}: registry {binding['registry_url']}, "
          f"org {binding['org_uuid']}")
    print(f"    The binding lapses on {binding['binding_expires_at']}; "
          "the name is reclaimable after.")
    print(f"    Any other machine that holds {args.slug}'s file and root renews it "
          f"at its own sign-on: run `graph org retire {args.slug}` there too.")
    _forget(args)


# ── argparse setup ──────────────────────────────────────────


def _wait_for_approval(approval_id: str, what: str) -> dict:
    """Hold the approval's GET until it has a result; Ctrl-C withdraws it."""
    import time
    import urllib.error

    from .link_cmd import _api_request

    try:
        while True:
            try:
                state = _api_request(
                    "GET", f"/api/approvals/{approval_id}?wait={_WAIT_SECONDS}")
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    print(f"Error: the dashboard refused the wait: {_refusal(exc)}",
                          file=sys.stderr)
                    sys.exit(2)
                time.sleep(2)  # a dashboard reloading answers 5xx for a moment
                continue
            except (urllib.error.URLError, OSError):
                time.sleep(2)
                continue
            if state.get("result") is not None:
                return state["result"]
    except KeyboardInterrupt:
        try:
            _api_request("POST", f"/api/approvals/{approval_id}/cancel", body={})
            how = "the request was withdrawn"
        except urllib.error.HTTPError as exc:
            how = (f"it was already approved; {what}" if exc.code == 409
                   else "the request could not be withdrawn")
        except Exception:
            how = "the request could not be withdrawn"
        print(f"  interrupted; {how}", file=sys.stderr)
        sys.exit(130)


def cmd_org_role_define(args) -> None:
    """Queue an ``org_role_define`` Central approval and wait for the role.

    A role, or a new version of one, is signed only by the organization
    root, in the operator's browser: the operator approves this request in
    Central and their dashboard runs the role ceremony the Members screen's
    role editor runs (ceremony/org-role.js ``defineRole``). No password
    reaches this command. The dashboard refuses, with its reason, a request
    the role editor would not accept, before it reaches Central.
    """
    import urllib.error

    from .link_cmd import _api_request, _dash_base

    request: dict = {"org_slug": args.org, "name": args.name,
                     "scope_set": list(args.scope or []), "new_version": bool(args.new_version)}
    if args.claim_requires is not None:
        request["claim_requires"] = args.claim_requires
    if args.threshold is not None:
        request["approver_threshold"] = args.threshold
    try:
        created = _api_request("POST", "/api/approvals",
                               body={"kind": "org_role_define", "request": request})
    except urllib.error.HTTPError as exc:
        print(f"Error: the dashboard refused the request: {_refusal(exc)}",
              file=sys.stderr)
        sys.exit(2)
    except urllib.error.URLError as exc:
        print(f"Error: cannot reach the dashboard at {_dash_base()}: {exc.reason}",
              file=sys.stderr)
        sys.exit(2)
    approval_id = created.get("id")
    if not approval_id:
        print("Error: the dashboard returned no approval id", file=sys.stderr)
        sys.exit(2)
    what = "a new version of" if args.new_version else "defining"
    print(f"  approval {approval_id} queued — waiting for the operator to approve "
          f"{what} {args.name!r} in {args.org!r} in Central (Ctrl-C withdraws it)",
          file=sys.stderr)

    result = _wait_for_approval(approval_id, "the role is being signed")
    if not result.get("approved"):
        print(f"Error: the request was {result.get('outcome') or 'declined'}; "
              "no role was defined", file=sys.stderr)
        sys.exit(1)
    execution = result.get("execution") or {}
    if not execution.get("ok"):
        print(f"Error: {execution.get('error') or 'the role was not defined'}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(execution, indent=2))
    print(f"  ✓ Role {execution['name']} v{execution['version']} defined in {execution['org']}  "
          f"event={str(execution.get('event_id') or '')[:12]}")


def attach_org_subparser(sub) -> None:
    """Wire up ``graph org ...`` subcommands."""
    p_org = sub.add_parser(
        "org", help="Org registry: per-org DB management (graph://d970d946-f95)",
    )
    org_sub = p_org.add_subparsers(dest="org_subcmd", required=True)

    # list
    p_list = org_sub.add_parser("list", help="Enumerate orgs")
    p_list.set_defaults(func=cmd_org_list)

    # show
    p_show = org_sub.add_parser(
        "show", help="Bootstrap row + autonomy.org#1 Setting for one org",
    )
    p_show.add_argument("slug")
    p_show.set_defaults(func=cmd_org_show)

    # create
    p_create = org_sub.add_parser(
        "create",
        help="Create an organization: queues a Central approval; the operator's "
             "approval runs the creation, no password here",
    )
    p_create.add_argument("slug")
    p_create.add_argument(
        "--type", default="shared", choices=VALID_ORG_TYPES,
        help="Org type (default: shared; the approval founds shared "
             "organizations and refuses the others with the reason)",
    )
    p_create.add_argument(
        "--identity",
        help="Optional path to a JSON/YAML autonomy.org#1 payload (name, color, ...)",
    )
    p_create.set_defaults(func=cmd_org_create)

    # role
    p_role = org_sub.add_parser(
        "role", help="Organization roles: queue a Central approval, signed in the operator's browser",
    )
    role_sub = p_role.add_subparsers(dest="org_role_subcmd", required=True)
    p_role_define = role_sub.add_parser(
        "define",
        help="Define a role, or a new version of one (--new-version): queues a Central "
             "approval; the operator's approval signs it with the organization root, "
             "no password here",
    )
    p_role_define.add_argument("--org", required=True, help="Organization slug")
    p_role_define.add_argument("--name", required=True,
                               help="Role name: lowercase letters, digits, '.', '_', '-'")
    p_role_define.add_argument(
        "--scope", action="append", default=[],
        help="A scope the role carries, from the scope catalog (repeatable; "
             "tools/dashboard/scope_catalog.py). The member baseline is added for you.",
    )
    p_role_define.add_argument(
        "--claim-requires", choices=["admin-ack", "sponsor", "self"], default=None,
        help="How people join it: admin-ack (after approval, the default), "
             "sponsor (the inviter approves), self (immediately, on a direct invitation)",
    )
    p_role_define.add_argument(
        "--threshold", type=int, default=None,
        help="Approvals needed to admit a joiner (admin-ack only; 1-16, default 1)",
    )
    p_role_define.add_argument(
        "--new-version", action="store_true",
        help="Replace the current version of an existing role for everyone who holds it",
    )
    p_role_define.set_defaults(func=cmd_org_role_define)

    # retrofit-ledgers
    p_retrofit = org_sub.add_parser(
        "retrofit-ledgers",
        help="Found the authority ledger for every org that lacks one "
             "(one-time, idempotent; keyless orgs get a sealed root first)",
    )
    p_retrofit.add_argument(
        "--password-stdin", action="store_true",
        help="Read the personal-identity password from stdin (first line).",
    )
    p_retrofit.add_argument(
        "--password-fd", type=int, default=None,
        help="Read the personal-identity password from this file descriptor.",
    )
    p_retrofit.set_defaults(func=cmd_org_retrofit_ledgers)

    # rename
    p_rename = org_sub.add_parser(
        "rename", help="Rename an org (move DB file + rewrite references)",
    )
    p_rename.add_argument("slug")
    p_rename.add_argument("new_slug")
    p_rename.set_defaults(func=cmd_org_rename)

    # remove
    p_remove = org_sub.add_parser(
        "remove", help="Delete an org's DB (refuses if Settings reference it)",
    )
    p_remove.add_argument("slug")
    p_remove.add_argument(
        "--force", action="store_true",
        help="Delete even when peer-org Settings reference the slug",
    )
    p_remove.add_argument(
        "--everywhere", action="store_true",
        help="Also remove the org's rows outside its file (storage delegate and "
             "its vault key, which fleet sync removes on every machine; this "
             "machine's serving credential)",
    )
    p_remove.set_defaults(func=cmd_org_remove)

    # retire
    p_retire = org_sub.add_parser(
        "retire", help="Founder: let the registry binding lapse, then forget the org here",
    )
    p_retire.add_argument("slug")
    p_retire.add_argument(
        "--force", action="store_true",
        help="Forget even when peer-org Settings reference the slug",
    )
    p_retire.add_argument(
        "--everywhere", action="store_true",
        help="Also remove the org's rows outside its file (as graph org remove)",
    )
    p_retire.set_defaults(func=cmd_org_retire)
