// The set-up as a walk of three steps: how one connects to the dashboard, the
// organization, and Auto. This is only which screen stands there and what is
// ticked; what a screen does is welcome.js's, welcome-home.js's and
// welcome-ways.js's. The list of the three steps comes back after each one,
// with what is done ticked and what was decided beside it.
//
// welcomeApp() takes this in with Object.assign.
(function () {
  'use strict';

  var FIRSTS = [
    { id: 'app', title: 'app', examples: ['Plan a trip', 'Track finances', 'Order groceries', 'Share a calendar link'] },
    { id: 'note', title: 'note', examples: ['Directions', 'Tickets'] },
    { id: 'site', title: 'site', examples: ['A birthday page', 'A home renovation page'] },
    { id: 'design', title: 'design', examples: ['Slides'] },
  ];
  var AGENTS = { claude: 'Claude', codex: 'ChatGPT', grok: 'Grok' };

  // Which pages were seen, in this browser: whoever comes back stands where they stood.
  function store(k, v) {
    try { if (v === undefined) return localStorage.getItem(k); if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); } catch (e) { /* no memory in this browser */ }
    return null;
  }

  window.AutonomyWelcomeWalk = {
    walkMet: false,            // "Nice to meet you" was left towards the choice
    walkPicture: false,        // the picture's own screen is open
    walkOrg: false,            // the list was seen before the organization
    walkUpdates: false,        // ... and before the updates
    walkAgents: false,         // the updates were left towards the agents
    walkLooked: false,         // Auto's look was chosen
    walkAuto: false,           // Launch Auto was pressed: Auto's own page
    walkFirst: null,           // which "Your first ..." is open
    walkWish: '',
    walkKind: '',              // the kind it was asked under: part of what they asked for
    walkVault: false,          // the vault was read, its question stands
    walkLook: null,            // {figure, voice}
    walkLater: '',             // what was tapped and isn't there yet

    walkFirsts: FIRSTS,

    _walkKey(what) { return 'autonomy.welcome.walk.' + what + ':' + location.host; },
    walkBegin() {
      this.walkOrg = store(this._walkKey('org')) === '1';
      this.walkUpdates = store(this._walkKey('updates')) === '1';
      this.walkAgents = store(this._walkKey('agents')) === '1';
      this.homeTakeUpOwn();
    },
    walkMark(what) {
      store(this._walkKey(what), '1');
      this[{ org: 'walkOrg', updates: 'walkUpdates', agents: 'walkAgents' }[what]] = true;
    },
    // The screen that stands there. Every step of welcome.js has one or more.
    walkScreen() {
      var step = this.step;
      if (this.assistantReturn || this.assistantStart || this.renewing) return 'sheet';
      if (step === 1) return this.newOrder ? 'you' : 'old-1';
      if (step === 'reach-wait') return 'reach-wait';
      if (step === 2) {
        if (this.newOrder && !this.hasIdentity && !this.walkMet && !this.reachChosen()) return this.walkPicture ? 'picture' : 'meet';
        return this.reachChosen() ? 'coming' : 'reach';
      }
      if (step === 3) return 'old-3';
      if (step === 'ways') return 'ways';
      if (step === 'vault') return this.walkVault && this.vaultAsks() ? 'lock' : 'vault';
      if (step === 5 && this.signin) return 'agents';       // one that runs, also after a reload
      if (this.walkAuto) return this.walkFirst ? 'first' : 'auto';
      if (step === 4) return this.walkOrg || this.invited ? 'org' : 'meet';
      if (!this.walkUpdates) return 'meet';
      if (!this.walkAgents) return 'updates';
      if (!this.assistantReady) return 'agents';
      return this.walkLooked ? 'meet' : 'look';
    },
    walkDone() {
      var org = this.step === 5;
      return [!!this.hasIdentity && this.step !== 2 && this.step !== 'ways' && this.step !== 'vault', org, org && !!this.assistantReady && this.walkLooked];
    },
    walkCount() {
      var s = this.walkScreen();
      if (['you', 'meet', 'picture', 'auto', 'first'].indexOf(s) >= 0) return '';
      return 'Step ' + (s === 'org' ? 2 : ['updates', 'agents', 'look'].indexOf(s) >= 0 ? 3 : 1) + ' of 3';
    },
    walkRows() {
      var done = this.walkDone(), end = done[2];
      var where = this.reachSummary().replace(/^https?:\/\//, '').replace(/\/$/, '') || location.host;
      var ways = ['Recovery code', 'password'].concat(this.passkeysForHost ? ['passkey'] : []).join(', ');
      var rows = [
        { label: 'Choose how you connect to your dashboard', lines: done[0] ? [where].concat(end ? [ways] : []) : [] },
        { label: 'Create or join your first organization', lines: done[1] ? [this.hasOrg ? this.orgName : 'Just me for now'] : [] },
        { label: 'Launch Auto, your first agent.', lines: end
          ? [this.assistantLabel(this.assistantReady), this.walkLookName(), 'Updates: ' + (this.updatePref.auto_install ? 'install' : this.updatePref.auto_check ? 'notify me' : 'off')].filter(Boolean)
          : ['Auto will show you around and help you get started.'] },
      ];
      return rows.map(function (r, i) { return { no: i + 1, done: done[i], label: r.label, lines: r.lines }; });
    },
    // The address without its scheme, in pieces that break only after a dot.
    // The address that was made, in the same halves and colours as where it was
    // chosen. One that isn't the network's, or a domain of the person's own with
    // more pieces, is read from its beginning: computer, account, subdomain, domain.
    walkAddress() {
      var host = this.reachSummary().replace(/^https?:\/\//, '').replace(/\/$/, ''), l = host.split('.');
      if (l.length < 5 || (this.reach || {}).mode !== 'autonomy') return [[{ id: 'machine', text: host }]];
      return [[{ id: 'machine', text: l[0], dot: true }, { id: 'name', text: l[1], dot: true }], [{ id: 'word', text: l[2], dot: true }, { id: 'base', text: l.slice(3).join('.') }]];
    },
    walkTitle() {
      var n = this.walkDone().filter(Boolean).length;
      return [['Nice to meet you,', this.walkFirstName()], ['Step 2', 'of 3'], ['Step 3', 'of 3'], ['Launch', 'Auto']][n];
    },
    walkFirstName() { return (this.heldName || this.userName || '').trim().split(/\s+/)[0] || ''; },
    walkOn() {
      var n = this.walkDone().filter(Boolean).length;
      if (n === 0) this.walkMet = true;
      else if (n === 1) this.walkMark('org');
      else if (n === 2) this.walkMark('updates');
      else this.walkAuto = true;
      this.startError = '';
      this.walkTop();
    },
    // One step back inside a step; nothing that is made is undone by it. In the
    // page always asked with !!: Alpine calls whatever function an expression gives.
    walkBack() {
      var s = this.walkScreen(), self = this;
      return { meet: !this.hasIdentity && function () { self.backToName(); }, picture: function () { self.walkPicture = false; },
        reach: this.homeScreen() !== 'way' ? function () { self.homeStepBack(); } : !this.hasIdentity && function () { self.walkMet = false; },
        lock: function () { self.walkVault = false; }, updates: function () { store(self._walkKey('updates'), null); self.walkUpdates = false; },
        agents: !this.signin && function () { store(self._walkKey('agents'), null); self.walkAgents = false; }, look: function () { self.assistantReady = ''; self.walkOpenAgents(); },
        first: function () { self.walkFirst = null; } }[s] || null;
    },
    walkGoBack() { var go = this.walkBack(); if (go) { go(); this.walkTop(); } },
    walkTop() { try { window.scrollTo(0, 0); document.getElementById('content').scrollTop = 0; } catch (e) { /* no page around it */ } },

    // The picture as it will be, on the button that opens its own screen.
    walkFace(at) {
      var P = window.AutonomyInitialsPicture;
      if (!P || !at) return;
      if (!this.picture) this.picture = P.defaults(this.heldName || this.userName || '');
      if (!this.picture.name) this.picture.name = this.heldName || this.userName || '';
      var aside = document.createElement('div');
      aside.style.cssText = 'position:absolute;left:-9999px';
      document.body.appendChild(aside);
      P.mount(aside, Object.assign({}, this.picture));
      var me = aside.querySelector('.ip-me');
      at.textContent = '';
      if (me) at.appendChild(me.cloneNode(true));
      aside.remove();
    },

    // ── the agents ──
    assistantLabel(h) { return AGENTS[h] || h || ''; },
    walkOpenAgents() { this.walkMark('agents'); this.walkTop(); return this.goToWorkspace(); },
    walkFound(h) { return this.assistantFound().some(function (x) { return x.harness === h && x.usable; }); },
    // One tap: a sign-in found on this computer is used, otherwise it begins.
    async walkAgent(h) {
      if (this.assistantBusy) return;
      this.assistantPick = h;
      this.walkLater = '';
      if (this.walkFound(h)) return this.useAssistant();
      this.assistantMode = 'setup';
      return this.startSignin();
    },

    // ── Auto's look ──
    walkFigures() { return window.AutonomyYourAuto ? window.AutonomyYourAuto.figures() : []; },
    walkDrawn: 0,
    walkDrawing(id) { return this.walkDrawn >= 0 && window.AutoMoves ? window.AutoMoves.drawing(id) : ''; },
    async walkLoadLook() { await this.loadAuto(); this.walkDrawn += 1; },
    walkLooks() {
      if (!this.walkLook) this.walkLook = window.AutonomyYourAuto ? window.AutonomyYourAuto.defaults() : { figure: 'flame', voice: '' };
      return this.walkLook;
    },
    walkLookName() { var id = this.walkLooks().figure, f = this.walkFigures().filter(function (x) { return x.id === id; })[0]; return f ? f.name : ''; },
    walkChooseLook(id) { this.walkLook = { figure: id, voice: this.walkLooks().voice }; },
    async walkKeepLook() {
      this.walkLooked = true;
      this.walkTop();
      try { await window.AutonomyYourAuto.save(this.walkLook); } catch (e) { /* it can be chosen again in the profile */ }
    },

    // ── the first thing ──
    async walkAsk(text, kind) {
      var wish = String(text || '').trim();
      if (!wish || this.startBusy) return;
      this.walkWish = wish;
      this.walkKind = kind || '';
      if (!this.imagesChecked) await this.loadImages();
      await this.launchFirstSession();
    },
    // It runs: what they tapped or wrote is its first message, on their page.
    async walkSendWish() {
      if (!this.walkWish) return;
      try {
        await fetch('/api/summary/start', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ org: 'personal', text: (this.walkKind ? 'Your first ' + this.walkKind + ': ' : '') + this.walkWish }) });
      } catch (e) { /* the session asks its first question all the same */ }
    },
  };
})();
