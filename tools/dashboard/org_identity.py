"""Org identity resolver — three-level fallback cascade.

Implements the design from ``graph://497cdc20-d43``: render an org's visual
identity (name, byline, color, favicon) by cascading per-field through

    1. operator-local override   (org overrides via ``workspace_settings.load_org_overrides()``, from ``autonomy.org#1``)
    2. subscribed canonical      (the org's own graph.db, post auto-hoi4)
    3. generated fallback        (deterministic from slug)

The cascade is per-field, not all-or-nothing: setting only ``color`` for
``anchore`` keeps generated ``name`` and ``favicon``. Stage 1 collapses
the canonical layer to the empty dict — the slot is wired so federation
(``auto-hoi4``) lands additively without changing call-sites.

Sessions don't carry an org slug today; they carry a ``project`` field
that is either a workspace id (``widgets-ng``) or an org slug
(``autonomy``). :func:`session_org_slug` normalises that.
"""

from __future__ import annotations

import functools

import hashlib
from functools import lru_cache
from typing import Any

from agents import workspace_settings

# Curated palette — 16 distinct, accessible colours that read on the
# dashboard's #0f172a background. Ordered to maximise visual distance
# between adjacent slots so hash collisions on neighbouring slugs are
# still distinguishable.
_PALETTE: tuple[str, ...] = (
    "#E63946", "#F77F00", "#FCBF49", "#06A77D",
    "#2A9D8F", "#118AB2", "#264653", "#6C63FF",
    "#9D4EDD", "#E07A5F", "#3D5A80", "#81B29A",
    "#F4A261", "#E76F51", "#588157", "#A4036F",
)

UNKNOWN_SLUG = "unknown"

#: The special organization slug reserved for the person themselves. Host
#: sessions and the graph's own-repo mapping resolve here (see
#: :func:`session_org_slug`). Its resolved identity is the ONLY one that
#: overlays the mutable Personal profile (auto-vlt7j.3).
PERSONAL_SLUG = "personal"

# Neutral gray painted behind the "?" glyph when the org is unresolved
# (legacy sessions with path-derived project junk, missing project field).
UNRESOLVED_COLOR = "#4b5563"

# Known path-derived patterns that should resolve to the autonomy org.
# Path-derived because the session ingester hasn't written a
# .session_meta.json for every session (dashboard-container mounts,
# host sessions running inside the autonomy repo dir), so `project`
# falls back to the parent directory name with separators rewritten.
_AUTONOMY_PATH_PATTERNS: tuple[str, ...] = (
    "-workspace-repo",                  # dashboard container mount
)


# Personal-profile projection freshness (auto-vlt7j.3).
#
# ``resolve_org_identity(PERSONAL_SLUG)`` overlays the effective Personal
# profile (display name, initials, photo URL) onto the resolved identity.
# That profile is a SECOND mutable input to the ``personal`` entry, independent
# of the ``autonomy.org`` overrides the main cascade keys on. It gets its own
# monotonic generation, mixed into the ``_identity_cached`` key for the
# ``personal`` slug ONLY (non-personal slugs always pass ``0``), so a Personal
# profile mutation moves the ``personal`` cache key without disturbing any other
# org's cached identity. Personal-profile mutators call
# :func:`invalidate_personal_identity` after a successful write; keying on the
# counter (rather than a registered flush callback) means a new mutation site
# cannot leave DB I/O stranded behind a permanently stale key.
_personal_generation: int = 0


def personal_identity_generation() -> int:
    """Monotonic counter identifying the current Personal-profile snapshot."""
    return _personal_generation


def invalidate_personal_identity() -> None:
    """Advance the Personal-profile generation so the next
    ``resolve_org_identity(PERSONAL_SLUG)`` rebuilds with the just-written
    profile. Only the ``personal`` cache key mixes this counter in, so no other
    org identity is invalidated and no process restart is required."""
    global _personal_generation
    _personal_generation += 1


def _hash_color(slug: str) -> str:
    """Pick a stable palette colour from the slug's blake2b hash."""
    digest = hashlib.blake2b(slug.encode("utf-8"), digest_size=4).digest()
    idx = int.from_bytes(digest, "big") % len(_PALETTE)
    return _PALETTE[idx]


def _initial(name_or_slug: str) -> str:
    """First alphanumeric character, uppercased. Returns '?' if none found.

    Skips non-alphanumeric characters so path-derived junk like
    ``-workspace-repo`` yields ``"?"`` rather than ``"-"``.
    """
    for ch in name_or_slug:
        if ch.isalnum():
            return ch.upper()
    return "?"


def _generated_identity(slug: str) -> dict[str, str]:
    """Deterministic identity for orgs with no override and no canonical."""
    color = _hash_color(slug or UNKNOWN_SLUG)
    return {
        "name": slug or UNKNOWN_SLUG,
        "color": color,
        "initial": _initial(slug or UNKNOWN_SLUG),
    }


def _canonical_identity(slug: str) -> dict[str, Any]:
    """Identity published by the org itself.

    Stage 1: empty. Once the federation read layer ships (``auto-hoi4``)
    this fetches from the subscribed org's own graph.db, with a local
    cache under ``data/org-cache/<uuid>/``.
    """
    # TODO(auto-hoi4): pull from subscribed org graph.db; cache under
    # data/org-cache/<uuid>/. See graph://497cdc20-d43.
    return {}


def resolve_org_identity(slug: str | None) -> dict[str, Any]:
    """Resolve the visual identity for ``slug`` via the three-level cascade.

    Returns a dict with stable keys:

        slug      — the input slug, normalised (empty → "unknown")
        name      — display name
        byline    — short tagline (may be empty string)
        color     — hex CSS colour for the org indicator background
        favicon   — the compact square icon: the portable ``icon_data_uri``
                    when present, else the legacy path/URL, else ``None``
                    (renderer paints ``initial`` on a circle of ``color``)
        icon_data_uri — the org's own bounded ``data:`` URI icon, or ``None``
        initial   — single uppercase character for the no-favicon case
        resolved  — ``True`` when the slug is a real org (anything other
                    than ``UNKNOWN_SLUG``); ``False`` for legacy / unknown
                    sessions, in which case the renderer paints ``?`` on
                    neutral gray.

    Per-field cascade — operator override → canonical → generated. An
    empty string in an override is treated as "no value" (falls through);
    use null/omit to be explicit.
    """
    slug = (slug or "").strip() or UNKNOWN_SLUG
    # Cached per (slug, override-generation). This is called once per rendered
    # session row and there are only ever a handful of orgs — a recent-sessions
    # build was observed making 3,043 calls with ONE distinct slug, each redoing
    # the full cascade below (load_org_overrides -> _ensure_cache_context ->
    # _orgs_root -> resolve_orgs_root, ~5 os.environ lookups apiece).
    # The generation is part of the key rather than a registered invalidation
    # callback so that a NEW override-invalidation site cannot forget to notify
    # this cache: the counter moves and the key moves with it.
    # A copy is returned so a caller that mutates the dict (rows stash it under
    # row["org"]) cannot poison the shared entry.
    #
    # The ``personal`` slug carries a SECOND mutable input — the Personal
    # profile overlay — so its own generation joins the key for that slug only.
    # Every other slug passes ``0``, leaving their cache entries untouched when
    # the Personal profile changes.
    personal_gen = _personal_generation if slug == PERSONAL_SLUG else 0
    return dict(_identity_cached(
        slug, workspace_settings.overrides_generation(), personal_gen))


@lru_cache(maxsize=256)
def _identity_cached(slug: str, _generation: int, _personal_gen: int = 0) -> dict[str, Any]:
    """Build one org's identity. ``_generation`` participates in the cache key
    only — see :func:`agents.workspace_settings.overrides_generation`.
    ``_personal_gen`` is the Personal-profile generation (see
    :func:`invalidate_personal_identity`); it is non-zero only for the
    ``personal`` slug and, like ``_generation``, only ever keys the cache.

    NOTE: when ``_canonical_identity`` stops being a stub (auto-hoi4, federated
    identity fetched from the subscribed org's own graph.db), it becomes a
    SECOND mutable input to this cascade and will need its own contribution to
    the cache key — the override generation alone will no longer be sufficient.
    """
    if slug == UNKNOWN_SLUG:
        return {
            "slug": slug,
            "name": slug,
            "byline": "",
            "color": UNRESOLVED_COLOR,
            "favicon": None,
            "icon_data_uri": None,
            "initial": "?",
            "resolved": False,
        }

    overrides = workspace_settings.load_org_overrides()
    override = overrides.get(slug)
    canonical = _canonical_identity(slug)
    generated = _generated_identity(slug)

    def pick(field: str, default: Any) -> Any:
        if override is not None:
            value = getattr(override, field, None)
            if value:
                return value
        canon_value = canonical.get(field)
        if canon_value:
            return canon_value
        return default

    name = pick("name", generated["name"])
    color = pick("color", generated["color"])
    byline = pick("byline", "")

    # Portable compact icon (auto-j1y0z): the org's own bounded ``data:`` URI
    # is the preferred compact presentation. Legacy ``favicon`` (a path/URL)
    # remains a read-compatible fallback during migration. The resolved
    # ``favicon`` slot every downstream consumer already reads prefers the
    # portable URI so it flows through unchanged; ``icon_data_uri`` is also
    # surfaced explicitly for callers that want the portable value directly.
    icon_data_uri = pick("icon_data_uri", None)
    favicon = icon_data_uri or pick("favicon", None)

    identity = {
        "slug": slug,
        "name": name,
        "byline": byline,
        "color": color,
        "favicon": favicon,
        "icon_data_uri": icon_data_uri,
        "initial": _initial(name),
        "resolved": True,
    }
    if slug == PERSONAL_SLUG:
        _overlay_personal_profile(identity)
    return identity


def _overlay_personal_profile(identity: dict[str, Any]) -> None:
    """Overlay the effective Personal profile onto the resolved ``personal``
    identity, in place (auto-vlt7j.3).

    The person, not generic ``Personal`` / ``P`` branding, is what every
    ``personal``-scoped consumer should show. This is the single shared seam
    where that projection happens; ``resolve_session_org`` and every downstream
    consumer receive it unchanged.

    Cascade, per ``graph://4f9e881c-a9`` §7:

      * No personal identity at all (no stored profile AND no personal root) →
        leave ``identity`` as the seeded/generated ``personal`` result
        (``name``/``P``/no-avatar).
      * A personal identity — either the service's unpersisted root-name
        baseline or a stored profile row — replaces ``name`` with the effective
        display name (when present), ``initial`` with the explicit-or-derived
        Personal initials (when present), and, when a photo is set, ``favicon``
        with the photo's same-origin attachment URL (``icon_data_uri`` stays
        ``None``: the Personal photo is the attachment, never an inline icon).

    Slug, color, byline, ``resolved``, and every other field are preserved. When
    the avatar is absent or removed, no unrelated branding is cleared and the
    effective Personal initials render. A read never writes (the service's
    baseline is unpersisted), and any failure degrades to the base identity so a
    profile-store hiccup can never break host-session rendering.
    """
    try:
        from tools.dashboard import personal_profile

        effective = personal_profile.get_effective_profile()
        if effective is None:
            return
        display_name = (effective.get("display_name") or "").strip()
        if display_name:
            identity["name"] = display_name
        initials = personal_profile.effective_initials(
            effective.get("display_name") or "", effective.get("initials"),
        )
        if initials:
            identity["initial"] = initials
        avatar = personal_profile.avatar_url(effective.get("avatar_attachment_id"))
        if avatar:
            identity["favicon"] = avatar
    except Exception:  # pragma: no cover - defensive
        # A profile-store read failure must never break identity resolution for
        # host sessions; fall back to the base ``personal`` identity.
        import logging

        logging.getLogger(__name__).warning(
            "personal profile overlay failed; using base identity",
            exc_info=True,
        )


_LEGACY_PATH_ORG = "autonomy"


@functools.lru_cache(maxsize=1)
def _legacy_path_org_exists() -> bool:
    """Cached: session_org_slug runs per session in list views, and an org
    appearing or vanishing is a reload-scale event."""
    try:
        from tools.graph import org_ops
        return org_ops.get_org(_LEGACY_PATH_ORG) is not None
    except Exception:
        return False


def session_org_slug(session: dict) -> str:
    """Derive an org slug from a session payload.

    Sessions carry a ``project`` field whose meaning has shifted with
    schema evolution:

      * Container sessions registered through the dispatcher store the
        workspace id (``enterprise``, ``widgets-ng``).
      * Sessions ingested from graph.db sources store the workspace's
        ``graph_project`` (the org slug — ``anchore``, ``autonomy``).
      * Recent-sessions output wraps the value in brackets (``[autonomy]``).

    We strip the brackets, then map workspace ids to their owning org
    via ``project_config``. Unknown values pass through as the slug
    itself so the generated fallback still gives a stable colour.
    """
    # The org the launcher stamped on the session's token is the record of
    # whom it acts for (E12), so every reader agrees with it. A private
    # group's workspace records "personal" (graph://912cc9da-fb3 D5), which
    # its workspace id must never be mapped back out of. A row minted before
    # the org column says nothing, and the mapping below decides; a token
    # store that cannot be read leaves the session unknown, never an org's.
    try:
        recorded = recorded_session_org(session)
    except Exception:
        return UNKNOWN_SLUG
    if recorded:
        return recorded
    # Dispatch and librarian runs register the org they were launched in
    # (agents.dispatcher._run_org); one with no project belongs to personal,
    # never a literal org (auto-2v6ay.2, D5). This must come before the
    # empty-raw guard, which would otherwise paint "?".
    session_type = session.get("session_type") or session.get("type")
    if session_type in ("dispatch", "librarian") and not str(
            session.get("project") or "").strip().strip("[]").strip():
        return "personal"
    # Host terminals have no real organization; they file and render as
    # personal (operator ruling 2026-08-31, superseding the earlier
    # "only host sessions should lack an org" contract that painted "?").
    # Matches the graph-side rule: the node's own repo maps to personal.
    if session_type == "host":
        return "personal"
    raw = session.get("project") or ""
    if isinstance(raw, str):
        raw = raw.strip().strip("[]").strip()
    if not raw:
        return UNKNOWN_SLUG
    # Path-derived project values ("-workspace-repo", the dashboard
    # container's cwd, and "…-workspace-autonomy" host checkouts) are what
    # rows registered before auto-2v6ay.2 carry; runs now register their real
    # org. On the deployment that wrote them they identify as autonomy -- a
    # deliberate, allowlisted literal, taken only where that org exists. Any
    # other node files them under personal, never under an org it lacks (D5).
    if raw in _AUTONOMY_PATH_PATTERNS or raw.endswith("-workspace-autonomy"):
        return _LEGACY_PATH_ORG if _legacy_path_org_exists() else "personal"
    # Other path-derived ingest junk never identifies an org. Treat it
    # as unresolved so the renderer paints "?".
    if raw.startswith("-"):
        return UNKNOWN_SLUG
    try:
        workspace = workspace_settings.get_workspace(raw)
        return workspace.graph_project
    except KeyError:
        return raw


def recorded_session_org(session: dict) -> str | None:
    """The org a launched session's token was minted for, or None when the
    session names no tmux session, has no token, or its token predates the
    org column. Raises when the token store cannot be read."""
    tmux_name = session.get("tmux_name")
    if not isinstance(tmux_name, str) or not tmux_name:
        return None
    from tools.dashboard.dao import auth_db

    org = auth_db.org_for_session(tmux_name)
    return org if isinstance(org, str) and org.strip() else None


def resolve_session_org(session: dict) -> dict[str, Any]:
    """Convenience: resolve identity for the org owning ``session``."""
    return resolve_org_identity(session_org_slug(session))
