/* librarian_request review in the shared approval control (Central).
 *
 * One kind for every librarian, with two buttons: its yes and its no. The X
 * decides nothing. One result shows its facts; several are a list to tick,
 * and what is unticked counts as a no. What the review shows of a text is read
 * when it is opened, on the computer that holds it, with the secret left out;
 * it is in no request. */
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
export function librarianReviewState(result, actions) {
  if (result?.state === 'done') return result.words || 'This is done.';
  return (actions || []).includes('granted') ? '' : 'This request is no longer available.';
}

/* A moment in the reader's own time and form; anything else as it is. */
export function plainValue(value) {
  const at = /^\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)$/.test(value || '') ? new Date(value) : null;
  return at && !isNaN(at) ? at.toLocaleString(undefined, {day: 'numeric', month: 'long', hour: 'numeric', minute: '2-digit'}) : value;
}

/* *lines*: the text around each result, by its finding; *now*: what is to be known at this moment. */
export function librarianReview(safe, lines = {}, unavailable = '', now = '') {
  const items = safe.items || [], one = items.length === 1, line = one ? lines[items[0].finding] : '';
  return {
    review: {
      kind: 'service', title: safe.title || 'A librarian asks',
      requester: {kind: 'Librarian', name: safe.librarian_label || '', byline: safe.machine || ''},
      fields: one
        ? [...(safe.facts || []).map(f => ({label: f.label, value: plainValue(f.value)})), ...(line ? [{label: 'Text', value: line, mono: true}] : [])]
        : items.map(i => ({control: 'choice', id: i.finding, label: i.line, value: lines[i.finding] || '', checked: true})),
      effect: [now, safe.effect].filter(Boolean).join(' '), primaryLabel: safe.yes || 'Yes', secondaryLabel: one ? safe.no || 'No' : 'None of them', unavailable,
    },
    result: {working: 'Working\u2026', success: 'Done', copy: '', fact: {name: '', byline: ''}},
  };
}

/* What a decision carries: nothing for a yes to all. */
export function chosenItems(fields) {
  const list = (fields || []).filter(f => f.control === 'choice');
  return list.every(f => f.checked !== false) ? {} : {items: list.filter(f => f.checked !== false).map(f => f.id)};
}

export async function openLibrarianCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const safe = item.safeReview || {}, unavailable = librarianReviewState(detail.review?.application_result || null, item.actions), lines = {}, now = new Set();
  if (!unavailable) {
    await Promise.all((safe.items || []).map(async i => {
      lines[i.finding] = await readJson('/api/librarians/shown/' + encodeURIComponent(i.finding)).then(r => { if (r.now) now.add(r.now); return r.line || ''; }, () => 'The text can\u2019t be read right now.');
    }));
  }
  const {review, result} = librarianReview(safe, lines, unavailable, [...now].join(' '));
  let decision = {};

  async function decide(outcome, body) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({outcome, decision: body}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
  }
  /* What was done, once it is; the answer stands in any case. */
  async function words() {
    for (let n = 0; n < 6; n++) {
      const after = (await readJson(itemUrl).catch(() => null))?.review?.application_result;
      if (after?.state === 'done') return after.words;
      await new Promise(next => setTimeout(next, 500));
    }
    return '';
  }
  return openApprovalDialog({
    retained: true, review,
    authorize: async (options, snapshot) => { decision = chosenItems(snapshot?.fields || review.fields); options.onAuthenticated(); return {}; },
    execute: async () => {
      await decide('granted', decision);
      const said = await words();
      onResolved();
      return {approved: true, words: said, execution: {ok: true}};
    },
    decline: !unavailable && (item.actions || []).includes('declined') ? async () => { await decide('declined', {}); onResolved(); } : null,
    result, onClose,
  });
}
