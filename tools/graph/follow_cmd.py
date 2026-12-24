"""``graph follow add|for|list|status|remove`` — the follower's local management
of the organizations this node mirrors read-only.

A follow is a per-operator declaration (``autonomy.org.follow#1``, home
``personal``) plus a local read-only mirror ``data/orgs/<slug>.db`` the
credential-free follow loop fills from the org's standing ``org:follow`` public
link (design of record graph://5f2f5a49-00d §10.4). These verbs are inherently
local — they create and drop mirror files on this node — so they act on the
local stores directly rather than through the dashboard API.

``graph follow publish`` (the org side) lives in ``link_cmd``; this module is
the *follower* side.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


#: While nobody who follows is answered (link_serving.FOLLOWS_PAUSED), what
#: ``publish`` and ``add`` say instead of asking for or making anything; the
#: guide 8cf067e3-ca3 says it too. Empty again once following is switched on.
SWITCHED_OFF = ("Following another organization isn't switched on in this version. "
                "It comes with a later update.")


def _fail(msg: str):
    print(f"✗ {msg}", file=sys.stderr)
    sys.exit(1)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _split_link_url(url: str) -> tuple[str, str, str, str]:
    """Split a published ``org:follow`` link into
    ``(registry_base, rendezvous, token, link_pub)``.

    ``url`` is ``https://host[:port]/l/<token>#<fragment_key>``. The fragment is
    the link's public key (the whole authentication); the base + ``/l/<token>``
    is the rendezvous; the base is the registry/relay origin the envelope is
    fetched from.
    """
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        _fail(f"not a link URL: {url!r}")
    fragment = parts.fragment.strip()
    if not fragment:
        _fail(
            "the link URL carries no #fragment key — paste it exactly as "
            "published, bare, with nothing selected around it"
        )
    # The published URL carries the key as unpadded base64url (43 chars);
    # the follow row and the viewer handshake use 64 hex. One normalizer,
    # shared with the first-run seed, so both forms are accepted.
    from tools.graph.schemas.org_follow import normalize_link_pub

    try:
        link_pub = normalize_link_pub(fragment)
    except ValueError as exc:
        _fail(f"the link URL's #fragment is not a channel key ({exc})")
    path = parts.path.rstrip("/")
    token = path.rsplit("/", 1)[-1] if path else ""
    if not token:
        _fail(f"the link URL names no token: {url!r}")
    registry_base = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
    rendezvous = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
    return registry_base, rendezvous, token, link_pub


def _fetch_envelope(registry_base: str, token: str, *, timeout: float = 30.0) -> dict:
    """GET the link envelope (``/v1/links/{token}/envelope``): the org uuid,
    target type and meta the follow row needs. Module-level so tests swap it."""
    url = f"{registry_base.rstrip('/')}/v1/links/{token}/envelope"
    ctx = ssl.create_default_context()
    if os.environ.get("AUTONOMY_INSECURE_TLS"):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        _fail(f"link envelope fetch failed ({exc.code}): the link may be "
              f"unknown, expired or revoked")
    except Exception as exc:  # noqa: BLE001
        _fail(f"could not reach the link's registry at {registry_base}: {exc}")
    try:
        return json.loads(body)
    except ValueError:
        _fail("link envelope response was not JSON")


def _local_org_id(slug: str) -> str | None:
    """The ``orgs.id`` of the local database at ``data/orgs/<slug>.db``.

    Read-only, best effort: returns ``None`` when the file is absent, holds no
    ``orgs`` row, or cannot be opened. Used to detect a slug collision before
    writing a follow row (D7)."""
    import sqlite3

    from tools.graph.db import _org_db_path

    path = Path(_org_db_path(slug))
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    except Exception:
        return None
    try:
        row = conn.execute("SELECT id FROM orgs LIMIT 1").fetchone()
        return str(row[0]) if row and row[0] is not None else None
    except Exception:
        return None
    finally:
        conn.close()


def _organizations_for(names: list[str] | None) -> list[str]:
    """The follow row's ``organizations`` from what ``--for`` named."""
    from tools.graph.db import is_followed_org

    if not names:
        _fail("say which of your organizations see it: --for <org> (repeat it "
              "for several), --for personal, or --for all")
    if "all" in names:
        return ["*"]
    out: list[str] = []
    for name in names:
        entry = name if name == "personal" else _local_org_id(name)
        if entry is None or is_followed_org(name):
            _fail(f"{name!r} is not one of your organizations on this machine")
        if entry not in out:
            out.append(entry)
    return out


def _organization_names(payload: dict) -> str:
    """Who sees a followed organization, in words."""
    from tools.graph.cross_org import _platform_follow, list_org_slugs

    entries = payload.get("organizations")
    if entries is None and _platform_follow() == (
            payload.get("org_uuid"), payload.get("link_pub")):
        entries = ["*"]
    if not entries:
        return "nobody (graph follow for <slug> --for <org>)"
    if "*" in entries:
        return "every organization"
    names = {_local_org_id(slug): slug for slug in list_org_slugs()}
    return ", ".join(names.get(e, e) for e in entries)


def cmd_follow_for(args) -> None:
    """graph follow for <slug> --for <org> — change whose sessions see it."""
    from tools.graph import settings_ops
    from tools.graph.schemas.org_follow import (
        ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID,
    )

    member = next((m for m in _follow_rows() if m.key == args.target), None)
    if member is None:
        _fail(f"not following {args.target!r}")
    payload = {**member.payload,
               "organizations": _organizations_for(getattr(args, "for_orgs", None))}
    try:
        settings_ops.upsert_by_key(
            ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, args.target, payload, org=None)
    except Exception as exc:  # noqa: BLE001
        _fail(f"could not write the follow row: {exc}")
    print(f"✓ {args.target} is visible to: {_organization_names(payload)}")


def cmd_follow_add(args) -> None:
    """graph follow add <url> --for <org>

    Follow an organization's public surface. Fetches the link envelope for the
    org's identity, writes the ``autonomy.org.follow#1`` row, creates the local
    read-only mirror, and lets the follow loop pull it (it fills within the
    poll cadence)."""
    from tools.graph import settings_ops
    from tools.graph.schemas.org_follow import (
        ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID,
    )

    url = args.target
    registry_base, rendezvous, token, link_pub = _split_link_url(url)
    envelope = _fetch_envelope(registry_base, token)
    if envelope.get("target_type") != "org:follow":
        _fail(
            f"that link is a {envelope.get('target_type')!r} link, not an "
            f"org:follow link — only org:follow links can be followed"
        )
    org_uuid = envelope.get("org")
    meta = envelope.get("meta") or {}
    published = meta.get("org") if isinstance(meta, dict) else None
    if not org_uuid or not isinstance(org_uuid, str):
        _fail("link envelope carried no org uuid")
    from tools.graph import org_ops

    explicit = getattr(args, "as_slug", None)
    if isinstance(explicit, str) and explicit:
        # The operator's own name for the mirror: taken exactly, and the
        # collision guard below refuses it rather than renaming it.
        slug = explicit
    elif isinstance(published, str) and published:
        # The envelope names the org slug (auto-iyxik), but it is the
        # PUBLISHER's claim: name the mirror the way the join path names a
        # joined org, keyed by the org's uuid (an existing local org of this
        # uuid keeps its slug; a different org holding the name disambiguates
        # with the uuid prefix; reserved names are skipped).
        try:
            slug = org_ops.local_slug_for_org(published, org_uuid)
        except Exception as exc:  # noqa: BLE001
            _fail(f"could not name a local mirror for {published!r} ({exc})")
    else:
        # A link published before its org republished carries no slug.
        _fail(
            "the link envelope names no org slug; pass --as <slug> to name "
            "the local mirror (data/orgs/<slug>.db), e.g. --as autonomy"
        )

    try:
        org_ops._validate_slug(slug)
    except Exception as exc:  # noqa: BLE001
        _fail(f"{slug!r} is not a valid org slug ({exc})")

    # Slug collision guard (D7, graph://5f2f5a49-00d §10.4/§10.8): the mirror
    # lives at data/orgs/<slug>.db. If a LOCAL organization of a DIFFERENT id
    # already owns that slug, following would either clobber it or be refused
    # downstream — refuse here, up front, naming BOTH ids so the operator can
    # resolve the collision before any follow row is written.
    local_id = _local_org_id(slug)
    if local_id is not None and local_id != org_uuid:
        _fail(
            f"cannot follow {slug!r}: a local organization named {slug!r} "
            f"already exists with a different id — local orgs.id {local_id}, "
            f"but this follow names org_uuid {org_uuid}. Resolve the slug "
            f"collision before following (graph://5f2f5a49-00d D7)."
        )

    from tools.graph.cross_org import _platform_follow

    wanted = getattr(args, "for_orgs", None)
    if not wanted and _platform_follow() == (org_uuid, link_pub):
        wanted = ["all"]
    payload = {
        "organizations": _organizations_for(wanted),
        "org_uuid": org_uuid,
        "rendezvous": rendezvous,
        "link_pub": link_pub,
        "registry_url": registry_base,
        "enabled": True,
        "added_at": _now_iso(),
    }
    try:
        settings_ops.upsert_by_key(
            ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, slug, payload, org=None,
        )
    except Exception as exc:  # noqa: BLE001
        _fail(f"could not write the follow row: {exc}")

    # Create the mirror now so it is readable immediately; the follow loop
    # fills it. A slug collision (a local org of a different id) is refused
    # here with both ids named.
    try:
        from tools.network.fleet_sync_scheduler import materialize_follow_scopes

        created = materialize_follow_scopes()
    except Exception as exc:  # noqa: BLE001
        created = []
        print(f"  (mirror creation deferred: {exc})", file=sys.stderr)

    print(f"✓ following {slug} ({org_uuid})")
    print(f"  visible to: {_organization_names(payload)}")
    if slug in created:
        print(f"  created mirror data/orgs/{slug}.db — the follow loop will "
              f"fill it from the org's public surface")
    else:
        print("  mirror already present; the follow loop keeps it current")


def _follow_rows() -> list:
    from tools.graph import settings_ops
    from tools.graph.schemas.org_follow import (
        ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID,
    )

    members = settings_ops.read_set(
        ORG_FOLLOW_SET_ID, org=None, peers=[],
        target_revision=ORG_FOLLOW_REVISION,
    )
    return sorted(members, key=lambda m: m.key)


def cmd_follow_list(args) -> None:
    """graph follow list — the organizations this node follows."""
    rows = _follow_rows()
    if not rows:
        print("  not following any organization")
        return
    for m in rows:
        p = m.payload or {}
        state = "enabled" if p.get("enabled") else "disabled"
        print(f"  {m.key}  [{state}]")
        print(f"    org_uuid: {p.get('org_uuid')}")
        print(f"    rendezvous: {p.get('rendezvous')}")
        print(f"    added: {p.get('added_at')}")
        print(f"    visible to: {_organization_names(p)}")


def _mirror_summary(slug: str) -> dict:
    """The mirror's cursor, public row count and last status, read-only."""
    from tools.graph.db import GraphDB, _org_db_path
    from tools.network.fleet_sync import follow_mirror

    path = _org_db_path(slug)
    out: dict = {"exists": Path(path).exists()}
    if not out["exists"]:
        return out
    try:
        db = GraphDB(path, mode="ro")
    except Exception:
        return out
    try:
        conn = db.conn
        cur = follow_mirror.read_follow_cursor(conn)
        out["cursor"] = cur[1] if cur else None
        out["genesis"] = cur[0] if cur else None
        out["status"] = follow_mirror.read_follow_status(conn)
        try:
            out["rows"] = conn.execute(
                "SELECT count(*) FROM sources WHERE publication_state IN "
                "('published','canonical')"
            ).fetchone()[0]
        except Exception:
            out["rows"] = None
    finally:
        db.close()
    return out


def cmd_follow_status(args) -> None:
    """graph follow status — last pull, row count and projection per follow."""
    rows = _follow_rows()
    if not rows:
        print("  not following any organization")
        return
    for m in rows:
        p = m.payload or {}
        summary = _mirror_summary(m.key)
        print(f"  {m.key}")
        if not summary.get("exists"):
            print("    mirror: not yet created")
            continue
        rows_n = summary.get("rows")
        cursor = summary.get("cursor")
        print(f"    projection: public   rows: {rows_n}   cursor: {cursor}")
        status = summary.get("status")
        if not status or not status.get("at"):
            print("    last pull: never")
            continue
        at = status.get("at")
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at else "?"
        outcome = status.get("outcome")
        if outcome == "ok":
            print(f"    last pull: ok at {when}")
        elif outcome == "unreachable":
            print(f"    unreachable since {when}: {status.get('error') or ''}")
        else:
            retry = status.get("retry_after")
            retry_when = (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(retry))
                if retry else "?"
            )
            print(f"    last refusal: {status.get('refusal') or outcome} at "
                  f"{when}; retry after {retry_when}")


def cmd_follow_remove(args) -> None:
    """graph follow remove <slug> [--keep-mirror] — stop following an org."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB, _org_db_path

    slug = args.target
    rows = _follow_rows()
    member = next((m for m in rows if m.key == slug), None)
    if member is None:
        _fail(f"not following {slug!r}")
    try:
        settings_ops.deprecate_setting(member.id, org=None)
    except Exception as exc:  # noqa: BLE001
        _fail(f"could not drop the follow row: {exc}")

    if getattr(args, "keep_mirror", False):
        print(f"✓ stopped following {slug} (mirror kept, read-only)")
        return

    path = Path(_org_db_path(slug))
    with_removed = False
    if path.exists():
        try:
            GraphDB.close_pooled_path(path)
        except Exception:
            pass
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(path) + suffix)
            try:
                candidate.unlink()
                with_removed = with_removed or (suffix == "")
            except FileNotFoundError:
                continue
            except Exception as exc:  # noqa: BLE001
                print(f"  (could not remove {candidate.name}: {exc})",
                      file=sys.stderr)
    # Without the live notes, back to the guides that come with the software.
    from tools.graph import platform_guides
    if slug == platform_guides._autonomy()[0]:
        platform_guides.install_quietly()
    print(f"✓ stopped following {slug}" + (
        " and removed its mirror" if with_removed else ""))
