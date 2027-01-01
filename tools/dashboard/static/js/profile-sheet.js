/* The profile sheet (auto-334wu; approved design dce5f427 rev 30).
 *
 * Opened from the shell's identity button: full screen with X on a phone, a
 * left panel on desktop. The markup is templates/partials/profile-sheet.html,
 * the design's own; this file replaces the design's fixture with the real API:
 *
 *   status tiles      GET /api/identity/unlock-state (catalog messages)
 *   failures          the sign-in step report (ceremony/step-report.js)
 *   organizations     GET /api/orgs; registration from GET /api/network/binding
 *   rows              the shipped organization screens (AutonomyOrgSettings)
 *   profiles          the Personal editor and /api/orgs/<slug>/member-profile
 *   leave             DELETE /api/orgs/<slug> (Forget)
 *
 * Every status and failure sentence is an operator-message catalog entry.
 */
(function (root) {
  'use strict';

  var NO_ANSWER = 'This dashboard didn\u2019t answer just now. Try again in a moment.';
  var STEP_FAILURES_STORAGE_KEY = 'autonomy.unlock.step-failures';
  var STEP_TILE = { 'vault-wake': 'key', 'organization-preparation': 'key', 'organization-delegate': 'key',
    'organization-recovery': 'key', 'secured-layer': 'key', 'serve-cert': 'cert', 'binding': 'identity',
    'checkpoint': 'identity', 'rekey': 'identity', 'personal-persona': 'identity', 'fleet': 'sync', 'tunnel': 'tunnel' };
  var LABELS = { key: 'Keys', session: 'Session', tunnel: 'Tunnel', cert: 'Cert', identity: 'Identity',
    approvals: 'Approvals', sync: 'Sync' };

  function json(url, options) {
    return root.fetch(url, Object.assign({ credentials: 'same-origin', headers: { Accept: 'application/json' } }, options || {}))
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) { return { ok: res.ok, status: res.status, body: body }; });
      });
  }

  function catalog() { return root.AutonomyOperatorMessages; }

  // /api/orgs entry -> the sheet's organization (Personal is added first).
  function orgFromEntry(entry) {
    var bootstrap = (entry && entry.org) || {};
    var identity = (entry && entry.identity_resolved) || ((entry && entry.identity) || {}).payload || {};
    var slug = bootstrap.slug || identity.slug || '';
    var name = identity.name || slug;
    return { slug: slug, id: bootstrap.id || '', name: name, byline: identity.byline || '',
      color: identity.color || '#4b5563', favicon: identity.icon_data_uri || identity.favicon || null,
      initial: String(identity.initial || name.charAt(0) || '?').toUpperCase(), registration: null };
  }

  // The tray's tiles: the shell's flag definitions, lit and worded by the
  // unlock-state payload.
  function flagsFrom(definitions, state) {
    return (definitions || []).map(function (f) {
      var s = (state && state[f.key]) || {};
      return { id: f.id, title: f.title, body: f.body, needs: !!s.needs,
        value: typeof s.value === 'string' ? s.value : '', messages: s.messages || [],
        note: s.note_messages || [] };
    });
  }

  function storedFailures() {
    try {
      var raw = root.sessionStorage && root.sessionStorage.getItem(STEP_FAILURES_STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : null;
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (e) { return {}; }
  }

  root.profileSheet = function () {
    var editor = root.profileEditor ? root.profileEditor('personal') : {};
    var sheet = {
      menuOpen: false,
      profPage: null, profSub: null, profTile: null, profErr: null, profConfirm: null,
      profBusy: null, profRowErr: {}, profResult: '', profError: '', profAnswered: 0, profLost: false, profEnded: false, profCopied: 'Copy',
      status: null, profFlags: [], profFailures: [], profOrgs: [], profOrg: 'personal',
      profIconFailed: {}, profProfiles: {}, profUpdate: { role: 'check', behind: 0, checked: '', status: null },
      profEditing: null, userName: '', userInitial: '',
      PROF_LABELS: LABELS,

      init: function () {
        var self = this;
        root.AutonomyProfileSheet = { open: function () { self.openProfile(); }, close: function () { self.closeProfile(); },
          // Straight to the profile's Credentials (a passkey from the set-up is removed there).
          openCredentials: function () { self.openProfile(); self.$nextTick(function () { self.profGo({ kind: 'credentials' }); }); },
          leave: function () { if (self.menuOpen) self.closeNow(); },
          handlePopstate: function (e) { return self.onPopstate(e); },
          // Joined while they weren't looking: one unlock makes the keys this computer needs. Without the restart, which would end
          // the very connection a page opened over its public address came through. -> true when it is done, false when they closed it.
          finishJoining: function (name) { return self.unlockOnce('Finish joining ' + name); },
          // The same for organizations that came to this computer after the last sign-in here.
          signInAgain: function () { return self.unlockOnce('Sign in here once more'); } };
        var api = root.AutonomyOrgSettings;
        if (api) {
          // A shipped screen asking for its own sub-view drives the sheet's title and ‹.
          api.subscreen = function (o) { if (self.menuOpen) self.profSub = { title: o.title, back: o.onBack }; };
          api.endSubscreen = function () { self.profSub = null; };
        }
        root.addEventListener('autonomy:identity-changed', function (e) {
          var target = (e && e.detail && e.detail.target) || 'personal';
          self.refreshProfile(target);
          if (target === 'personal') self.loadStatus();
        });
      },

      // ---- open / close, with the browser's history ----
      // The sheet is one history entry and a page inside it a second, so a
      // swipe or the back button steps back through the sheet before it
      // leaves the page (app.js hands popstate here first). The sheet's own
      // ‹ and X go through history too, so the two never disagree.
      histDepth: 0,
      pushHistory: function (depth) {
        try { root.history.pushState(Object.assign({}, root.history.state, { profileSheet: depth }), ''); this.histDepth = depth; } catch (e) { this.histDepth = 0; }
      },
      onPopstate: function (e) {
        if (!this.menuOpen) return false;
        var depth = (e && e.state && e.state.profileSheet) || 0;
        this.histDepth = depth;
        if (depth < 2 && (this.profPage || this.profSub)) this.backToMain();
        if (depth < 1) this.closeNow();
        return true;
      },
      openProfile: function () {
        this.pushHistory(1);
        this.profPage = null; this.profSub = null; this.profTile = null; this.profConfirm = null;
        this.profResult = ''; this.profError = ''; this.profRowErr = {};
        this.profLoadAutoSwitch();
        this.menuOpen = true;
        var self = this;
        this.$nextTick(function () { if (self.$refs.profBody) self.$refs.profBody.scrollTop = 0; });
        this.loadAll();
      },
      closeProfile: function () {
        if (this.histDepth > 0) { root.history.go(-this.histDepth); return; }   // popstate closes it
        this.closeNow();
      },
      closeNow: function () {
        this.profLeaveEditor();
        this.profHushAuto();
        this.histDepth = 0;
        this.menuOpen = false; this.profPage = null; this.profSub = null; this.profTile = null; this.profConfirm = null;
      },
      profEscape: function () {
        if (!this.menuOpen) return;
        if (this.profSub || this.profPage) this.profBack(); else this.closeProfile();
      },

      // ---- loading ----
      loadAll: function () {
        var self = this;
        var ready = catalog() ? catalog().load().catch(function () {}) : Promise.resolve();
        ready.then(function () {
          self.loadStatus(); self.loadFlags(); self.loadFailures(); self.loadOrgs(); self.loadUpdate(); self.loadSignIns();
        });
      },
      loadStatus: function () {
        var self = this;
        return json('/api/identity/status', { cache: 'no-store' }).then(function (r) {
          if (!r.ok) return;
          self.status = r.body;
          var profile = r.body.profile || {};
          self.profProfiles = Object.assign({}, self.profProfiles, { personal: {
            name: profile.display_name || '', bio: profile.biography || '', photo: profile.avatar_url || null } });
        });
      },
      loadFlags: function () {
        var self = this;
        var definitions = (root.AutonomyIdentityIndicator && root.AutonomyIdentityIndicator.FLAGS) || [];
        return json('/api/identity/unlock-state', { cache: 'no-store' }).then(function (r) {
          self.profFlags = flagsFrom(definitions, r.ok ? r.body : null);
        });
      },
      loadFailures: function () {
        var self = this;
        return import('/static/js/ceremony/step-report.js').then(function (m) {
          self.profFailures = m.groupStepFailures(storedFailures());
        }).catch(function () { self.profFailures = []; });
      },
      loadOrgs: function () {
        var self = this;
        return json('/api/orgs').then(function (r) {
          var listed = ((r.ok && r.body.orgs) || []).map(orgFromEntry).filter(function (o) {
            return o.slug && o.slug !== 'personal' && o.slug !== 'machine';
          });
          var own = ((r.ok && r.body.orgs) || []).map(orgFromEntry).filter(function (o) { return o.slug === 'personal'; })[0] || {};
          self.profOrgs = [{ slug: 'personal', name: 'Personal', personal: true, color: '#9ca3af', initial: 'P', favicon: own.favicon || null }].concat(listed);
          if (!self.profOrgs.some(function (o) { return o.slug === self.profOrg; })) self.profOrg = 'personal';
          // Scroll-snap keeps the Add tile (the only item before the list
          // arrived) snapped, which scrolls Personal out of view: start over.
          self.$nextTick(function () { if (self.$refs.orgRow) self.$refs.orgRow.scrollLeft = 0; });
          self.loadSelected();
        });
      },
      loadSelected: function () {
        var o = this.profOrgSel;
        if (!o || o.personal) return;
        this.loadRegistration(o);
        this.refreshProfile(o.slug);
      },
      loadRegistration: function (o) {
        json('/api/network/binding?org=' + encodeURIComponent(o.slug), { headers: { Accept: 'application/json', 'X-Graph-Org': o.slug } })
          .then(function (r) { o.registration = { state: r.ok ? 'live' : (r.status === 404 ? 'private' : 'unknown') }; });
      },
      refreshProfile: function (slug) {
        var self = this;
        if (slug === 'personal') return;
        json('/api/orgs/' + encodeURIComponent(slug) + '/member-profile').then(function (r) {
          var p = r.ok && r.body.profile;
          var next = Object.assign({}, self.profProfiles);
          next[slug] = p ? { name: p.display_name || '', bio: p.byline || '', photo: p.avatar_url || null, persisted: !!p.persisted } : {};
          self.profProfiles = next;
        });
      },
      loadUpdate: function () {
        var self = this;
        return json('/api/software/update-status?fetch=0').then(function (r) {
          if (!r.ok) return;
          var s = r.body;
          self.profAnswered = Date.now(); self.profLost = false;
          // An update seen running has ended here, and it looked for the newest itself.
          if (self.profUpdate.role === 'doing' && !s.doing) self.profEnded = true;
          self.profUpdate = { status: s, behind: s.behind || 0, checked: s.checked_at || '',
            role: s.doing ? 'doing' : s.can_update ? 'update' : 'check',
            fetched: !!s.fetched || !!(self.profEnded && s.at_tip && !s.went_wrong) };
        }).catch(function () { /* the dashboard is starting anew */ }).then(function () {
          var held = self.profUpdate.status;
          // Nothing has answered for six minutes: the way back, from what the page still holds.
          self.profLost = !!(self.profUpdate.role === 'doing' && held && held.way_back && Date.now() - self.profAnswered > 360000);
          // While an update runs, the open sheet says where it stands.
          clearTimeout(self._profFollow);
          if (self.menuOpen && self.profUpdate.role === 'doing') self._profFollow = setTimeout(function () { self.loadUpdate(); }, 4000);
        });
      },

      // ---- identity header ----
      get state() {
        var indicator = root.AutonomyIdentityIndicator;
        return indicator && this.status ? indicator.deriveIdentityState(this.status) : 'loading';
      },
      get avatarName() {
        var indicator = root.AutonomyIdentityIndicator;
        return indicator && this.status ? indicator.identityName(this.status) : '';
      },
      get indicatorPhoto() { var p = this.status && this.status.profile; return (p && p.avatar_url) || null; },
      get indicatorInitials() {
        var indicator = root.AutonomyIdentityIndicator;
        return indicator && this.status ? indicator.identityInitial(this.status) : '';
      },
      get profMethodLine() {
        var indicator = root.AutonomyIdentityIndicator;
        return indicator && this.status ? indicator.statusLabel(this.status) : '';
      },
      get profLineAmber() { return ['setup', 'gate-off', 'open'].indexOf(this.state) >= 0; },
      get profSetup() { return this.state === 'setup'; },
      profAddPasskey: function () {
        this.closeNow();
        if (root.AutonomyOnboarding && typeof root.AutonomyOnboarding.open === 'function') root.AutonomyOnboarding.open({ step: 2 });
      },

      // ---- catalog ----
      profMsg: function (item) { return catalog() ? catalog().render(item) : ''; },
      profMsgs: function (list) { return catalog() ? catalog().renderAll(list) : ''; },

      // ---- status tiles ----
      profFlagSvg: function (id) {
        var definitions = (root.AutonomyIdentityIndicator && root.AutonomyIdentityIndicator.FLAGS) || [];
        var f = definitions.filter(function (x) { return x.id === id; })[0];
        return ((f && f.shapes) || []).map(function (s) {
          return '<' + s[0] + ' ' + Object.keys(s[1]).map(function (k) { return k + '="' + s[1][k] + '"'; }).join(' ') + '/>';
        }).join('');
      },
      profFailureTile: function (f) { return STEP_TILE[f.step || (f.tag || '').split('/')[0]] || 'identity'; },
      profTileFailures: function (id) { var self = this; return this.profFailures.filter(function (f) { return self.profFailureTile(f) === id; }); },
      profTileLit: function (f) { return f.needs || this.profTileFailures(f.id).length > 0; },
      profTileValue: function (f) {
        var n = this.profTileFailures(f.id).length;
        return n ? (n === 1 ? '1 problem' : n + ' problems') : f.value;
      },
      get profAnyServerLit() { return this.profFlags.some(function (f) { return f.needs; }); },
      // An organization this computer joined but has no keys for yet: the
      // button says so and finishes it with a sign-in, without a restart.
      get profJoinMissing() {
        var key = this.profFlags.filter(function (f) { return f.id === 'key'; })[0];
        var m = key && (key.messages || []).filter(function (x) { return x && x.code === 'agent.org_key_missing'; })[0];
        return (m && m.params && m.params.org) || null;
      },
      // One unlock that makes the keys this computer needs, without a restart.
      // -> true when it is done, false when they closed it.
      unlockOnce: function (title) {
        var self = this, opened = false, setup = root.AutonomyOnboarding;
        if (setup && setup.makeWay) setup.makeWay();
        return self.runCeremony(title, 'join', false, function () { opened = true; }).then(function () {
          if (self.profError) throw new Error(self.profError);
          return opened;
        });
      },
      profFinishJoining: function () {
        var slug = this.profJoinMissing;
        this.profTile = null;
        // The same unlock as the front page's button.
        return this.unlockOnce('Finish joining ' + this.profOrgName(slug));
      },
      get profCurrentFlag() { var id = this.profTile; return this.profFlags.filter(function (f) { return f.id === id; })[0] || null; },
      profToggleTile: function (id) { this.profTile = this.profTile === id ? null : id; this.profErr = null; },
      profFailureKey: function (f) { return f.cause ? 'c:' + f.cause : 's:' + f.step + '@' + (f.org || ''); },
      profExpanded: function (f) { return this.profTileFailures(this.profTile).length === 1 || this.profErr === this.profFailureKey(f); },
      profToggleError: function (f) { var k = this.profFailureKey(f); this.profErr = this.profErr === k ? null : k; },
      profOrgName: function (slug) { var o = this.profOrgBySlug(slug); return o.name || slug; },
      profShortTitle: function (f) {
        var self = this;
        if (f.cause) return this.profMsg(f.title) + ' · ' + f.orgs.map(function (o) { return self.profOrgName(o.slug); }).join(', ');
        return this.profMsg(f.messages[0]) + (f.org ? ' · ' + this.profOrgName(f.org) : '');
      },
      profFailureLine: function (f) {
        var self = this;
        if (!f.cause) return this.profMsgs(f.messages);
        return this.profMsg(f.title) + ': ' + f.orgs.map(function (o) { return self.profOrgName(o.slug); }).join(', ') + ' — '
          + this.profMsg(f.orgs.length === 1 && f.effectsOne ? f.effectsOne : f.effects);
      },
      profOrgBySlug: function (slug) {
        return this.profOrgs.filter(function (o) { return o.slug === slug; })[0] || { color: '#4b5563', initial: (slug || '?').charAt(0).toUpperCase(), name: slug };
      },
      profLeaveFrom: function (slug) { this.profTile = null; this.profErr = null; this.profSelectOrg(slug); this.profConfirm = 'leave'; },

      // Sign on / Publish seed / Restore: the root sign-on ceremony the shell's
      // tray runs (identity-indicator runRestart); each step's stored outcome
      // is rewritten by that step, so the sheet re-reads afterwards.
      runCeremony: function (title, busy, restore, onOpened) {
        var self = this;
        self.profError = '';
        return Promise.all([import('/static/js/ceremony/open-root.js'), import('/static/js/ceremony/signon-phases.js')])
          .then(function (mods) {
            var openRootMod = mods[0], phases = mods[1];
            return phases.fetchPreparation(function (u, o) { return root.fetch(u, o); }).then(function (encrypted) {
              return openRootMod.openRoot({ title: title }).then(function (opened) {
                if (!opened) return;
                self.profBusy = busy;
                if (onOpened) onOpened();
                var seed = opened.seed; opened.seed = null;
                return phases.prepareSignon(seed, encrypted, root.AutonomyNetworkSession)
                  .finally(function () { seed.fill(0); opened.signingKey = null; })
                  .then(function (prepared) {
                    var fetchFn = function (u, o) { return root.fetch(u, o); };
                    if (!restore) return phases.submitSignon(prepared, fetchFn);
                    // Restart first (fresh connectors are armed by what is sent
                    // after it), then wait until the server says every
                    // organization's restart is over: a page on the public
                    // address comes through a connector the restart ends.
                    self.profBusy = 'reconnect';
                    return phases.restoreAndWait(fetchFn).then(function (result) {
                      if (result.outcome !== 'done') throw new Error(phases.restoreProblem(result.outcome));
                      self.profBusy = busy;
                      return phases.submitSignon(prepared, fetchFn).then(function (report) {
                        // Sent to every one that came back; name the others.
                        var left = phases.restoreLeftOut(result.failed, function (slug) { return self.profOrgName(slug); });
                        if (left) self.profError = left;
                        return report;
                      });
                    });
                  });
              });
            });
          })
          .catch(function (e) { self.profError = (e && e.message) || String(e); })
          .finally(function () {
            self.profBusy = null;
            self.loadFlags(); self.loadFailures();
          });
      },
      profSignOn: function (f, kind) { return this.runCeremony('Sign on', kind + ':' + this.profFailureKey(f), false); },
      profRestore: function () { this.profTile = null; return this.runCeremony('Restore fleet services', 'restore', true); },

      // ---- organizations ----
      get profOrgSel() { var s = this.profOrg; return this.profOrgs.filter(function (o) { return o.slug === s; })[0] || this.profOrgs[0] || { slug: 'personal', personal: true, name: 'Personal' }; },
      profScreens: function (o) {
        if (o.personal) {
          return [{ id: 'profile', label: 'Profile' }, { id: 'emblem', label: 'Icon', page: { kind: 'emblem' } }]
            .concat(this.profAutoOn ? [{ id: 'auto', label: 'Auto', detail: 'Look and voice', page: { kind: 'auto' } }] : [])
            .concat([{ id: 'published-links', label: 'Published links' },
            { id: 'machines', label: 'Synchronization', link: '/fleet' }]);
        }
        var shipped = ((root.AutonomyOrgSettings && root.AutonomyOrgSettings.screens()) || []).slice()
          .sort(function (a, b) { return (a.order || 0) - (b.order || 0); })
          .map(function (s) {
            var count = null;
            try { count = typeof s.count === 'function' ? s.count(o.slug) : null; } catch (e) { count = null; }
            return { id: s.id, label: s.label, detail: (count && count.text) || '' };
          });
        return [{ id: 'profile', label: 'Profile' }].concat(shipped);
      },
      profProfileName: function (slug) {
        var p = this.profProfiles[slug] || {}, me = this.profProfiles.personal || {};
        if (!p.name) return '';
        if (slug !== 'personal' && p.name === me.name && p.bio === me.bio) return 'Same as Personal';
        return p.name;
      },
      profFavicon: function (o) { return !!o.favicon && !this.profIconFailed[o.slug]; },
      // The shared browser's stored sign-ins with the older protection: there
      // only while there are some, or while what became of them is said.
      profSignIns: { older: 0, said: '', failed: false },
      loadSignIns: function () {
        var self = this;
        return json('/api/vault/browser-sign-ins', { cache: 'no-store' }).then(function (r) {
          if (r.ok) self.profSignIns = { older: r.body.older || 0, said: '', failed: false };
        }).catch(function () { /* the row stays away; the next opening asks again */ });
      },
      profSignInsLine: function () {
        var n = this.profSignIns.older;
        return this.profSignIns.said || (n === 1 ? '1 still has the older protection.' : n + ' still have the older protection.');
      },
      profSignInsAre: function (done, left) {
        this.profSignIns = !left ? { older: 0, said: done === 1 ? 'It is updated.' : 'All ' + done + ' are updated.', failed: false }
          : { older: left, said: done > 0 ? done + ' updated, ' + left + ' left. Try again.' : 'That didn\u2019t work. Nothing was changed. Try again.', failed: true };
      },
      profUpdateSignIns: function () {
        var self = this, n = self.profSignIns.older;
        if (self.profBusy) return Promise.resolve();
        self.profBusy = 'sign-ins';
        self.profSignIns = { older: n, said: '', failed: false };
        return Promise.all([self._signInsLoad('/static/js/ceremony/browser-sign-ins.js'), self._signInsLoad('/static/js/ceremony/open-root.js')]).then(function (m) {
          return m[0].updateSignIns({ openRoot: m[1].openRoot, agreed: n,
            title: 'Update the protection of ' + n + (n === 1 ? ' browser sign-in' : ' browser sign-ins'), detail: '' });
        }).then(function (r) {
          if (r) self.profSignInsAre(r.done, r.left);
        }).catch(function (e) {
          console.warn('[profile]', e);
          // The answer may be lost and the change made: what is there counts.
          return json('/api/vault/browser-sign-ins', { cache: 'no-store' }).then(function (now) {
            if (!now.ok) throw new Error('not known');
            self.profSignInsAre(n - now.body.older, now.body.older);
          }).catch(function () { self.profSignIns = { older: n, said: 'That didn\u2019t work. Try again.', failed: true }; });
        }).finally(function () { self.profBusy = null; });
      },
      _signInsLoad: function (path) { return import(path); },
      profSelectOrg: function (slug) { this.profOrg = slug; this.profConfirm = null; this.profRowErr = {}; this.loadSelected(); },
      profRegLine: function (o) { return (o.registration || {}).state === 'private' ? 'Private — not on auto.network' : ''; },
      _load: function (path) { return import(path); },
      profPublishOrg: function (o) {
        var self = this;
        self.profRowErr = {};
        self.profBusy = 'publish-org';
        return Promise.all([self._load('/static/js/ceremony/founding.js'), self._load('/static/js/ceremony/open-root.js')])
          .catch(function (e) { throw Object.assign(new Error(NO_ANSWER), { cause: e }); })
          .then(function (m) {
            return m[0].registerFoundedOrganizationLater({
              org: o.slug, orgId: o.id, openRoot: m[1].openRoot,
              transport: { fetch: function (route, options) { return root.fetch(route, options).catch(function (e) { throw Object.assign(new Error(NO_ANSWER), { cause: e }); }); } },
            });
          }).then(function () { self.loadRegistration(o); })
          .catch(function (e) {
            if (e && e.cause) console.warn('[profile]', e.cause);
            self.profRowErr = { publish: (e && e.message) || String(e) };
            // It stands under the button, which may be the last thing in sight.
            self.$nextTick(function () { var said = self.$refs.publishError; if (said && said.scrollIntoView) said.scrollIntoView({ block: 'nearest' }); });
          })
          .finally(function () { self.profBusy = null; });
      },
      // What leaving ends for their own sessions of it, on all of their
      // computers: '' when none runs. Leaving stops none of them.
      get profLeaveSessions() {
        var all = (root.Alpine && root.Alpine.store && root.Alpine.store('sessions')) || {}, o = this.profOrgSel;
        var n = Object.keys(all).filter(function (id) { return id.indexOf('pending-') !== 0 && all[id] && all[id].isLive && all[id].org && (all[id].org.slug || all[id].org) === o.slug; }).length;
        if (!n) return '';
        return (n === 1 ? '1 of your sessions still runs there. After you leave, it' : n + ' of your sessions still run there. After you leave, they')
          + " can't use " + o.name + "'s notes.";
      },
      // Leave = Forget this organization on this dashboard and the operator's
      // other machines (org_ops.remove_org, auto-epr2e).
      profLeave: function () {
        var self = this, o = this.profOrgSel;
        self.profBusy = 'leave';
        json('/api/orgs/' + encodeURIComponent(o.slug) + '?everywhere=1', { method: 'DELETE' }).then(function (r) {
          if (!r.ok) {
            self.profConfirm = null;
            self.profRowErr = { leave: self.profMsgs(r.body.messages) || r.body.error || 'The organization could not be removed.' };
            return;
          }
          self.profConfirm = null;
          self.profOrgs = self.profOrgs.filter(function (x) { return x.slug !== o.slug; });
          self.profOrg = 'personal';
          self.loadFailures();
        }).finally(function () { self.profBusy = null; });
      },

      // ---- pages inside the sheet ----
      profGo: function (page) {
        var self = this;
        if (page.link) { this.closeNow(); root.location.assign(page.link); return; }
        if (!this.profPage) this.pushHistory(2);
        this.profTile = null; this.profConfirm = null; this.profSub = null; this.profPage = page;
        if (page.kind === 'profile') { this.profEditing = this.profOrg; this.loadTarget(this.profOrg); }
        this.$nextTick(function () {
          if (self.$refs.profBody) self.$refs.profBody.scrollTop = 0;
          if (page.kind === 'org') self.profMount(page.screen);
          if (page.kind === 'credentials') self.profMountCredentials();
          if (page.kind === 'auto') self.profMountAuto();
          if (page.kind === 'emblem') self.profLoadEmblem();
        });
      },
      profBack: function () {
        // A shipped screen's own sub-view steps back inside it; leaving the
        // page goes through history (popstate returns to the main view).
        if (this.profSub) { var b = this.profSub.back; this.profSub = null; if (b) b(); return; }
        if (this.histDepth >= 2) { root.history.back(); return; }
        this.backToMain();
      },
      backToMain: function () {
        var self = this;
        this.profSub = null;
        this.profLeaveEditor();
        this.profHushAuto();
        this.profPage = null;
        this.$nextTick(function () { if (self.$refs.profBody) self.$refs.profBody.scrollTop = 0; });
      },
      profLeaveEditor: function () { if (this.profEditing) { this.profEditing = null; if (this.cancelPhoto) this.cancelPhoto(); } },
      profMount: function (screenId) {
        var host = this.$refs.screenMount, slug = this.profOrg;
        if (!host || !root.AutonomyOrgSettings) return;
        var s = root.AutonomyOrgSettings.screens().filter(function (x) { return x.id === screenId; })[0];
        host.innerHTML = '<div class="orgset-loading">Loading…</div>';
        if (!s) return;
        Promise.resolve(s.render(slug, {})).then(function (node) { host.innerHTML = ''; host.appendChild(node); })
          .catch(function (e) {
            host.innerHTML = '';
            var d = root.document.createElement('div'); d.className = 'orgset-error'; d.textContent = (e && e.message) || String(e);
            host.appendChild(d);
          });
      },
      profMountCredentials: function () {
        var host = this.$refs.credMount, self = this;
        if (!host) return;
        host.innerHTML = '';
        // A failed load must show, not leave an empty page (macOS Safari run,
        // 2026-12-04: Credentials opened blank with nothing to say why).
        import('/static/js/factor-management.js').then(function (m) {
          return m.open({ mount: host, onBack: function () { self.profBack(); }, onClose: function () { self.closeProfile(); },
            onSubscreen: function (o) { self.profSub = o ? { title: o.title, back: o.onBack } : null; } });
        }).catch(function (e) {
          host.innerHTML = '';
          var d = root.document.createElement('div'); d.className = 'orgset-error px-4 pt-4';
          d.textContent = 'Credentials could not open: ' + ((e && e.message) || String(e));
          host.appendChild(d);
          if (root.console) root.console.error('credentials panel', e);
        });
      },
      // The icon of one's own workspace: a tap chooses and saves (personal_emblem.py).
      profEmblem: { icon: '', color: '', photo: '' }, profEmblems: null, profEmblemError: '', _emblemTap: 0, _emblemSaves: Promise.resolve(),
      profLoadEmblem: function () {
        var self = this;
        self.profEmblemError = '';
        return Promise.all([self.profEmblems ? { ok: true, body: self.profEmblems } : json('/static/emblems/emblems.json'), json('/api/personal/emblem', { cache: 'no-store' })]).then(function (r) {
          if (!r[0].ok || !r[1].ok) throw new Error();
          self.profEmblems = r[0].body; self.profEmblem = r[1].body;
        }).catch(function () { self.profEmblemError = 'The icons couldn’t be loaded. Go back and try again.'; });
      },
      get profEmblemColors() { var c = (this.profEmblems || {}).colors || {}; return Object.keys(c).map(function (id) { return { id: id, ground: c[id].ground, ink: c[id].ink }; }); },
      profEmblemNow: function () {
        var id = this.profEmblem.icon, color = this.profEmblem.color, found = null;
        ((this.profEmblems || {}).groups || []).forEach(function (g) { g.icons.forEach(function (i) { if (i.id === id) found = i; }); });
        return { path: found ? found.path : '', color: this.profEmblemColors.filter(function (c) { return c.id === color; })[0] || { ground: '', ink: '#e9e4da' } };
      },
      profChooseEmblem: function (change) {
        var self = this, tap = ++self._emblemTap, mine = Object.assign({}, self.profEmblem, change);
        self.profEmblem = mine;
        self.profEmblemError = '';
        // One after the other, so that the last tap is also the last one saved.
        self._emblemSaves = self._emblemSaves.then(function () {
          if (self._emblemTap !== tap) return null;
          return json('/api/personal/emblem', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ icon: mine.icon, color: mine.color }) }).then(function (r) {
            if (!r.ok) throw new Error();
            root.dispatchEvent(new CustomEvent('orgs:changed'));
            return self.loadOrgs();
          });
        }).catch(function () { self.profEmblemError = 'Your choice couldn’t be saved. Try again.'; });
        return self._emblemSaves;
      },
      // How the person's own Auto looks and sounds (your-auto.js), behind the
      // same switch as in the set-up. Its files are loaded when it is opened.
      profAutoOn: false, profAutoError: '', _auto: null, _autoTurn: 0,
      profLoadAutoSwitch: function () {
        var self = this, flags = (root.Autonomy || {}).flags;
        if (flags && flags.get) Promise.resolve(flags.get('onboarding.auto')).then(function (on) { self.profAutoOn = on === true; }).catch(function () {});
      },
      profAutoFiles: function () {
        if (root.AutonomyYourAuto && root.AutoMoves) return Promise.resolve();
        var d = root.document, own = d.querySelector('script[src*="/js/profile-sheet.js"]'), at = own ? own.src.indexOf('?') : -1, v = at > 0 ? own.src.slice(at) : '';
        var css = d.createElement('link'); css.rel = 'stylesheet'; css.href = '/static/css/your-auto.css' + v; d.head.appendChild(css);
        return ['lib/auto-moves.js', 'your-auto.js'].reduce(function (before, file) {
          return before.then(function () { return new Promise(function (ok, no) {
            var s = d.createElement('script'); s.src = '/static/js/' + file + v; s.onload = ok;
            s.onerror = function () { no(new Error('Auto could not be loaded. Reload the page and try again.')); }; d.head.appendChild(s);
          }); });
        }, Promise.resolve());
      },
      profMountAuto: function () {
        var self = this, host = this.$refs.autoMount, mine = ++this._autoTurn;
        if (!host) return;
        host.innerHTML = ''; self.profAutoError = '';
        self.profAutoFiles().then(function () { return root.AutonomyYourAuto.load(); }).then(function (state) {
          if (self._autoTurn !== mine) return;                      // it was left meanwhile
          self._auto = root.AutonomyYourAuto.mount(host, state, function () {
            self.profAutoError = '';
            root.AutonomyYourAuto.save(state).catch(function () { self.profAutoError = 'Your choice couldn’t be saved. Try again.'; });
          });
        }).catch(function (e) { if (self._autoTurn === mine) self.profAutoError = (e && e.message) || String(e); });
      },
      profHushAuto: function () { this._autoTurn += 1; if (this._auto) this._auto.stop(); this._auto = null; },
      get profTitle() {
        if (this.profSub) return this.profSub.title;
        var p = this.profPage;
        if (!p) return 'Profile';
        if (p.kind === 'credentials') return 'Credentials';
        if (p.kind === 'auto') return 'Auto';
        if (p.kind === 'emblem') return 'Icon';
        if (p.kind === 'profile') return 'Profile';
        if (p.kind === 'add') return 'Add an organization';
        var s = this.profScreens(this.profOrgSel).filter(function (x) { return x.id === p.screen; })[0];
        return s ? s.label : '';
      },
      get profSubtitle() { var p = this.profPage; return p && (p.kind === 'org' || p.kind === 'profile' || p.kind === 'emblem') ? this.profOrgSel.name : ''; },
      profCreateOrg: function () { this.closeProfile(); if (root.AutonomyCreateOrg) root.AutonomyCreateOrg.open({ entry: 'standalone' }); },
      profJoin: function () { this.closeNow(); root.location.assign('/network/join'); },

      // ---- security / this dashboard ----
      get profCredsDetail() {
        var keys = (this.status && this.status.passkeys) || [];
        var n = keys.length;
        return 'Password · ' + (n ? n + ' passkey' + (n === 1 ? '' : 's') : 'no passkey');
      },
      profLock: function () {
        var self = this;
        self.profBusy = 'lock';
        var signer = root.AutonomyNetworkSession;
        Promise.resolve(signer && typeof signer.signOut === 'function' ? signer.signOut() : null)
          .then(function () { return json('/api/identity/lock', { method: 'POST' }); })
          .then(function (r) {
            if (!r.ok) throw new Error(r.body.error || 'Could not lock this dashboard session');
            var here = (root.location.pathname || '/') + (root.location.search || '');
            root.location.assign('/unlock?next=' + encodeURIComponent(here) + (root.location.hash || ''));
          })
          .catch(function (e) { self.profBusy = null; self.profError = (e && e.message) || String(e); });
      },
      get profUpdateLabel() {
        if (this.profBusy === 'update') return 'Updating…';
        if (this.profBusy === 'check') return 'Checking for updates…';
        if (this.profUpdate.role === 'doing') return 'Updating…';
        return this.profUpdate.role === 'update' ? 'Software update available' : 'Check for updates';
      },
      get profWentWrong() {
        var s = this.profUpdate.status;
        return !this.profResult && s && s.went_wrong ? "The last update didn't work. " + s.went_wrong : '';
      },
      get profUpdateDetail() {
        var u = this.profUpdate;
        if (this.profBusy === 'update') return 'Pulling the latest code';
        if (this.profBusy === 'check') return 'Asking GitHub';
        if (u.role === 'doing') return u.status.doing;
        if (u.role === 'update') return u.status && u.status.release ? 'Version ' + u.status.release
          : u.behind + ' commit' + (u.behind === 1 ? '' : 's') + ' behind';
        if (u.checkError) return 'Could not reach GitHub — tap to try again';
        if (u.status && u.status.refusal) return u.status.refusal;   // never "up to date" while it isn't
        if (!u.checked) return 'Not checked yet';
        var d = new Date(u.checked);
        var when = isNaN(d.getTime()) ? u.checked : d.toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
        return (u.fetched ? 'Up to date as of ' : 'Last checked ') + when;
      },
      // Copied where the browser allows it (https or localhost); else the
      // lines are selected, for the browser's own Copy.
      profCopyWayBack: function () {
        var self = this, box = this.$refs.profWayBack;
        var mark = function () {
          var range = document.createRange(), sel = root.getSelection();
          range.selectNodeContents(box); sel.removeAllRanges(); sel.addRange(range);
          self.profCopied = 'Selected: now choose Copy';
        };
        if (!root.navigator || !root.navigator.clipboard) { mark(); return; }
        root.navigator.clipboard.writeText(box.textContent).then(function () { self.profCopied = 'Copied'; }, mark);
      },
      profRunUpdate: function () {
        var self = this;
        if (this.profBusy || this.profUpdate.role === 'doing') return;
        if (this.profUpdate.role === 'update') {
          this.profBusy = 'update'; this.profResult = '';
          json('/api/software/update', { method: 'POST' }).then(function (r) {
            var b = r.body || {};
            if (!r.ok) throw new Error(b.error || ('Update failed (HTTP ' + r.status + ')'));
            // Said at once: the dashboard may be away before it is asked again.
            if (b.started) self.profUpdate = Object.assign({}, self.profUpdate, { role: 'doing',
              status: Object.assign({}, self.profUpdate.status, { doing: 'Looking for the new version…', went_wrong: null }) });
            self.profResult = b.started ? '' : b.updated ? 'Updated ' + b.count + ' commit' + (b.count === 1 ? '' : 's') + '. Reloading…'
              : (b.reason || 'Already up to date.');
          }).catch(function (e) { self.profResult = (e && e.message) || String(e); })
            .finally(function () { self.profBusy = null; self.loadUpdate(); });
          return;
        }
        this.profBusy = 'check';
        json('/api/software/update-status').then(function (r) {
          var b = r.body || {};
          if (!r.ok || (b.error && !b.fetched)) { self.profUpdate = Object.assign({}, self.profUpdate, { checkError: true }); return; }
          self.profUpdate = { status: b, behind: b.behind || 0, checked: b.checked_at || '', role: b.can_update ? 'update' : 'check', fetched: !!b.fetched };
        }).finally(function () { self.profBusy = null; });
      },
    };
    // The editor's getters (trimmedName, hasPhoto, …) must stay getters.
    var merged = {};
    Object.defineProperties(merged, Object.getOwnPropertyDescriptors(editor));
    Object.defineProperties(merged, Object.getOwnPropertyDescriptors(sheet));
    return merged;
  };

  root.AutonomyProfileSheetModel = { flagsFrom: flagsFrom, orgFromEntry: orgFromEntry, STEP_TILE: STEP_TILE };
})(typeof window !== 'undefined' ? window : this);
