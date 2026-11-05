/* shared_folder_commit review in the shared approval control (Central, operator).
 *
 * A session asks to commit a change to an organization-shared folder that
 * sends more than 100 MB. The operator sees what the host measured: the
 * folder, the generation it creates, the bytes it sends against the limit,
 * and which files changed. Grant and decline carry nothing; the session's
 * machine publishes the commit when the Grant reaches it. */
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

export function megabytes(n) {
  const value = Number(n);
  return Number.isFinite(value) ? (value / 1e6).toFixed(1) + ' MB' : '?';
}

export function sharedFolderCommitFacts(review) {
  const facts = [
    ['Folder', review.folder || '?'],
    ['Generation', `${review.parent_generation ?? '?'} → ${review.new_generation ?? '?'}`],
    ['Sends', `${megabytes(review.commit_bytes)} (limit ${megabytes(review.limit_bytes)})`],
    ['Files changed', String(review.changed_files ?? 0) +
      (review.deleted_files ? ` · ${review.deleted_files} removed` : '')],
  ];
  const files = Array.isArray(review.files) ? review.files : [];
  if (files.length) facts.push(['Changed', files.slice(0, 5).join(', ') + (files.length > 5 ? ', …' : '')]);
  return facts;
}

export async function openSharedFolderCommitCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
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
      kind: 'operation', title: 'Commit to a shared folder',
      intro: 'This commit sends more than the 100 MB limit to every machine that keeps the folder.',
      organization: organization
        ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''}
        : undefined,
      requester: {kind: 'Requested by', name: review.requester_label || review.session || 'A session',
        href: requester.href, byline: requester.byline || organization?.name || ''},
      target: {type: 'Shared folder', name: review.folder || '?'},
      facts: sharedFolderCommitFacts(review),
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
    result: {working: 'Approving…', success: 'Commit approved',
      copy: 'The session’s machine publishes the commit.',
      fact: {name: review.folder || '?', byline: megabytes(review.commit_bytes)}},
    onClose,
  });
}
