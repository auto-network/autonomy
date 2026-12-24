/* workspace_reach review in the shared approval control (Central, operator).
 *
 * A workspace gets something of this computer beyond its own container: all
 * rights for a Docker of its own, the computer's network, its folders. One
 * request names one workspace somebody wants to start, or once all that have
 * such rights here. The servers that an organization's mail password goes to
 * are one entry more, under the name '@mailbox'. The yes names the ones that are ticked. */
import {openApprovalDialog} from './approval-dialog.js';

async function readJson(url, init) {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || 'This request is no longer available.');
  return data;
}

const FULL = 'all-rights';
const full = (w) => (w.has || []).includes(FULL);

const mail = (w) => w.workspace === '@mailbox';

/** "imap.example.com, smtp.example.com, with the password NAME" */
function serversOf(w) {
  const all = (w.has || []).map((has) => /^mailbox:([^@]+)@(.+):(\d+)$/.exec(has)).filter(Boolean);
  const names = [...new Set(all.map(([, name]) => name))];
  const several = (port) => all.length !== new Set(all.map(([, , host]) => host)).size ? `:${port}` : '';
  const which = names.map((name) => (name === 'this-computer' ? 'this computer’s own password' : `the password ${name}`));
  return `${all.map(([, , host, port]) => host + several(port)).join(', ')}, with ${which.join(' and ')}`;
}

/** What a workspace gets, in a few words. */
export function getsOf(w) {
  if (mail(w)) return serversOf(w);
  const said = [];
  const other = [];
  for (const has of w.has || []) {
    if (has === FULL) said.push('Docker of its own');
    else if (has === 'network') said.push('this computer’s network');
    else if (has === 'folders') said.push('folders of this computer');
    else if (has.startsWith('folder:')) said.push(`the folder ${has.slice(7)} of this computer`);
    else if (has.startsWith('key:')) said.push(`one of your own keys: ${has.slice(4)}`);
    else other.push(has.replace(/^(variable|runtime):/, ''));
  }
  if (other.length) said.push(other.join(', '));
  const text = said.join(' and ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** At the start of a line. A name someone gave stands as they wrote it. */
function requester(machine) {
  return machine === 'an unnamed computer' ? 'An unnamed computer' : machine || 'This computer';
}

function computers(review) {
  const names = [review.machine, ...(review.machines || [])];
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : '';
}

const CHANGE = 'until these rights, its image or its start script change.';

/** The sentences of a request, from what the dashboard found out. */
export function workspaceReachWords(review) {
  const all = review.workspaces || [];
  const network = all.some((w) => (w.has || []).includes('network'))
    ? 'Sessions on this computer’s own network also reach what listens only there.' : '';
  const where = computers(review);
  const sentences = (...said) => said.filter(Boolean).join(' ');
  if (all.length === 1) {
    const [one] = all;
    if (mail(one)) {
      return {
        title: `May the mail of ${one.org_name} use these servers?`, lead: '',
        intro: 'The mail password is sent to them.',
        effect: sentences('Until you allow it, no mail is read or sent there.', where ? `It counts for ${where}` : 'It counts',
          'until a server or the password’s name changes.'),
      };
    }
    return {
      title: `May ${one.name} (${one.org_name}) have ${full(one) ? 'full' : 'more'} rights on this computer?`,
      lead: '',
      intro: sentences(full(one) && 'Its sessions run Docker of their own. They can reach everything on this computer, your keys and other sessions’ files too.', network),
      effect: sentences(`Any session of ${one.org_name} that can start this workspace can use these rights.`,
        (where ? `It counts for ${where} ` : 'It counts ') + CHANGE),
    };
  }
  return {
    title: `May these ${all.length} ${all.some(mail) ? '' : 'workspaces '}keep their rights on your computer${where ? 's' : ''}?`,
    lead: all.some(full) ? `Sessions with Docker of their own can reach everything on ${where ? 'these computers' : 'this computer'}, your keys and other sessions’ files too.` : '',
    intro: 'These workspaces have these rights today. This version asks you first. Any session of the same organization that can start one can use its rights.',
    effect: sentences('The ones you leave out, or all if you decline, can’t start sessions until you allow them. Running sessions go on.',
      all.some(mail) && 'Mail you leave out waits: its password is sent nowhere.',
      network, where && `It counts for ${where}.`),
  };
}

/** The list's rows: the sentence that matters, then each organization's workspaces under its name. */
function listRows(all, lead, key) {
  const rows = lead ? [{control: 'lead', value: lead}] : [];
  for (const org of [...new Set(all.map((w) => w.org_name))].sort((a, b) => a.localeCompare(b))) {
    rows.push({control: 'heading', value: org});
    for (const w of all.filter((x) => x.org_name === org).sort((a, b) => full(b) - full(a) || a.name.localeCompare(b.name))) {
      rows.push({label: mail(w) ? `The mail of ${org}` : w.name, value: getsOf(w), control: 'choice', checked: true, key: key(w)});
    }
  }
  return rows;
}

export async function openWorkspaceReachCentralApproval(item, {onResolved = () => {}, onClose = () => {}} = {}) {
  const review = item.safeReview || {};
  const all = review.workspaces || [];
  const words = workspaceReachWords(review);
  const itemUrl = '/api/attention/items/' + encodeURIComponent(item.id);
  const open = (item.actions || []).includes('granted');
  const key = (w) => `${w.org}:${w.workspace}`;
  let ticked = all.map(key);
  const one = all.length === 1 ? all[0] : null;

  async function decide(outcome, decision) {
    const response = await readJson(itemUrl + '/approval-decision', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({outcome, decision}),
    });
    if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
  }
  return openApprovalDialog({
    retained: true,
    review: {
      kind: 'operation', title: words.title, intro: words.intro, linkifyIntro: true,
      organization: one ? {name: one.org_name} : undefined,
      requester: {kind: 'Requested by', name: requester(review.machine), byline: 'This dashboard'},
      fields: one ? [{label: mail(one) ? 'Servers' : 'It gets', value: getsOf(one)}] : listRows(all, words.lead, key),
      effect: words.effect, consequence: '',
      primaryLabel: one ? 'Allow' : 'Allow the ticked ones',
      unavailable: open ? '' : 'This request is no longer available.',
    },
    authorize: async (options, chosen) => {
      if (!one) ticked = (chosen?.fields || []).filter((f) => f.control === 'choice' && f.checked).map((f) => f.key);
      if (!ticked.length) throw new Error('Tick at least one, or decline.');
      options.onAuthenticated();
      return {};
    },
    execute: async () => {
      await decide('granted', {allowed: [...ticked].sort()});
      onResolved();
      return {approved: true, execution: {ok: true}};
    },
    decline: open && (item.actions || []).includes('declined')
      ? async () => { await decide('declined', {}); onResolved(); } : null,
    result: {working: 'Allowing…', success: 'Allowed',
      copy: one && mail(one) ? 'Mail goes on by itself.' : one ? 'Start the session again. A task that waited goes on by itself.' : 'Tasks that waited go on by themselves.',
      fact: {name: one ? one.name : `${all.length} workspaces`, byline: one ? one.org_name : ''}},
    onClose,
  });
}
