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
        // departed member's secured rows in the same unlock (auto-99oc2);
        // what fails here, a remaining member's next unlock does.
        await layer.cycleAudience({ seed, org: group.org, audienceId: group.group_id })
          .catch(() => null);
        await layer.adoptSecuredRows({ seed, org: group.org }).catch(() => null);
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
  if (review.group) {
    return openGroupApproval(review, requester, {
      canDecline: item.actions.includes('declined'),
      unavailable: !approvalId || !item.actions.includes('granted') ? 'This request is no longer available.' : '',
      decide, onClose,
      async authorize() {
        // The persona signs the group record and its event in one unlock.
        let opened = null;
        const openRoot = async () => (opened = opened || await (ceremony || await import('../ceremony/open-root.js'))
          .openRoot({ title: 'Sign this change', detail: 'Unlock your personal root to sign it.' }));
        let signed;
        try {
          signed = await depositWithSignature('/api/vault/deposit/' + encodeURIComponent(approvalId), {}, openRoot);
        } finally {
          if (opened && opened.seed) opened.seed.fill(0);
        }
        if (!signed.event_id) throw new Error('The group change was not confirmed.');
        return { event_id: signed.event_id };
      },
    });
  }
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
          title: review.access_change ? 'Sign this change' : 'Sign this secret',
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
      working: 'Sealing secret…', success: shown.success, copy: '',
      fact: { name: shown.target.name, byline: shown.receipt, href: requester.href, linkLabel: 'View requesting session' },
    },
    onClose,
  });
}

/* ── The secret-group approval (auto-13ed7) ──────────────────────────────
 * The operator-approved design 016c03bc-296a-448a-bd0c-701959e8460c,
 * revision c5fd4476-c8c9-46f8-a687-b1f970cfb7ca, integrated verbatim: its
 * styles, markup and words. Every person appears once, by the name they
 * chose for this organization; a key the directory lacks shows short. The
 * signing is the group ceremony above, unchanged. */
const GROUP_STYLES = `
/* Production approval sheet (approval-experiment.js approvedStyles subset). */
.sg-surface{--ink:#e9eaf0;min-height:100dvh;display:flex;align-items:stretch;justify-content:center;background:#080b12;color:var(--ink);font:14px/1.5 ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.sg-surface *{box-sizing:border-box}
.sg-surface button{font:inherit;cursor:pointer}
.sg-surface button:focus-visible{outline:2px solid #b9aaff;outline-offset:3px}
.sheet{width:100%;min-height:100dvh;background:#11141c;padding:20px 24px}
.brand{display:flex;align-items:center;gap:9px;color:#c3c4d0;font-size:13px;font-weight:600}
.brand img,.brand .brand-fallback{width:24px;height:24px;border-radius:7px;object-fit:cover}
.brand-fallback{display:grid;place-items:center;background:#6c63ff;color:#fff;font-weight:700;font-size:12px}
.brand .close{margin-left:auto;font-size:23px;padding:0 4px;background:none;border:0;color:#9398ab;line-height:1}
h1.sg-title{font-size:24px;line-height:1.22;letter-spacing:-.6px;font-weight:650;margin:25px 0 11px;overflow-wrap:anywhere}
.sg-title em{font-style:normal;color:#a78bfa}
.intro{color:#c3c8d6;font-size:14px;line-height:1.65;margin:0}
.purpose{color:#939aad;font-size:12px;margin:10px 0 0}
.purpose span{color:#c3c8d6}
.eyebrow{color:#939aad;font-size:11px;font-weight:500;margin:0 0 8px}
/* People: one row per persona, each shown once. */
.people{margin-top:22px;padding:16px 0;border-top:1px solid #2b2e3c;border-bottom:1px solid #2b2e3c}
.person{display:flex;align-items:center;gap:10px;min-width:0;padding:6px 0}
.p-avatar{width:30px;height:30px;flex:none;border-radius:999px;display:grid;place-items:center;font-size:12px;font-weight:650;color:#fff}
.p-avatar.unmapped{background:#2a2e3b;color:#9398ab}
.p-main{min-width:0;flex:1}
.p-name{font-size:13px;font-weight:600;color:#e9eaf0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.p-name.mono,.p-key{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.p-sub{font-size:11px;color:#8b92a6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip{flex:none;padding:2px 7px;border-radius:999px;font-size:10px;font-weight:650;letter-spacing:.02em;color:#c7d2fe;background:#2c2a55}
.chip.new{color:#a7f3d0;background:#13372c}
/* Requesting session — unchanged from production. */
.from{display:flex;gap:11px;align-items:center;padding:17px 0;border-bottom:1px solid #2b2e3c;text-decoration:none;color:inherit}
.from .avatar{width:34px;height:34px;flex:none;border-radius:10px;display:grid;place-items:center;color:#beb5ff;background:#27233b}
.from svg{width:17px;height:17px;stroke:currentColor;fill:none;stroke-width:1.7}
.from .f-main{min-width:0;flex:1}
.from .eyebrow{margin:0 0 2px;font-size:10px}
.from .name{font-size:13px;font-weight:600;overflow-wrap:anywhere}
.from .byline{font-size:11px;color:#939aad;margin-top:2px}
.from .go{color:#a6c4ff;flex:none}
.signs{display:flex;gap:9px;align-items:flex-start;font-size:12px;color:#a6adbf;line-height:1.65;padding:16px 0 0}
.signs svg{width:16px;height:16px;flex:none;margin-top:2px;stroke:#a6c4ff;fill:none;stroke-width:1.7}
.buttons{display:flex;gap:10px;margin-top:20px}
.buttons button{min-height:44px;border-radius:9px;font-size:13px;font-weight:600}
.primary{flex:1.6;background:#326add;border:1px solid #5988eb;color:#fff}
.primary:hover:not(:disabled){background:#3975ef}
.secondary{flex:1;background:none;border:1px solid #363c4b;color:#abb3c3}
.sg-surface button:disabled{opacity:.5;cursor:default}
.status{font-size:12px;color:#bdb4e3;display:flex;align-items:center;justify-content:center;gap:8px;margin-top:16px;min-height:20px}
.spinner{width:13px;height:13px;border:2px solid #514b6c;border-top-color:#d2c3ff;border-radius:50%;animation:sgspin .8s linear infinite}
@keyframes sgspin{to{transform:rotate(360deg)}}
.result{text-align:center;padding:40px 0 12px}
.result-mark{margin:0 auto 20px;width:46px;height:46px;border-radius:50%;background:#15372c;display:grid;place-items:center;color:#8cdbb7}
.result-mark.muted{background:#262a36;color:#9398ab}
.result-mark svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.8}
.result h2{font-size:21px;margin:0 0 8px;overflow-wrap:anywhere}
.result p{font-size:13px;line-height:1.7;color:#a8b2c3;margin:0}
.result .secondary{margin-top:24px;min-height:44px;padding:0 28px;border-radius:9px}
@media(min-width:768px){.sg-surface{padding:28px;align-items:center}.sheet{max-width:460px;min-height:0;border:1px solid #2b2e3c;border-radius:20px;padding:28px}}
.sg-error{color:#fca5a5}`;
const GROUP_COLORS = ['#0f766e', '#7c3aed', '#b45309', '#be185d', '#1d4ed8'];
const SIGNS_ICON = '<circle cx="8" cy="15" r="4"/><path d="m10.8 12.2 8.7-8.7M17 6l2 2M15 8l2 2"/>';
const FROM_ICON = '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4M7 9l2 2-2 2"/>';
const GO_ICON = '<path d="M7 17 17 7M9 7h8v8"/>';
const DONE_ICON = '<path d="m5 12.5 4.5 4.5L19 7.5"/>';
const DECLINED_ICON = '<path d="M6 6l12 12M18 6 6 18"/>';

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

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'text') node.textContent = v; else node.setAttribute(k, v === true ? '' : v);
  }
  node.append(...children.filter(c => c !== null && c !== undefined));
  return node;
}

function icon(paths, attrs = {}) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  svg.innerHTML = paths;          // constant markup, never review text
  return svg;
}

/* The dialog: review → signing → signed | declined; closed disposes it.
 * `authorize()` signs and deposits, `decide(outcome, decision)` records the
 * decision. A failure is shown under the buttons and Authorize can be
 * pressed again. */
export function openGroupApproval(review, requester, { authorize, decide, canDecline, unavailable, onClose }) {
  const m = groupDialogModel(review);
  const host = document.createElement('div');
  host.setAttribute('data-testid', 'approval-dialog');
  host.style.cssText = 'position:fixed;inset:0;z-index:1300;overflow:auto;background:rgba(4,6,11,.72)';
  document.body.append(host);
  const root = host.attachShadow({ mode: 'open' });
  let phase = 'review', error = '', disposed = false;

  const brand = el('div', { class: 'brand' },
    m.organization.image ? el('img', { src: m.organization.image, alt: '' })
      : el('span', { class: 'brand-fallback', text: m.organization.name[0] }),
    el('span', { text: m.organization.name }),
    el('button', { class: 'close', 'aria-label': 'Close', text: '×' }));
  brand.querySelector('.close').onclick = () => close();

  const reviewView = () => {
    const title = el('h1', { class: 'sg-title', id: 'sg-title' },
      m.title[0], el('em', { text: m.title[1] }), m.title[2]);
    const people = el('div', { class: 'people' }, el('p', { class: 'eyebrow', text: m.peopleLabel }),
      ...m.people.map(p => {
        const avatar = el('span', { class: 'p-avatar' + (p.mapped ? '' : ' unmapped'), text: p.initial });
        if (p.mapped) avatar.style.background = p.color;
        return el('div', { class: 'person' }, avatar,
          el('div', { class: 'p-main' },
            el('div', { class: 'p-name' + (p.mapped ? '' : ' mono'), text: p.name }),
            p.mapped ? null : el('div', { class: 'p-sub', text: 'Not in ' + m.organization.name + '’s member directory' })),
          p.joining ? el('span', { class: 'chip new', text: 'New' }) : null,
          p.admin ? el('span', { class: 'chip', text: 'Admin' }) : null);
      }));
    const from = el('a', { class: 'from', href: requester.href || null },
      el('span', { class: 'avatar' }, icon(FROM_ICON)),
      el('span', { class: 'f-main' }, el('p', { class: 'eyebrow', text: 'Requesting session' }),
        el('div', { class: 'name', text: requester.name }), el('div', { class: 'byline', text: requester.byline })),
      icon(GO_ICON, { class: 'go', width: '16', height: '16', style: 'stroke:currentColor;fill:none;stroke-width:1.8' }));
    const signs = el('p', { class: 'signs' }, icon(SIGNS_ICON),
      el('span', {}, 'Authorize: your passkey signs this and it is recorded in ', el('span', { text: m.organization.name }),
        '’s membership log. Only members can see that ', el('span', { text: m.name }), ' exists.'));
    const busy = phase === 'signing';
    const decline = el('button', { class: 'secondary', disabled: busy || !canDecline, text: 'Decline' });
    const primary = el('button', { class: 'primary', disabled: busy || !!unavailable, text: 'Authorize' });
    decline.onclick = () => run('decline');
    primary.onclick = () => run('authorize');
    const status = busy ? el('div', { class: 'status' }, el('span', { class: 'spinner' }), 'Waiting for your passkey…')
      : (error || unavailable) ? el('div', { class: 'status sg-error', role: 'alert', text: error || unavailable }) : null;
    return el('div', {}, title, el('p', { class: 'intro', text: m.consequence }),
      m.purpose ? el('p', { class: 'purpose' }, 'Purpose: ', el('span', { text: m.purpose })) : null,
      people, from, signs, el('div', { class: 'buttons' }, decline, primary), status);
  };

  const resultView = (signed) => {
    const button = el('button', { class: 'secondary', text: signed ? 'Done' : 'Close' });
    button.onclick = () => close();
    return el('div', { class: 'result' },
      el('div', { class: 'result-mark' + (signed ? '' : ' muted') }, icon(signed ? DONE_ICON : DECLINED_ICON)),
      el('h2', { text: signed ? m.done : 'Declined' }),
      signed ? el('p', {}, 'Recorded in ', el('span', { text: m.organization.name }), '’s membership log.')
        : el('p', { text: 'Nothing was signed. The requesting session is told you declined.' }),
      button);
  };

  const render = () => {
    if (disposed) return;
    const sheet = el('div', { class: 'sheet', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'sg-title' },
      brand, phase === 'signed' ? resultView(true) : phase === 'declined' ? resultView(false) : reviewView());
    root.replaceChildren(el('style', { text: GROUP_STYLES }), el('main', { class: 'sg-surface' }, sheet));
  };

  async function run(action) {
    if (phase !== 'review') return;
    phase = action === 'authorize' ? 'signing' : 'review';
    error = '';
    render();
    try {
      if (action === 'authorize') {
        await decide('granted', await authorize());
        phase = 'signed';
      } else {
        await decide('declined', {});
        phase = 'declined';
      }
    } catch (e) {
      phase = 'review';
      error = (e && e.message) || String(e);
    }
    render();
  }

  function close() {
    if (disposed) return true;
    if (phase === 'signing') return false;
    disposed = true;
    host.remove();
    onClose();
    return true;
  }

  render();
  return { close, dispose: close };
}
