/* Central renderer for a ``vault_seal`` request: an agent asked the operator
 * to vault a secret it does not hold. Data/operation adapter only — the shared
 * approval control presents it. The typed value goes to the deposit route and
 * is sealed there; the decision carries only the sealed row's id. */
import { openApprovalDialog, localHref } from './approval-dialog.js';

async function request(url, body) {
  const response = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  let value = null;
  try { value = await response.json(); } catch (_) { value = null; }
  if (!response.ok) {
    const error = new Error((value && value.error) || 'The request could not be completed.');
    error.reason = value && value.reason;
    throw error;
  }
  return value || {};
}

/* A deposit whose write needs the member's persona signature (auto-r2lpw.15)
 * answers with the record to sign instead of a row. The root is unlocked
 * once: if the personal store knows no persona yet, the root first binds
 * persona_personal and the deposit is made again; then the persona the
 * record names signs it here, and only the signature is sent. */
export async function depositWithSignature(url, body, openRoot) {
  let opened = null;
  const unlock = async () => {
    opened = opened || await openRoot();
    if (!opened) throw new Error('Approval cancelled.');
    return opened;
  };
  try {
    let receipt;
    try {
      receipt = await request(url, body);
    } catch (error) {
      if (error.reason !== 'signer_unknown') throw error;
      const { personalPersonaBinding, PERSONAL_PERSONA_ROUTE } = await import('../ceremony/persona-write.js');
      await request(PERSONAL_PERSONA_ROUTE, await personalPersonaBinding((await unlock()).seed));
      receipt = await request(url, body);
    }
    if (receipt.sign_group) {
      // A secret-group event (auto-bwfsh): the persona signs the group record
      // and the ledger event carrying it, in this same unlock.
      const { signedGroupDeposit } = await import('../ceremony/group-event.js');
      const group = receipt.sign_group;
      const appended = await signedGroupDeposit(group, (await unlock()).seed,
        { post: groupBody => request(url, groupBody) });
      const layer = await import('../ceremony/secured-layer.js');
      const seed = (await unlock()).seed;
      if (group.op === 'add') {
        // A group add wraps the newcomer into the group's secured layer in the
        // same unlock (auto-189ri, §7.2 flow 9); else a member's next unlock.
        await layer.reconcileAudiences({ seed, org: group.org }).catch(() => null);
      } else if (group.op === 'remove' && group.visibility === 'private') {
        // A private group's remove cycles its secured layer and adopts the
        // departed member's secured rows in the same unlock (auto-99oc2).
        await layer.cycleAudience({ seed, org: group.org, audienceId: group.group_id });
        await layer.adoptSecuredRows({ seed, org: group.org });
      }
      return appended;
    }
    if (!receipt.sign) return receipt;
    const { signPersonaRecord } = await import('../ceremony/persona-write.js');
    const signature = await signPersonaRecord((await unlock()).seed, receipt.sign);
    return await request(url, { signature });
  } finally {
    if (opened && opened.seed) opened.seed.fill(0);
  }
}

export function releaseLabel(tier) {
  return tier === 'audited' ? 'Unattended, to authorized sessions' : 'Only with your approval, each time';
}

export function accessLabel(access) {
  return {
    dashboard: 'Dashboard only: never delivered into a session',
    session: 'Sessions: delivered into authorized sessions',
    all: 'All: the dashboard and authorized sessions',
  }[access];
}

/* What the review says. A browser sign-in secret, filed by the browser
 * capability on the server (never by a request body), names the site and how
 * the value is used: only the browser broker reads it, at sign-in, so nothing
 * here may suggest a session receives it (personal-p26). The username is
 * itself vaulted, so the field being requested is shown, never a value. */
export function vaultSealReview(review) {
  if (review.group) return groupReview(review);
  const name = review.name || 'secret';
  const p = review.presentation;
  if (p && p.kind === 'browser_sign_in') {
    const host = new URL(p.origin).host;
    const field = p.field === 'username' ? 'username' : 'password';
    const Field = field === 'username' ? 'Username' : 'Password';
    return {
      title: `Add ${field} for ${host}`, intro: '',
      target: { type: 'Site', name: host },
      facts: [
        ['Site', p.frame ? `${p.origin} (form on ${p.frame})` : p.origin],
        ['Used by', (p.workspaces || []).join(', ')],
        ['Used for', "Typed into this site's sign-in form by the browser broker only"],
      ],
      technical: [['Vault key', review.key || name], ['Tier', review.tier || '']],
      consequence: 'Sealed into your vault on this dashboard. No session ever receives it: only the browser broker reads it, at sign-in, on the site above.',
      secretEntry: { label: Field, placeholder: `Type the ${field} for ${host}` },
      success: `${Field} added`, receipt: `${host} · browser sign-in`,
    };
  }
  if (review.access_change) {
    // `graph vault access` (auto-7xl03): the stored secret is unchanged; only
    // who it is released to changes. The title says what is happening and the
    // section below names the secret (operator, 2026-11-01).
    const { from, to } = review.access_change;
    return {
      title: 'Change who can read this secret', intro: '',
      target: { type: 'Secret', name: review.key },
      facts: [['Access now', accessLabel(from)], ['New access', accessLabel(to)]],
      consequence: 'You unlock your personal root to sign this change. The secret itself is not changed and is never shown.',
      secretEntry: null,
      success: 'Access changed', receipt: accessLabel(to),
    };
  }
  if (review.sign_only) {
    // A session sent the value; storing it needs the member's signature.
    return {
      title: 'Sign this secret', intro: review.detail || '',
      target: { type: 'Secret', name, byline: review.key && review.key !== name ? 'Stored as ' + review.key : '' },
      facts: [['Release', releaseLabel(review.tier)],
        ...(review.replace ? [['Replaces', 'the existing value under this name']] : [])],
      consequence: 'You unlock your personal root to sign the sealed value. Nothing is stored until you do.',
      secretEntry: null,
      success: 'Secret stored', receipt: releaseLabel(review.tier),
    };
  }
  const facts = [['Release', releaseLabel(review.tier)]];
  if (review.replace) facts.push(['Replaces', 'the existing value under this name']);
  return {
    // A defined name carries its registry definition's title and description
    // (auto-9ynrc.1); otherwise the requester's own words. Either way the
    // https links open in a new tab (auto-1z8lf).
    title: review.title || 'Vault a secret', intro: review.detail || '',
    linkifyIntro: true,
    target: { type: 'Secret', name, byline: review.key && review.key !== name ? 'Stored as ' + review.key : '' },
    facts,
    consequence: 'The value is sealed into your vault on this dashboard. The requesting session learns only that it exists until the vault releases it.',
    secretEntry: { label: 'Secret value', placeholder: 'Paste or type the secret' },
    success: 'Secret vaulted', receipt: releaseLabel(review.tier),
  };
}

/* The same login's other sign-in field (same site, form and workspaces, as
 * the dialog shows), if it is waiting too: one dialog
 * collects both, each still sealed and approved through its own request. */
async function signInSibling(item, items) {
  const mine = item.safeReview && item.safeReview.presentation;
  if (!mine || mine.kind !== 'browser_sign_in') return null;
  for (const other of items || []) {
    if (other.id === item.id || other.rendererId !== 'approval.vault_seal.review' ||
        other.attentionState !== 'needs_attention') continue;
    const review = (await request('/api/attention/items/' + encodeURIComponent(other.id))).review || {};
    const theirs = (review.safe_review || {}).presentation;
    if (theirs && theirs.kind === 'browser_sign_in' && theirs.origin === mine.origin && theirs.field !== mine.field &&
        theirs.frame === mine.frame && [...theirs.workspaces].sort().join() === [...mine.workspaces].sort().join()) {
      return { id: other.id, approvalId: review.safe_review.approval_id, field: theirs.field };
    }
  }
  return null;
}

export async function openVaultSealApproval(item, { onResolved, onClose, items, ceremony = null }) {
  const review = item.safeReview || {};
  const path = '/api/attention/items/' + encodeURIComponent(item.id);
  const approvalId = review.approval_id;
  const requester = {
    name: review.requester_label || 'Requesting session',
    href: localHref(item.requester && item.requester.href),
    byline: (item.requester && item.requester.byline) || '',
  };
  const decide = async (outcome, decision) => {
    const response = await request(path + '/approval-decision', { outcome, decision });
    if (!response.resolution || response.resolution.outcome !== outcome) {
      throw new Error('This request was not completed.');
    }
    onResolved();
    if (outcome !== 'granted') return;
    const detail = await request(path);
    const result = detail.review && detail.review.application_result;
    if (!result || !result.execution || result.execution.ok !== true) {
      throw new Error((result && result.execution && result.execution.error) ||
        'The approval was recorded, but the deposit has not been confirmed.');
    }
    return result;
  };
  const shown = vaultSealReview(review);
  const sibling = await signInSibling(item, items);
  if (sibling) {
    const host = shown.target.name, Other = sibling.field === 'username' ? 'Username' : 'Password';
    shown.title = `Add username and password for ${host}`;
    shown.secretEntry2 = { label: Other, placeholder: `Type the ${sibling.field} for ${host}` };
    shown.success = 'Sign-in added';
  }
  return openApprovalDialog({
    review: {
      kind: 'vault-seal', ...shown, requester,
      unavailable: !approvalId || !item.actions.includes('granted') ? 'This request is no longer available.' : '',
    },
    async authorize(options, snapshot) {
      const url = '/api/vault/deposit/' + encodeURIComponent(approvalId);
      const openRoot = async () => {
        const { openRoot: open } = ceremony || await import('../ceremony/open-root.js');
        const opened = await open({ ...options,
          title: review.access_change || review.group ? 'Sign this change' : 'Sign this secret',
          detail: 'Unlock your personal root to sign it.' });
        if (opened && options.onAuthenticated) options.onAuthenticated();
        return opened;
      };
      if (review.sign_only) {
        if (snapshot) delete snapshot.secret;
        let signed;
        let rootOpened = null;
        const openRootOnce = async () => (rootOpened = rootOpened || await openRoot());
        try {
          if (review.tier === 'secured' && review.org && review.audience_id) {
            // A session's secured secret: if its audience has no secured layer
            // yet, this browser mints the first generation in this same unlock
            // before the value is sealed and signed (auto-8xaro).
            const layer = await import('../ceremony/secured-layer.js');
            const root = await openRootOnce();
            if (!root) throw new Error('Approval cancelled.');
            await layer.ensureGeneration({ seed: root.seed, org: review.org, audienceId: review.audience_id });
          }
          signed = await depositWithSignature(url, {}, openRootOnce);
        } finally {
          if (rootOpened && rootOpened.seed) rootOpened.seed.fill(0);
        }
        if (review.group) {
          // A secret-group change: the persona signed the record and its event.
          if (!signed.event_id) throw new Error('The group change was not confirmed.');
          return { event_id: signed.event_id };
        }
        if (!signed.setting_id) throw new Error('The vault did not confirm the deposit.');
        return { setting_id: signed.setting_id };
      }
      const value = snapshot && typeof snapshot.secret === 'string' ? snapshot.secret : '';
      if (snapshot) delete snapshot.secret;
      if (!value.trim()) throw new Error('Enter the secret before approving.');
      if (options.signal && options.signal.aborted) throw new Error('Approval cancelled.');
      let opened = null;
      const openOnce = async () => (opened = opened || await openRoot());
      let receipt;
      try {
        if (review.tier === 'secured' && review.org && review.audience_id) {
          // An organization secured deposit: if the audience has no secured
          // layer yet, this browser mints its first generation in this same
          // unlock (auto-r2lpw.10, rows 12, 28); the class key never leaves it.
          const layer = await import('../ceremony/secured-layer.js');
          const root = await openOnce();
          if (!root) throw new Error('Approval cancelled.');
          await layer.ensureGeneration({ seed: root.seed, org: review.org, audienceId: review.audience_id });
        }
        receipt = await depositWithSignature(url, { value }, openOnce);
      } finally {
        if (opened && opened.seed) opened.seed.fill(0);
      }
      if (!receipt.setting_id) throw new Error('The vault did not confirm the deposit.');
      if (sibling) {
        const second = await depositWithSignature('/api/vault/deposit/' + encodeURIComponent(sibling.approvalId),
          { value: snapshot.secret2 }, openRoot);
        delete snapshot.secret2;
        sibling.settingId = second.setting_id;
      }
      if (options.onAuthenticated) options.onAuthenticated();
      return { setting_id: receipt.setting_id };
    },
    execute: async decision => {
      if (sibling) {
        await request('/api/attention/items/' + encodeURIComponent(sibling.id) + '/approval-decision',
          { outcome: 'granted', decision: { setting_id: sibling.settingId } });
      }
      return decide('granted', decision);
    },
    decline: item.actions.includes('declined') ? () => decide('declined', {}) : null,
    result: {
      working: shown.working || 'Sealing secret…', success: shown.success, copy: '',
      fact: { name: shown.target ? shown.target.name : shown.receiptName, byline: shown.receipt, href: requester.href, linkLabel: 'View requesting session' },
    },
    onClose,
  });
}

/* ── The secret-group approval (auto-13ed7) ──────────────────────────────
 * The content of the operator-approved design 016c03bc-296a-448a-bd0c-
 * 701959e8460c, revision c5fd4476-c8c9-46f8-a687-b1f970cfb7ca, presented by
 * the shared approval control. Every person appears once, by the name they
 * chose for this organization; a key the directory lacks shows short. */
const GROUP_COLORS = ['#0f766e', '#7c3aed', '#b45309', '#be185d', '#1d4ed8'];

/* What the dialog says, from the review alone: the design's model. */
export function groupDialogModel(review) {
  const g = review.group, directory = review.directory || {};
  const organization = { name: (review.organization && review.organization.name) || g.org,
    image: (review.organization && review.organization.image) || '' };
  const who = k => {
    const d = directory[k], you = k === review.viewer_persona;
    return d ? { key: k, name: d.display_name + (you ? ' (you)' : ''), first: d.display_name.split(' ')[0], mapped: true,
                 initial: d.display_name[0], color: GROUP_COLORS[[...k].reduce((a, c) => a + c.charCodeAt(0), 0) % GROUP_COLORS.length] }
             : { key: k, name: k.slice(0, 8) + '…', first: k.slice(0, 8) + '…', mapped: false, initial: '?' };
  };
  const subject = g.subject ? who(g.subject) : null;
  // Each persona once: admin is a chip, not a second list.
  const all = [...new Set([...(g.admins || []), ...(g.members || []), ...(g.op === 'add' ? [g.subject] : [])])];
  const people = all.filter(k => !(g.op === 'remove' && k === g.subject))
    .map(k => ({ ...who(k), admin: (g.admins || []).includes(k), joining: g.op === 'add' && k === g.subject }));
  const s = subject && subject.first;
  return {
    organization, people, name: g.name, op: g.op,
    peopleLabel: g.op === 'charter' ? 'Members' : 'Members after this',
    // The title, with the group's name set apart: [before, name, after].
    title: g.op === 'charter' ? ['Create the ', g.name, ` group in ${organization.name}`]
      : g.op === 'add' ? [`Add ${subject.name} to the `, g.name, ' group']
      : [`Remove ${subject.name} from the `, g.name, ' group'],
    consequence: g.op === 'charter' ? `Only these members can open secrets stored for ${g.name}. Admins can add or remove members.`
      : g.op === 'add' ? `${s} will be able to open ${g.name}'s secrets, including ones stored before today.`
      : `${s} will not be able to open anything stored in ${g.name} after today. What ${s} could already open stays readable to them.`,
    purpose: g.op === 'charter' && g.description ? g.description : '',
    done: g.op === 'charter' ? `${g.name} created`
      : g.op === 'add' ? `${subject.name} added to ${g.name}` : `${subject.name} removed from ${g.name}`,
  };
}

/* The model as the shared control's review: the title with the group's name
 * accented, the consequence, the people, and the one Authorize line. */
export function groupReview(review) {
  const m = groupDialogModel(review), org = m.organization.name;
  return {
    organization: m.organization,
    title: m.title.join(''), titleIsStatement: true, titleAccent: m.name, titleAccentAt: m.title[0].length,
    intro: m.consequence,
    facts: m.purpose ? [['Purpose', m.purpose]] : [],
    people: { label: m.peopleLabel, rows: m.people.map(p => ({
      name: p.name, mono: !p.mapped, initial: p.initial, color: p.mapped ? p.color : '',
      detail: p.mapped ? '' : `Not in ${org}’s member directory`,
      chips: [...(p.joining ? [{ label: 'New', tone: 'new' }] : []), ...(p.admin ? [{ label: 'Admin' }] : [])],
    })) },
    consequence: `Authorize: your passkey signs this and it is recorded in ${org}’s membership log. Only members can see that ${m.name} exists.`,
    secretEntry: null, working: 'Recording the change…',
    success: m.done, receiptName: m.name, receipt: `Recorded in ${org}’s membership log.`,
  };
}
