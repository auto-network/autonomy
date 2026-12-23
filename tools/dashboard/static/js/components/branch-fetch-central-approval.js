/* branch_fetch review in the shared approval control (Central, operator).
 *
 * A session asks to read finished code from the operator's other machines so
 * that it can put it live. What it grants is fixed: one session, one
 * repository, read-only, until the session ends or the operator takes it
 * back. Grant and decline carry nothing. */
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
    ['Code', review.repo || '?'],
    ['From', `Sessions of ${review.org || '?'} on your other machines`],
    ['Can change it', 'No, read only'],
    ['Ends', 'With this session, or when you take it back'],
  ];
}

export async function openBranchFetchCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const requester = await requestingSession(review.session, review.requester_label || review.session);
  const organization = requester.organization || null;
  const open = (item.actions || []).includes('granted');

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
      kind: 'operation', title: 'Read finished code from your other machines',
      intro: 'This session puts finished code live. It needs to read what sessions on your other machines wrote.',
      organization: organization
        ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''}
        : undefined,
      requester: {kind: 'Requested by', name: review.requester_label || review.session || 'A session',
        href: requester.href, byline: requester.byline || organization?.name || ''},
      target: {type: 'Code', name: review.repo || '?'},
      facts: branchFetchFacts(review),
      consequence: '',
      unavailable: open ? '' : 'This request is no longer available.',
    },
    authorize: async (options) => { options.onAuthenticated(); return {}; },
    execute: async () => {
      await decide('granted');
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: open && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Approving…', success: 'Permission given',
      copy: 'It ends when the session does.',
      fact: {name: review.repo || '?', byline: 'Read only'}},
    onClose,
  });
}
