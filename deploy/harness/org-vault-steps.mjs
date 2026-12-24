// Organization vault proofs (workflow.mjs --org-vault), on the two-dashboard
// organization scenario. Each person gets a second browser, signed in through
// the product's own unlock page, for Central and for launching a session; the
// scenario's own browsers stay where its steps expect them.
//
// Requests are made the product's way, by a session through its CLI (graph
// vault request / group / read), run in the session container: the ruling in
// WORKFLOW-REQUIREMENTS.md. Every transition after the request is the
// browser's: the Central review, the typed value, the root unlock, signing,
// sealing, sync and release. Values are random dummies, compared by sha256
// inside the session; no value is logged, saved or captured.
import {createHash, randomBytes} from 'node:crypto';
import {spawnSync} from 'node:child_process';

const ORG = 'simulation-organization';
const WORKSPACE = 'vault-proof';
const DEF = {
  audited: 'acceptance.org-audited',      // proof 1: written before bob is admitted
  orgSecured: 'acceptance.org-secured',   // (a) auto-189ri: secured, organization audience, before admission
  group: 'acceptance.group-secured',      // proof 2: secured, secret-group audience
  dashboardOnly: 'acceptance.dashboard-only', // (b) auto-r2lpw.12
};
const GROUP = 'vault-proof-group';
const NOT_RELEASED = 'this secret is not released into sessions';
// The dialog's result titles for a completed deposit, release and signature.
const SUCCESS_TITLES = ['Secret vaulted', 'Secret released', 'Credential released', 'Signed'];

export function orgVaultSteps(h) {
  const {browser, js, action, waitFor, click, save, withStep, compose, evidence, alicePort, bobPort, openOrganizationScreen} = h;
  const port = person => (person.startsWith('alice') ? alicePort : bobPort);
  const values = {};
  const record = evidence.orgVault = {sessions: {}, requests: {}, checks: {}};

  // Test data on a node, as setup (WORKFLOW-REQUIREMENTS ruling): no secret in it.
  // --force-host writes the node's own store: the CLI holds no dashboard
  // credential inside the container, and the rows are read at request time.
  function setting(node, setId, key, payload) {
    const json = JSON.stringify(payload).replace(/'/g, "'\\''");
    compose('exec', '-T', '-u', 'autonomy', node, 'sh', '-c',
      `printf '%s' '${json}' > /tmp/acc-setting.json && graph --force-host set add ${setId} --org ${ORG} --key ${key} --from /tmp/acc-setting.json`);
  }
  function definition(name, payload) {
    setting('alice', 'autonomy.vault.definition#1', name, {
      title: 'Acceptance ' + name.split('.').pop(), description: 'A dummy secret for the organization vault proofs.',
      kind: 'password', scope: 'organization', ...payload,
    });
  }
  function workspace(node) {
    setting(node, 'autonomy.workspace#2', WORKSPACE, {
      name: 'Vault proof (test)', image: 'autonomy-session-platform', harness: 'codex', working_dir: '/workspace',
    });
  }

  // The second browser, signed in on the product's unlock page.
  function signIn(person, password) {
    browser(person, 'open', 'https://localhost:' + port(person) + '/');
    browser(person, 'set', 'viewport', '1280', '900');
    waitFor(person, '#unlock-password, #unlock-use-password', '[data-testid="unlock-loaderror"]', 30000);
    js(person, `(()=>{const b=document.getElementById('unlock-use-password');if(b&&b.getClientRects().length)b.click();return true})()`);
    waitFor(person, '#unlock-password', '[data-testid="unlock-loaderror"]');
    js(person, `(()=>{const i=document.getElementById('unlock-password');i.value=${JSON.stringify(password)};i.dispatchEvent(new Event('input',{bubbles:true}));return true})()`);
    browser(person, 'click', '#unlock-primary');
    browser(person, 'wait', '--fn', "!location.pathname.startsWith('/unlock')");
    waitFor(person, '[data-testid="identity-trigger"]', '#unlock-error, [data-testid="unlock-error"]', 30000);
  }

  // A session in the organization's workspace, launched from the Sessions page.
  function launchSession(person) {
    browser(person, 'open', 'https://localhost:' + port(person) + '/sessions');
    waitFor(person, '[data-testid="session-launch-dropdown"] > button', '.mem-error', 20000);
    const before = js(person, `Array.from(document.querySelectorAll('[data-testid="session-card"]')).map(e=>e.dataset.sessionId)`);
    click(person, '[data-testid="session-launch-dropdown"] > button');
    waitFor(person, `[data-testid="workspace-${WORKSPACE}"], [data-testid="launch-org-tab-${ORG}"]`, '.mem-error', 10000);
    if (js(person, `!!Array.from(document.querySelectorAll('[data-testid="launch-org-tab-${ORG}"]')).find(e=>e.getClientRects().length)`)) {
      click(person, `[data-testid="launch-org-tab-${ORG}"]`);
    }
    click(person, `[data-testid="workspace-${WORKSPACE}"]`);
    // A machine or account chooser may follow; each is a visible control.
    for (const [panel, choice] of [
      ['[data-testid="launch-machine-chooser"]', '[data-testid="launch-machine-chooser"] button[data-testid^="launch-machine-"]'],
      ['[data-testid="launch-account-chooser"]', '[data-testid="launch-account-chooser"] button[data-testid^="launch-account-"]'],
    ]) {
      if (js(person, `!!Array.from(document.querySelectorAll('${panel}')).find(e=>e.getClientRects().length)`)) {
        waitFor(person, choice, '[data-testid="launch-machines-failed"]', 20000);
        js(person, `(()=>{const b=Array.from(document.querySelectorAll('${choice}')).find(e=>e.getClientRects().length&&!e.disabled);b.click();return true})()`);
      }
    }
    // The launched session's card: the first one that was not listed before.
    const fresh = '[data-testid="session-card"]' + before.map(id => `:not([data-session-id="${id}"])`).join('');
    waitFor(person, fresh, '.mem-error', 60000);
    const name = js(person, `(()=>{const card=document.querySelector(${JSON.stringify(fresh)});
      const label=Array.from(card.querySelectorAll('.sc-footer-label')).find(e=>e.textContent.trim()==='tmux');
      return label&&label.nextElementSibling?label.nextElementSibling.textContent.trim():''})()`);
    if (!/^[a-z0-9-]+$/.test(name)) throw new Error('the new session card shows no tmux name: ' + JSON.stringify(name));
    // The container's own start event: event-driven, no polling.
    const started = spawnSync('sh', ['-c', `docker container inspect -f '{{.State.Running}}' ${name} 2>/dev/null | grep -q true || timeout 240 docker events --since 0 --filter container=${name} --filter event=start --format started | head -1`], {encoding: 'utf8'});
    if (started.status !== 0) throw new Error(`session ${name}: its container did not start`);
    record.sessions[person] = name;
    return name;
  }

  // The session's own CLI request (the requester's surface).
  function sessionCli(session, args) {
    const r = spawnSync('docker', ['exec', session, 'graph', ...args], {encoding: 'utf8', timeout: 180000});
    return {rc: r.status, out: ((r.stdout || '') + (r.stderr || '')).trim()};
  }
  function approvalId(out) {
    const m = out.match(/approval (\S+?)[ .\n]/);
    if (!m) throw new Error('no approval id in: ' + out.slice(0, 300));
    return m[1];
  }
  function sha256InSession(session, path) {
    const r = spawnSync('docker', ['exec', session, 'sha256sum', path], {encoding: 'utf8'});
    if (r.status !== 0) throw new Error(`sha256sum ${path}: ${(r.stdout + r.stderr).slice(0, 300)}`);
    return r.stdout.split(/\s+/)[0];
  }
  const sha = v => createHash('sha256').update(v).digest('hex');

  // Central: the request's own dialog, decided by the operator in the browser.
  function decideInCentral(person, id, {value = null, password}) {
    browser(person, 'open', 'https://localhost:' + port(person) + '/activity?focus=approval&id=' + encodeURIComponent(id));
    waitFor(person, '[data-testid="approval-dialog"]', '.mem-error', 30000);
    const after = '#password, #result[aria-busy="false"] #result-title';
    action(person, '#primary', value === null ? {} : {'#secret-value': value}, after, '#error:not([hidden])', 30000);
    if (js(person, `(()=>{const e=document.querySelector('[data-testid="approval-dialog"]').shadowRoot.querySelector('#password');return !!e&&!!e.getClientRects().length})()`)) {
      action(person, '.verify', {'#password': password}, '#result[aria-busy="false"] #result-title', '#error:not([hidden])', 60000);
    }
    const result = js(person, `(()=>{const r=document.querySelector('[data-testid="approval-dialog"]').shadowRoot;return {title:r.querySelector('#result-title').textContent.trim(),error:(r.querySelector('#error')||{}).textContent||''}})()`);
    if (result.error && result.error.trim()) throw new Error('Central: ' + result.error.trim());
    if (!SUCCESS_TITLES.includes(result.title)) throw new Error('Central: ' + result.title);
    return result.title;
  }

  function deposit(person, session, name, password, label) {
    values[name] = randomBytes(18).toString('base64url');
    const asked = withStep(person, `${label}: session asks to vault ${name}`, () => sessionCli(session, ['vault', 'request', '--org', ORG, name]));
    const id = approvalId(asked.out);
    record.requests[name] = {deposit_approval: id};
    const title = withStep(person, `${label}: deposit ${name} in Central`, () => decideInCentral(person, id, {value: values[name], password}));
    record.requests[name].deposit_result = title;
    // A screenshot and the result title only: a snapshot could carry the typed value.
    save(person, `${label}-deposited`, {name, result: title});
  }

  // A secret deposited on the other dashboard reaches this one by
  // organization sync: when it is not here yet, wait for this node's next
  // pull that brings transactions (its fleet log), then ask again. Three
  // looks at most; each is the session's own request.
  function readWhenSynced(person, session, name) {
    const node = person.startsWith('alice') ? 'alice' : 'bob';
    for (let look = 1; ; look++) {
      const r = sessionCli(session, ['vault', 'read', '--org', ORG, name]);
      if (!/no vault secret named/.test(r.out) || look === 3) return {...r, looks: look};
      try {
        compose('exec', '-T', node, 'sh', '-c',
          `timeout 90 tail -n0 -F /app/data/logs/fleet.log | grep -m1 -E "scope '${ORG}': got [1-9]"`);
      } catch (error) { /* no pull with transactions within 90 s: the next look decides */ }
    }
  }

  // A member reads a secret in their session: audited at once, secured through
  // their own Central approval (the value opens in their browser).
  function readInSession(person, session, name, password, label) {
    const read = withStep(person, `${label}: session reads ${name}`, () => readWhenSynced(person, session, name));
    let path = read.out.split('\n').pop().trim();
    if (/pending/.test(read.out)) {
      const id = approvalId(read.out);
      path = read.out.match(/placed at (\S+)/)[1];
      record.requests[name] = {...record.requests[name], open_approval: id};
      record.requests[name].open_result = withStep(person, `${label}: open ${name} in ${person}'s Central`,
        () => decideInCentral(person, id, {password}));
    } else if (read.rc !== 0) {
      throw new Error(`vault read ${name}: ${read.out.slice(0, 300)}`);
    }
    const got = withStep(person, `${label}: ${name} in the session matches what was deposited`, () => {
      const hash = sha256InSession(session, path);
      if (hash !== sha(values[name])) throw new Error(`${name}: the session's copy does not match the deposited value`);
      return hash === sha(values[name]);
    });
    record.checks[name] = {read_by: person, path, sha256_match: got};
  }

  return {
    // Before bob is invited: the organization's secrets exist before his admission.
    beforeInvite(alicePassword) {
      withStep('alice', 'org vault: definitions and workspace (setup)', () => {
        definition(DEF.audited, {tier: 'audited'});
        definition(DEF.orgSecured, {tier: 'secured', audience: 'organization'});
        workspace('alice');
      });
      withStep('alice-vault', 'org vault: alice signs in a second browser', () => signIn('alice-vault', alicePassword));
      const session = withStep('alice-vault', 'org vault: alice launches a session', () => launchSession('alice-vault'));
      deposit('alice-vault', session, DEF.audited, alicePassword, 'proof1');
      deposit('alice-vault', session, DEF.orgSecured, alicePassword, 'admission-extend');
    },
    // After bob is admitted and synced.
    afterAdmission(alicePassword, bobPassword) {
      const personas = withStep('alice', 'org vault: read the members\' personas from alice\'s directory', () => {
        // Alice's settings dialog is on the Charter screen after the sync proof.
        openOrganizationScreen('alice','membership', '[data-testid="membership-members"]', '.mem-error');
        waitFor('alice', '[data-member]', '.mem-error');
        return js('alice', `Array.from(document.querySelectorAll('[data-member]')).map(e=>({persona:e.dataset.member,you:Array.from(e.querySelectorAll('.mem-chip')).some(c=>c.textContent.trim()==='You')}))`);
      });
      const alicePersona = (personas.find(p => p.you) || {}).persona;
      const bobPersona = (personas.find(p => !p.you) || {}).persona;
      if (!alicePersona || !bobPersona) throw new Error('member directory does not show both personas');
      record.personas = {alice: alicePersona, bob: bobPersona};
      withStep('bob', 'org vault: workspace on bob (setup)', () => workspace('bob'));
      withStep('bob-vault', 'org vault: bob signs in a second browser', () => signIn('bob-vault', bobPassword));
      const bobSession = withStep('bob-vault', 'org vault: bob launches a session', () => launchSession('bob-vault'));
      // Proof 1: a secret written before bob's admission, read by bob.
      readInSession('bob-vault', bobSession, DEF.audited, bobPassword, 'proof1');
      // (a) auto-189ri: bob opens a secured organization secret sealed before his admission.
      readInSession('bob-vault', bobSession, DEF.orgSecured, bobPassword, 'admission-extend');
      // Proof 2: alice charters a group with bob, deposits a secured group secret, bob opens it.
      const aliceSession = record.sessions['alice-vault'];
      const charter = withStep('alice-vault', 'proof2: session asks to charter the secret group', () =>
        // alice is a member too: a generation's author must be in the audience
        // (org_secured_layer.generation_valid), and an admin is not one by charter.
        sessionCli(aliceSession, ['vault', 'group', 'create', GROUP, '--org', ORG, '--admin', alicePersona,
          '--member', alicePersona, '--member', bobPersona]));
      const charterId = approvalId(charter.out);
      record.requests.group = {charter_approval: charterId};
      record.requests.group.charter_result = withStep('alice-vault', 'proof2: alice signs the charter in Central',
        () => decideInCentral('alice-vault', charterId, {password: alicePassword}));
      withStep('alice', 'proof2: group definition (setup)', () => definition(DEF.group, {tier: 'secured', audience: GROUP}));
      deposit('alice-vault', aliceSession, DEF.group, alicePassword, 'proof2');
      readInSession('bob-vault', bobSession, DEF.group, bobPassword, 'proof2');
      // (b) auto-r2lpw.12: a dashboard-only secret is not delivered into a session.
      withStep('alice', 'dashboard-only: definition (setup)', () => definition(DEF.dashboardOnly, {tier: 'audited', access: 'dashboard'}));
      deposit('alice-vault', aliceSession, DEF.dashboardOnly, alicePassword, 'dashboard-only');
      const refused = withStep('bob-vault', 'dashboard-only: bob\'s session read is refused', () => {
        const r = readWhenSynced('bob-vault', bobSession, DEF.dashboardOnly);
        if (r.rc === 0 || !r.out.includes(NOT_RELEASED)) throw new Error('expected the refusal "' + NOT_RELEASED + '", got rc=' + r.rc + ': ' + r.out.slice(0, 300));
        return r.out.split('\n').find(l => l.includes(NOT_RELEASED));
      });
      record.checks[DEF.dashboardOnly] = {read_by: 'bob-vault', refused: refused};
    },
  };
}
