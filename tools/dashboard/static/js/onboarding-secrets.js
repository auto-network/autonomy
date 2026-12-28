/* Member onboarding — the secrets step (bead auto-9ynrc.2).
 *
 * Asks the member, once per organization they belong to, for every
 * definition in that organization's secret registry
 * (autonomy.vault.definition) with scope member and onboard true that they
 * have not yet provided. Organization-scope and onboard-false definitions are
 * never asked for.
 *
 * Visuals: Design Studio 79a02313, approved revision 6367bccc, integrated
 * verbatim (SECRETS_MARKUP and the pure derivations below). The design's
 * simulated server is replaced by the existing Central vault_seal path
 * (decision 11): the operator raises a vault_seal for the definition
 * (POST /api/approvals, X-Graph-Org naming the organization), the value goes
 * to POST /api/vault/deposit/{id} (the definition's kind check, then sealed
 * into the member's personal store), and the grant names the deposited row.
 */
import { linkifyInto as linkifyPlain } from './components/approval-experiment.js';
import { releaseLabel } from './components/vault-seal-approval.js';

/* ── Pure derivations (verbatim from the design) ─────────────────────── */
export var SECRET_KIND = {
  'github-token':    { label: 'GitHub token',    field: 'Token',       placeholder: 'Paste the token GitHub showed you', rows: 2, file: false },
  'ssh-private-key': { label: 'SSH private key', field: 'Private key', placeholder: 'Paste the private key, or choose its file', rows: 4, file: true },
  'gpg-private-key': { label: 'GPG private key', field: 'Private key', placeholder: 'Paste the ASCII-armored private key, or choose its file', rows: 4, file: true },
  'password':        { label: 'Password',        field: 'Password',    placeholder: 'Paste or type the password', rows: 1, file: false },
  'file':            { label: 'File',            field: 'File',        placeholder: 'Choose the file', rows: 2, file: true },
};

/* Which definitions this step asks for: member onboarding asks for scope
   member and onboard true. Organization-scope definitions are provided once
   when the organization defines them and are never asked of a member;
   onboard false is never asked. */
export function requestedDefinitions(registry) {
  return (registry || []).filter(function (d) { return d.scope === 'member' && d.onboard === true; });
}

/* linkifyInto() from components/approval-experiment.js (its link rules:
   only https links whose visible text names the real host become anchors),
   with the design's anchor style. */
var LINK_CLS = 'text-indigo-300 underline underline-offset-2 break-all hover:text-indigo-200';
export function linkifyInto(el, text) {
  linkifyPlain(el, text);
  el.querySelectorAll('a').forEach(function (a) { a.className = LINK_CLS; });
}

var VAULT_SETS = ['autonomy.vault.audited', 'autonomy.vault.secured'];
var DEFINITION_SET = 'autonomy.vault.definition';

function _json(resp) {
  return resp.json();
}

/* The server's own refusal text. */
async function _error(resp) {
  var body = await _json(resp);
  return body.detail || body.error;
}

/* {'<org>:<name>': true} for every secret in the member's vault. */
async function _provided(f) {
  var provided = {};
  for (var i = 0; i < VAULT_SETS.length; i++) {
    var resp = await f('/api/graph/settings/' + VAULT_SETS[i]);
    if (!resp.ok) throw new Error(await _error(resp));
    ((await _json(resp)).members || []).forEach(function (m) { provided[m.key] = true; });
  }
  return provided;
}

/* The step for exactly one secret, whether or not onboarding asks for it: a
   session that didn't start for want of it (launch_failures.NEEDS_SECRET). */
export async function loadOneSecret(org, name, fetchImpl) {
  var f = fetchImpl || window.fetch.bind(window);
  var provided = await _provided(f);
  var defs = await f('/api/graph/settings/' + DEFINITION_SET, { headers: { 'X-Graph-Org': org.slug } });
  if (!defs.ok) throw new Error(await _error(defs));
  var row = ((await _json(defs)).members || []).find(function (m) {
    return m.key === name && (m.payload || {}).scope === 'member';
  });
  if (!row) throw new Error(org.name + ' doesn\u2019t say how its members add this secret.');
  return { org: org, only: name, registry: [Object.assign({}, row.payload, { name: name })],
           provided: provided[org.slug + ':' + name] ? [name] : [] };
}

/* The organizations whose secrets step has something to ask (decision 12):
   each organization with a member-scope, onboard-true definition the member
   has not provided. A provided name is a row under <org>:<name> in either
   vault set of the personal store; listing a vault set without naming a key
   returns metadata only, never a value. */
export async function loadOrgSecrets(orgs, fetchImpl) {
  var f = fetchImpl || window.fetch.bind(window);
  var provided = await _provided(f);
  var out = [];
  for (var j = 0; j < (orgs || []).length; j++) {
    var org = orgs[j];
    var defs = await f('/api/graph/settings/' + DEFINITION_SET, { headers: { 'X-Graph-Org': org.slug } });
    if (!defs.ok) continue;
    var registry = ((await _json(defs)).members || []).map(function (m) {
      return Object.assign({}, m.payload || {}, { name: m.key });
    });
    var have = requestedDefinitions(registry)
      .filter(function (d) { return provided[org.slug + ':' + d.name]; })
      .map(function (d) { return d.name; });
    if (requestedDefinitions(registry).length > have.length) {
      out.push({ org: org, registry: registry, provided: have });
    }
  }
  return out;
}

/* The production inputs that replace the design's SIMULATED_SERVER.
   prepare → raise the operator's own vault_seal for the definition and
   deposit the value (the kind check runs there): {record} or {error}.
   store → grant it, naming only the deposited row: {setting_id}.
   discard → decline a request left open by a refused value. */
export function createServer(org, fetchImpl) {
  var f = fetchImpl || window.fetch.bind(window);
  var open = {};
  function post(url, body, headers) {
    return f(url, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, headers || {}),
      body: JSON.stringify(body),
    });
  }
  function decide(approvalId, outcome, decision) {
    return post('/api/attention/items/' + encodeURIComponent(approvalId) + '/approval-decision',
      { outcome: outcome, decision: decision });
  }
  return {
    prepare: async function (definition, value) {
      var approvalId = open[definition.name];
      if (!approvalId) {
        var created = await post('/api/approvals',
          { kind: 'vault_seal', request: { definition: definition.name } },
          { 'X-Graph-Org': org.slug });
        if (!created.ok) return { error: await _error(created) };
        approvalId = open[definition.name] = (await _json(created)).id;
      }
      var deposited = await post('/api/vault/deposit/' + encodeURIComponent(approvalId), { value: value });
      if (!deposited.ok) return { error: await _error(deposited) };
      return { record: { approval_id: approvalId, setting_id: (await _json(deposited)).setting_id } };
    },
    store: async function (definition, record) {
      var resp = await decide(record.approval_id, 'granted', { setting_id: record.setting_id });
      if (!resp.ok) throw new Error(await _error(resp));
      delete open[definition.name];
      return { setting_id: record.setting_id };
    },
    discard: function (definition) {
      var approvalId = open[definition.name];
      if (!approvalId) return Promise.resolve();
      delete open[definition.name];
      return decide(approvalId, 'declined', {}).then(async function (resp) {
        if (!resp.ok) throw new Error(await _error(resp));
      });
    },
  };
}

/* The design's onboardingSecrets() component; its data comes from
   loadOrgSecrets() instead of the fixture, and its server from
   createServer(). */
export function onboardingSecrets(input, server) {
  var progress = {};
  (input.provided || []).forEach(function (name) { progress[name] = 'stored'; });
  function asked(registry) { return input.only ? registry : requestedDefinitions(registry); }
  var first = asked(input.registry).find(function (d) { return !progress[d.name]; });
  var data = {
    org: input.org, registry: input.registry, only: input.only || '', phase: 'list', progress: progress,
    open: first ? first.name : null, drafts: {}, fileNames: {}, errors: {}, reveal: {},
    busy: null, busyLabel: '',
  };
  var component = {
    linkifyInto: linkifyInto,
    get requested() { return asked(this.registry); },
    statusOf(name) { return this.progress[name] || 'pending'; },
    get storedCount() { var s = this; return this.requested.filter(function (d) { return s.statusOf(d.name) === 'stored'; }).length; },
    get laterCount() { var s = this; return this.requested.filter(function (d) { return s.statusOf(d.name) === 'later'; }).length; },
    get pendingCount() { return this.requested.length - this.storedCount - this.laterCount; },
    kind(d) { return SECRET_KIND[d.kind] || SECRET_KIND.file; },
    release(d) { return releaseLabel(d.tier); },
    toggle(d) {
      if (this.statusOf(d.name) === 'stored' || this.busy) return;
      this.open = this.open === d.name ? null : d.name;
    },
    later(d) {
      this.discard(d);
      this.progress[d.name] = 'later';
      this.drafts[d.name] = ''; this.fileNames[d.name] = ''; this.errors[d.name] = '';
      this.openNext();
    },
    discard(d) {
      var s = this;
      server.discard(d).catch(function (e) { s.errors[d.name] = (e && e.message) || String(e); });
    },
    openNext() {
      var s = this, next = this.requested.find(function (d) { return s.statusOf(d.name) === 'pending'; });
      this.open = next ? next.name : null;
    },
    chooseFile(d, event) {
      var file = event.target.files && event.target.files[0], s = this;
      event.target.value = '';
      if (!file) return;
      var reader = new FileReader();
      reader.onload = function () { s.drafts[d.name] = String(reader.result); s.fileNames[d.name] = file.name + ' (' + file.size + ' bytes)'; s.errors[d.name] = ''; };
      reader.readAsText(file);
    },
    store(d) {
      if (!(this.drafts[d.name] || '').trim() || this.busy) return;
      var s = this;
      this.errors[d.name] = '';
      this.busy = d.name; this.busyLabel = 'Checking…';
      server.prepare(d, this.drafts[d.name]).then(function (r) {
        if (r.error) { s.busy = null; s.errors[d.name] = r.error; return; }
        s.commit(d, r.record);
      }, function (e) { s.busy = null; s.errors[d.name] = (e && e.message) || String(e); });
    },
    commit(d, record) {
      var s = this;
      this.busyLabel = 'Storing…';
      server.store(d, record).then(function () {
        s.busy = null;
        s.drafts[d.name] = ''; s.fileNames[d.name] = ''; s.reveal[d.name] = false;
        s.progress[d.name] = 'stored';
        s.openNext();
      }, function (e) { s.busy = null; s.errors[d.name] = (e && e.message) || String(e); });
    },
    finish() {
      var s = this;
      this.requested.forEach(function (d) { if (s.statusOf(d.name) === 'pending') { s.discard(d); s.progress[d.name] = 'later'; } });
      this.drafts = {}; this.open = null;
      if (this.only) this.leave(); else this.phase = 'summary';
    },
    provideNow(d) { this.phase = 'list'; this.open = d.name; },
    /* stored: the one secret's vault entry, for whoever asked for it. */
    leave() {
      var stored = this.only && this.storedCount ? this.org.slug + ':' + this.only : '';
      window.dispatchEvent(new CustomEvent('onboarding-secrets:done', { detail: { stored: stored } }));
    },
  };
  /* Copy data onto the component; Object.assign would evaluate the getters. */
  Object.keys(data).forEach(function (k) { component[k] = data[k]; });
  return component;
}

/* The design's markup, verbatim (its Design Studio fixture hook removed). */
export var SECRETS_MARKUP = `
<div x-data="onboardingSecrets()" data-testid="onboarding-secrets" :data-phase="phase"
     class="min-h-screen bg-gray-900 text-gray-100">
  <div class="min-h-screen flex flex-col items-center md:justify-center px-5 py-6 md:p-8">
    <div class="text-lg md:text-xl font-bold text-indigo-400 self-start md:self-center md:mb-6">Autonomy</div>

    <div class="w-full md:max-w-lg flex flex-col flex-1 md:flex-none md:bg-gray-800 md:border md:border-gray-700 md:rounded-2xl md:shadow-2xl md:p-8 pt-4 md:pt-8">

      <!-- Organization this step belongs to -->
      <div class="flex items-center gap-2.5 mb-4">
        <div class="w-7 h-7 rounded-md flex items-center justify-center font-bold text-xs flex-shrink-0"
             :style="org.favicon ? '' : 'background:' + org.color"><template x-if="org.favicon"><img :src="org.favicon" alt="" class="w-full h-full rounded-md object-contain"></template><span x-show="!org.favicon" x-text="org.initial"></span></div>
        <span class="text-sm text-gray-300" x-text="org.name"></span>
      </div>

      <!-- ═══ LIST ═══ -->
      <template x-if="phase === 'list'">
        <div class="flex flex-col flex-1">
          <h1 class="text-2xl md:text-xl font-semibold" data-testid="secrets-title"
              x-text="(only ? 'A secret for ' : 'Your secrets for ') + org.name"></h1>

          <!-- Empty: no member-scope definition has onboard true -->
          <template x-if="requested.length === 0">
            <div data-testid="secrets-empty">
              <p class="text-gray-400 text-sm mt-2 leading-relaxed"
                 x-text="org.name + ' does not ask its members for any secrets during onboarding.'"></p>
              <div class="flex gap-2.5 bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-lg p-3 mt-5 text-sm text-gray-400 leading-relaxed">
                <span>&#8505;&#65039;</span>
                <span>If a session later needs a secret you do not have, it asks for it, and the request appears in Central.</span>
              </div>
            </div>
          </template>

          <template x-if="requested.length > 0">
            <div>
              <p class="text-gray-400 text-sm mt-2 leading-relaxed"
                 x-text="only ? 'A session needs this. The value is checked, then sealed into your personal vault.'
                         : org.name + ' asks each member for these. Each value is checked, then sealed into your personal vault. You can leave any of them for later.'"></p>

              <!-- Progress: one segment per requested definition -->
              <div class="flex gap-1.5 mt-5" data-testid="secrets-progress">
                <template x-for="d in requested" :key="d.name">
                  <div class="flex-1 h-0.5 rounded"
                       :class="statusOf(d.name) === 'stored' ? 'bg-indigo-500' : statusOf(d.name) === 'later' ? 'bg-gray-500' : 'bg-gray-700'"></div>
                </template>
              </div>
              <p class="text-xs text-gray-500 mt-1.5" data-testid="secrets-count">
                <span x-text="storedCount + ' of ' + requested.length + ' stored'"></span><span x-show="laterCount > 0" x-text="' · ' + laterCount + ' left for later'"></span>
              </p>

              <!-- One row per definition -->
              <div class="mt-3">
                <template x-for="d in requested" :key="d.name">
                  <div class="bg-gray-800 md:bg-gray-900 border rounded-xl mt-3 first:mt-0"
                       :class="open === d.name ? 'border-indigo-500/70' : 'border-gray-700'"
                       :data-testid="'secret-row-' + d.name" :data-status="statusOf(d.name)">
                    <button type="button" class="w-full flex items-center gap-3 p-3.5 text-left"
                            :class="statusOf(d.name) === 'stored' ? 'cursor-default' : ''"
                            @click="toggle(d)" :aria-expanded="open === d.name">
                      <div class="w-9 h-9 rounded-lg flex items-center justify-center flex-shrink-0"
                           :class="statusOf(d.name) === 'stored' ? 'bg-emerald-400/10 text-emerald-400' : 'bg-gray-700 text-gray-300'">
                        <svg x-show="statusOf(d.name) === 'stored'" viewBox="0 0 24 24" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5 10 17.5 19 7"/></svg>
                        <svg x-show="statusOf(d.name) !== 'stored'" viewBox="0 0 24 24" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="15" r="4"/><path d="m10.8 12.2 8.7-8.7M17 6l2.5 2.5M14.5 8.5 16.5 10.5"/></svg>
                      </div>
                      <div class="text-sm leading-snug flex-1 min-w-0">
                        <span x-text="d.title"></span>
                        <span class="block text-xs text-gray-400 mt-0.5"
                              x-text="statusOf(d.name) === 'stored' ? 'Sealed. This page cannot show it again.'
                                      : kind(d).label"></span>
                      </div>
                      <span x-show="statusOf(d.name) === 'stored'" class="text-[11px] text-emerald-400 bg-emerald-400/10 border border-emerald-400/30 rounded-full px-2.5 py-1 whitespace-nowrap">stored</span>
                      <span x-show="statusOf(d.name) === 'later'" class="text-[11px] text-gray-400 bg-gray-700/40 border border-gray-600 rounded-full px-2.5 py-1 whitespace-nowrap">later</span>
                      <svg x-show="statusOf(d.name) === 'pending'" viewBox="0 0 24 24" class="w-4 h-4 text-gray-500 flex-shrink-0 transition-transform" :class="open === d.name ? 'rotate-180' : ''" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>
                    </button>

                    <!-- Expanded: the Central deposit prompt's content, inline -->
                    <template x-if="open === d.name && statusOf(d.name) !== 'stored'">
                      <div class="px-3.5 pb-4 border-t border-gray-700/70" :data-testid="'secret-entry-' + d.name">
                        <p class="text-sm text-gray-300 leading-relaxed mt-3 whitespace-pre-line"
                           x-init="linkifyInto($el, d.description)"></p>

                        <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 text-xs mt-3">
                          <dt class="text-gray-500">Stored in</dt>
                          <dd class="text-gray-300" x-text="'Your personal vault'"></dd>
                          <dt class="text-gray-500">Release</dt>
                          <dd class="text-gray-300" x-text="release(d)"></dd>
                          <dt class="text-gray-500">Name</dt>
                          <dd class="text-gray-400 font-mono break-all" x-text="d.name"></dd>
                        </dl>

                        <label class="block text-sm text-gray-400 mt-4 mb-1.5" :for="'secret-value-' + d.name" x-text="kind(d).field"></label>
                        <textarea :id="'secret-value-' + d.name" :data-testid="'secret-value-' + d.name"
                                  :rows="kind(d).rows" :placeholder="kind(d).placeholder"
                                  x-model="drafts[d.name]" @input="errors[d.name] = ''; fileNames[d.name] = ''"
                                  :disabled="busy === d.name"
                                  autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
                                  class="w-full bg-gray-800 md:bg-gray-900 border rounded-lg px-3 py-3 md:py-2.5 text-base md:text-sm font-mono resize-none focus:outline-none focus:ring-2 focus:ring-indigo-500 disabled:opacity-60"
                                  :class="[reveal[d.name] ? '' : 'masked', errors[d.name] ? 'border-red-500/70' : 'border-gray-700']"></textarea>
                        <div class="flex flex-wrap items-center gap-x-4 gap-y-2 mt-2">
                          <label class="flex items-center gap-2 text-xs text-gray-400 cursor-pointer">
                            <input type="checkbox" class="accent-indigo-500" x-model="reveal[d.name]">
                            <span>Show what I typed</span>
                          </label>
                          <template x-if="kind(d).file">
                            <label class="text-xs text-indigo-300 hover:text-indigo-200 cursor-pointer">
                              <input type="file" class="sr-only" @change="chooseFile(d, $event)">
                              <span>Choose file…</span>
                            </label>
                          </template>
                          <span x-show="fileNames[d.name]" class="text-xs text-gray-500" x-text="'Loaded ' + fileNames[d.name]"></span>
                        </div>

                        <p x-show="errors[d.name]" class="text-sm text-red-400 mt-3 leading-relaxed" role="alert"
                           :data-testid="'secret-error-' + d.name" x-text="errors[d.name]"></p>

                        <div class="flex items-center gap-2.5 mt-4">
                          <span x-show="busy === d.name" class="text-xs text-gray-500 mr-auto" x-text="busyLabel"></span>
                          <button type="button" class="ml-auto border border-gray-600 text-gray-300 rounded-lg px-4 py-3 md:py-2 text-sm font-semibold disabled:opacity-50"
                                  :data-testid="'secret-later-' + d.name" x-show="!only" :disabled="busy === d.name" @click="later(d)">Later</button>
                          <button type="button" class="bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg px-5 py-3 md:py-2 text-sm font-semibold disabled:opacity-50 disabled:hover:bg-indigo-600"
                                  :data-testid="'secret-store-' + d.name"
                                  :disabled="busy === d.name || !(drafts[d.name] || '').trim()" @click="store(d)">Store</button>
                        </div>
                      </div>
                    </template>
                  </div>
                </template>
              </div>

              <details class="mt-4" x-show="!only">
                <summary class="text-xs text-gray-500 cursor-pointer">Technical detail</summary>
                <div class="mt-2 bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-lg p-3 text-xs text-gray-400 leading-relaxed"
                     x-text="only ? '' : 'This list is every definition in ' + org.name + '’s secret registry with scope member and onboard true. Each value is stored in your personal store. Organization secrets are not asked for here: they are provided once, when the organization defines them.'"></div>
              </details>
            </div>
          </template>

          <div class="mt-auto md:mt-7 pt-6 md:pt-0">
            <div class="flex items-center gap-2.5">
              <span class="text-xs text-gray-500 mr-auto hidden md:inline"
                    x-show="requested.length > 0 && !only" x-text="pendingCount === 0 ? 'Every secret is stored or left for later' : pendingCount + ' not answered yet'"></span>
              <button type="button" data-testid="secrets-primary"
                      class="flex-1 md:flex-none md:ml-auto rounded-lg px-5 py-3 md:py-2 text-sm font-semibold disabled:opacity-50"
                      :class="only && !storedCount ? 'border border-gray-600 text-gray-300' : 'bg-indigo-600 hover:bg-indigo-500 text-white'"
                      :disabled="!!busy"
                      @click="requested.length === 0 ? leave() : finish()"
                      x-text="only ? (storedCount ? 'Done' : 'Not now') : requested.length === 0 || pendingCount === 0 ? 'Continue' : 'Leave the rest for later'"></button>
            </div>
          </div>
        </div>
      </template>

      <!-- ═══ SUMMARY ═══ (titles and status only, never values) -->
      <template x-if="phase === 'summary'">
        <div class="flex flex-col flex-1" data-testid="secrets-summary">
          <h1 class="text-2xl md:text-xl font-semibold"
              x-text="laterCount === 0 ? 'Every secret is stored' : storedCount + ' of ' + requested.length + ' secrets stored'"></h1>
          <p class="text-gray-400 text-sm mt-2 leading-relaxed"
             x-text="'The values are sealed in your personal vault. This page shows their names only.'"></p>

          <div class="mt-4">
            <template x-for="d in requested" :key="d.name">
              <div class="flex items-center gap-3 bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-xl p-3.5 mt-3 first:mt-0"
                   :data-testid="'summary-row-' + d.name">
                <div class="w-9 h-9 rounded-lg flex items-center justify-center flex-shrink-0"
                     :class="statusOf(d.name) === 'stored' ? 'bg-emerald-400/10 text-emerald-400' : 'bg-gray-700 text-gray-400'">
                  <svg x-show="statusOf(d.name) === 'stored'" viewBox="0 0 24 24" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5 10 17.5 19 7"/></svg>
                  <svg x-show="statusOf(d.name) !== 'stored'" viewBox="0 0 24 24" class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 12h12"/></svg>
                </div>
                <div class="text-sm leading-snug flex-1 min-w-0">
                  <span x-text="d.title"></span>
                  <span class="block text-xs text-gray-400 mt-0.5"
                        x-text="statusOf(d.name) === 'stored' ? 'Stored in your personal vault'
                                : 'Not provided. The workspace doctor reports it as missing until it is stored.'"></span>
                </div>
                <button type="button" x-show="statusOf(d.name) === 'later'" @click="provideNow(d)"
                        class="text-xs text-indigo-300 hover:text-indigo-200 whitespace-nowrap" :data-testid="'summary-provide-' + d.name">Provide now</button>
              </div>
            </template>
          </div>

          <div x-show="laterCount > 0" class="flex gap-2.5 bg-gray-800 md:bg-gray-900 border border-gray-700 rounded-lg p-3 mt-5 text-sm text-gray-400 leading-relaxed">
            <span>&#8505;&#65039;</span>
            <span>You can provide the rest later from this same step. The workspace doctor and Settings open it again.</span>
          </div>

          <div class="mt-auto md:mt-7 pt-6 md:pt-0">
            <div class="flex items-center gap-2.5">
              <button type="button" data-testid="secrets-continue" @click="leave()"
                      class="flex-1 md:flex-none md:ml-auto bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg px-5 py-3 md:py-2 text-sm font-semibold">Continue</button>
            </div>
          </div>
        </div>
      </template>
    </div>
  </div>

</div>
`;
