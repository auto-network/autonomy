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
      } else if (group.op === 'remove') {
        // A remove cycles the group's secured layer and adopts the departed
        // member's secured rows in the same unlock (auto-99oc2).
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

/* What the review says: the fixed title, the labelled fields and one plain
 * sentence of the effect (design 3118c0fe rev d909289c). The Secret field is
 * the registry's name for it when the organization defines one (friendly_name),
 * else the name the session asked for. A browser sign-in secret, filed by the
 * browser capability on the server (never by a request body), names its site;
 * only the shared browser reads it, so nothing here may suggest a session
 * receives it (personal-p26). The username is itself vaulted, so it is typed,
 * never shown. */
export function vaultSealReview(review) {
  if (review.group) return groupReview(review);
  const name = review.name || 'secret';
  const secret = review.friendly_name || name;
  const org = review.organization_name || '';
  const p = review.presentation;
  if (p && p.kind === 'browser_sign_in') {
    const host = new URL(p.origin).host;
    const field = p.field === 'username' ? 'username' : 'password';
    const Field = field === 'username' ? 'Username' : 'Password';
    return {
      title: 'Vault a browser sign-in',
      fields: [{label: 'Site', value: host}],
      effect: `The ${field} is stored in the vault so the shared browser can sign in to the site without anyone seeing the password.`,
      secretEntry: { label: Field, placeholder: `Type the ${field} for ${host}` },
      working: 'Vaulting sign-in…', success: 'Sign-in vaulted', host,
    };
  }
  const fields = [{label: 'Secret', value: secret}, ...(org ? [{label: 'Organization', value: org}] : [])];
  if (review.access_change) {
    // `graph vault access` (auto-7xl03): the stored secret is unchanged; only
    // whether sessions may ask for it changes.
    const restrict = review.access_change.to === 'dashboard';
    return {
      title: restrict ? 'Restrict session access to a secret' : 'Allow session access to a secret',
      fields,
      effect: restrict ? 'Sessions can no longer ask for the secret; it can be used only from the dashboard.'
        : `Sessions${org ? ' in ' + org : ''} can use the secret. Secured secrets still ask you each time; audited ones do not.`,
      secretEntry: null, working: 'Changing access…',
      success: restrict ? 'Session access removed' : 'Session access allowed',
    };
  }
  if (review.group_name) fields.push({label: 'Group', value: review.group_name});
  const where = org ? `${org}'s vault` : 'your vault';
  const effect = `The secret is stored in ${where}` + (review.group_name ? `, and only members of the ${review.group_name} group can open it.` : '.')
    + (review.replace ? ' It replaces the value stored under this name.' : '');
  return {
    title: 'Securely vault a secret',
    // The requester's own words, https links clickable (auto-1z8lf).
    intro: review.sign_only ? '' : review.detail || '', linkifyIntro: true,
    fields, effect,
    // A session sent the value (sign_only): there is nothing to type.
    secretEntry: review.sign_only ? null : { label: 'Secret value', placeholder: 'Paste or type the secret' },
    working: 'Vaulting secret…', success: 'Secret vaulted',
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
    const host = shown.host, Other = sibling.field === 'username' ? 'Username' : 'Password';
    shown.secretEntry2 = { label: Other, placeholder: `Type the ${sibling.field} for ${host}` };
    shown.effect = 'The username and password are stored in the vault so the shared browser can sign in to the site without anyone seeing the password.';
  }
  return openApprovalDialog({
    review: {
      kind: 'vault-seal',
      organization: review.organization_name ? { name: review.organization_name, image: '' } : undefined,
      ...shown, requester,
      unavailable: !approvalId || !item.actions.includes('granted') ? 'This request is no longer available.' : '',
    },
    async authorize(options, snapshot) {
      const url = '/api/vault/deposit/' + encodeURIComponent(approvalId);
      const openRoot = async () => {
        const { openRoot: open } = ceremony || await import('../ceremony/open-root.js');
        const opened = await open({ ...options, title: shown.title, detail: '' });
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
      working: shown.working, success: shown.success, copy: '',
      fact: { name: '', byline: '', href: requester.href, linkLabel: 'View requesting session' },
    },
    onClose,
  });
}

/* ── The secret-group approval (auto-13ed7) ──────────────────────────────
 * Every person appears by the name they chose for this organization (the
 * member directory); a key the directory lacks shows short. */

/* What the dialog says, from the review alone. */
export function groupDialogModel(review) {
  const g = review.group, directory = review.directory || {};
  const organization = { name: (review.organization && review.organization.name) || g.org,
    image: (review.organization && review.organization.image) || '' };
  const who = k => {
    const d = directory[k];
    return d ? d.display_name + (k === review.viewer_persona ? ' (you)' : '') : k.slice(0, 8) + '…';
  };
  const subject = g.subject ? who(g.subject) : '';
  // Each persona once, admins first.
  const members = [...new Set([...(g.admins || []), ...(g.members || [])])].map(who);
  return {
    organization, name: g.name, op: g.op, subject, members,
    title: g.op === 'charter' ? 'Create a new private group'
      : g.op === 'add' ? 'Add a new member to a group' : 'Remove a member from a group',
    effect: g.op === 'charter' ? 'Only the members can see the group and open the secrets stored in it.'
      : g.op === 'add' ? `${subject} can open the group's secrets, including ones stored before today.`
      : `${subject} cannot open secrets added to the group from now on; secrets already open to them stay readable.`,
    done: g.op === 'charter' ? 'Group created' : g.op === 'add' ? 'Member added' : 'Member removed',
  };
}

/* The model as the shared control's review. */
export function groupReview(review) {
  const m = groupDialogModel(review), org = m.organization.name;
  const fields = m.op === 'charter'
    ? [{label: 'Group', value: m.name}, {label: 'Organization', value: org}, {label: 'Members', value: m.members.join(', ')}]
    : [{label: 'Person', value: m.subject}, {label: 'Group', value: m.name}, {label: 'Organization', value: org}];
  return {
    organization: m.organization, title: m.title, fields, effect: m.effect,
    secretEntry: null, working: 'Saving the change…', success: m.done,
  };
}
