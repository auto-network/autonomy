/* github_write review in the shared approval control (Central, operator).
 *
 * A session's consequential gh command (merge, close, approve, rerun,
 * anything the gh broker does not run directly) waits for the member. The
 * review shows exactly what runs: the command line, the repository it runs
 * against, and each file the command reads (its first lines, size and
 * sha256). Grant and decline carry nothing; the session's own machine runs
 * the command once when the Grant reaches it (github_write_central.py). */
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

const TITLES = {
  'pr merge': 'Merge this pull request',
  'pr close': 'Close this pull request',
  'pr review': 'Approve this pull request',
  'run rerun': 'Re-run this workflow run',
  'workflow run': 'Run this workflow',
};

function size(bytes) {
  const n = Number(bytes) || 0;
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

/* What the operator reads: the command, then each file it reads. */
export function githubReview(r) {
  const files = Array.isArray(r.files) ? r.files : [];
  let text = r.command_line || '';
  for (const f of files) {
    const lines = Array.isArray(f.lines) ? f.lines : [];
    const note = f.complete ? '' : lines.length ? ', first lines shown' : ', not text';
    text += `\n\n${f.name} (${size(f.size)}${note})` + (lines.length ? '\n' + lines.join('\n') : '');
  }
  return {
    review: {
      title: TITLES[r.command] || 'Run this GitHub command',
      intro: 'This command changes GitHub with your token. It runs once, exactly as shown, if you allow it.',
      target: {type: 'Repository', name: r.repository || ''},
      facts: [['Command', `gh ${r.command || ''}`]],
      reviewLabel: 'Runs', reviewText: text,
      technical: [['Session', r.session || ''], ['Runs on', r.machine_label || ''],
        ...files.map(f => [`sha256 ${f.name}`, f.sha256 || ''])],
    },
    result: {working: 'Approving…', success: 'Approved',
      copy: `The command runs once on ${r.machine_label || 'the session\'s machine'}.`},
  };
}

export function githubUnavailable(result, actions, r) {
  const state = result?.state || 'pending';
  const machine = result?.machine_label || r.machine_label || 'another machine';
  if (state === 'elsewhere') return `Approved; ${machine} runs it.`;
  if (state === 'awaiting_execution') return 'Approved; running.';
  if (state === 'done') return result.exit_code ? `Ran; gh exited ${result.exit_code}: ${result.reason || ''}` : 'Done.';
  if (state === 'failed') return `Not run: ${result.reason || 'unknown reason'}.`;
  if (state === 'unknown') return 'Interrupted; it may or may not have reached GitHub. Check the repository before asking again.';
  return (actions || []).includes('granted') ? '' : 'This request is no longer available.';
}

export async function openGithubWriteCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const r = item.safeReview || {};
  const label = r.requester_label || r.session || 'A session';
  const session = await requestingSession(r.session || label.split(' · ')[0], label);
  const organization = session.organization || null;
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const detail = await readJson(itemUrl);
  const unavailable = githubUnavailable(detail.review?.application_result || null, item.actions, r);
  const {review, result} = githubReview(r);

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
    decline: (item.actions || []).includes('declined')
      ? async () => { await decide('declined'); onResolved(); } : null,
    result: {...result, fact: {name: r.repository || '', byline: r.command_line || ''}},
    onClose,
  });
}
