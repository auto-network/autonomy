/* org_invite review in the shared approval control (Central, operator).
 *
 * A session asked to invite a host into an organization by the host's own
 * persona key (auto-yhsbs.10). The operator sees the organization, that it
 * joins as Host, the host's name, and who asked -- no form of the key: it is
 * data the session read, which no one can verify by eye. A ceremony that
 * does not complete is not granted: Authorize unlocks, then runs the
 * Membership screen's own invite (ceremony/org-invite-link.js) with that one
 * unlock -- the Host role if needed, the invitation bound to that key, its
 * join link -- and the Grant is recorded only after the link is published. The session reads the
 * result back (org_invite_central.py); nothing is shown to copy here. */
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

/* Whether the organization defines the Host role now (the Membership
 * view's role_defs, read from its fold). */
function hostRoleExists(view) {
  return (view.role_defs || []).some(role => role && role.name === 'host');
}

/* Whether *key* is a member now: it has joined, so there is nothing to
 * invite (auto-f7brg). */
function alreadyMember(view, key) {
  return (view.members || []).some(member => member && (member.persona === key || member.current_key === key));
}

const ALREADY_A_HOST = 'Already a host here.';

/* What the review says for the request's state; '' means it can proceed. */
export function orgInviteReviewState(result, actions, resolution) {
  if (result?.state === 'published') return {state: 'published', unavailable: 'Invited.'};
  // Undecided, but the host joined since (through another approval): never
  // mint again; Decline clears it.
  if (result?.state === 'joined') return {state: 'joined', unavailable: ALREADY_A_HOST};
  // Granted, the invitation not published yet (one that failed after the
  // Grant): Authorize runs the invite again.
  if (result?.state === 'awaiting') return {state: 'awaiting', unavailable: ''};
  if (resolution?.outcome && resolution.outcome !== 'granted') return {state: resolution.outcome, unavailable: 'This request is no longer available.'};
  return {state: 'pending', unavailable: (actions || []).includes('granted') ? '' : 'This request is no longer available.'};
}

export async function openOrgInviteCentralApproval(item, {onResolved = () => {}, onClose = () => {},
  ceremony = null} = {}) {
  const review = item.safeReview || {};
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const view = orgInviteReviewState(detail.review?.application_result || null, item.actions,
    detail.review?.resolution || item.resolution);
  // The requester label starts with the session handle (attention_routes.session_requester_label).
  const session = (review.requester_label || '').split(' · ')[0];
  const requester = await requestingSession(session, review.requester_label);

  async function decide(outcome) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision: {}}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not approved.');
  }

  async function modules() {
    if (ceremony) return ceremony;
    const [invite, inviteLink, linkSigning, root, role] = await Promise.all([
      import('../ceremony/org-invite.js'), import('../ceremony/org-invite-link.js'),
      import('./link-signing.js'), import('../ceremony/open-root.js'),
      import('../ceremony/org-role.js'),
    ]);
    return {mintOrgInvite: invite.mintOrgInvite, inviteLink, linkSigning, openRoot: root.openRoot,
      defineRole: role.defineRole, hostRole: role.HOST_ROLE_DEFINITION};
  }

  let prepared = null;
  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation', title: 'Invite a host',
      requester: {kind: 'Requested by', name: review.requester_label || 'A session',
        href: requester.href, byline: requester.byline || ''},
      fields: [
        {label: 'Organization', value: review.org_name || review.org || '?'},
        {label: 'Joins as', value: 'Host'},
        {label: 'Host', value: review.label || '?'},
        ...(review.define_host_role ? [{label: 'Host role', value: 'Defined by this approval'}] : []),
      ],
      // Not true of a host that has already joined.
      effect: view.state === 'joined' ? '' : 'Joins when it claims this invitation. No second approval.',
      unavailable: view.unavailable,
    },
    async authorize(options) {
      const {mintOrgInvite, inviteLink, linkSigning, openRoot, defineRole, hostRole} = await modules();
      // The operator's rule: a ceremony that does not complete is not
      // granted. So the unlock comes first (cancelled: nothing recorded),
      // the invitation is minted and its link prepared here, and the Grant
      // is recorded only in execute, once the link is published.
      const opened = await openRoot({...options, title: 'Invite a host',
        detail: 'Unlock your personal identity to sign the invitation and publish its link.'});
      if (!opened) throw new Error('Approval cancelled.');
      try {
        options.onAuthenticated?.();
        // Read again now: the host may have joined while this was open.
        const view = await membership(review.org);
        if (alreadyMember(view, review.invitee_pub)) throw new Error(ALREADY_A_HOST);
        // An organization without the Host role gets it first, from the one
        // fixed definition, signed with its root opened by the same unlock.
        // The request was filed earlier and never expires, so whether the
        // role exists is read again NOW, and the definition is pinned to
        // version 1: one defined (or edited) since is left untouched, and a
        // race fails rather than overwrites.
        if (review.define_host_role && !hostRoleExists(view)) {
          await defineRole({fetchImpl: (route, init) => fetch(route, init), org: review.org,
            personalRootSeed: opened.seed, name: hostRole.name, scopeSet: [...hostRole.scopeSet],
            claimRequires: hostRole.claimRequires, contentGranting: hostRole.contentGranting,
            version: 1});
        }
        prepared = await inviteLink.prepareInviteLink({
          fetchImpl: (route, init) => fetch(route, init), mintOrgInvite, linkSigning, opened,
          org: review.org, orgUuid: review.org_uuid, genesisId: review.genesis_id,
          role: review.role, expiry: Date.now() + (review.expiry_days || 7) * 86400000,
          invitePub: review.invitee_pub, label: review.label || '',
        });
      } finally {
        if (opened.seed && opened.seed.fill) opened.seed.fill(0);
      }
      return prepared.signed;
    },
    execute: async () => {
      const {inviteLink} = await modules();
      await inviteLink.publishInviteLink({fetchImpl: (route, init) => fetch(route, init), prepared});
      // Minted and published: only now is the request granted. A replay of
      // the same Grant (a retry) is accepted.
      try {
        await decide('granted');
      } catch (error) {
        throw new Error('The invitation was published, but this request was not approved '
          + '(it was decided elsewhere). Deactivate the invitation in Membership.');
      }
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: (view.state === 'pending' || view.state === 'joined') && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {working: 'Publishing the invitation…', success: 'Host invited', copy: '',
      fact: {name: '', byline: '', href: requester.href, linkLabel: 'View requesting session'}},
    onClose,
  });
}
