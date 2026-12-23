/* org_create review in the shared approval control (Central, operator).
 *
 * A session asked to create an organization (`graph org create`). The
 * operator sees the name, the short name and that they become its founding
 * owner. Authorize unlocks FIRST (a cancelled unlock records nothing), then
 * records the Grant -- which the store requires before it founds -- and then
 * runs the one creation path,
 * createOrganization (ceremony/founding.js), the same function onboarding
 * calls, with the slug, type, identity and id frozen in the request. */
import {openApprovalDialog, requestingSession} from './approval-dialog.js';

// A founding that registered but did not finish (auto-awyxd), kept in this
// page's memory per approval so Authorize again resumes it with the root
// that registered. Gone when the page goes (the accepted cost).
const incompleteFoundings = new Map();

/* The operator-facing account of a founding that stopped part way. */
export function foundingFailureText(error) {
  const progress = error?.progress;
  if (!progress) return error?.message || String(error);
  const done = progress.succeeded.length ? progress.succeeded.join(', ') : 'nothing yet';
  return `Registered on auto.network, but the creation stopped at ${progress.failed.error}. `
    + `Done: ${done}. Authorize again to resume.`;
}

/* Set-up steps that did not finish after a complete founding, or ''. */
export function setupFailureText(setup) {
  if (!setup || setup.ready || !setup.failed?.length) return '';
  return 'Organization created and registered, but these set-up steps did not finish: '
    + setup.failed.map((f) => `${f.step} (${f.error || 'failed'})`).join('; ')
    + '. Every sign-on retries them.';
}


async function readJson(url, init) {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error === 'not_found' ? 'This request is no longer available.' : (data.error || 'This request is no longer available.'));
    error.status = response.status;
    throw error;
  }
  return data;
}

/* What the review says for the request's state; '' means it can proceed. */
export function orgCreateReviewState(result, actions, resolution, existsHere = false) {
  if (result?.state === 'founded') return {state: 'founded', unavailable: 'Created.'};
  // Approved on another of your machines: only that machine founds it, and
  // the organization arrives here by sync. Never offered again here.
  if (result?.state === 'elsewhere') return {state: 'elsewhere', unavailable: 'Approved on another machine, which creates it; it arrives here by sync.'};
  // Granted on THIS machine, not founded yet (a creation that failed here):
  // Authorize runs the same creation again; the store is reused.
  if (result?.state === 'awaiting') return {state: 'awaiting', unavailable: ''};
  if (!resolution?.outcome && existsHere) return {state: 'exists', unavailable: 'An organization with this short name already exists on this machine. Decline, and ask for another name.'};
  if (resolution?.outcome && resolution.outcome !== 'granted') return {state: resolution.outcome, unavailable: 'This request is no longer available.'};
  return {state: 'pending', unavailable: (actions || []).includes('granted') ? '' : 'This request is no longer available.'};
}

export async function openOrgCreateCentralApproval(item, {onResolved = () => {}, onClose = () => {},
  ceremony = null} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  // A name taken on this machine would be refused at creation, after the
  // Grant, leaving the session waiting: say so before anything is decided.
  const existsHere = review.slug
    ? (await fetch('/api/orgs/' + encodeURIComponent(review.slug)).catch(() => null))?.ok === true
    : false;
  const view = orgCreateReviewState(detail.review?.application_result || null, item.actions,
    detail.review?.resolution || item.resolution, existsHere);
  // The requester label starts with the session handle (attention_routes.session_requester_label).
  const session = (review.requester_label || '').split(' · ')[0];
  const requester = await requestingSession(session, review.requester_label);
  const name = review.name || review.slug;

  async function decide(outcome) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision: {}}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not approved.');
  }

  async function modules() {
    if (ceremony) return ceremony;
    const [founding, root] = await Promise.all([
      import('../ceremony/founding.js'), import('../ceremony/open-root.js'),
    ]);
    return {createOrganization: founding.createOrganization, openRoot: root.openRoot};
  }

  let created = null;
  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation', title: 'Create a new organization',
      requester: {kind: 'Requested by', name: review.requester_label || 'A session',
        href: requester.href, byline: requester.byline || ''},
      fields: [{label: 'Name', value: name || '?'}],
      effect: 'A new organization is created with you as its only member.',
      unavailable: view.unavailable,
    },
    async authorize(options) {
      const {createOrganization, openRoot} = await modules();
      // Creating registers at auto.network, which needs the person's yes. Not
      // now records nothing: the request stays as it was.
      if (!incompleteFoundings.has(item.id)
          && !await window.AutonomyRegistry.ensure({reason: 'organization'})) {
        throw new Error('Nothing was created. For now, an organization needs auto.network.');
      }
      // The unlock FIRST: a cancelled unlock records nothing. The Grant must
      // come before the creation (POST /api/orgs founds under the frozen id
      // only for a granted approval, OrgCreateDesk.authorize_founding), so a
      // creation that fails after it leaves the approval awaiting -- shown in
      // Central as still needing attention -- and Authorize runs it again.
      const opened = await openRoot({...options, title: 'Create a new organization'});
      if (!opened) throw new Error('Approval cancelled.');
      options.onAuthenticated?.();
      // A replay of the same Grant is accepted, so a retry after a failed
      // creation records nothing new.
      await decide('granted');
      onResolved();
      // The Grant names the one machine that founds. If it was recorded
      // elsewhere first, this machine creates nothing.
      const after = await readJson(itemUrl);
      if (after.review?.application_result?.state !== 'awaiting') {
        throw new Error('Approved on another machine, which creates it.');
      }
      const resume = incompleteFoundings.get(item.id) || null;
      if (resume) {
        // The founding keeps its own unlocked root; this unlock only
        // authenticated the retry.
        opened.seed?.fill?.(0);
        opened.signingKey = null;
      }
      try {
        created = await createOrganization({
          slug: review.slug, type: review.type || 'shared', identity: review.identity,
          orgId: review.org_id, approvalId: item.id,
          // The creation's one unlock is the one the operator already gave.
          openRoot: async () => opened,
          transport: {fetch: (route, init) => fetch(route, init)},
          resume,
        });
      } catch (error) {
        if (error?.founding) incompleteFoundings.set(item.id, error.founding);
        else incompleteFoundings.delete(item.id);
        throw new Error(foundingFailureText(error));
      }
      incompleteFoundings.delete(item.id);
      return {};
    },
    // Every step that did not finish is named (auto-awyxd (c)).
    execute: async () => {
      const unfinished = setupFailureText(created?.setup);
      return unfinished
        ? {approved: true, execution: {ok: false, error: unfinished, org: created?.org || null}}
        : {approved: true, execution: {ok: true, org: created?.org || null}};
    },
    decline: (view.state === 'pending' || view.state === 'exists') && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Creating the organization…', success: 'Organization created', copy: '',
      fact: {name: '', byline: '', href: requester.href, linkLabel: 'View requesting session'}},
    onClose,
  });
}
