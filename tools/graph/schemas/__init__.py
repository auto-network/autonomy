"""Setting schema registry.

Every Setting carries a ``(set_id, schema_revision)`` contract. Concrete
contracts (``autonomy.org#1``, ``autonomy.workspace#1``, ...) register
themselves here at import time. This package owns *only* the registration
machinery — specific contracts ship with their own migration beads
(auto-S1..S4). See graph://0d3f750f-f9c.
"""

from .registry import (
    SchemaValidationError,
    RemediationRef,
    REMEDIATION_ID_PATTERN,
    normalize_remediation_ref,
    SettingSchema,
    register_schema,
    register_upconverter,
    get_schema,
    schema_key,
    upconvert_chain,
    upconvert_payload,
    validate_key,
    validate_keyed_payload,
    validate_payload,
    list_registered_set_ids,
    registered_schemas,
    flush_schema_meta,
    flush_schema_meta_machine_store,
    # Schema-declared payload expression indexes (Tier 3). The decorator
    # declares selective fields; one shared reconciler installs the physical
    # index; the JSON-path helper is the single expression both the index DDL
    # and the ``where_payload`` predicate consume so SQLite sees identical text.
    indexed_payload,
    indexed_payload_declarations,
    reconcile_payload_indexes,
    payload_json_extract_sql,
    cache_expires_at,
    SCHEMA_META_SET_ID,
    SCHEMA_META_REVISION,
    SYNOPSIS_META_SET_ID,
    SYNOPSIS_META_REVISION,
    # Authoring API: schemas declare their fields and access pattern
    # using these helpers / decorators.
    field,
    append_only_log,
    declared_deletion_lock,
    declared_permanent,
    declared_strict_append_only,
    singleton,
    keyed_per_entity,
    org_writeback_namespace,
    cache,
    # Which database a Setting lives in. Orthogonal to cardinality above:
    # how many rows there are, and whose database they are in, are
    # different questions and neither implies the other.
    home,
    declared_home,
    declared_org_writeback_key_strategy,
    derive_org_writeback_key,
    readiness_gate,
    readiness_gated_by,
    publication_band,
    declared_band,
    states_allowed,
    PUBLICATION_ORDER,
    VALID_HOMES,
    # Whether this set's payloads are secrets stored as encrypted storage
    # objects, and who must participate to read one back.
    signer,
    host_readable,
    host_readable_set_ids,
    own_computers_only,
    own_computers_only_set_ids,
    signer_declaration,
    vaulted,
    payload_union,
    declared_union,
    payload_schema,
    declared_signer,
    declared_writer,
    declared_session_writes,
    sessions_may_write,
    written_by,
    declared_vault_tier,
    VALID_VAULT_TIERS,
    # Mediator-action marker decorators: declare a default action or a
    # per-``kind`` action method directly on the schema class. Discovery
    # in ``SettingSchema.__init_subclass__`` registers each via the
    # settings-mediator substrate.
    action,
    on_kind,
)

# Concrete schema registrations. Importing for side effects — each module
# calls ``register_schema`` at import time.
from . import org  # noqa: F401
from . import org_member_profile  # noqa: F401 — autonomy.org.member-profile#1
from . import org_ledger_event  # noqa: F401 — autonomy.org.ledger-event#1
from . import org_fleet_reachability  # noqa: F401 — autonomy.org.fleet-reachability#1
from . import org_session_runner  # noqa: F401 — autonomy.org.session-runner#2
from . import org_install_seed  # noqa: F401 — autonomy.machine.org-install-seed#1
from . import personal_fleet_reachability  # noqa: F401 — autonomy.personal.fleet-reachability#1
from . import fleet_connection  # noqa: F401 — autonomy.fleet.connection-cert#1, .ended-connection#1
from . import fleet_diagnostic_target  # noqa: F401 — autonomy.fleet.diagnostic-target#1
from . import workspace  # noqa: F401
from . import dispatch_limits  # noqa: F401 — autonomy.dispatch.limits#1
from . import workspace_reach  # noqa: F401 — autonomy.machine.workspace-reach#1
from . import organization_trust  # noqa: F401 — autonomy.organization-trust#1
from . import session_memory  # noqa: F401 — autonomy.session.memory-default#1, autonomy.session.memory-limit#1
from . import use_control  # noqa: F401 — autonomy.use.limit#1, autonomy.use.stop#1
from . import session_visibility  # noqa: F401 — dashboard.session.visibility#1
from . import peer_connections  # noqa: F401 — autonomy.network.peer-connections#1
from . import service_watch  # noqa: F401 — dashboard.service-watch#1
from . import mail_watch  # noqa: F401 — dashboard.mail-watch#1, .state#1, dashboard.mail-arrival#1
from . import browser_defaults  # noqa: F401 — autonomy.browser.defaults#1
from . import browser_standing  # noqa: F401 — autonomy.browser.standing#1
from . import note_similarity  # noqa: F401 — autonomy.graph.note-similarity#1
from . import vault_audit  # noqa: F401 — autonomy.vault.audit#1
from . import workspace_provision  # noqa: F401 — autonomy.workspace.provision#1
from . import workspace_image_build  # noqa: F401 — autonomy.workspace.image-build#1
from . import session_base_image_build  # noqa: F401 — autonomy.session.base-image-build#1
from . import artifact_path  # noqa: F401 — autonomy.artifact-path#1
from . import org_peer_subscription  # noqa: F401 — autonomy.org.peer-subscription#1
from . import org_follow  # noqa: F401 — autonomy.org.follow#1
from . import mount  # noqa: F401 — autonomy.workspace.mount#1
from . import shared_folder  # noqa: F401 — autonomy.org.shared-folder{,-head}#1
from . import shared_folder_lease  # noqa: F401 — autonomy.org.shared-folder-lease#1
from . import machine_shared_folder_suspension  # noqa: F401 — autonomy.machine.shared-folder-suspension#1
from . import machine_shared_folder_disabled  # noqa: F401 — autonomy.machine.shared-folder-disabled#1
from . import missing_keys_put_away  # noqa: F401 — dashboard.session.missing-keys-put-away#1
from . import agent_actions  # noqa: F401 — dashboard.agent-actions#1
from . import capability_contract  # noqa: F401 — autonomy.capability.contract#1
from . import host_usage  # noqa: F401 — autonomy.host.usage#1
from . import machine_first_setup  # noqa: F401 — autonomy.machine.first-setup#1
from . import machine_collect  # noqa: F401 — autonomy.machine.collect-run#1
from . import machine_disk  # noqa: F401 — autonomy.machine.disk#1
from . import backup_state  # noqa: F401 — autonomy.backup.state#1
from . import capability_impl  # noqa: F401 — autonomy.capability.impl#1
from . import host_install_state  # noqa: F401 — dashboard.capability.host_install_state#1
from . import onboarding_state  # noqa: F401 — dashboard.onboarding.state#1
from . import org_capability_install  # noqa: F401 — autonomy.org.capability.install#1
from . import workspace_capability_enable  # noqa: F401 — autonomy.workspace.capability.enable#1
from . import commit_policy  # noqa: F401 — autonomy.commit.policy#1 + operation_policy#1
from . import network_identity  # noqa: F401 — autonomy.network.{org-key,binding,link-grant}#1
from . import namespace_reservation  # noqa: F401 — autonomy.network.namespace-reservation#1
from . import serve_zone  # noqa: F401 — autonomy.network.serve-zone#1
from . import own_name_ticket  # noqa: F401 — autonomy.network.own-name-ticket#1
from . import dashboard_auth  # noqa: F401 — autonomy.identity.dashboard-auth#1
from . import personal_identity  # noqa: F401 — autonomy.identity.{personal,passkey}#1
from . import user  # noqa: F401 — autonomy.user#1 (mutable Personal profile)
from . import client_error  # noqa: F401 — autonomy.identity.client-error#1
from . import layout_recording  # noqa: F401 — dashboard.layout-recording#1
from . import network_ledger  # noqa: F401 — autonomy.network.{ledger-state,ledger-projection}#1
from . import worktree_review_binding  # noqa: F401 — autonomy.worktree.review_binding#1
from . import source_control_review_state  # noqa: F401 — autonomy.source_control.review_state#1
from . import worktree_watch  # noqa: F401 — dashboard.worktree.watch#1
from . import worktree_terminal_fire  # noqa: F401 — dashboard.worktree.terminal_fire#1
from . import turn_correction  # noqa: F401 — autonomy.workspace.turn_correction#1
from . import org_primer  # noqa: F401 — autonomy.org.primer#1
from . import workspace_primer  # noqa: F401 — autonomy.workspace.primer#1
from . import machine_primer  # noqa: F401 — autonomy.machine.primer#1
from . import org_capability_primer  # noqa: F401 — autonomy.org.capability.primer#1
from . import feature_flags  # noqa: F401 — dashboard.feature_flags#1
from . import bootstrap_allowlist  # noqa: F401 — autonomy.org.bootstrap-allowlist#1
from . import harness_bootstrap  # noqa: F401 — autonomy.harness.bootstrap#1
from . import vault_policy_class  # noqa: F401 — autonomy.vault.policy-class#1
from . import vault_credential  # noqa: F401 — autonomy.vault.audited#1 + .secured#1
from . import vault_class_generation  # noqa: F401 — autonomy.org.vault.class-generation#1
from . import org_ended_computer  # noqa: F401 — autonomy.org.ended-computer#1
from . import fleet_ended_in  # noqa: F401 — autonomy.fleet.ended-in#1
from . import harness_account  # noqa: F401 — autonomy.harness.account#1, autonomy.vault.harness-credential#1 + org
from . import machine_vault  # noqa: F401 — autonomy.machine.vault.audited#1
from . import machine_serve_cert  # noqa: F401 — autonomy.machine.serve-cert#1
from . import mailbox_send  # noqa: F401 — autonomy.machine.mailbox-send#1
from . import jira_write  # noqa: F401 — autonomy.machine.jira-write#1
from . import serve_publish  # noqa: F401 — autonomy.machine.serve-publish#1
from . import github_write  # noqa: F401 — autonomy.machine.github-write#1
from . import link_operation  # noqa: F401 — autonomy.machine.link-operation#1
from . import sealed_row  # noqa: F401 — autonomy.sealed-settings.row#1
from . import org_private_deletion  # noqa: F401 — autonomy.org.private-deletion#1
from . import org_private_envelope  # noqa: F401 — autonomy.org.private-envelope#2
from . import commit_signing_key  # noqa: F401 — autonomy.commit.signing-key#1
from . import commit_identity  # noqa: F401 — autonomy.commit.identity#1
from . import disclosure_verdict  # noqa: F401 — autonomy.disclosure.verdict#1 (auto-o90p7)
from . import disclosure_mark  # noqa: F401 — autonomy.disclosure.mark#1
from . import branch_fetch  # noqa: F401 — autonomy.branch_fetch.ended#1
from . import landing  # noqa: F401 — autonomy.landing.request#1, autonomy.landing.home#1 (auto-6l00j)
from . import job  # noqa: F401 — autonomy.job.definition#1 + autonomy.job.run#1 (auto-9grfd)
from . import beads_tracker_home  # noqa: F401 — autonomy.beads.tracker-home#1
from . import github_credential  # noqa: F401 — autonomy.github.credential#1
from . import vault_definition  # noqa: F401 — autonomy.vault.definition#1
from . import github_gh_rule  # noqa: F401 — autonomy.github.gh-rule#1
from . import github_ci_source  # noqa: F401 — autonomy.github.ci-source#1
from . import fleet_roster  # noqa: F401 — autonomy.fleet.roster#2
from . import fleet_org_roster  # noqa: F401 — autonomy.fleet.org-roster#1
from . import tasks_run  # noqa: F401 — autonomy.machine.tasks-run#1
from . import machine_identity  # noqa: F401 — autonomy.machine.identity#1
from . import service_target  # noqa: F401 — autonomy.network.service-target#1
from . import dashboard_remote_access  # noqa: F401 — autonomy.dashboard.remote-access#1
from . import network_registration_choice  # noqa: F401 — autonomy.network.registration-choice#1
from . import dashboard_passkey_gate  # noqa: F401 — autonomy.dashboard.passkey-gate#1
from . import service_auth  # noqa: F401 — organization OIDC configuration
from . import service_certificate  # noqa: F401 — autonomy.network.service-certificate#1
from . import fleet_joining  # noqa: F401 — autonomy.machine.fleet-joining#1
from . import fleet_tunnel_server  # noqa: F401 — autonomy.fleet.tunnel-server#1
from . import fleet_machine_profile  # noqa: F401 — autonomy.fleet.machine-profile#1
from . import personal_session_presence  # noqa: F401 — autonomy.personal.session-presence#1
from . import org_session_presence  # noqa: F401 — autonomy.org.session-presence#1
from . import fleet_direct  # noqa: F401 — autonomy.machine.fleet-direct#1
from . import fleet_sync_telemetry  # noqa: F401 — autonomy.machine.fleet-sync-telemetry#1
from . import fleet_sync_traffic  # noqa: F401 — autonomy.machine.fleet-sync-traffic#1
from . import fleet_sync_peer_scope  # noqa: F401 — autonomy.machine.fleet-sync-peer-scope#1
from . import fleet_sync_best_known  # noqa: F401 — autonomy.machine.fleet-sync-best-known#1
from . import fleet_counter_baseline  # noqa: F401 — autonomy.machine.fleet-counter-baseline#1
from . import fleet_descriptor_generation  # noqa: F401 — autonomy.machine.fleet-descriptor-generation#1
from . import agent_test_capacity  # noqa: F401 — dashboard.agent-test.{capacity,lease}#1
from . import dashboard_shell  # noqa: F401 — dashboard.shell.default-org#1
from . import dashboard_auto  # noqa: F401 — dashboard.auto.choice#1
from . import dashboard_emblem  # noqa: F401 — dashboard.personal.emblem#1
from . import host_release  # noqa: F401 — autonomy.host.release#1
from . import central_attention  # noqa: F401 — dashboard.{attention,approval}.*#1

__all__ = [
    "SchemaValidationError",
    "RemediationRef",
    "REMEDIATION_ID_PATTERN",
    "normalize_remediation_ref",
    "home",
    "declared_home",
    "declared_org_writeback_key_strategy",
    "derive_org_writeback_key",
    "readiness_gate",
    "readiness_gated_by",
    "publication_band",
    "declared_band",
    "states_allowed",
    "PUBLICATION_ORDER",
    "VALID_HOMES",
    "signer",
    "host_readable",
    "host_readable_set_ids",
    "own_computers_only",
    "own_computers_only_set_ids",
    "signer_declaration",
    "vaulted",
    "payload_union",
    "declared_union",
    "payload_schema",
    "declared_signer",
    "declared_writer",
    "declared_session_writes",
    "sessions_may_write",
    "written_by",
    "declared_vault_tier",
    "VALID_VAULT_TIERS",
    "SettingSchema",
    "register_schema",
    "register_upconverter",
    "get_schema",
    "schema_key",
    "upconvert_chain",
    "upconvert_payload",
    "validate_key",
    "validate_keyed_payload",
    "validate_payload",
    "list_registered_set_ids",
    "registered_schemas",
    "flush_schema_meta",
    "flush_schema_meta_machine_store",
    "cache_expires_at",
    "SCHEMA_META_SET_ID",
    "SCHEMA_META_REVISION",
    "SYNOPSIS_META_SET_ID",
    "SYNOPSIS_META_REVISION",
    "field",
    "append_only_log",
    "declared_deletion_lock",
    "declared_permanent",
    "declared_strict_append_only",
    "singleton",
    "keyed_per_entity",
    "org_writeback_namespace",
    "cache",
    "action",
    "on_kind",
]
