/* jira_write review in the shared approval control (Central, operator).
 *
 * Design of record: bc4d034a revision 42774731, states "Jira · add comment",
 * "· transition", "· create issue", "· change field", "· change type",
 * "· story points", "· attachment". Data mapping only; the dialog,
 * authentication, progress and result are the shared control's. The decision
 * carries nothing. */
import {openApprovalDialog, requestingSession, localHref} from './approval-dialog.js';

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

function text(review) {
  return Array.isArray(review.content?.lines) ? review.content.lines.join('\n') : '';
}

// A Jira field value as a person reads it: {"name": "High"} is High, a list
// is its readable items, and plain text stays as it is.
function readable(value) {
  let parsed = value;
  try { parsed = JSON.parse(value); } catch (_) { return String(value ?? ''); }
  const one = v => (v && typeof v === 'object')
    ? (v.name ?? v.value ?? v.displayName ?? v.key ?? JSON.stringify(v)) : String(v);
  return Array.isArray(parsed) ? parsed.map(one).join(', ') : one(parsed);
}

// The fields of the ticket being created, besides the ones shown on their own.
function createFacts(r) {
  const shown = new Set(['project', 'summary', 'issuetype']);
  return (Array.isArray(r.facts) ? r.facts : [])
    .filter(fact => !shown.has(fact.label))
    .map(fact => [fact.label.charAt(0).toUpperCase() + fact.label.slice(1).replace(/_/g, ' '),
      readable(fact.value)]);
}

// Short single-line text reads as a field; longer Markdown reads below the
// fields, rendered as Jira will show it.
const SHORT = 300;
function short(value) { return value.length <= SHORT && !value.includes('\n'); }

/* Each operation: the fixed title, the issue (its key and the summary Jira
 * gave it, the key alone when that could not be fetched), what changes, and
 * one sentence of the effect (design 3118c0fe rev d909289c). */
export function jiraReview(r) {
  const key = r.target || '';
  const issue = {label: 'Issue', value: key + (r.target_summary ? ' ' + r.target_summary : '')};
  const update = (changes, extra = {}) => ({review: {title: 'Update a Jira issue',
    fields: [issue, {label: 'What changes', value: changes}], effect: 'The issue is changed in Jira as shown.', ...extra},
    result: {working: 'Updating issue…', success: 'Issue updated', copy: ''}});
  switch (r.op) {
    case 'comment': {
      const body = text(r);
      return {review: {title: 'Post a Jira comment',
        fields: [issue, ...(short(body) ? [{label: 'Comment', value: body}] : [])],
        effect: 'The comment is posted on the issue in Jira under your name.',
        ...(short(body) ? {} : {reviewLabel: 'Comment', reviewText: body, reviewFormat: 'markdown'})},
        result: {working: 'Posting comment…', success: 'Comment posted', copy: ''}};
    }
    case 'transition':
      return update(`Status: ${r.to_status || r.transition || ''}`);
    case 'create': {
      // The issue as it will be created: its fields, then its description
      // rendered from the Markdown the agent wrote.
      const description = text(r);
      return {review: {title: 'Create a Jira issue',
        fields: [{label: 'Project', value: (r.project || key) + (r.project_name ? ' — ' + r.project_name : '')},
          {label: 'Summary', value: r.summary || ''},
          ...(r.issue_type ? [{label: 'Issue type', value: r.issue_type}] : []),
          ...createFacts(r).map(([label, value]) => ({label, value}))],
        effect: 'A new issue is created in the project.',
        ...(description ? {reviewLabel: 'Description', reviewText: description, reviewFormat: 'markdown'} : {})},
        result: {working: 'Creating issue…', success: 'Issue created', copy: ''}};
    }
    case 'set_field': {
      // The value is Markdown like a comment's, and often long.
      const value = text(r);
      return short(value) ? update(`${r.field || 'Field'}: ${value}`)
        : update(`${r.field || 'Field'}, as shown below`, {reviewLabel: 'New value', reviewText: value, reviewFormat: 'markdown'});
    }
    case 'change_type':
      return update(`Type: ${r.issue_type || ''}`);
    case 'set_story_points':
      return update(`Story points: ${r.value ?? ''}`);
    case 'attach':
      return {review: {title: 'Add a Jira attachment',
        fields: [issue, {label: 'File', value: r.filename || ''}],
        effect: 'The file is attached to the issue in Jira.'},
        result: {working: 'Attaching file…', success: 'Attachment added', copy: ''}};
    default:
      return update(r.action_label || 'As requested');
  }
}

function unavailableFor(result, actions, r) {
  const state = result?.state || 'pending';
  const machine = result?.machine_label || r.machine_label || 'another machine';
  if (state === 'elsewhere') return `Approved; ${machine} carries it out.`;
  if (state === 'awaiting_execution') return 'Approved; running.';
  if (state === 'done') return 'Done.';
  if (state === 'failed') return `Jira refused it: ${result.reason || 'unknown reason'}.`;
  if (state === 'unknown') return 'Interrupted; it may or may not have been applied. Check the ticket before retrying.';
  return (actions || []).includes('granted') ? '' : 'This request is no longer available.';
}

export async function openJiraCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const r = item.safeReview || {};
  const label = r.requester_label || 'A session';
  const session = await requestingSession(label.split(' · ')[0], label);
  const organization = session.organization || null;
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  let unavailable = unavailableFor(detail.review?.application_result || null, item.actions, r);
  let shown = r;
  // A long comment or value arrives as a prefix: read it whole from the
  // machine that holds it. Without the whole text there is nothing to approve.
  if (!unavailable && ['comment', 'set_field', 'create'].includes(r.op) && r.content?.complete === false) {
    try {
      const whole = await readJson(itemUrl + '/jira-write-content');
      shown = {...r, content: {...r.content, lines: whole.lines, complete: true}};
    } catch (error) {
      // The whole text is staged only on the machine that will perform the
      // write: read it there before approving.
      unavailable = error.status === 409
        ? `The full text is on ${r.machine_label || 'another machine'}; open this request there to read it before approving.`
        : 'The full text is unavailable, so this cannot be approved.';
    }
  }
  const {review, result} = jiraReview(shown);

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
      kind: 'operation', ...review,
      organization: organization
        ? {name: organization.name, image: organization.favicon || organization.icon_data_uri || ''}
        : undefined,
      requester: {kind: 'Requested by', name: session.name, byline: session.byline || '',
        href: session.href || localHref(item.requester?.href)},
      consequence: '',
      unavailable,
    },
    authorize: async (options) => { options.onAuthenticated(); return {}; },
    execute: async () => { await decide('granted'); onResolved(); return {approved: true, execution: {ok: true}}; },
    // Decline stays available even when the review cannot be completed here.
    decline: (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {...result, fact: {name: '', byline: '', href: session.href, linkLabel: 'View requesting session'}},
    onClose,
  });
}
