/* org_role_define review in the shared approval control (Central, operator).
 *
 * A session asked to define a role in an organization, or a new version of
 * one (`graph org role define`, auto-1gcbp). The operator sees the
 * organization, the role and its version, what the role can do in the scope
 * catalog's words, how people join it, and for a new version what it takes
 * from everyone who holds it (the Members screen's lostScopes wording).
 * Approve unlocks and runs the one role ceremony (ceremony/org-role.js
 * defineRole, signed with the organization root), pinned to the version the
 * request froze; the Grant is recorded only once the definition is on the
 * ledger. The session reads the role back (org_role_define_central.py). */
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

function membership(org) {
  return readJson('/api/orgs/' + encodeURIComponent(org) + '/membership');
}

const JOINING = {
  'admin-ack': 'After approval',
  sponsor: 'When the inviter approves',
  self: 'Immediately, on a direct invitation',
};

function roleWord(name) {
  const text = String(name || '');
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : text;
}

/* The Members screen's sentence for what a new version removes
 * (org-membership.js roleFormHtml, lostScopes). */
export function removesSentence(name, removes) {
  if (!removes || !removes.length) return '';
  return 'Removing ' + removes.map(s => s.label || s.scope).join(', ').toLowerCase()
    + ' from everyone who holds ' + roleWord(name) + '. Storage records this as a contraction.';
}

export function joiningText(review) {
  const words = JOINING[review.claim_requires] || review.claim_requires || '?';
  if (review.claim_requires !== 'admin-ack') return words;
  const n = review.approver_threshold || 1;
  return words + ' (' + n + (n === 1 ? ' approver)' : ' approvers)');
}

/* What the review says for the request's state; '' means it can proceed. */
export function orgRoleDefineReviewState(result, actions, resolution) {
  // The ledger holds exactly this version. Granted: done. Undecided (its
  // ceremony ran but the Grant was not recorded): Approve records it and
  // signs nothing.
  if (result?.state === 'defined') return {state: 'defined',
    unavailable: resolution?.outcome ? 'Defined.' : ''};
  if (result?.state === 'superseded') return {state: 'superseded',
    unavailable: 'This role was changed since the request; this version can no longer be signed.'};
  if (result?.state === 'awaiting') return {state: 'awaiting', unavailable: ''};
  if (resolution?.outcome && resolution.outcome !== 'granted') return {state: resolution.outcome, unavailable: 'This request is no longer available.'};
  return {state: 'pending', unavailable: (actions || []).includes('granted') ? '' : 'This request is no longer available.'};
}

export async function openOrgRoleDefineCentralApproval(item, {onResolved = () => {}, onClose = () => {},
  ceremony = null} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const view = orgRoleDefineReviewState(detail.review?.application_result || null, item.actions,
    detail.review?.resolution || item.resolution);
  const session = (review.requester_label || '').split(' · ')[0];
  const requester = await requestingSession(session, review.requester_label);
  const isVersion = review.base_version != null;
  const title = isVersion ? 'New role version' : 'Define a role';

  async function decide(outcome) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision: {}}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not approved.');
  }

  async function modules() {
    if (ceremony) return ceremony;
    const [root, role] = await Promise.all([
      import('../ceremony/open-root.js'), import('../ceremony/org-role.js'),
    ]);
    return {openRoot: root.openRoot, defineRole: role.defineRole};
  }

  const can = (review.scopes || []).map(s => s.label || s.scope);
  const removes = removesSentence(review.name, review.removes);
  const effect = view.state === 'superseded' ? ''
    : view.state === 'defined' ? 'This version is already on the ledger. Approving records it; nothing is signed again.'
    : (isVersion
      ? 'Version ' + review.version + ' replaces version ' + review.base_version + ' for everyone who holds it.'
        + (removes ? ' ' + removes : '')
      : 'Signed with the organization root. Granted by name afterwards.');
  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation', title,
      requester: {kind: 'Requested by', name: review.requester_label || 'A session',
        href: requester.href, byline: requester.byline || ''},
      fields: [
        {label: 'Organization', value: review.org_name || review.org || '?'},
        {label: 'Role', value: roleWord(review.name) + (isVersion ? ' · version ' + review.version : '')},
        {label: 'Can', value: can.length ? can.join('\n') : 'Nothing beyond membership'},
        {label: 'Joining', value: joiningText(review)},
        ...(review.removes?.length
          ? [{label: 'Removes', value: review.removes.map(s => s.label || s.scope).join('\n')}] : []),
      ],
      effect,
      unavailable: view.unavailable,
    },
    async authorize(options) {
      const {openRoot, defineRole} = await modules();
      if (view.state === 'defined') return {};
      // A ceremony that does not complete is not granted: the unlock comes
      // first (cancelled: nothing recorded), the definition is signed here,
      // and the Grant is recorded only in execute.
      const opened = await openRoot({...options, title,
        detail: 'Unlock your personal identity to open the organization root and sign the definition.'});
      if (!opened) throw new Error('Approval cancelled.');
      try {
        options.onAuthenticated?.();
        // The request never expires, so the role is read again NOW: one
        // defined or re-versioned since is never overwritten. The version is
        // pinned too, so a race fails rather than overwrites.
        const now = (await membership(review.org)).role_defs || [];
        const current = now.find(role => role && role.name === review.name);
        if (!isVersion && current) throw new Error(roleWord(review.name) + ' was defined since this request was made.');
        if (isVersion && (!current || current.version !== review.base_version)) {
          throw new Error(roleWord(review.name) + ' changed since this request was made; ask again for a new version.');
        }
        const threshold = review.claim_requires === 'admin-ack' ? (review.approver_threshold || 1) : null;
        return await defineRole({fetchImpl: (route, init) => fetch(route, init), org: review.org,
          personalRootSeed: opened.seed, name: review.name, scopeSet: [...(review.scope_set || [])],
          claimRequires: review.claim_requires, approverThreshold: threshold,
          version: review.version});
      } catch (error) {
        if (error && error.reason) throw new Error('The organization refused this definition: ' + error.reason + '.');
        throw error;
      } finally {
        if (opened.seed && opened.seed.fill) opened.seed.fill(0);
      }
    },
    execute: async () => {
      // Defined: only now is the request granted. A replay of the same Grant
      // (a retry) is accepted.
      try {
        await decide('granted');
      } catch (error) {
        throw new Error('The role was defined, but this request was not approved '
          + '(it was decided elsewhere).');
      }
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: (view.state === 'pending' || view.state === 'superseded')
      && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Signing the role…', success: isVersion ? 'Role version signed' : 'Role defined', copy: '',
      fact: {name: '', byline: '', href: requester.href, linkLabel: 'View requesting session'}},
    onClose,
  });
}
