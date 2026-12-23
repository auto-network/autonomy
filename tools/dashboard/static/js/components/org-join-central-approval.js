/* org_join_request in the shared approval control (Central).
 *
 * Somebody asks to join an organization. The item says who, and leads to the
 * organization's members page, where the request stands on top and is
 * approved with the person's own signature. Nothing is decided here. */
import {openApprovalDialog} from './approval-dialog.js';

export function joinReview(review, {state, organization} = {}) {
  return {
    review: {
      kind: 'operation',
      title: `${review.name || 'Somebody'} wants to join`,
      organization: {name: review.organization_name || ''},
      // The control says "Requested by": that is the newcomer.
      requester: {name: review.name || 'Somebody', byline: ''},
      fields: [
        {label: 'Organization', value: review.organization_name || ''},
        {label: 'Invited by', value: review.invited_by || 'An invitation link'},
        {label: 'Would be', value: review.role ? review.role.charAt(0).toUpperCase() + review.role.slice(1) : 'Member'},
      ],
      effect: 'On the next page you let them in or not. The name is what they call themselves.',
      primaryLabel: 'Look at it',
      unavailable: state === 'settled' ? 'This request is settled.'
        : state === 'not-here' ? "This organization isn't on this computer yet."
        // No answer about where it lies: nothing to open.
        : !organization ? "This request can't be opened right now. Look on the organization's members page." : '',
    },
    result: {working: 'Opening…', success: '', copy: '', fact: {name: '', byline: ''}},
  };
}

export async function openOrgJoinCentralApproval(item, {onClose = () => {}} = {}) {
  const response = await fetch('/api/attention/items/' + encodeURIComponent(item.id));
  const detail = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error('This request is no longer available.');
  const here = detail.review?.application_result || {};
  const {review, result} = joinReview(item.safeReview || {}, here);
  const dialog = openApprovalDialog({
    retained: true,
    review,
    // The members page takes over: this dialog leaves, undecided.
    authorize: async () => {
      dialog.dispose();
      window.AutonomyOrgSettings.open(here.organization, {screen: 'membership'});
      return new Promise(() => {});
    },
    execute: async () => { throw new Error('A join request is approved on the members page.'); },
    decline: null,
    result,
    onClose,
  });
  return dialog;
}
