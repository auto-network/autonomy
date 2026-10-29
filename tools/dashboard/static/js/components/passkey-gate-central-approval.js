/* passkey_gate_enrollment review in the shared approval control (Central).
 *
 * A device registered a first-use passkey at a Personal service's sign-in
 * page (trust on first use, operator 2026-10-29). The operator sees the
 * address, browser and network address it came from and approves it only if
 * it was them; the Grant makes it a gate passkey. The decision carries
 * nothing. */
import {openApprovalDialog} from './approval-dialog.js';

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

/* What the review says for each state; '' means the decision is open. */
export function passkeyReviewState(result, actions) {
  const state = result?.state || 'pending';
  if (state === 'trusted') return 'This passkey is trusted.';
  if (state === 'gone') return 'This passkey is no longer waiting.';
  return (actions || []).includes('granted') ? '' : 'This request is no longer available.';
}

export function passkeyReview(review, unavailable = '') {
  const host = review.host || 'a Personal service';
  return {
    review: {
      kind: 'service', title: 'Trust a new passkey',
      intro: 'A device registered a new passkey. Approve it only if you just did this yourself and your device shows this code.',
      target: {type: 'Code on your device', name: review.match_code || '?', byline: host},
      requester: {kind: 'Device', name: review.user_agent || 'Unknown browser', byline: host},
      facts: [['Registered at', host], ['Machine', review.machine_label || '']],
      consequence: 'This passkey will open every Personal service you publish, and the dashboard too if you publish it.',
      unavailable,
    },
    result: {working: 'Trusting passkey…', success: 'Passkey trusted',
      copy: 'The device signs in on its own now.', fact: {name: host, byline: 'Code ' + (review.match_code || '?')}},
  };
}

export async function openPasskeyGateCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const unavailable = passkeyReviewState(detail.review?.application_result || null, item.actions);
  const {review, result} = passkeyReview(item.safeReview || {}, unavailable);

  async function decide(outcome) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision: {}}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
  }

  return openApprovalDialog({
    retained: true,
    review,
    authorize: async (options) => { options.onAuthenticated(); return {}; },
    execute: async () => { await decide('granted'); onResolved(); return {approved: true, execution: {ok: true}}; },
    decline: !unavailable && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result,
    onClose,
  });
}
