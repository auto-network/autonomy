"""``librarian_request``: what a librarian asks the operator, in Central.

One kind for all of them, with two answers: granting is the librarian's yes,
declining its no, and closing the request decides nothing. Several results of
one run are one request, where the operator can take single ones out of the
yes. What was found lies on one computer, so the answer is acted on there,
wherever it was given: the row is looked up here, and one that isn't is left
to the computer that has it. An answer that was missed is found again at the
librarian's next run.
"""
from __future__ import annotations

import collections
import logging
import threading
from typing import Any, Callable

from tools.dashboard.approval_kind_registry import ApprovalKindRuntime, ApprovalPlanningContext, ApprovalRequestPlan, RegisteredApprovalProducer
from tools.dashboard.approval_service import ApprovalServiceError, ApprovalStatus
from tools.dashboard.dashboard_access_central import _CENTRAL_ID_PREFIX, DashboardAccessCoordinator, _bounded_approval_id
from tools.dashboard.plugins.librarians.entrypoints.schemas import FINDING_SET_ID
from tools.dashboard.plugins.librarians.librarian import Librarian, NotYet

logger = logging.getLogger(__name__)
KIND = "librarian_request"
APPLICATION_SCOPE = "librarians"
RENDERER_ID = "approval.librarian_request.review"
CONSUMER_ID = "librarian_request.answer.v1"
PRODUCER = RegisteredApprovalProducer("librarians.request", "Librarians", frozenset({KIND}), stable_source_ids=True)
_FIELDS = {"librarian_label", "machine", "title", "facts", "effect", "yes", "no", "items"}
ITEMS_MAX = 40


def request_body(librarian: Librarian, rows: list[dict], machine: str) -> dict:
    ask, one = librarian.ask, rows[0] if len(rows) == 1 else None
    return {"librarian_label": librarian.label, "machine": machine, "title": (ask.title(one) if one else ask.many.format(n=len(rows)))[:120],
            "facts": [{"label": label[:40], "value": str(value)[:200]} for label, value in (ask.facts(one) if one else []) if value],
            "effect": (ask.effect if one else ask.many_effect or ask.effect)[:300], "yes": ask.yes.label, "no": ask.no.label,
            "items": [{"finding": row["key"], "line": ask.line(row)[:200]} for row in rows]}


def _plan(context: ApprovalPlanningContext, body: Any) -> ApprovalRequestPlan:
    if context.producer_id != PRODUCER.producer_id:
        raise ValueError("a librarian's request is opened only by the librarians")
    if not isinstance(body, dict) or set(body) != _FIELDS or not body["title"] or not 1 <= len(body["items"]) <= ITEMS_MAX:
        raise ValueError(f"a librarian's request carries {', '.join(sorted(_FIELDS))}")
    return ApprovalRequestPlan(subject_ref=f"librarian:{body['items'][0]['finding']}", safe_review=dict(body), request=dict(body))


def _validate_decision(_context, request, decision, is_grant) -> dict[str, Any]:
    """Yes to all, or to the ones it names; the others are a no."""
    if not decision:
        return {}
    known = {i["finding"] for i in (request.get("request") or request)["items"]}
    chosen = decision.get("items") if isinstance(decision, dict) and set(decision) == {"items"} else None
    if not is_grant or not isinstance(chosen, list) or not chosen or not set(map(str, chosen)) <= known:
        raise ValueError("the decision names some of the results, or nothing")
    return {"items": sorted(set(chosen))}


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(request_planner=_plan, decision_validator=_validate_decision, resolution_consumer_id=CONSUMER_ID,
                               result_ref_builder=lambda approval_id, _request, _decision: f"librarian-request:{approval_id}")


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    return review.get("title") or "A librarian asks", " \u00b7 ".join(f["value"] for f in (review.get("facts") or [])[:2]) or review.get("machine") or None


def stable_id(key: str) -> str:
    """The request's id for the row *key*. Central's events pass on no other form."""
    return _CENTRAL_ID_PREFIX + "librarian-" + key.replace(":", "-")


class Desk:
    """From a result to its request, and from the answer to what follows."""

    def __init__(self, store, *, approvals: Callable[[], Any], librarians: Callable[[], tuple[Librarian, ...]], machine: Callable[[], str],
                 count: Callable[[Librarian, dict], None], clock: Callable[[], float]) -> None:
        self.store, self.approvals, self.librarians, self.machine, self.count, self.clock = store, approvals, librarians, machine, count, clock
        self._acting = threading.Lock()

    def _librarian(self, key: str) -> Librarian | None:
        return next((one for one in self.librarians() if one.name == key.partition(":")[0]), None)

    def raise_for(self, librarian: Librarian, rows: list[dict]) -> None:
        """A request for each new row, or one for all when there are many. Its
        id comes from the rows, so a second try after a stop finds the first."""
        groups = [rows[i:i + ITEMS_MAX] for i in range(0, len(rows), ITEMS_MAX)] if len(rows) >= librarian.ask.together else [[r] for r in rows]
        for group in groups:
            made = self.approvals().create_from_producer(KIND, PRODUCER, request_body(librarian, group, self.machine()),
                                                         source_approval_id=stable_id(group[0]["key"]))
            for row in group:
                stored = {k: v for k, v in row.items() if k != "key"}
                self.store.put(FINDING_SET_ID, row["key"], {**stored, "state": "asked", "request": made.approval_id}, "machine")

    def settle(self, librarian: Librarian) -> None:
        """Act on every answer that has not been acted on: missed, or not possible until now."""
        open_ = {row["request"] for key, row in self.store.rows(FINDING_SET_ID, "machine").items()
                 if key.startswith(librarian.name + ":") and row.get("request") and (row.get("done") or {}).get("state") != "done"}
        for approval_id in sorted(open_):
            try:
                self.act(approval_id)
            except ApprovalServiceError:
                logger.info("librarians: a request can't be read now", exc_info=True)

    def act(self, approval_id: str, status: ApprovalStatus | None = None) -> None:
        with self._acting:                              # the event and the hourly run may meet
            rows = {k: r for k, r in self.store.rows(FINDING_SET_ID, "machine").items()
                    if r.get("request") == approval_id and (r.get("done") or {}).get("state") != "done"}
            if not rows:
                return
            status = status or self.approvals().status(approval_id)
            if status.resolution is None:
                return
            granted = status.resolution.payload.get("outcome") == "granted"
            chosen = (status.resolution.payload.get("decision") or {}).get("items")
            for key, row in rows.items():
                librarian = self._librarian(key)
                if librarian is None or librarian.ask is None:
                    continue
                answer = librarian.ask.yes if granted and (chosen is None or key in chosen) else librarian.ask.no
                if row["state"] == "asked":
                    row = {**row, "state": "right" if answer.right else "wrong", "done": {"state": "begun", "at": self.clock()}}
                    self.store.put(FINDING_SET_ID, key, row, "machine")
                    self.count(librarian, {row["state"]: 1})
                given = {"key": key, **row, "touched": list((row.get("done") or {}).get("touched") or [])}
                try:
                    state, words = "done", answer.do(given)
                except NotYet as exc:
                    state, words = "begun", str(exc)
                self.store.put(FINDING_SET_ID, key, {**row, "done": {"state": state, "at": self.clock(), "words": words[:300],
                                                                     "touched": given["touched"]}}, "machine")

    def operator_result(self, status: ApprovalStatus) -> dict:
        if status.resolution is None:
            return {"state": "pending"}
        rows = [{"key": k, **r} for k, r in self.store.rows(FINDING_SET_ID, "machine").items() if r.get("request") == status.request.approval_id]
        librarian = self._librarian(rows[0]["key"]) if len(rows) > 1 else None
        if librarian and librarian.ask and librarian.ask.many_done and all(r.get("done") for r in rows):
            return {"state": "done", "words": librarian.ask.many_done(rows)}
        said = collections.Counter(w for r in rows if (w := (r.get("done") or {}).get("words")))
        words = [w if len(rows) == 1 else f"{n} \u00d7 {w}" for w, n in said.most_common(4)]
        return {"state": "done", "words": " ".join(words) or "Your answer was saved. The computer that has the text acts on it."}

    def shown(self, key: str) -> dict | None:
        """What the review shows of the text and says of this moment; None when it lies on another computer."""
        row, librarian = self.store.get(FINDING_SET_ID, key, "machine"), self._librarian(key)
        if row is None or librarian is None or librarian.ask is None:
            return None
        whole = {"key": key, **row}
        return {"line": librarian.ask.shown(whole), "now": librarian.ask.now(whole)}


class Coordinator(DashboardAccessCoordinator):
    """Acts when a decision arrives, here or through the sync."""

    def __init__(self, *, desk: Callable[[], Desk], **kwargs) -> None:
        super().__init__(consumer=None, **kwargs)
        self.desk = desk

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except ApprovalServiceError as exc:
            if exc.code == "not_found":
                return None
            raise
        if status.request.payload.get("kind") != KIND:
            return None
        if status.resolution is not None:
            self.desk().act(approval_id, status)
        return status
