/* serve_publish review in the shared approval control (Central, operator).
 *
 * An agent session asks to publish a serve link: create it, point an existing
 * one at itself, or widen its access. The operator sees exactly what the Grant
 * applies -- the hostname, the session and port it will point at, the access
 * mode -- and, for an existing link, where it points today. Grant and decline
 * carry nothing; the session's own machine publishes when the Grant reaches it. */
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

const ACCESS = {public: 'Anyone with the link', oidc: 'Organization members', personal: 'Only you'};

export function accessLabel(mode, org = '') {
  if (mode === 'oidc' && org) return `${org} members`;
  return ACCESS[mode] || mode || 'unknown';
}

/* What the review says for each state; '' means the decision is open. */
export function servePublishReviewState(result, actions, review = {}) {
  const state = result?.state || 'pending';
  const machine = result?.machine_label || review.machine_label || 'another machine';
  const origin = result?.origin || review.origin || 'the link';
  if (state === 'elsewhere') return {state, unavailable: `Approved; ${machine} publishes it.`};
  if (state === 'awaiting_publication') return {state, unavailable: 'Approved; publishing.'};
  if (state === 'applied') return {state, unavailable: `Published: ${origin}.`};
  if (state === 'failed') return {state, unavailable: `Not published: ${result.reason || 'unknown reason'}.`};
  if (state === 'unknown') return {state, unavailable: `Not published: ${result.reason || 'publishing was interrupted'}.`};
  return {state, unavailable: (actions || []).includes('granted') ? '' : 'This request is no longer available.'};
}

/* The link, what it points to and who can open it; for an existing link,
 * what changes is shown beside what it was. */
export function servePublishFields(review, org = '') {
  const link = review.hostname || String(review.origin || '?').replace(/^https:\/\//, '');
  const target = `${review.session || 'the session'} · port ${review.port ?? '?'}`;
  const who = accessLabel(review.access_mode, org);
  const current = review.current_target && typeof review.current_target === 'object' ? review.current_target : null;
  const was = current ? {target: `${current.session_id || current.kind || 'another target'} · port ${current.port ?? '?'}`,
    who: accessLabel(current.access_mode, org)} : null;
  return [
    {label: 'Link', value: link},
    {label: 'What it points to', value: target + (was && was.target !== target ? ` (was: ${was.target})` : '')},
    {label: 'Who can open it', value: who + (was && was.who !== who ? ` (was: ${was.who})` : '')},
  ];
}

export function servePublishEffect(review, org = '') {
  const who = accessLabel(review.access_mode, org);
  if (review.change === 'repoint') return 'The link now opens the session’s port, including for people already given it.';
  if (review.change === 'widen') return review.access_mode === 'public'
    ? `People outside ${org || 'the organization'} can open the link.` : `${who} can open the link.`;
  return review.access_mode === 'public' ? 'The link goes live and opens the session’s port for anyone who has it.'
    : `The link goes live and opens the session’s port for ${who === 'Only you' ? 'you only' : who}.`;
}

const TITLES = {create: 'Publish a link', repoint: 'Re-point a link', widen: 'Widen access to a link'};

export async function openServePublishCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const view = servePublishReviewState(detail.review?.application_result || null, item.actions, review);
  const requester = await requestingSession(review.session, review.requester_label || review.session);
  const organization = requester.organization || null;

  async function decide(outcome) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision: {}}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
  }

  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation', title: TITLES[review.change] || TITLES.create,
      organization: organization
        ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''}
        : undefined,
      requester: {kind: 'Requested by', name: review.requester_label || review.session || 'A session',
        href: requester.href, byline: requester.byline || organization?.name || ''},
      fields: servePublishFields(review, organization?.name || ''),
      effect: servePublishEffect(review, organization?.name || ''),
      unavailable: view.unavailable,
    },
    authorize: async (options) => { options.onAuthenticated(); return {}; },
    execute: async () => {
      await decide('granted');
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: !view.unavailable && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Approving…', success: 'Link approved', copy: '',
      fact: {name: '', byline: '', href: requester.href, linkLabel: 'View requesting session'}},
    onClose,
  });
}
