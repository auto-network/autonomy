/* org_create review in the shared approval control (Central, operator).
 *
 * A session asked to create an organization (`graph org create`). The
 * operator sees the name, the short name and that they become its founding
 * owner. Authorize records the Grant FIRST -- a decline that won elsewhere
 * leaves nothing created -- and then runs the one creation path,
 * createOrganization (ceremony/founding.js), the same function onboarding
 * calls, with the slug, type, identity and id frozen in the request. */
import {openApprovalDialog, requestingSession} from './approval-dialog.js';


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

export function orgCreateFacts(review) {
  return [
    ['Organization', review.name || review.slug || '?'],
    ['Short name', review.slug || '?'],
    ['Type', review.type || 'shared'],
    ['Founding owner', 'You — your personal identity'],
  ];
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
      kind: 'operation', title: 'Create this organization',
      intro: 'Review the organization before creating it. You unlock your personal root to found it.',
      requester: {kind: 'Requested by', name: review.requester_label || 'A session',
        href: requester.href, byline: requester.byline || ''},
      target: {type: 'Organization', name},
      facts: orgCreateFacts(review),
      consequence: 'Creates the organization and its signing key, registers it, and adds it to every machine in your fleet.',
      unavailable: view.unavailable,
    },
    async authorize(options) {
      const {createOrganization, openRoot} = await modules();
      // The Grant first; a replay of the same Grant is accepted, so a retry
      // after a failed creation records nothing new.
      await decide('granted');
      onResolved();
      // The Grant names the one machine that founds. If it was recorded
      // elsewhere first, this machine creates nothing.
      const after = await readJson(itemUrl);
      if (after.review?.application_result?.state !== 'awaiting') {
        throw new Error('Approved on another machine, which creates it.');
      }
      created = await createOrganization({
        slug: review.slug, type: review.type || 'shared', identity: review.identity,
        orgId: review.org_id, approvalId: item.id,
        openRoot: async (args) => {
          const opened = await openRoot({...options, ...args, title: 'Create this organization'});
          if (opened) options.onAuthenticated?.();
          return opened;
        },
        transport: {fetch: (route, init) => fetch(route, init)},
      });
      return {};
    },
    execute: async () => ({approved: true, execution: {ok: true, org: created?.org || null}}),
    decline: (view.state === 'pending' || view.state === 'exists') && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Creating the organization…', success: 'Organization created',
      copy: 'It reaches every machine in your fleet by sync.',
      fact: {name, byline: review.slug || ''}},
    onClose,
  });
}
