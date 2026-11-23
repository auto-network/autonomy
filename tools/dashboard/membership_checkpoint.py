"""Checkpoint publication — the sign-on-cadence server prep (auto-tmers).

Design of record: graph://da0dd9fb-e75 + the auto-tmers bead. At sign-on the
dashboard decides, per org, whether a fresh membership checkpoint is due —
by a LOCAL comparison against a cached last-adopted record, never a registry
call — and if so assembles the UNSIGNED checkpoint record. The browser
ceremony signs it (root for a seq-0 seed, persona otherwise) and POSTs it;
:func:`record_adopted` updates the cache on success.

Nothing here signs or reaches the network. It folds the org ledger, reads
and writes the local cache, and returns a decision the browser acts on —
the same shape as the serve-cert status prep.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_CHECKPOINT_CACHE_REVISION,
    NETWORK_CHECKPOINT_CACHE_SET_ID,
)
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger import membership_commitment as mc

import logging as _logging
import os as _os
import sys as _sys
import threading as _threading

logger = _logging.getLogger(__name__)

#: What the browser must sign an assembled record with.
SIGN_WITH_ROOT = "root"        # seq-0 seed / reset
SIGN_WITH_PERSONA = "persona"  # every advancing checkpoint


@dataclass(frozen=True)
class CheckpointDecision:
    """The per-org outcome of the sign-on check.

    ``action`` is one of:
      * ``up-to-date`` — the registry (as cached) already reflects the fold.
      * ``assemble`` — ``record`` is the UNSIGNED checkpoint; sign it with
        ``sign_with`` and POST it, then call :func:`record_adopted`.
      * ``not-checkpointer`` — this persona holds no membership:checkpoint
        scope; nothing to do.
      * ``not-eligible`` — this persona is a checkpointer in the current
        fold but is not in the previous adopted ``checkpointers_root``, so it
        cannot be the first to publish the checkpoint that includes it; an
        existing checkpointer must go first.
    """

    action: str
    record: Optional[dict] = None
    sign_with: Optional[str] = None
    reason: Optional[str] = None


def _open_ledger(org: str) -> LedgerStore:
    """The ONE store a decision reads: heads, head choice and every fold of
    one checkpoint decision come from it (no re-reads)."""
    return LedgerStore(org_ledger_db_path(org))


#: Why no record can be built at the current heads (PROPOSAL-v2 §5.4 A1).
PREVIOUS_HEAD_NOT_HELD = "previous-head-not-held"
NO_COVERING_HEAD = "no-covering-head"


def _roots(state) -> tuple:
    return mc.members_root(state), mc.checkpointers_root(state)


def covering_head(store: LedgerStore, prev_head: Optional[str], *, state=None):
    """The head a record may name (rule A1): a held head h such that
    *prev_head* (the previous record's ledger_head, or the genesis id when
    there is none) is h or in h's ancestry, and the fold at h has exactly the
    two Merkle roots of the fold of all current heads; the first such head in
    id order. *state* is the fold of all heads when the caller already has
    it.

    Returns (h, fold at h, None), or (None, None, reason) when no record can
    be built: the previous head is not held, or no head qualifies. Nothing is
    written to the ledger either way."""
    if not isinstance(prev_head, str) or prev_head not in store:
        return None, None, PREVIOUS_HEAD_NOT_HELD
    full = state if state is not None else store.fold()
    want = _roots(full)
    heads = tuple(store.heads())
    for head in heads:
        if prev_head not in store.ledger.ancestry([head]):   # inclusive of head
            continue
        at = full if heads == (head,) else store.fold(heads=[head])
        if _roots(at) == want:
            return head, at, None
    return None, None, NO_COVERING_HEAD


def _fold_at(org: str, heads):
    store = LedgerStore(org_ledger_db_path(org))
    try:
        return store.fold(heads=list(heads))
    finally:
        store.close()


def _cached_payload(org: str) -> Optional[dict]:
    """The checkpoint cache row's payload at the current revision (a
    revision-1 row upgrades on read), or None. A missing cache for ANY reason
    reads as "no adopted checkpoint known", the seed case; correctness never
    rests on the cache (the registry's seq+1 rule is the gate)."""
    try:
        members = settings_ops.read_set(
            NETWORK_CHECKPOINT_CACHE_SET_ID, org=org, peers=[],
            target_revision=NETWORK_CHECKPOINT_CACHE_REVISION, key_equals="default")
    except Exception:
        return None
    for member in members:
        if member.key == "default" and isinstance(member.payload, dict):
            return member.payload
    return None


def _cached_adopted(org: str) -> Optional[dict]:
    """The newest adopted checkpoint record, or None."""
    payload = _cached_payload(org)
    return payload.get("record") if payload is not None else None


def adopted_history(org: str) -> dict[int, dict]:
    """Every retained adopted record by seq (OrgAdmission.tla E-any-adm:
    the verifier accepts a proof under any of these at or after the prover's
    admission, and proves back under the peer's seq from them)."""
    payload = _cached_payload(org)
    if payload is None:
        return {}
    history = payload.get("history")
    if not isinstance(history, dict):
        record = payload.get("record")
        return {int(payload["seq"]): record} if isinstance(record, dict) else {}
    out: dict[int, dict] = {}
    for key, record in history.items():
        if isinstance(key, str) and key.isdigit() and isinstance(record, dict):
            out[int(key)] = record
    return out


def adopted_record_for(org: str, seq: int) -> Optional[dict]:
    return adopted_history(org).get(int(seq))


def checkpoint_due(org: str, persona_pub: str, *, ts: int,
                   genesis_id: str,
                   org_uuid: Optional[str] = None) -> CheckpointDecision:
    """The sign-on decision for one org. Pure of network and signing.

    *org* is the local ledger slug (it names the ledger DB); *org_uuid* is the
    org's registry identity and is what the assembled ``record["org"]`` must
    carry, because the registry — and the dashboard forward route — reject a
    record whose org is not the path uuid. When *org_uuid* is omitted the slug
    stands in, which only holds where slug and uuid coincide (the unit fold
    fixtures); a registered org must pass its uuid.

    *persona_pub* is this node's persona in the org; *genesis_id* anchors a
    seed's ``prev``. *ts* stamps an assembled record.
    """
    record_org = org_uuid or org
    with _open_ledger(org) as store:
        return _checkpoint_due(store, org, record_org, persona_pub, ts=ts,
                               genesis_id=genesis_id)


def _checkpoint_due(store: LedgerStore, org: str, record_org: str, persona_pub: str, *,
                    ts: int, genesis_id: str) -> CheckpointDecision:
    state = store.fold()
    members_root = mc.members_root(state)
    checkpointers_root = mc.checkpointers_root(state)

    cached = _cached_adopted(org)
    if cached is not None \
            and cached.get("members_root") == members_root \
            and cached.get("checkpointers_root") == checkpointers_root:
        return CheckpointDecision("up-to-date")

    # Only a checkpointer can sign, so past this point the persona must hold
    # the scope. (Determined from the fold already computed.)
    if persona_pub not in mc.checkpointer_pubs(state):
        return CheckpointDecision("not-checkpointer")

    # The record names a head whose own fold gives these roots (rule A1).
    prev_head = cached.get("ledger_head") if cached is not None else store.genesis_id
    ledger_head, _at, why = covering_head(store, prev_head, state=state)
    if ledger_head is None:
        return CheckpointDecision("skipped", reason=why)

    if cached is None:
        # No adopted checkpoint known locally: this is the seed (seq 0),
        # root-signed, anchored at genesis, no proof (the root form). The
        # browser fills `signer` (the root pub) and `sig`. If the registry is
        # in fact already seeded, the POST fails and the browser does a
        # one-time read to populate the cache, then re-evaluates.
        record = {
            "v": mc.CHECKPOINT_VERSION,
            "org": record_org,
            "seq": 0,
            "prev": genesis_id,
            "ledger_head": ledger_head,
            "members_root": members_root,
            "checkpointers_root": checkpointers_root,
            "ts": ts,
        }
        return CheckpointDecision("assemble", record=record,
                                  sign_with=SIGN_WITH_ROOT)

    # Advancing checkpoint: prove this persona under the PREVIOUS
    # checkpointers_root, reconstructed by re-folding at the cached record's
    # ledger_head — the checkpointer set as of the adopted checkpoint.
    chain = mc.chain_record_for(cached)
    if chain is None:
        return CheckpointDecision(
            "chain-missing",
            reason=("the newest adopted checkpoint was adopted by fold without its "
                    "signed bytes; read the registry's record first"))
    prev_checkpointers = mc.checkpointer_pubs(store.fold(heads=[prev_head]))
    if persona_pub not in prev_checkpointers:
        return CheckpointDecision(
            "not-eligible",
            reason=("this persona became a checkpointer after the last "
                    "adopted checkpoint; an existing checkpointer must "
                    "publish the checkpoint that first includes it"))
    index, path = mc.inclusion_proof(prev_checkpointers, persona_pub)
    record = {
        "v": mc.CHECKPOINT_VERSION,
        "org": record_org,
        "seq": cached["seq"] + 1,
        "prev": mc.checkpoint_hash(chain),
        "ledger_head": ledger_head,
        "members_root": members_root,
        "checkpointers_root": checkpointers_root,
        "ts": ts,
        "signer": persona_pub,
        "proof": path,
        "proof_index": index,
    }
    return CheckpointDecision("assemble", record=record,
                              sign_with=SIGN_WITH_PERSONA)


def checkpoint_status(org: str, *, store: Optional[LedgerStore] = None, state=None) -> dict:
    """The persona-INDEPENDENT checkpoint verdict for the unlock plan.

    ``needed`` is true when the fold's roots differ from the last adopted
    checkpoint — i.e. a fresh checkpoint would change the committed view —
    AND a record can be built (:func:`covering_head`); when none can,
    ``needed`` is false and ``reason`` says why. ``fold_moved`` is the bare
    roots comparison (what decides whether to read the registry).
    ``checkpointer_pubs`` is the permission set: a client whose derived persona
    is not in it can never publish and must never attempt. No persona, no
    network, no signing here — the unlock plan carries both so the client gates
    the checkpoint step LOCALLY (needed AND my persona in checkpointer_pubs).

    *store* (and *state*, the fold of all its heads) are the caller's open
    store, read instead of opening one.
    """
    if store is None:
        try:
            store = _open_ledger(org)
        except Exception:
            return {"needed": False, "checkpointer_pubs": [], "reason": "no-ledger"}
        with store:
            return checkpoint_status(org, store=store, state=state)
    try:
        state = state if state is not None else store.fold()
    except Exception:
        return {"needed": False, "checkpointer_pubs": [], "reason": "no-ledger"}
    members_root = mc.members_root(state)
    checkpointers_root = mc.checkpointers_root(state)
    cached = _cached_adopted(org)
    up_to_date = (cached is not None
                  and cached.get("members_root") == members_root
                  and cached.get("checkpointers_root") == checkpointers_root)
    why = None
    if not up_to_date:
        prev_head = cached.get("ledger_head") if cached is not None else store.genesis_id
        _head, _at, why = covering_head(store, prev_head, state=state)
    out = {
        "needed": not up_to_date and why is None,
        "fold_moved": not up_to_date,
        "checkpointer_pubs": list(mc.checkpointer_pubs(state)),
        "members_root": members_root,
        # The seq this node has adopted, or None when no checkpoint has been
        # adopted at all. None is what makes a PERSONA-signed serving
        # credential unusable for this org: it authenticates only at a registry
        # that has adopted the org's seed, and the provisioning route refuses
        # to store one before then.
        "adopted_seq": (cached or {}).get("seq") if cached is not None else None,
    }
    if why is not None:
        out["reason"] = why
    return out


def forward_refusal(org: str, record: dict) -> Optional[str]:
    """Why a browser-signed *record* must not be forwarded to the registry,
    or None: from one open store, its ledger_head must be held, have the
    newest adopted record's ledger_head (the genesis id when none) in its
    ancestry, and the fold at it must give exactly the record's two roots."""
    try:
        store = _open_ledger(org)
    except Exception as exc:  # noqa: BLE001
        return f"this node has no readable ledger for the organization ({type(exc).__name__})"
    with store:
        head = record.get("ledger_head")
        if not isinstance(head, str) or head not in store:
            return "the checkpoint's ledger_head is not held here"
        cached = _cached_adopted(org)
        prev_head = cached.get("ledger_head") if cached is not None else store.genesis_id
        if not isinstance(prev_head, str) or prev_head not in store.ledger.ancestry([head]):
            return "the checkpoint's ledger_head does not descend from the adopted checkpoint's"
        if _roots(store.fold(heads=[head])) != (record.get("members_root"),
                                               record.get("checkpointers_root")):
            return "the fold at the checkpoint's ledger_head does not give its roots"
    return None


def record_adopted(org: str, signed_record: dict) -> None:
    """Retain an adopted checkpoint (after a successful publish, a fold
    adoption of a registry or bundle state, or a verified peer record). The
    newest retained record is the row's ``record``; the history keeps the
    newest NETWORK_CHECKPOINT_HISTORY_LIMIT records by seq. Recording a seq
    already retained replaces that entry (a signed form may replace a state
    tuple); recording an older seq never changes which record is newest
    (NoRegression)."""
    from tools.graph.schemas.network_identity import NETWORK_CHECKPOINT_HISTORY_LIMIT

    seq = int(signed_record["seq"])
    history = adopted_history(org)
    history[seq] = dict(signed_record)
    kept = sorted(history, reverse=True)[:NETWORK_CHECKPOINT_HISTORY_LIMIT]
    newest = kept[0]
    settings_ops.upsert_by_key(
        NETWORK_CHECKPOINT_CACHE_SET_ID, NETWORK_CHECKPOINT_CACHE_REVISION,
        "default",
        {"seq": newest, "record": history[newest],
         "history": {str(k): history[k] for k in kept}},
        org=org,
    )


# -- helpers -------------------------------------------------------------------


def _first_head(state) -> str:
    """The lowest head id. Not a record's head: a record names
    :func:`covering_head`. Kept for the founding seed (network_routes), whose
    four founding events have one head."""
    heads = sorted(state.heads) if getattr(state, "heads", None) else []
    return heads[0] if heads else state.genesis_id


def _is_head(value) -> bool:
    return isinstance(value, str) and len(value) == 64


def adopt_after_membership_events(slugs=None, *, adopt=None) -> dict[str, dict]:
    """The AutoAdopt machine step (OrgAdmissionBundleBound.tla): after a pull
    materialized ledger events, for every org this node syncs whose current
    fold no longer matches its newest retained record, read the registry
    once and adopt its record by fold. An org whose fold still matches costs
    nothing (no registry read): a checkpoint newer than the fold cannot
    exist. Returns slug -> {"skipped": reason} | the adoption result."""
    if slugs is None:
        from tools.dashboard import org_sync_channels
        slugs = sorted(org_sync_channels.report())
    if adopt is None:
        from tools.dashboard.network_routes import _adopt_registry_checkpoint as adopt
    out: dict[str, dict] = {}
    for slug in slugs:
        status = checkpoint_status(slug)
        if not status.get("fold_moved"):
            out[slug] = {"skipped": "fold matches the newest retained record"}
            continue
        try:
            out[slug] = adopt(slug)
        except Exception as exc:  # noqa: BLE001
            out[slug] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return out


# ── Checkpoint at admission (OrgAdmission.tla P2) ─────────────────────────
#: Bounded retry when the registry moved between our read and our POST
#: (two checkpointers, or two admissions close together, on one prev).
PUBLISH_RETRIES = 3


def _post_checkpoint_to_registry(binding: dict, record: dict) -> tuple[int, str]:
    """POST one record to the org's registry; (status, text). Seam."""
    import httpx

    with httpx.Client(base_url=str(binding["registry_url"]), verify=True, timeout=15.0) as client:
        resp = client.post(f"/v1/orgs/{binding['org_uuid']}/membership-checkpoints", json=record)
    return resp.status_code, resp.text


def _delegate_signer(org: str, store: Optional[LedgerStore] = None):
    """(delegate KeyPair, grant event wire) for this node's hot delegate in
    *org* when it carries the checkpoint scope; else (None, why). *store* is
    the caller's open store (default: one opened here)."""
    from tools.dashboard import org_storage_delegate

    key = org_storage_delegate.signing_key(org)
    if key is None:
        return None, "no organization delegate on this node"
    metadata = org_storage_delegate.prepare(org)["delegate_metadata"]
    grant_id = metadata.get("grant_event_id")
    if not grant_id:
        return None, "the delegate's grant is not recorded"
    own = store is None
    if own:
        store = LedgerStore(org_ledger_db_path(org))
    try:
        grant = store.get(grant_id)
    except KeyError:
        return None, "the delegate's grant is not in the ledger"
    finally:
        if own:
            store.close()
    if mc.CHECKPOINT_SCOPE not in list(grant.payload.get("scope") or []):
        return None, "the delegate does not carry the checkpoint scope"
    return (key, grant.to_json().decode("utf-8")), None


#: org -> the last non-published outcome logged here, so a repeated
#: identical skip (the worker's catch-up tick) is logged once, and every
#: change of outcome, including recovery, is logged.
#: org -> (action, reason, ledger heads) of the last outcome logged that was
#: not 'published' or 'up-to-date'. Keyed on the heads, so each new change
#: (a second admission with the same skip reason) is logged; only the same
#: outcome on the same ledger is not repeated.
_LAST_OUTCOME: dict[str, tuple] = {}
_LAST_OUTCOME_LOCK = _threading.Lock()


def _process_name() -> str:
    """Which process ran the publish: the dashboard worker and the serving
    connector subprocess (python -m tools.dashboard.link_serving) differ in
    whether this node's vault is warm (auto-qltqc)."""
    return f"{_os.path.basename(_sys.argv[0] or 'python') or 'python'}[{_os.getpid()}]"


def _ledger_heads(org: str) -> tuple:
    with LedgerStore(org_ledger_db_path(org)) as store:
        return tuple(sorted(store.heads()))


def _log_outcome(org: str, out: dict, heads: Optional[tuple] = None) -> None:
    """Every outcome that is not 'published' or 'up-to-date' at WARNING,
    with its reason and the process (auto-qltqc: four admissions were
    skipped on Home and nothing recorded why). *heads* are the sorted
    ledger heads when the caller has its store open."""
    action = out.get("action")
    current = action in ("published", "up-to-date")
    key = None if current else (action, out.get("reason"),
                                heads if heads is not None else _ledger_heads(org))
    with _LAST_OUTCOME_LOCK:
        previous = _LAST_OUTCOME.get(org)
        if current:
            _LAST_OUTCOME.pop(org, None)
        else:
            _LAST_OUTCOME[org] = key
    if current:
        # The recovery, whichever way it came (a publish here, or a
        # checkpoint adopted from elsewhere that made this one current).
        if previous is not None:
            seq = f" (seq {out.get('seq')})" if out.get("seq") is not None else ""
            logger.warning("membership checkpoint for %s %s%s in %s, after %s: %s",
                           org, action, seq, _process_name(), previous[0], previous[1])
        return
    if previous != key:
        logger.warning("membership checkpoint for %s %s in %s: %s",
                       org, action, _process_name(), out.get("reason"))


def publish_after_membership_change(
    org: str, *, signer=None, post=None, adopt_registry=None, now: Optional[int] = None,
) -> dict:
    """:func:`_publish_after_membership_change` over ONE open ledger store,
    its outcome logged (:func:`_log_outcome`) from the same store."""
    try:
        store = _open_ledger(org)
    except Exception:
        # No readable ledger: checkpoint_status's no-ledger verdict, nothing to publish.
        out = {"action": "up-to-date", "seq": None}
        _log_outcome(org, out, heads=())
        return out
    with store:
        out = _publish_after_membership_change(
            org, store=store, signer=signer, post=post, adopt_registry=adopt_registry, now=now)
        _log_outcome(org, out, heads=tuple(sorted(store.heads())))
    return out


def _publish_after_membership_change(
    org: str, *, store: LedgerStore, signer=None, post=None, adopt_registry=None,
    now: Optional[int] = None,
) -> dict:
    """The step that admits (or removes) also publishes the checkpoint that
    reflects it, with no persona present: signed by this node's hot delegate
    when it carries the checkpoint scope and its granting persona is in the
    previous checkpointers root. Fires after any append; when the current
    fold's roots still match the newest retained record there is nothing to
    publish and nothing is read.

    *store* is the one open ledger store every read here comes from. The
    record names :func:`covering_head`; when no head qualifies, nothing is
    posted ("skipped", with the reason).

    *signer* is (delegate KeyPair, grant wire) (default: this node's
    delegate); *post* posts a record to the registry (default: HTTP);
    *adopt_registry* re-reads and fold-adopts the registry's record on a
    seq/prev refusal (default: network_routes._adopt_registry_checkpoint).
    Returns {"action": "published"|"up-to-date"|"skipped"|"refused",
    ...}. Never raises."""
    import time as _time

    from tools.dashboard.network_routes import NETWORK_BINDING_SET_ID, _first_member

    try:
        state = store.fold()
        status = checkpoint_status(org, store=store, state=state)
        if not status.get("needed"):
            if status.get("fold_moved"):
                return {"action": "skipped", "reason": status.get("reason")}
            return {"action": "up-to-date", "seq": status.get("adopted_seq")}
        cached = _cached_adopted(org)
        if cached is None:
            return {"action": "skipped", "reason": "no adopted checkpoint to advance (seed pending)"}
        binding_member = _first_member(NETWORK_BINDING_SET_ID, org)
        binding = binding_member.payload if binding_member is not None else None
        if not isinstance(binding, dict) or not isinstance(binding.get("org_uuid"), str):
            return {"action": "skipped", "reason": "no registry binding"}
        if signer is None:
            signer, why = _delegate_signer(org, store)
            if signer is None:
                return {"action": "skipped", "reason": why}
        key, grant_wire = signer
        persona = mc.checkpoint_signer_persona({"grant": grant_wire})
        post = post or _post_checkpoint_to_registry
        if adopt_registry is None:
            from tools.dashboard.network_routes import _adopt_registry_checkpoint as adopt_registry
        last = "no attempt"
        for _attempt in range(PUBLISH_RETRIES):
            chain = mc.chain_record_for(cached)
            if chain is None:
                # Adopted by fold without the signed bytes (B1): the registry
                # serves its stored record with the tuple; one read.
                adopt_registry(org)
                cached = _cached_adopted(org)
                chain = mc.chain_record_for(cached) if cached is not None else None
                if chain is None:
                    return {"action": "skipped", "reason": (
                        "the newest adopted checkpoint has no signed bytes to chain from")}
            head, at, why = covering_head(store, cached.get("ledger_head"), state=state)
            if head is None:
                return {"action": "skipped", "reason": why}
            if (cached.get("members_root"), cached.get("checkpointers_root")) == (
                    mc.members_root(at), mc.checkpointers_root(at)):
                # The record we chain from already states these lists: a
                # concurrent publisher won with the same state. Publishing
                # again would post a duplicate state under the next seq
                # (P0 runs 11 and 12: one head under seq N and N+1).
                return {"action": "up-to-date", "seq": cached.get("seq")}
            prev_checkpointers = mc.checkpointer_pubs(store.fold(heads=[cached["ledger_head"]]))
            if persona not in prev_checkpointers:
                return {"action": "skipped", "reason": (
                    "the delegate's persona is not in the previous checkpointers root")}
            record = mc.build_delegate_checkpoint(
                org=binding["org_uuid"], seq=int(cached["seq"]) + 1,
                prev=mc.checkpoint_hash(chain), ledger_head=head,
                members_root_hex=mc.members_root(at),
                checkpointers_root_hex=mc.checkpointers_root(at),
                ts=int(now if now is not None else _time.time()), delegate=key,
                grant_wire=grant_wire, genesis_id=store.genesis_id,
                prev_checkpointer_pubs=prev_checkpointers,
            )
            code, text = post(binding, record)
            if code == 201:
                record_adopted(org, record)
                return {"action": "published", "seq": record["seq"], "sign_with": "delegate"}
            last = f"registry refused ({code}): {text[:200]}"
            if code == 403 and any(marker in text for marker in mc.CHAIN_REFUSALS):
                # The registry moved past our prev: adopt its record and
                # re-assemble on it (F3), still including every member so far.
                adopt_registry(org)
                newer = _cached_adopted(org)
                if newer is None or newer.get("seq") == cached.get("seq"):
                    break
                cached = newer
                continue
            break
        return {"action": "refused", "reason": last}
    except Exception as exc:  # noqa: BLE001 — the admission stands regardless
        return {"action": "refused", "reason": f"{type(exc).__name__}: {exc}"}


#: org -> (heads, adopted seq) at its last catch-up whose outcome a retry
#: on the same ledger could not change ('up-to-date', 'skipped').
_CATCH_UP_SEEN: dict[str, tuple] = {}


def catch_up(org: str, *, publish=None) -> Optional[dict]:
    """The worker's catch-up for *org* (auto-qltqc): publish the checkpoint
    an append left behind, from THIS process, whose vault is warm.

    A membership change made in the serving connector subprocess (a host's
    claim over the join channel) runs publish_after_membership_change
    there, where the vault is cold, so it is skipped ("no organization
    delegate on this node"). The worker's serving watchdog calls this every
    tick. Steady state does not fold: the ledger's heads (one read) are
    compared with the adopted checkpoint's ledger_head and with the heads of
    the last check that ended up to date or skipped; only a ledger that
    moved since is checked, and published when behind. None when nothing
    was checked. A ledger that cannot be read raises, to the watchdog's own
    failure report; only a registry refusal is retried on the same ledger."""
    if not org_ledger_db_path(org).exists():
        raise FileNotFoundError(f"{org!r} is served here but has no authority ledger")
    heads = _ledger_heads(org)
    cached = _cached_adopted(org)
    if cached is not None and heads == (cached.get("ledger_head"),):
        return None
    marker = (heads, (cached or {}).get("seq"))
    if _CATCH_UP_SEEN.get(org) == marker:
        return None
    out = (publish or publish_after_membership_change)(org)
    if out.get("action") in ("up-to-date", "skipped"):
        _CATCH_UP_SEEN[org] = marker
    else:
        _CATCH_UP_SEEN.pop(org, None)
    return out
