/* branch_fetch review in the shared approval control (Central, operator).
 *
 * A session asks to read finished code from the operator's other machines so
 * that it can put it live. What it grants is fixed: one session, one
 * repository, read-only, until the session ends or the operator takes it
 * back. Grant and decline carry nothing. Opened again while it stands, the
 * same review offers "Take back". */
import {openApprovalDialog, requestingSession} from './approval-dialog.js';

async function readJson(url, init) {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || 'This request is no longer available.');
    error.status = response.status;
    throw error;
  }
  return data;
}

export function branchFetchFacts(review) {
  return [
    ['Written by', `${review.org || '?'} sessions on your other machines`],
    ['Can change it', 'No, read only'],
    ['Ends', 'With this session, or when you take it back'],
  ];
}

/** What the review can still do: give the permission, take it back, or
 * neither, and then why. */
export function branchFetchReviewState(result, actions) {
  if (result?.state === 'standing') return {mode: 'take_back', unavailable: ''};
  if (result?.state === 'ended') return {mode: 'none', unavailable: 'This permission has ended.'};
  const open = (actions || []).includes('granted');
  return {mode: open ? 'give' : 'none', unavailable: open ? '' : 'This request is no longer available.'};
}

export async function openBranchFetchCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const requester = await requestingSession(review.session, review.requester_label || review.session);
  const organization = requester.organization || null;
  const detail = await readJson(itemUrl);
  const {mode, unavailable} = branchFetchReviewState(detail.review?.application_result || null, item.actions);
  const takingBack = mode === 'take_back';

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
      kind: 'operation',
      title: takingBack ? 'Take this permission back?' : 'Read finished code from your other machines',
      intro: takingBack
        ? 'This session can read finished code from your other machines now.'
        : 'This session puts finished code live. It needs to read what sessions on your other machines wrote.',
      primaryLabel: takingBack ? 'Take back' : '',
      organization: organization
        ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''}
        : undefined,
      requester: {kind: 'Requested by', name: review.requester_label || review.session || 'A session',
        href: requester.href, byline: requester.byline || organization?.name || ''},
      target: {type: 'Code', name: review.repo || '?'},
      facts: branchFetchFacts(review),
      consequence: takingBack ? 'After this, the session can’t read them. It can ask again.' : '',
      unavailable,
    },
    authorize: async (options) => { options.onAuthenticated(); return {}; },
    execute: async () => {
      if (takingBack) {
        await readJson('/api/worktrees/branch-fetch/' + encodeURIComponent(review.session), {method: 'DELETE'});
      } else {
        await decide('granted');
      }
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: mode === 'give' && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: takingBack
      ? {working: 'Taking back…', success: 'Permission taken back',
        copy: 'The session can no longer read code from your other machines.',
        fact: {name: review.repo || '?', byline: 'No access'}}
      : {working: 'Approving…', success: 'Permission given',
        copy: 'It ends when the session does. To take it back sooner, open it again in Central.',
        fact: {name: review.repo || '?', byline: 'Read only'}},
    onClose,
  });
}
