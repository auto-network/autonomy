"""Pydantic schema for ``plugin.yaml`` manifests.

A manifest is data, not code. The loader can enumerate and validate
manifests without importing any plugin Python — entrypoints carry
``module:attr`` strings that are only resolved for plugins that survive
the enable filter.
"""
from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


# The substrate API version this dashboard supports. Plugins declare the
# version they target; mismatched versions are skipped at discovery.
SUBSTRATE_API_VERSION = 1


class PluginAssets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str
    script: str
    style: Optional[str] = None


class PluginNav(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    # A plugin may belong in a contextual shell launcher instead of the
    # always-visible sidebar.  The shell consumes these generic hints; it
    # never needs to know which product plugin supplied them.
    sidebar: bool = True
    identity_menu: bool = False
    identity_detail: Optional[str] = None


class PluginVoice(BaseModel):
    """Voice surfaces an active plugin is allowed to replace.

    These are declarations of capability, not an always-on claim.  A plugin
    still acquires a route-scoped lease from ``Autonomy.voice.claimSurface``
    while its Alpine root is mounted.
    """

    model_config = ConfigDict(extra="forbid")
    live_transcript: bool = False
    replace_caption: bool = False
    replace_controls: bool = False


class PluginFrontend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alpine_root: str
    voice: PluginVoice = Field(default_factory=PluginVoice)


class PluginCapability(BaseModel):
    """Capability implementation whose deterministic UI this plugin is."""

    model_config = ConfigDict(extra="forbid")
    contract: str = Field(min_length=1)
    implementation: str = Field(min_length=1)


class PluginEntrypoints(BaseModel):
    """All entrypoint fields are independent and optional."""
    model_config = ConfigDict(extra="forbid")
    api: Optional[str] = None
    # ``module:attr`` resolving to a ``register(subparsers)`` callable;
    # mounted into the ``graph`` CLI while the plugin is enabled
    # (tools/graph/plugin_cli.py — deliberately validated here but
    # imported there without pydantic).
    cli: Optional[str] = None
    badge_counter: Optional[str] = None
    # Optional batched callback for session-card / session-viewer chrome.
    # Signature: ``(session_ids: list[str], request: Request) ->
    # dict[str, list[descriptor]]``. The plugin owns relationship lookup and
    # authorization; the substrate only normalizes and renders descriptors.
    session_contributions: Optional[str] = None
    schemas: Optional[List[str]] = None
    # ``module:attr`` resolving to a callable that returns an iterable of
    # zero-argument coroutine factories (auto-jjqct). The substrate's
    # PluginBackgroundSupervisor owns their lifecycle: started while the
    # plugin is enabled, cancelled when it is disabled or at shutdown,
    # restarted with bounded backoff when one crashes. Plugins never
    # create their own lifespan tasks.
    background: Optional[str] = None
    # Each entry is a bare module path — the loader imports it for the
    # ``register_action(...)`` side effect at module top-level. No attribute
    # is resolved; the registry is the contract.
    actions: Optional[List[str]] = None
    # Each entry is a bare module path, imported for its ``@live_source``
    # registrations (tools/dashboard/live_sources.py): named functions that
    # turn data the plugin already has into a live percentage.
    live_sources: Optional[List[str]] = None


class PluginSettingDeclaration(BaseModel):
    """A graph Setting bundled with a plugin and owned by its lifecycle."""
    model_config = ConfigDict(extra="forbid")

    set_id: str
    schema_revision: int
    key: str
    state: str = "canonical"
    payload: Optional[dict[str, Any]] = None
    payload_file: Optional[str] = None
    uninstall: str = "deprecate_if_unchanged"

    @model_validator(mode="after")
    def _validate_payload_source(self):
        if (self.payload is None) == (self.payload_file is None):
            raise ValueError("exactly one of payload or payload_file is required")
        if self.state not in {"raw", "curated", "published", "canonical"}:
            raise ValueError("state must be raw, curated, published, or canonical")
        if self.uninstall not in {"deprecate_if_unchanged", "leave"}:
            raise ValueError("uninstall must be deprecate_if_unchanged or leave")
        return self


class PluginManifest(BaseModel):
    """Validated shape of a ``plugin.yaml`` file."""
    model_config = ConfigDict(extra="forbid")

    id: str
    api_version: int
    # Where the plugin's DECLARED Settings install, never a literal org
    # (auto-2v6ay.2, operator decision D5): ``personal`` keeps them in the
    # operator's own store; ``every`` installs them into every shared org this
    # node holds plus personal. Toggle rows always live in PLUGIN_TOGGLE_ORG
    # (personal) and action handlers fire for every org. An operator narrows
    # a plugin to one org by writing ``org: <slug>`` into its toggle payload.
    org: str
    # A plugin with a page declares all four of paths, assets, nav and
    # frontend. A plugin that only carries Settings rows declares none of
    # them and registers no route, fragment or nav entry.
    paths: List[str] = Field(default_factory=list)
    assets: Optional[PluginAssets] = None
    nav: Optional[PluginNav] = None
    frontend: Optional[PluginFrontend] = None
    # Voice for a plugin whose surface the app itself opens (the front page at
    # /summary) rather than as a plugin page. A plugin with a page declares it
    # under ``frontend``.
    voice: Optional[PluginVoice] = None
    # Optional direct link from a deterministic dashboard projection to the
    # workspace capability that supplies its agent-facing tools and primer.
    capability: Optional[PluginCapability] = None
    entrypoints: PluginEntrypoints = Field(default_factory=PluginEntrypoints)
    # Graph Settings installed/reconciled as part of plugin lifecycle.
    settings: List[PluginSettingDeclaration] = Field(default_factory=list)
    # Bootstrap default for when no `dashboard.plugin#1` Setting row
    # exists yet. Plugins that should ship dormant (operator opts in)
    # set this to false; the directory-name convention (``_``-prefix)
    # still applies as a fallback so existing samples keep working.
    default_enabled: Optional[bool] = None
    # Optional agent-facing documentation, path relative to the plugin
    # directory (convention: SKILL.md). When set, the file is embedded
    # into the workspace primer's "Dashboard Apps" section for every
    # session while the plugin is enabled, and served at
    # GET /api/plugins/{id}/skill.
    skill: Optional[str] = None
    # Organizations whose sessions get the skill in their primer; None = all.
    # For a plugin whose instructions only hold where it is live (the summary
    # page shows only some organizations).
    skill_orgs: Optional[List[str]] = None
    # The same where the plugin decides it while it runs: "module:function",
    # which returns the organizations. One that fails gives the skill to nobody.
    skill_orgs_from: Optional[str] = None
    # The page (its ``paths`` and its ``/pages/<id>`` fragment) opens for a
    # valid session bearer, not only the operator's cookie, so an agent can
    # point a browser at what it made. Only for a page whose shell carries no
    # data: everything it shows comes from this plugin's API, which must scope
    # every read to the caller's organization.
    agent_pages: bool = False

    @property
    def has_page(self) -> bool:
        return bool(self.paths)

    @model_validator(mode="after")
    def _validate_page_fields(self):
        page = (bool(self.paths), self.assets is not None,
                self.nav is not None, self.frontend is not None)
        if any(page) and not all(page):
            raise ValueError(
                "a plugin with a page declares paths, assets, nav and "
                "frontend together; a Settings-only plugin declares none"
            )
        if self.voice is not None and self.frontend is not None:
            raise ValueError("a plugin with a page declares voice under frontend")
        if self.agent_pages and not self.paths:
            raise ValueError("agent_pages needs a page to open")
        return self
