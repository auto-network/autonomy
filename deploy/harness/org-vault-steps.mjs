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
  group: 'acceptance.group-secured',      // proof 2: secured, inside the private group
  groupKey: 'acceptance.group-audited',   // proof 3: audited, inside the private group
  dashboardOnly: 'acceptance.dashboard-only', // (b) auto-r2lpw.20
};
const GROUP = 'vault-proof-group';
// Workspaces that live inside the group; the second is handed the group's key.
const INSIDE = 'inside-the-group';
const KEYED = 'keyed-in-the-group';
// The dialog's result titles for a completed deposit, release and signature.
const SUCCESS_TITLES = ['Secret vaulted', 'Secret released', 'Group created', 'Credential released', 'Signed'];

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

  // A session of *workspace*, started by the call the Sessions page makes.
  // Returns once its container runs.
  function launchSession(person, workspace = WORKSPACE) {
    browser(person, 'open', 'https://localhost:' + port(person) + '/sessions');
    waitFor(person, '[data-testid="session-launch-dropdown"] > button', '.mem-error', 20000);
    const said = js(person, `fetch('/api/session/create',{method:'POST',headers:{'Content-Type':'application/json','X-Graph-Org':'${ORG}'},body:JSON.stringify({project:'${workspace}',type:'container'})}).then(async r=>r.status+' '+(await r.text()).slice(0,400))`);
    if (!/^20/.test(said)) throw new Error('the session was not taken: ' + said);
    const name = JSON.parse(said.slice(4)).tmux_name;
    const started = spawnSync('sh', ['-c', `i=0; while [ $i -lt 240 ]; do docker container inspect -f '{{.State.Running}}' ${name} 2>/dev/null | grep -q true && exit 0; i=$((i+1)); sleep 1; done; exit 1`], {encoding: 'utf8'});
    if (started.status !== 0) throw new Error(`session ${name}: its container did not start`);
    record.sessions[person] = name;
    return name;
  }

  // The session's own CLI request (the requester's surface).
  function sessionCli(session, args) {
    // As agents/session_launcher.session_exec_argv: the session's secrets are
    // files, exported only in its own process tree.
    const r = spawnSync('docker', ['exec', session, 'sh', '-c', 'i=0; until [ -s /run/secrets/env.CROSSTALK_TOKEN ] || [ $i -ge 60 ]; do i=$((i+1)); sleep 1; done; for f in /run/secrets/env.*; do [ -f "$f" ] && export "${f##*/env.}=$(cat "$f")"; done; exec graph "$@"', 'autonomy-exec', ...args], {encoding: 'utf8', timeout: 180000});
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
  // "Secure your account" may open by itself in a browser that just signed in,
  // over or under the dialog: put off, as a person does.
  function notNow(person) {
    js(person, `(async()=>{for(let i=0;i<8;i++){const b=document.querySelector('#onboarding-notnow');if(b&&b.getClientRects().length)b.click();await new Promise(r=>setTimeout(r,500))}return true})()`);
  }

  function decideInCentral(person, id, {value = null, password}) {
    browser(person, 'open', 'https://localhost:' + port(person) + '/activity?focus=approval&id=' + encodeURIComponent(id));
    waitFor(person, '[data-testid="approval-dialog"]', '.mem-error', 30000);
    notNow(person);
    const shown = '#password, #result-title';
    action(person, '#primary', value === null ? {} : {'#secret-value': value}, shown, '#error:not([hidden])', 25000);
    // Asked again and again, never one long wait: making a group can take
    // longer than the browser tool waits for a single answer (2 to 3 s
    // as a rule, once over 30 s, 2026-12-24). The password is asked for before the
    // saving or in the middle of it.
    const state = () => js(person, `(()=>{const r=document.querySelector('[data-testid="approval-dialog"]').shadowRoot,seen=q=>{const e=r.querySelector(q);return !!e&&!!e.getClientRects().length};
      const e=r.querySelector('#error');if(e&&!e.hidden&&e.textContent.trim())return 'error';if(seen('#password'))return 'password';
      return seen('#result-title')&&r.querySelector('#result').getAttribute('aria-busy')==='false'?'done':'busy'})()`);
    const begun = Date.now();
    let typed = false;
    for (let now = state(); now === 'busy' || now === 'password'; now = state()) {
      if (now === 'password' && !typed) {
        action(person, '.verify', {'#password': password}, '#result-title', '#error:not([hidden])', 25000);
        typed = true;
      } else spawnSync('sleep', ['0.5']);
      if (Date.now() - begun > 180000) throw new Error('Central is still saving after three minutes');
    }
    record.savedAfterMs = {...record.savedAfterMs, [id]: Date.now() - begun};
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
      // A private group is told only to its members, and a session names it only
      // from a workspace inside it: so the workspaces and the definitions are
      // rows of the group. Bob has been signed in since before it was made.
      const inside = (setId, revision, key, payload) => {
        const said = js('alice-vault', `fetch('/api/graph/setting',{method:'POST',headers:{'Content-Type':'application/json','X-Graph-Org':'${ORG}'},body:JSON.stringify(${JSON.stringify({set_id: setId, schema_revision: revision, key, payload, state: 'raw', to: GROUP})})}).then(async r=>r.status+' '+(await r.text()).slice(0,300))`);
        if (!/^201/.test(said)) throw new Error(`${setId} ${key} in the group: ${said}`);
      };
      const secret = (name, tier) => inside('autonomy.vault.definition', 1, name, {title: 'Acceptance ' + name.split('.').pop(), description: 'A dummy secret of the group.', kind: 'password', scope: 'organization', tier});
      const place = (id, env) => inside('autonomy.workspace', 2, id, {name: id, image: 'autonomy-session-platform', harness: 'codex', working_dir: '/workspace', ...(env ? {env} : {})});
      withStep('alice-vault', 'proof2: a workspace and a definition inside the group', () => { place(INSIDE); secret(DEF.group, 'secured'); });
      const listed = (person, id) => {
        const begun = Date.now();
        while (!js(person, "fetch('/api/projects').then(r=>r.json()).then(j=>j.projects.map(p=>p.id))").includes(id)) {
          if (Date.now() - begun > 60000) throw new Error(`${id} is not in ${person}'s list within a minute`);
          spawnSync('sleep', ['1']);
        }
      };
      withStep('alice-vault', 'proof2: her list has the workspace of the group', () => listed('alice-vault', INSIDE));
      const aliceInside = withStep('alice-vault', 'proof2: alice launches a session in the group', () => launchSession('alice-vault', INSIDE));
      deposit('alice-vault', aliceInside, DEF.group, alicePassword, 'proof2');
      withStep('bob-vault', 'proof2: his list has it, with no new sign-in', () => listed('bob-vault', INSIDE));
      const bobInside = withStep('bob-vault', 'proof2: bob launches a session in the group', () => launchSession('bob-vault', INSIDE));
      readInSession('bob-vault', bobInside, DEF.group, bobPassword, 'proof2');
      record.checks[DEF.group].outside = withStep('bob-vault', 'proof2: a session outside the group is told what it is told of a name nobody holds', () => {
        const asked = name => { const r = sessionCli(bobSession, ['vault', 'read', '--org', ORG, name]); return `${r.rc} ${r.out.replace(name, 'X')}`; };
        const held = asked(DEF.group), nobodys = asked('acceptance.nobodys');
        if (held !== nobodys || !/^1 Error: no vault secret named/.test(held)) throw new Error(`outside the group: ${held.slice(0, 200)} / ${nobodys.slice(0, 200)}`);
        return held;
      });
      // Proof 3: the group's audited key is handed to a session of the group's workspace at its start.
      withStep('alice-vault', 'proof3: a key and a workspace that is handed it', () => { secret(DEF.groupKey, 'audited'); place(KEYED, {GROUP_KEY: `credential:${ORG}:${DEF.groupKey}`}); });
      deposit('alice-vault', aliceInside, DEF.groupKey, alicePassword, 'proof3');
      for (const person of ['alice-vault', 'bob-vault']) withStep(person, 'proof3: the session has the key', () => {
        listed(person, KEYED);
        // The key can arrive after the workspace that names it; a session begun
        // before that has none, so another is begun.
        for (let start = 1; ; start++) {
          const session = launchSession(person, KEYED);
          const r = spawnSync('docker', ['exec', session, 'sh', '-c', 'i=0; until [ -s /run/secrets/env.CROSSTALK_TOKEN ] || [ $i -ge 60 ]; do i=$((i+1)); sleep 1; done; [ -f /run/secrets/env.GROUP_KEY ] && printf %s "$(cat /run/secrets/env.GROUP_KEY)" | sha256sum'], {encoding: 'utf8'});
          if (r.stdout.split(/\s+/)[0] === sha(values[DEF.groupKey])) break;
          if (r.stdout.trim() || start === 6) throw new Error(`the group's key in ${session}: ${r.stdout.trim() ? 'another value' : 'none, ' + start + ' sessions long'}`);
          spawnSync('sleep', ['5']);
        }
        record.checks[DEF.groupKey] = {...record.checks[DEF.groupKey], [person]: true};
      });
      // (b) auto-r2lpw.20: a dashboard-only secret comes into a session only on the person's click.
      withStep('alice', 'dashboard-only: definition (setup)', () => definition(DEF.dashboardOnly, {tier: 'audited', access: 'dashboard'}));
      deposit('alice-vault', aliceSession, DEF.dashboardOnly, alicePassword, 'dashboard-only');
      record.checks[DEF.dashboardOnly] = {read_by: 'bob-vault', asked: withStep('bob-vault', 'dashboard-only: bob is asked before his session gets it', () => {
        const r = readWhenSynced('bob-vault', bobSession, DEF.dashboardOnly);
        if (!/pending/.test(r.out)) throw new Error(`expected a request to the person, got rc=${r.rc}: ${r.out.slice(0, 300)}`);
        return true;
      })};
    },
  };
}
