/* vault_open review in the shared approval control (Central, operator session).
 *
 * Releasing a saved credential is two server steps behind one operator
 * gesture: the Grant is recorded with an empty decision (resolutions replicate
 * to every personal machine, so the content key can never ride them), then the
 * content key opened by the factor ceremony goes to this Dashboard's delivery
 * endpoint, which writes the value to the requesting session and returns a
 * value-free receipt. The key lives only in this function's memory and its
 * reference is cleared once the delivery settles. It is a JS string, which
 * cannot be overwritten in place: clearing drops the reference, it does not
 * wipe the bytes.
 *
 * Approved on another machine than the requesting session's, this Dashboard
 * opens the credential and seals it to the request's one-time reply key; the
 * sealed value rides the Grant and the requesting machine delivers it. A
 * Grant whose delivery did not finish offers Deliver, which repeats the
 * ceremony; nothing about the key is ever stored to resume from.
 *
 * A secret only the dashboard uses unasked (review.mode 'click',
 * auto-r2lpw.20) has no ceremony: Approve records the empty Grant and the
 * requesting machine's Dashboard opens and delivers it itself. The dialog
 * reads the same; only the button path differs. */
import {localHref, openApprovalDialog, requestingSession} from './approval-dialog.js';
import {collectVaultOpeners, clearVaultOpeners} from '../ceremony/open-vault.js';
import {openContentKey} from '../ceremony/policy-class-open.js';

// The endpoint's fixed error codes, in the words the operator reads.
const ERRORS = {
  session_gone: 'The session ended before the secret reached it. It must ask again.',
  elsewhere: 'This release was already approved.',
  binding_drift: 'The session or the saved secret changed since the request. The session must ask again.',
  open_failed: 'The secret could not be opened. Try again.',
  not_actionable: 'This release is no longer waiting for a decision.',
  delivery_failed: 'The secret could not reach the session. The session must ask again.',
  not_found: 'This request is no longer available.',
  invalid_request: 'This release request is incomplete.',
  unavailable: 'The Dashboard could not complete this release. Try again.',
};

function lifetime(seconds) {
  if (!seconds) return 'Until this session ends';
  if (seconds % 3600 === 0) return `${seconds / 3600} hour${seconds === 3600 ? '' : 's'}`;
  if (seconds % 60 === 0) return `${seconds / 60} minute${seconds === 60 ? '' : 's'}`;
  return `${seconds} seconds`;
}

async function readJson(url, init) {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(ERRORS[data.error] || data.error || 'This request is no longer available.');
    error.status = response.status;
    error.code = data.error || '';
    throw error;
  }
  return data;
}

/* What the review says for each delivery state; '' means the action is open.
 * *browser*: the shared browser holds it, the session gets nothing. */
export function vaultReviewState(result, actions, click = false, browser = false) {
  const state = result?.state || 'pending';
  if (click && state === 'awaiting_delivery') {
    return {state, deliver: false, unavailable: 'Approved. The secret is on its way to the session.'};
  }
  if (state === 'elsewhere') {
    return {state, deliver: false, unavailable: 'This release was already approved.'};
  }
  if (state === 'awaiting_delivery') return {state, deliver: true, unavailable: ''};
  if (state === 'session_gone') {
    return {state, deliver: false, unavailable: 'Approved, but the session ended before delivery. It must ask again.'};
  }
  if (state === 'delivered') return {state, deliver: false, unavailable: browser ? 'You allowed this already.' : 'The secret reached the session.'};
  if (state === 'delivery_failed') {
    return {state, deliver: false, unavailable: browser
      ? 'Approved, but it didn\u2019t work. The session must ask again.'
      : 'The secret could not reach the session. The session must ask again.'};
  }
  return {state, deliver: false,
    unavailable: (actions || []).includes('granted') ? '' : 'This request is no longer available.'};
}

export async function openVaultCentralApproval(item, {
  onResolved = () => {}, onClose = () => {},
  collect = collectVaultOpeners, openKey = openContentKey,
} = {}) {
  const read = readJson;
  const review = item.safeReview || {};
  const click = review.mode === 'click';
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await read(itemUrl);
  const result = detail.review?.application_result || null;
  const label = review.requester_label || 'A session';
  const session = await requestingSession(label.split(' · ')[0], label);
  const organization = session.organization || null;
  // deliver_to=browser: the browser capability holds the sign-in store for
  // the session's sign-ins and the session never receives it.
  const browser = review.deliver_to === 'browser';
  const view = vaultReviewState(result, item.actions, click, browser);
  const secret = review.friendly_name || review.target || 'Secret';
  const orgName = organization?.name || review.organization_name || '';
  const sessionName = session.name || label;
  // Which site is released is not decided yet (operator, 2026-11-02): the
  // request releases the whole sign-in store, so no Site field is shown.
  const fields = [
    ...(browser ? [] : [{label: 'Secret', value: secret}]),
    {label: 'Session', value: sessionName},
    ...(orgName ? [{label: 'Organization', value: orgName}] : []),
  ];
  const lasting = review.ttl_seconds ? 'for ' + lifetime(review.ttl_seconds) : 'while it runs';
  const effect = (!view.deliver ? '' : browser ? 'You approved this earlier, but it isn\u2019t in force yet. '
    : 'You approved this earlier, but it did not reach the session. ') + (browser
    ? 'The shared browser can sign in to the sites stored for the session; the session never sees the passwords.'
    : `The session receives the secret and can use it ${lasting}.`);

  async function decide(outcome, decision = {}) {
    const response = await read(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({outcome, decision}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
  }

  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation',
      title: browser ? 'Allow agent browser to access browser logins' : 'Release secret into session?',
      organization: organization ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''} : undefined,
      requester: {kind: 'Requesting session', name: sessionName, byline: session.byline || '', href: session.href || localHref(item.requester?.href)},
      fields, effect,
      unavailable: view.unavailable,
    },
    authorize: async (options) => {
      if (click) { options.onAuthenticated(); return {}; }
      // The ceremony material is served only here, only to the operator, and
      // only while this machine can still deliver.
      const {ceremony, bundle} = await read(itemUrl + '/vault-open-bootstrap');
      let gathered;
      try {
        gathered = await collect(ceremony, options);
        if (options.signal?.aborted) throw new Error('Approval cancelled.');
        options.onAuthenticated();
        return {content_key: await openKey(bundle, gathered.openers)};
      } finally {
        clearVaultOpeners(gathered);
      }
    },
    execute: async (decision) => {
      if (click) {
        await decide('granted');
        onResolved();
        return {approved: true, execution: {ok: true}};
      }
      try {
        if (!view.deliver && !result?.seal) await decide('granted');
        const delivered = await read(itemUrl + '/vault-open-delivery', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({content_key: decision.content_key}),
        });
        // Requested on another machine: the Grant carries the sealed value,
        // and that machine delivers it.
        if (delivered.sealed_value) await decide('granted', {sealed_value: delivered.sealed_value});
        onResolved();
        // The shared control confirms only a result whose execution is ok.
        return {approved: true, execution: {ok: true, ...(delivered.receipt || {})}};
      } finally {
        decision.content_key = '';
      }
    },
    decline: !view.deliver && !view.unavailable && (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {
      working: browser ? 'Releasing sign-in…' : 'Releasing secret…',
      success: browser ? 'Sign-in released' : 'Secret released',
      copy: '',
      fact: {name: '', byline: '', href: session.href, linkLabel: 'View requesting session'},
    },
    onClose,
  });
}
