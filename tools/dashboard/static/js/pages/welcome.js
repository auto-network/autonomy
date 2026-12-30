// The welcome rail's Alpine component (design graph://9a4219b3). Markup lives
// in templates/pages/welcome.html and is injected by the shell router; this
// file only sequences the delivered onboarding, create-org and join flows.
// When the sign-in scan finds nothing usable, say where it looked and what
// to do, without naming commands that do not run inside a Compose node.
var HARNESS_LABELS = { claude: 'Claude', codex: 'Codex', grok: 'Grok' };
function noSignInMessage(found) {
  var home = found && found.home;
  return 'No Claude, Codex or Grok sign-in was found' +
    (home ? ' in ' + home : ' on this machine') +
    '. Sign in to one of them on this computer, then press Get started again.';
}
function noSignInDetails(found) {
  var home = found && found.home;
  return ((found && found.harnesses) || []).map(function (h) {
    var why = h.detail || h.status || 'not found';
    // The scan runs in the dashboard container, where the operator's home is
    // mounted at /host-home; show the path the operator knows.
    if (home) why = why.split('/host-home').join(home);
    return (HARNESS_LABELS[h.harness] || h.harness) + ': ' + why;
  });
}

function welcomeApp() {
  return Object.assign({
    ready: false,
    hasIdentity: false,
    userName: '',
    // Secure your account (step 3) happens once, on the final address
    // (operator, 2026-12-03): the recovery code, then a passkey counted per
    // address and skippable for the password alone.
    passkeysForHost: 0,
    hasRecovery: true,         // read from the identity ceremony; unknown blocks nothing
    // Flip once a restart obeys vault_remote_unlock (its own piece, after landing B).
    vaultQuestionLive: false,
    recoveryRead: false,       // the recovery code was really read (never assumed)
    signinCopied: '',          // what Copy said: Copied, or couldn't
    // "Just me for now": step 4 resolves without an
    // organization. Recorded on the dashboard (/api/onboarding/state) so the
    // Welcome gate lets the person in once Get started finishes.
    orgSkipped: false,
    orgSkipNote: '',
    // Your vault (operator, 2026-12-04): after Reach your dashboard, only
    // when the address is on the Autonomy Network; one question, how the
    // dashboard reconnects after a restart. Nothing is preselected.
    vaultRemote: '',           // the recorded answer: 'allowed' | 'local_only'
    vaultChoice: '',
    vaultNote: '',
    passkeySkipped: false,
    handoffSeconds: 0,         // the redirect dialog's countdown
    handoffTimer: null,
    stayHere: false,           // the person chose to stay on this address for now
    stayOrigin: '',            // ...for this address, kept across a reload
    returnToFront: false,      // ?return=summary: back to the front page once the open step is done
    returnFrom: null,          // the step that was open when the page came
    hasOrg: false,
    orgName: '',
    // Arrived-via-invitation: the same shell, org-attached. The context
    // rides the URL exactly as /network/join reads it (auto-yw5gz) — this
    // shell only detects it and hands it on, one source of truth.
    invited: false,
    inviteBroken: false,
    secondOpen: false,
    reachSeenAt: 0,
    // The picture chosen at 'You' couldn't be stored (initials-picture.js).
    pictureNotKept: false,
    pictureNotKeptLine: '',
    inviteName: '',
    inviteInitial: '?',
    fleetEnrollment: null,
    fleetSync: false,
    // The set-up in the new order (onboarding.new_order, read by the server).
    newOrder: false,
    yourAuto: false,       // onboarding.auto: Auto speaks on the name page and is chosen there
    auto: null,            // {figure, voice}, once there is something to keep
    // New order: the name given at step 1 before any key exists, the picture
    // chosen beside it, and whether the account is still unfinished (its key
    // held until the password is saved at the final address).
    heldName: '',
    nameDraft: '',
    picture: null,
    heldUnfinished: false,
    // How often the address's status couldn't be read while nothing of it
    // is known yet (0 once read).
    reachUnread: 0,
    reachAsked: false,
    localStoreSlugs: [],
    fleetSyncStatus: 'synchronizing',
    fleetSyncTimer: null,
    fleetResumeTimer: null,
    fleetResumeBusy: false,
    // Step 2 — how the operator reaches this dashboard (auto-1zjk8). The
    // recorded row (GET /api/network/remote-access/status) decides whether
    // the step is done; every transition below is an API result.
    reach: null,               // the status payload once recorded
    // No choice is preselected: the option that publishes through
    // auto.network registers this dashboard there, which the person chooses
    // knowingly (graph://dcdba7fe-3f8; Mac run 2026-12-03, D4).
    reachChoice: '',
    // The address, <this computer>.<their name>.<ending>. It stands there as
    // soon as the network is chosen; the network is asked only after their yes.
    names: null,               // {state, domains, mine}, what the dashboard says of names
    reachName: '',
    reachNameTyped: false,     // changed by hand: no longer proposed from the person's name
    reachMachineTyped: false,
    reachFreeName: '',         // a free one of the same kind, while the one that stands there is taken
    reachNameCheck: null,      // {name, state, reason} for reachName
    reachNameTimer: null,
    reachUnder: '',            // the ending they chose, '' is the first one
    reachRegistered: false,    // connected with the network, as far as this page knows
    reachNameRetryMs: [2000, 5000],   // asked again after 'unknown' before saying it
    reachAskingNames: false,   // asking the server for names right after registering
    // The address's first piece names this computer (operator, 2026-12-04):
    // home.maya-chen.serve.auto.network, prefilled from the machine's name.
    reachMachine: '',
    reachMachineCheck: null,
    reachMachineTimer: null,
    handoffBusy: false,        // asking for the one-time sign-in link
    handoffError: '',
    reachOrigin: '',           // Tailscale: the Tailnet address the operator names
    reachBusy: false,
    reachError: '',
    reachStatus: null,         // live status while the relay publish converges
    reachTimer: null,
    reachPolls: 0,             // polls so far: 2 s for two minutes, then 10 s, then stops at the gate
    reachPollingStopped: false,
    // Software updates (design c35fe726; operator decision D8): check and
    // notify, on by default; install automatically, off by default and only
    // offered while checking is on. Read from / saved to the operator's
    // preference (GET / PUT /api/software/preference).
    updatePref: { auto_check: true, auto_install: false },
    updatePrefSaving: false,
    updatePrefError: '',

    // The five steps (operator, 2026-12-03; auto-ft7nt): 1 You; 2 Reach
    // your dashboard, which ends on the final address; 3 Secure your
    // account there; 4 Create an organization; 5 Software updates, then Get started opens the assistant.
    get step() {
      if (!this.hasIdentity) return this.newOrder && this.heldName ? 2 : 1;
      if (!this.reach && this.reachAsked) return 'reach-wait';
      if (!(this.reach && this.reach.recorded)) return 2;
      if (this.reachAwayFromFinal()) return 2;
      // New order: the recovery code, the password and the passkey on one
      // page at the final address (partials/welcome-ways.html).
      // It stands until its own Continue: with the password saved nothing is
      // held any more, and the passkey is still to come. Somebody set up in
      // the old order without a recovery code gets one where it is made.
      if (this.newOrder && (this.heldUnfinished || this.waysRead || (this.hasRecovery && this.reachNeedsPasskeyHere()))) {
        if (!this.waysDone) return 'ways';
      } else if (this.needsSecure()) return 3;
      // Your vault follows Secure your account (operator, 2026-12-04).
      if (this.showVault() && !this.vaultRemote) return 'vault';
      if (!this.hasOrg && !this.orgSkipped) return 4;
      return 5;
    },
    needsSecure() {
      return !this.hasRecovery || this.reachNeedsPasskeyHere();
    },
    async justMe() {
      this.orgSkipped = true;
      this.orgSkipNote = '';
      try {
        var response = await fetch('/api/onboarding/state', {
          method: 'POST', cache: 'no-store', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ org_step: 'skipped' }),
        });
        if (!response.ok) throw new Error(String(response.status));
      } catch (e) {
        // Moving on still works on this page; only the dashboard's memory
        // of the choice is missing, so this step may show again later.
        this.orgSkipNote = 'Couldn\u2019t save';
      }
    },
    // Getting started finishes onboarding on the dashboard, so the Welcome
    // page stops opening by itself (best effort).
    async recordFinished() {
      if (!this.setupOpen) return;
      try {
        await fetch('/api/onboarding/state', {
          method: 'POST', cache: 'no-store', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ finished: true }),
        });
      } catch (e) { /* the gate also opens once an organization exists */ }
    },
    secureAccount() {
      return this.withScript('AutonomyOnboarding', 'secure', function (ob) { return ob.open({ step: 2 }); }, this.overlayStands);
    },
    // The identity overlay stands on the page (its open() can end without
    // one when something closed it meanwhile).
    overlayStands() { return !!document.getElementById('network-onboarding'); },
    // A button that needs another script of the page (the identity overlay,
    // creating an organization, registering): a tap made before that script
    // is there is kept, the button says 'Opening…' until the screen stands,
    // and if the script never comes the page says so; a tap never vanishes.
    waiting: '',
    waitError: '',
    scriptWait: 30000,
    async withScript(name, which, go, stands) {
      if (this.waiting) return;
      this.waitError = '';
      this.waiting = which;
      try {
        var t0 = Date.now();
        while (!window[name] && Date.now() - t0 < this.scriptWait) {
          await new Promise(function (r) { setTimeout(r, 200); });
        }
        if (!window[name]) {
          this.waitError = 'Page didn\u2019t load';
          return;
        }
        await go(window[name]);
        // An opening that ends without its screen is no success: once more
        // by itself, then the page says so; a tap never vanishes.
        if (stands && !stands()) {
          await go(window[name]);
          if (!stands()) this.waitError = 'Page didn\u2019t load';
        }
      } finally {
        this.waiting = '';
      }
    },
    reachChosen() {
      return !!(this.reach && this.reach.recorded);
    },
    // The chosen address is elsewhere and this page is not on it yet.
    reachAwayFromFinal() {
      var st = this.reachStatus || this.reach || {};
      if (this.staying() || !st.origin || (st.mode !== 'autonomy' && st.mode !== 'tailscale')) return false;
      try { return new URL(st.origin).origin !== location.origin; } catch (e) { return false; }
    },
    reachNeedsPasskeyHere() {
      // Whether this browser can make one is the identity ceremony's answer.
      var ob = window.AutonomyOnboarding;
      return !this.passkeysForHost && !this.passkeySkipped &&
        !!(ob && ob.canCreatePasskey && ob.canCreatePasskey());
    },
    _skipKey() { return 'autonomy.welcome.passkeySkipped:' + location.host; },
    skipPasskey() {
      try { localStorage.setItem(this._skipKey(), '1'); } catch (e) {}
      this.passkeySkipped = true;
    },
    // The browser goes to the final address only when the person says so
    // (Go now, or the announced countdown ends), never on its own (M7).
    // The Autonomy path asks this dashboard for a one-time sign-in link at
    // that moment, so the person arrives signed in on Secure your account;
    // the Tailscale path opens the Welcome page on the Tailnet address.
    reachLiveElsewhere() {
      var st = this.reachStatus || this.reach || {};
      if (!st.origin || (st.mode !== 'autonomy' && st.mode !== 'tailscale')) return false;
      try {
        if (new URL(st.origin).origin === location.origin) return false;
      } catch (e) { return false; }
      return st.mode === 'tailscale' || this.reachLive();
    },
    startHandoffCountdown() {
      var self = this;
      // Never behind a page that stands before the steps (coming back): the
      // countdown is seen only at its step, and whoever is typing a recovery
      // code would be carried off. It begins when that page has gone.
      // The walk's page says the address is ready and waits for the tap.
      if (this.walkScreen || this.comeBack || this.handoffTimer || !this.handoffReady()) return;
      this.handoffSeconds = 5;
      this.handoffTimer = setInterval(function () {

        self.handoffSeconds -= 1;
        if (self.handoffSeconds <= 0) self.goToFinal();
      }, 1000);
    },
    stopHandoffCountdown() {
      if (this.handoffTimer) clearInterval(this.handoffTimer);
      this.handoffTimer = null;
      this.handoffSeconds = 0;
    },
    async goToFinal() {
      this.stopHandoffCountdown();
      if (this.handoffBusy) return;
      var st = this.reachStatus || this.reach || {};
      this.handoffError = '';
      // New order, unfinished: the key's hold goes along to the final
      // address (both ways, the network's and a Tailnet's).
      var keyPart = window.AutonomyOnboarding;
      if (this.newOrder && this.heldUnfinished && keyPart && keyPart.handOverLink) {
        this.handoffBusy = true;
        try {
          location.assign(await keyPart.handOverLink());
        } catch (e) {
          this.handoffError = this.saidPlainly(e);
        } finally {
          this.handoffBusy = false;   // back with the browser's Back, "Open it" works again
        }
        return;
      }
      if (st.mode === 'tailscale') {
        location.assign(st.origin.replace(/\/$/, '') + '/welcome');
        return;
      }
      this.handoffBusy = true;
      try {
        var response = await fetch('/api/network/remote-access/handoff', {
          method: 'POST', cache: 'no-store', credentials: 'same-origin',
        });
        var body = await response.json().catch(function () { return {}; });
        if (response.ok && body.ok && body.url) {
          location.assign(body.url);
          return;
        }
        if (response.status === 401) {
          // This computer's sign-in ran out: sign in again, then come back.
          location.assign('/unlock?next=' + encodeURIComponent('/welcome'));
          return;
        }
        this.handoffError = this.saidPlainly(this.reachRefusal(body, response));
      } catch (e) {
        this.handoffError = this.saidPlainly(e);
      } finally {
        this.handoffBusy = false;
      }
    },
    // Continue: set-up continues on this address and the new one comes by
    // itself. Offered from the start of setting up, not only once it is live,
    // so nobody waits on a certificate (the weekly limit can mean hours), and
    // kept across a reload or the next day.
    // Continue: the dashboard keeps the address waited for (no browser
    // storage), so a reload stays here, and the front page says when it is
    // ready, only to whoever tapped it, until it is opened or put away.
    stayOnThisAddress() {
      this.stopHandoffCountdown();
      this.handoffError = '';
      this.stayHere = true;
      var st = this.reachStatus || this.reach || {};
      if (st.origin) {
        this.stayOrigin = st.origin;
        fetch('/api/onboarding/state', {
          method: 'POST', cache: 'no-store', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ address_waiting: st.origin }),
        }).catch(function () { /* this page stays here all the same */ });
      }
    },
    // Staying holds for the address it was chosen for, not for a later one.
    staying() {
      var st = this.reachStatus || this.reach || {};
      return this.stayHere || (!!this.stayOrigin && this.stayOrigin === st.origin);
    },
    reachCanGoOnHere() {
      return this.reachAwayFromFinal() && !this.reachLive() && !this.reachShut() && (this.reachWeeklyLimit() || this.reachSlow());
    },
    // Nothing works on the address while the vault is locked. In a set-up
    // that isn't finished the browser opens it by itself; until then the
    // address isn't slow, and nobody is asked to finish elsewhere. For a
    // minute from when the page saw it locked: one that stays shut must
    // leave nobody without a way on.
    reachShut() {
      var st = this.reachStatus || this.reach || {};
      if (!this.heldUnfinished || st.working_since !== null) { this.reachShutAt = 0; return false; }
      if (!this.reachShutAt) this.reachShutAt = Date.now();
      return Date.now() - this.reachShutAt < 60000;
    },
    // Continue shows only once the address has taken a minute, counted from
    // when the server could begin (working_since: chosen, and the vault open;
    // after a restart of the computer that is anew), so a reload keeps it; at
    // the weekly limit at once. The status is asked every 2 s while it works,
    // which redraws this.
    reachSlow() {
      var st = this.reachStatus || this.reach || {};
      var since = 'working_since' in st ? st.working_since : st.published_at;
      var at = since ? Date.parse(since) : NaN;
      // Without the server's time: from when this page first saw it working,
      // so nobody is left without the way on.
      if (isNaN(at)) at = this.reachShutAt || this.reachSeenAt || (this.reachSeenAt = Date.now());
      return Date.now() - at >= 60000;
    },
    // The certificate waits for the limit all new addresses share (the
    // manager's own flag, never the authority's text).
    reachWeeklyLimit() {
      var st = this.reachStatus || this.reach || {};
      return st.mode === 'autonomy' && st.certificate !== 'ok' && st.certificate_waiting_for === 'weekly_limit';
    },
    // Later steps, while the address is still coming: days only where it is
    // known that many are waiting, and never how many.
    reachWaitLine() {
      return this.reachWeeklyLimit() ? 'This can take a few days' : '';
    },
    // The address is there and one stayed here. With the set-up finished here
    // the link lets one in but doesn't sign in: the password is typed there
    // once, so the browser can save it where it is used.
    async openReadyAddress() {
      var ob = window.AutonomyOnboarding;
      if (!ob || !ob.openAddress || !ob.heldState) return this.goToFinal();
      if (this.handoffBusy) return;
      this.handoffError = '';
      this.handoffBusy = true;
      try {
        if ((await ob.heldState()).state === 'finished') {
          location.assign(await ob.openAddress());
          return;
        }
      } catch (e) {
        this.handoffError = this.saidPlainly(e);
        return;
      } finally { this.handoffBusy = false; }
      return this.goToFinal();
    },
    handoffReady() {
      return !this.staying() && this.reachLiveElsewhere();
    },

    async init() {
      if (window.AutonomyLine) window.AutonomyLine.start();
      // When a step opens below the fold (on a phone everything finished
      // above it is tall), bring it to the top. A step that already starts
      // in view stays put: moving it hid the title and the step before it
      // (operator, on the Mac, 2026-12-23).
      var self = this;
      if (this.$watch) this.$watch('comeBack', function () { self.comeBackCountdown(); });
      if (this.$watch) this.$watch('step', function () {
        // 'One moment…' at Reach is Reach itself, not a step done.
        var now = self.step === 'reach-wait' ? 2 : self.step;
        if (self.returnToFront && self.returnFrom !== null && now !== self.returnFrom) {
          location.assign('/summary');
          return;
        }
        setTimeout(function () {
          var el = document.querySelector('[data-testid="welcome"] .ob-left');
          if (!el || !el.scrollIntoView) return;
          var top = el.getBoundingClientRect().top;
          if (top >= 0 && top <= window.innerHeight * 0.6) return;
          el.scrollIntoView({ block: 'start', behavior: 'smooth' });
        }, 60);
      });
      // Server first-render facts ride on the fragment root (see
      // templates/pages/welcome.html); read them before the first refresh.
      var data = (this.$root && this.$root.dataset) || {};
      try { this.fleetEnrollment = JSON.parse(data.fleetEnrollment || 'null'); } catch (e) {}
      this.fleetSync = data.fleetSync === 'true';
      this.newOrder = data.newOrder === 'true';
      this.yourAuto = data.yourAuto === 'true';
      if (this.yourAuto) this.loadAuto();
      try { this.localStoreSlugs = JSON.parse(data.localStoreSlugs || '[]'); } catch (e) {}
      // A finish is recorded only while set-up is open: the operator's own
      // /welcome (start=1, assistant=1) never writes one.
      this.setupOpen = data.setup !== 'done';
      // The page has said whether set-up is open: from here the bars follow
      // that (onboarding.css), not the before-load guess (base.html).
      document.documentElement.classList.remove('welcome-shell');
      var q = new URLSearchParams(location.search);
      // /welcome?assistant=1 opens Choose your assistant again: after setup,
      // when no assistant is signed in yet or a sign-in has run out (the
      // sentence a session shows then links here). Not an invitation.
      // /welcome?start=1 is the front page's "Start a session": the same
      // sheet, and once an assistant is chosen or signed in, the session
      // starts and is watched as step 6 does.
      var wantsStart = q.get('start') === '1';
      var wantsAssistant = q.get('assistant') === '1' || wantsStart;
      // /welcome?return=summary: opened from the front page's set-up card;
      // once the open step is done, back to the front page. Only that one
      // word is taken, never an address.
      this.returnToFront = q.get('return') === 'summary';
      var IP = window.AutonomyInitialsPicture;
      if (IP) {
        this.pictureNotKeptLine = IP.NOT_KEPT_LINE;
        this.pictureNotKept = IP.notKept();
        window.addEventListener('autonomy:picture-not-kept', () => { this.pictureNotKept = true; });
      }
      // An invitation is only what carries an invitation's parts (as
      // /network/join reads them); anything else after the ? or the # (a
      // setup code, an anchor, a mail program's addition) is none. A link
      // with some of them but not all is said to be incomplete.
      var link = this.invitationLink(location.search, location.hash);
      this.invited = !wantsAssistant && link === 'complete';
      this.inviteBroken = !wantsAssistant && link === 'incomplete';
      // The link's org is the organization's id, never its name: the page
      // says 'an organization' until the name is known (the join page asks).
      this.inviteName = '';
      this.inviteInitial = '?';
      // What this browser remembers, before anything is asked: a page that opens
      // for a moment without it ("Three ways back in" after a "Not now") stays.
      try { this.passkeySkipped = localStorage.getItem(this._skipKey()) === '1'; } catch (e) {}
      try { this.splashSeen = localStorage.getItem(this._splashKey()) === '1'; } catch (e) {}
      try { if (localStorage.getItem(this._vaultSeenKey()) === '1' && !this.vaultRemote) this.vaultRemote = 'seen'; } catch (e) {}
      this.takeUpBegun();
      if (this.walkBegin) this.walkBegin();
      if (this.comeBackHolds) this.comeBackHolds();
      // New order: the hold a link brought is taken out of the address line
      // before anything asks how the set-up stands.
      var keyPart = window.AutonomyOnboarding;
      if (this.newOrder && keyPart && keyPart.takeHold) {
        try { await keyPart.takeHold(); } catch (e) { /* the come-back page says what is there */ }
      }
      await this.refresh();
      if (this.hasIdentity) this.forgetBegun();
      else if (this.newOrder && this.heldName) this.refreshReach();       // what the choice proposes, as after Continue
      if (this.$watch) this.$watch('reachChoice', (way) => { this.keepBegun(); if (way === 'autonomy' && !this.names) this.loadNames(); });
      if (this.lookWhetherBack) await this.lookWhetherBack();
      this.returnFrom = this.step === 'reach-wait' ? 2 : this.step;
      this.loadUpdatePref();
      if (this.heldName || this.userName) this.loadNames();
      if (this.fleetEnrollment) {
        await this.resumeFleetEnrollment();
        this.fleetResumeTimer = setInterval(
          () => this.resumeFleetEnrollment(), 3000);
      } else if (this.fleetSync) {
        await this.refreshFleetSync();
        this.fleetSyncTimer = setInterval(() => this.refreshFleetSync(), 1000);
      }
      // Completing a step elsewhere (the ceremony overlay, the create-org
      // screen) fires these — the rail re-reads and advances live.
      window.addEventListener('autonomy:identity-changed', () => this.refresh());
      window.addEventListener('autonomy:passkey-skipped', () => this.skipPasskey());
      var starting = null;
      try { starting = JSON.parse(localStorage.getItem(this._firstKey()) || 'null'); } catch (e) { starting = null; }
      if (starting && starting.name && this.hasIdentity) {
        // A reload while the first session was starting: the same one again,
        // with the assistant it was started with.
        this.splashSeen = true;
        if (starting.harness) this.assistantReady = starting.harness;
        this.watchFirstSession(starting.name);
      }
      if (wantsAssistant && this.hasIdentity) {
        this.splashSeen = true;
        // Only after setup is finished does the sheet lead back to the front
        // page; during onboarding it returns to step 6 as before.
        this.assistantReturn = data.setup === 'done';
        this.assistantStart = wantsStart;
        // &renew=claude&account=<id>: one account's sign-in was refused.
        if (this.assistantReturn && !wantsStart && this.assistantNames[q.get('renew')] && q.get('account')) this.goRenew(q.get('renew'), q.get('account'));
        else this.goToWorkspace();
      } else if (this.hasIdentity) {
        this.resumeSignin().then(() => { if (this.signin) this.splashSeen = this.assistantOpen = true; });
      }
      // The identity overlay asks this page for its count, so both say the
      // same "Step N of M" on either path.
      window.AutonomyWelcomeCount = (n) => 'Step ' + this.displayNo(n) + ' of ' + this.stepTotal();
      window.AutonomyWelcomeTotal = () => this.stepTotal();
      window.AutonomyWelcomeNo = (n) => this.displayNo(n);
      window.addEventListener('autonomy:orgs-changed', () => this.refresh());
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState !== 'visible') return;
        this.refresh();
        if (this.comeBackLooksAgain) this.comeBackLooksAgain();
      });
    },

    async refresh() {
      try {
        var s = await (await fetch('/api/identity/status', { cache: 'no-store' })).json();
        this.hasIdentity = !!s.personal_identity;
        this.userName = (s.personal_identity || {}).display_name || this.heldName || '';
        this.passkeysForHost = s.passkeys_for_host || 0;
        try {
          var ob = await (await fetch('/api/onboarding/state', { cache: 'no-store' })).json();
          var state = (ob && ob.state) || {};
          if (state.org_step === 'skipped') this.orgSkipped = true;
          if (state.vault_remote_unlock) this.vaultRemote = state.vault_remote_unlock;
          if (state.address_waiting) this.stayOrigin = state.address_waiting;
        } catch (e) { /* no record yet: the step stays */ }
        var ob = window.AutonomyOnboarding;
        if (this.hasIdentity && ob && ob.hasRecoveryCode) {
          var recovery = await ob.hasRecoveryCode();   // true, false, or null when unreadable
          this.hasRecovery = recovery !== false;
          this.recoveryRead = recovery === true;
        }
        // A held key means the new order, whatever the switch says on this
        // load; unfinished while the key is held in this browser. An answer
        // that doesn't come is not "finished": the last one is kept (and the
        // come-back page stands before every step until one comes).
        if (this.hasIdentity && ob && ob.heldState) {
          try {
            var held = (await ob.heldState()).state;
            if (held === 'here' || held === 'elsewhere') this.newOrder = true;
            this.heldUnfinished = held === 'here';
          } catch (e) { /* kept as it was */ }
        }
      } catch (e) { /* fresh install: no status yet → step 1 */ }
      try {
        var o = await (await fetch('/api/orgs')).json();
        var orgs = (o.orgs || []).map(function (e) {
          var id = e.identity_resolved || {};
          return { slug: id.slug || (e.org || {}).slug || '',
                   name: id.name || (e.org || {}).slug || '' };
        }).filter((x) => {
          // Same reserved-store list used by the server's onboarding gate.
          return x.slug && !this.localStoreSlugs.includes(x.slug);
        });
        this.hasOrg = orgs.length > 0;
        this.orgName = orgs.length ? (orgs[0].name || orgs[0].slug) : '';
      } catch (e) { /* org list unreadable → stay on the org step */ }
      if (this.hasIdentity) await this.refreshReach();
      if (!this.ready && typeof document !== 'undefined' && document.fonts && document.fonts.load) await this.fontsThere();
      this.ready = true;
    },

    // ── step 2: reach this dashboard from anywhere ───────────────────
    // A question with a limit: one that hangs counts as not answered.
    fetchWithin(url, ms) {
      var abort = typeof AbortController !== 'undefined' ? new AbortController() : null;
      var later = this.later || setTimeout, forget = this.forget || clearTimeout, clock = null;
      var limit = new Promise(function (_, fail) {
        clock = later(function () { if (abort) abort.abort(); fail(new TypeError('no answer in time')); }, ms);
      });
      var asked = fetch(url, abort ? { cache: 'no-store', signal: abort.signal } : { cache: 'no-store' });
      asked.then(function () { forget(clock); }, function () { forget(clock); });
      return Promise.race([asked, limit]);
    },
    // The full answer of the address's status (it also tries the address
    // from outside, so it can take long); taken in whenever it comes. Once
    // the choice is known as recorded, an answer that says otherwise (its
    // own reading failed) never brings the choice back.
    async readFullReach() {
      try {
        var response = await this.fetchWithin('/api/network/remote-access/status', 20000);
        var body = await response.json().catch(function () { return {}; });
        if (!(response.ok && body.status)) return false;
        if (this.reach && this.reach.recorded && !body.status.recorded) {
          this.reachStatus = Object.assign({}, body.status, { recorded: true, mode: this.reach.mode, origin: this.reach.origin });
        } else {
          this.reach = body.status;
          this.reachStatus = body.status;
        }
        return true;
      } catch (e) { return false; }
    },
    async refreshReach() {
      this.reachAsked = true;   // 'One moment…' only while asked and not answered
      // What is recorded first, at once (?stored=1 asks nobody); the page goes
      // on with whatever that said. The full answer runs behind it in every
      // case and is taken in when it comes.
      if (!this.reach || !this.reach.recorded) {
        try {
          var quick = await this.fetchWithin('/api/network/remote-access/status?stored=1', 5000);
          var known = await quick.json().catch(function () { return {}; });
          if (quick.ok && known.status && known.status.recorded) {
            this.reach = Object.assign({}, this.reach || {}, known.status);
            this.reachUnread = 0;
          }
        } catch (e) { /* the full answer, or asking again */ }
      }
      // What the choice proposes comes with the full answer only; before it
      // there would be nothing but the stopgap names.
      if (this.reach && this.reach.recorded) this.reachSettle();
      this.readFullReach().then((read) => this.reachAnswered(read));
    },
    // An answer that didn't come is not "nothing chosen yet": while nothing
    // is known the step is "One moment…", asked again by itself (after 1 s,
    // then every 3 s; one clock only), and after half a minute Try again; a
    // known answer is kept.
    reachAnswered(read) {
      if (this.reachAgain) { (this.forget || clearTimeout)(this.reachAgain); this.reachAgain = null; }
      if (read) { this.reachUnread = 0; }
      else if (!this.reach) {
        this.reachUnread = (this.reachUnread || 0) + 1;
        if (this.reachUnread < 10) this.reachAgain = (this.later || setTimeout)(() => { this.reachAgain = null; this.refreshReach(); }, this.reachUnread === 1 ? 1000 : 3000);
      }
      this.reachSettle();
    },
    // What the step needs once the status is known (the choice's defaults,
    // the polling of a recorded address).
    reachSettle() {
      if (this.reach && !this.reach.recorded) {
        // Not recorded yet: the status carries what the question needs.
        if (!this.reachMachine) {
          this.reachMachine = this.reach.default_machine || 'home';
          this.checkReachMachine();
        }
        if (!this.reachOrigin && this.reach.tailnet_origin) this.reachOrigin = this.reach.tailnet_origin;
      }
      if (this.reach && this.reach.recorded && this.reach.mode === 'autonomy' && !this.reachLive()) this.startReachPolling();
    },
    // The first screen waits for its letters, a second and a half at most: in the
    // stand-in font a title takes a line more, and everything under it would
    // move up just when somebody taps.
    fontsThere() {
      return Promise.race([
        Promise.all(['400 40px "FP News"', 'italic 400 40px "FP News"', '400 17px "FP Text"', '600 17px "FP Text"'].map(function (f) { return document.fonts.load(f); })).catch(function () {}),
        new Promise(function (r) { setTimeout(r, 1500); }),
      ]);
    },
    destroy() {
      // Alpine calls this when the component leaves the page: no interval
      // may outlive the welcome rail.
      this.homeGone = true;
      if (window.AutonomyLine) window.AutonomyLine.stop();
      if (this.reachTimer) clearInterval(this.reachTimer);
      this.reachTimer = null;
      if (this.reachNameTimer) clearTimeout(this.reachNameTimer);
      if (this.reachMachineTimer) clearTimeout(this.reachMachineTimer);
      if (this.imagesTimer) clearTimeout(this.imagesTimer);
      if (this.firstTimer) clearTimeout(this.firstTimer);
      this.imagesTimer = null;
      if (this.fleetSyncTimer) clearInterval(this.fleetSyncTimer);
      if (this.fleetResumeTimer) clearInterval(this.fleetResumeTimer);
      if (this.handoffTimer) clearInterval(this.handoffTimer);
      if (this.signinTimer) clearInterval(this.signinTimer);
    },
    // ── A name of one's own on the network ─────────────────────────────
    // What the dashboard proposes for the person's name, under which endings,
    // and which name they have already. Before their yes to the network it
    // answers by itself and nothing goes out.
    async loadNames() {
      var whose = this.heldName || this.userName || '';
      try {
        var response = await fetch('/api/network/remote-access/name?for=' + encodeURIComponent(whose), { cache: 'no-store' });
        var body = response.ok ? await response.json().catch(function () { return null; }) : null;
        if (!body || !body.state || whose !== (this.heldName || this.userName || '')) return;
        this.names = { state: body.state, domains: body.domains && body.domains.length ? body.domains : null, mine: body.mine || null };
        if (body.state === 'ready') this.reachRegistered = true;
        // Both parts come with the one quick answer: the status that has the
        // computer's name as well also tries the address from outside.
        if (!this.reachMachine) this.reachMachine = body.machine || '';
        if (this.reachMachine && !this.reachMachineCheck) this.checkReachMachine();
        if (body.mine) this.reachUnder = '';              // theirs stands under the first one
        var name = body.mine || (this.reachNameTyped ? this.reachName : this.reachNameFit(body.suggested));
        // A page loaded anew comes to the address without the tap on the network.
        var begins = this.homeBegins ? this.homeBegins() : '';
        if (begins) this.reachUnder = begins;
        if (name !== this.reachName || begins || !this.reachNameCheck) { this.reachName = name; this.checkReachName(); }
      } catch (e) { /* asked again with Continue */ }
    },
    // A name made from theirs, long enough for an address: "Ada" on a computer
    // called studio -> "ada-studio".
    reachNameFit(name) {
      name = name || '';
      if (!name || name.length >= 6) return name;
      return (name + '-' + ((this.reachMachine || '').toLowerCase().replace(/[^a-z0-9]+/g, '-') || 'computer')).slice(0, 39).replace(/-+$/, '');
    },
    // Taken: the next one of the same kind that is free, offered beside it.
    async reachNextFree(name) {
      var under = this.reachEnding();
      this.reachFreeName = '';
      for (var i = 2; i < 6; i++) {
        var next = name.slice(0, 37) + i, answer = await this.askReachName(next);
        if (this.reachNameWanted() !== name || this.reachEnding() !== under) return;     // they typed on
        if (answer.state === 'free') { this.reachFreeName = next; return; }
        if (answer.state !== 'taken' && answer.reason !== 'looks_alike') return;
        await new Promise((go) => setTimeout(go, 1000));      // the network answers one question a second
      }
    },
    useFreeName() { this.reachName = this.reachFreeName; this.reachNameTyped = true; this.reachFreeName = ''; this.checkReachName(); },
    reachEndings() { return (this.names && this.names.domains) || ['serve.auto.network']; },
    reachEnding() { return this.reachEndings().indexOf(this.reachUnder) > 0 ? this.reachUnder : this.reachEndings()[0]; },
    chooseEnding(under) { this.reachUnder = under; this.checkReachName(); this.keepBegun(); },
    reachNameWanted() { return (this.reachName || '').trim().toLowerCase(); },
    // One question about the name as it stands there. No answer before the
    // network is connected says nothing against it; afterwards it is 'unknown'.
    async askReachName(name) {
      var url = '/api/network/remote-access/name?name=' + encodeURIComponent(name) + '&domain=' + encodeURIComponent(this.reachEnding());
      try {
        var response = await fetch(url, { cache: 'no-store' });
        var answer = response.ok ? await response.json().catch(function () { return null; }) : null;
        if (answer && answer.state) return answer;
      } catch (e) { /* no answer */ }
      return this.reachRegistered ? { name: name, state: 'unknown' } : { name: name, state: 'not_asked', unjudged: true };
    },
    checkReachName() {
      var self = this, name = this.reachNameWanted(), under = this.reachEnding();
      this.reachNameCheck = null;
      this.reachFreeName = '';
      if (this.reachNameTimer) clearTimeout(this.reachNameTimer);
      if (!name) return;
      // 'unknown' can come from typing fast (one question a second) or a
      // short break: ask again by itself before saying so; Continue waits.
      var waits = [250].concat(this.reachNameRetryMs);
      var ask = function (i) {
        self.reachNameTimer = setTimeout(async function () {
          var answer = await self.askReachName(name);
          if (self.reachNameWanted() !== name || self.reachEnding() !== under) return;   // superseded
          if (answer.state === 'unknown' && i + 1 < waits.length) { ask(i + 1); return; }
          self.reachNameCheck = answer;
          if (answer.state === 'taken') self.reachNextFree(name);
        }, waits[i]);
      };
      ask(0);
    },
    // Connected: whether the name that stands there can be had. Only then the
    // address is made; otherwise the page says why, with the name still in it.
    async reachNameHad() {
      this.reachAskingNames = true;
      if (this.reachNameTimer) clearTimeout(this.reachNameTimer);
      try {
        var shown = this.reachEnding();
        await this.loadNames();
        if (this.reachNameTimer) clearTimeout(this.reachNameTimer);
        if (this.names && this.names.state === 'ready' && !this.names.mine) {
          // Another ending than the one they saw is never taken in silence.
          if (this.reachEndings().indexOf(shown) < 0) {
            this.reachUnder = '';
            this.reachNameCheck = { name: this.reachNameWanted(), state: 'ending' };
            return false;
          }
          this.reachUnder = shown;
        }
        var name = this.reachNameWanted(), waits = [0].concat(this.reachNameRetryMs), answer = { name: name, state: 'unknown' };
        for (var i = 0; name && answer.state === 'unknown' && i < waits.length; i++) {
          if (waits[i]) await new Promise(function (r) { setTimeout(r, waits[i]); });
          answer = await this.askReachName(name);
        }
        // Connected, and the dashboard hasn't noticed: no judgement either.
        this.reachNameCheck = answer.state === 'not_asked' ? { name: name, state: 'unknown' } : answer;
        if (answer.state === 'taken') this.reachNextFree(name);
        return this.reachNameOk();
      } finally { this.reachAskingNames = false; }
    },
    reachNameText() {
      // A name in letters no address has proposes nothing.
      if (!this.reachNameWanted()) return this.names ? 'Use at least 6 letters, numbers or hyphens' : '';
      var c = this.reachNameCheck;
      if (!c) return 'Checking…';
      if (c.state === 'not_asked') return 'Public';
      if (c.state === 'free') return 'Available';
      if (c.state === 'yours') return 'Your name';
      if (c.state === 'taken') return 'Name taken';
      if (c.state === 'ending' && this.reachEndings().length === 1) return 'Only ' + this.reachEnding() + ' is available';
      if (c.state === 'ending') return 'Domain unavailable';
      if (c.state === 'refused') return {
        short: 'Use at least 6 characters',
        letters: 'Use letters, numbers and hyphens',
        looks_alike: 'Too similar to another name',
        reserved: 'Name reserved',
        have_one: c.mine ? 'Your name is already ' + c.mine : 'You already have a name',
      }[c.reason] || 'Name unavailable';
      return 'Couldn\u2019t reach auto.network';
    },
    reachNameTone() {
      var c = this.reachNameCheck;
      // A short first name is nobody's mistake: red only for what was typed here.
      if (c && c.state === 'refused' && !this.reachNameTyped) return '';
      return !c || c.state === 'not_asked' ? '' : c.state === 'free' || c.state === 'yours' ? 'ok' : 'bad';
    },
    reachNameOk() {
      var c = this.reachNameCheck;
      return !!(c && this.reachNameWanted() && (c.state === 'free' || c.state === 'yours'));
    },
    // The address as it will read, while nothing speaks against the name.
    reachNameAddress() {
      var c = this.reachNameCheck, name = this.reachNameWanted();
      if (!name || (c && (c.state === 'taken' || c.state === 'refused'))) return '';
      return ((this.reachMachine || '').trim().toLowerCase() || 'home') + '.' + name + '.' + this.reachEnding();
    },
    // A check that brought no judgement on the name (nobody is signed in just
    // then, or no answer) is no refusal: nothing is said, Continue stays, and
    // publishing looks at the name itself.
    reachMayPass(check, name) {
      return !!check && check.label === name && (check.ok || !!check.unjudged);
    },
    // Asked again once somebody is signed in.
    reachCheckAgain() {
      if (this.reachMachineCheck && this.reachMachineCheck.unjudged) this.checkReachMachine();
      if (!this.names) this.loadNames();
      else if (this.reachNameCheck && this.reachNameCheck.unjudged) this.checkReachName();
    },
    reachCanSubmit() {
      if (this.reachChoice === 'autonomy') {
        var machine = (this.reachMachine || '').trim().toLowerCase();
        var machineOk = !machine || this.reachMayPass(this.reachMachineCheck, machine);
        if (this.homeKind === 'own') return machineOk && this.homeOwnOk();
        var check = this.reachNameCheck;
        return machineOk && !!this.reachNameWanted() && !!check && check.state !== 'taken' && check.state !== 'refused';
      }
      if (this.reachChoice === 'tailscale') return /^https?:\/\/[^\s/]+$/.test((this.reachOrigin || '').trim());
      return this.reachChoice === 'local';
    },
    reachSubmitText() {
      if (this.reachAskingNames) return 'Checking name…';
      if (this.reachBusy) return 'Publishing…';
      if (this.reachError && this.errDo === 'again') return 'Try again';
      if (this.reachChoice === 'autonomy' && this.reachNameCheck && this.reachNameCheck.state === 'unknown') return 'Try again';
      return 'Continue';
    },
    reachMachineText() {
      var machine = (this.reachMachine || '').trim();
      if (!machine || !this.reachMachineCheck) return '';
      if (this.reachMachineCheck.ok || this.reachMachineCheck.unjudged) return '';
      return this.reachMachineCheck.reason || 'Use letters, numbers and hyphens in the computer name';
    },
    checkReachMachine() {
      var self = this;
      var machine = (this.reachMachine || '').trim().toLowerCase();
      this.reachMachineCheck = null;
      if (this.reachMachineTimer) clearTimeout(this.reachMachineTimer);
      if (!machine) return;
      this.reachMachineTimer = setTimeout(async function () {
        try {
          var response = await fetch('/api/network/remote-access/label/check?app_label=' + encodeURIComponent(machine), { cache: 'no-store' });
          var body = await response.json().catch(function () { return {}; });
          if ((self.reachMachine || '').trim().toLowerCase() !== machine) return;   // superseded
          var r = body && body.app_label;
          self.reachMachineCheck = r ? { ok: !!r.ok, label: r.label || machine,
            reason: r.ok ? '' : 'Use letters, numbers and hyphens in the computer name' }
            : { ok: false, label: machine, unjudged: true };
        } catch (e) {
          self.reachMachineCheck = { ok: false, label: machine, unjudged: true };
        }
      }, 250);
    },
    // Connected already, on this page, earlier or on another computer of theirs.
    async reachConnected() {
      if (this.reachRegistered) return true;
      try {
        var response = await fetch('/api/network/registration-choice', { cache: 'no-store' });
        var now = response.ok ? await response.json().catch(function () { return {}; }) : {};
        this.reachRegistered = !!now && now.registry === true && now.bound === true;
      } catch (e) { /* asked: registering twice is registering once */ }
      return this.reachRegistered;
    },
    async submitReach() {
      if (this.reachBusy || !this.reachCanSubmit()) return;
      this.reachBusy = true;
      this.reachError = '';
      // New order: the key is made here, at the choice, before anything is
      // registered or published; one way for all three choices.
      if (this.newOrder && !this.hasIdentity) {
        try { await this.beginHeld(); } catch (e) {
          await this.reachFailed(e);
          this.reachBusy = false;
          return;
        }
      }
      // The Autonomy Network needs this dashboard registered with
      // auto.network: the one opt-in for that is offered here, explained,
      // and declining keeps the dashboard on this machine with no error.
      if (this.reachChoice === 'autonomy' && !(await this.reachConnected())) {
        // Never past registering because its script wasn't there yet.
        var t0 = Date.now();
        while (!window.AutonomyRegistry && Date.now() - t0 < this.scriptWait) {
          await new Promise(function (r) { setTimeout(r, 200); });
        }
        if (!window.AutonomyRegistry) {
          this.reachError = 'Page didn\u2019t load'; this.errDo = 'reload';
          this.reachBusy = false;
          return;
        }
        var ask = { reason: 'reach' };
        if (this.newOrder && this.walkCount) ask.count = this.walkCount();
        var choice = await window.AutonomyRegistry.offer(ask);
        if (choice === 'back') {      // Go back: the choices as they were, nothing recorded
          this.reachCheckAgain();
          this.reachBusy = false;
          return;
        }
        if (choice !== 'chosen') {
          this.reachChoice = 'local';
          this.reachBusy = false;
          return;
        }
        this.reachRegistered = true;
      }
      // One's own domain: the records first, then the address under it.
      var own = this.reachChoice === 'autonomy' && this.homeKind === 'own';
      if (own && !(this.homeRecords && this.homeRecords.state === 'found' && this.homeRecords.domain === this.homeOwnDomain())) {
        this.homePanel = 'dns';
        this.reachBusy = false;
        return;
      }
      if (this.reachChoice === 'autonomy' && !own && !(await this.reachNameHad())) {
        this.reachBusy = false;
        return;
      }
      var body = { mode: this.reachChoice };
      if (this.reachChoice === 'autonomy' && (this.reachMachine || '').trim()) body.app_label = this.reachMachine.trim().toLowerCase();
      if (own) body.own_domain = this.homeOwnDomain();
      else if (this.reachChoice === 'autonomy') {
        body.name = this.reachNameWanted();
        body.domain = this.reachEnding();
      }
      if (this.reachChoice === 'tailscale') body.origin = this.reachOrigin.trim();
      try {
        var response = await fetch('/api/network/remote-access/publish', {
          method: 'POST', cache: 'no-store',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        var payload = await response.json().catch(function () { return {}; });
        if (response.status === 409 && /^name_/.test(String(payload.error || ''))) {
          // Nothing was changed; the name couldn't be had: say why.
          throw new Error({
            name_taken: 'Name taken\nChoose another name',
            name_refused: 'Name unavailable\nChoose another name',
            name_have_one: 'You already have a name',
            name_needed: 'Enter an account name',
          }[payload.error] || 'Couldn\u2019t reach auto.network');
        }
        if (own && /^zone_/.test(String(payload.error || ''))) {
          // The records are gone, or it's somebody else's by now: they are asked for again.
          this.homeRecords = null;
          this.homePanel = 'dns';
          this.homeCheckAgain();
          return;
        }
        if (!response.ok || payload.ok === false) {
          throw this.reachRefusal(payload, response);
        }
        this.reach = Object.assign({ recorded: true }, payload.remote_access);
        if (own) this.homeKeepOwn(false);
        this.reachStatus = null;
        if (this.reachChoice === 'autonomy') this.startReachPolling();
        if (this.reachChoice === 'tailscale') this.startHandoffCountdown();
        if (this.reachChoice === 'autonomy' && this.reachLive()) this.startHandoffCountdown();
        window.dispatchEvent(new Event('autonomy:remote-access-changed'));
      } catch (error) {
        await this.reachFailed(error);
      } finally {
        this.reachBusy = false;
      }
    },
    // Without an answer it was no error of theirs: it goes on by itself when the
    // dashboard is back, if they are still at the same choice.
    async reachFailed(e) {
      var line = window.AutonomyLine, self = this, way = this.reachChoice, step = this.step;
      if (!line || !e || e.name !== 'TypeError' || await line.ask()) { this.reachError = this.saidPlainly(e); return; }
      line.whenBack(function () { if (!self.homeGone && self.reachChoice === way && self.step === step) self.submitReach(); });
    },
    reachErrorText(code, detail, status) {
      var texts = {
        origin_invalid: 'Not a Tailscale address\nEnter an address ending in .ts.net',
        origin_not_this_node: 'Wrong computer\nEnter this computer\u2019s Tailscale address',
        through_gateway: 'Not available remotely\nOpen Autonomy on its own computer',
        dashboard_container_unavailable: 'Public address unavailable\nChoose Local machine only',
        persona_not_configured: 'Enter your name first',
        invalid_app_label: 'Computer name not allowed\nUse letters, numbers and hyphens',
        not_published: 'Address not ready yet',
      };
      if (code && code.indexOf('label_') === 0) return detail || 'Name unavailable\nChoose another name';
      return texts[code] || '';
    },
    // Why the dashboard said no. What has no sentence of its own is a fault in Autonomy.
    reachRefusal(body, response) {
      var said = this.reachErrorText(body.error, body.detail, response.status);
      return said ? new Error(said) : this.fault('Couldn\u2019t save your address', 'address', response, body);
    },
    // Live means reachable NOW: the route advertised, its gate up, and the
    // gateway serving the loaded config. Windows run 10 handed the tab to
    // the new address while the gateway was still loading, and the tab
    // stayed blank.
    reachLive() {
      var st = this.reachStatus || this.reach || {};
      return !!(st.advertised && st.gate === 'up' && st.gateway_state === 'healthy');
    },
    startReachPolling() {
      var self = this;
      if (this.reachTimer) return;
      this.reachPollingStopped = false;
      this.reachPolls = 0;
      this.reachTimer = setInterval(function () { self.pollReach(); }, 2000);
      this.pollReach();
    },
    stopReachPolling(stopped) {
      if (this.reachTimer) clearInterval(this.reachTimer);
      this.reachTimer = null;
      this.reachPollingStopped = !!stopped;
    },
    // The status is asked every 2 s for the first two minutes, then every
    // 10 s, for as long as the address is wanted. It must never stop before it
    // is live: whatever it waits for may come later, and what isn't asked
    // isn't redrawn either.
    async pollReach() {
      this.reachPolls += 1;
      if (this.reachPolls === 60) this.pollReachSlowly();
      try {
        var response = await fetch('/api/network/remote-access/status', { cache: 'no-store' });
        var body = await response.json().catch(function () { return {}; });
        if (!response.ok || !body.status) return;
        this.reachStatus = body.status;
        if (this.reachLive()) {
          // Live: the move to the new address is announced (the dialog and
          // its countdown); the browser never moves on its own (M7).
          this.stopReachPolling(false);
          this.startHandoffCountdown();
          return;
        }
        // It never stops asking while the address is wanted. Advertised with
        // its gate not up yet is a moment, after a restart of the computer
        // above all; and a certificate given up on may come later. Only less
        // often then, with "Check again" beside it.
        if (body.status.mode !== 'autonomy') this.stopReachPolling(false);
        else if (body.status.certificate === 'failed') this.pollReachSlowly();
      } catch (e) { /* keep polling; the next tick may answer */ }
    },
    pollReachSlowly() {
      if (!this.reachTimer || this.reachPollingStopped) return;
      var self = this;
      clearInterval(this.reachTimer);
      this.reachTimer = setInterval(function () { self.pollReach(); }, 10000);
      this.reachPollingStopped = true;                 // no more every 2 s: the button stands
    },
    checkReachAgain() {
      this.pollReach();
    },
    // The splash before step 1 sets the stage once per dashboard address
    // (operator, 2026-12-04); Get started goes straight to step 1.
    splashSeen: false,
    _splashKey() { return 'autonomy.welcome.splashSeen:' + location.host; },
    getStarted() {
      try { localStorage.setItem(this._splashKey(), '1'); } catch (e) {}
      if (this.newOrder) this.makeAuto(true);
      this.splashSeen = true;
      if (!this.newOrder) this.beginIdentity();   // new order: the name page, no overlay
    },
    // Your vault appears once the address is chosen, on every path (the
    // question only on the Autonomy Network), so onboarding has six steps.
    // Your vault is a step on every path, so the list and the count show it
    // from the start: six steps throughout, never five that become six.
    showVault() {
      return true;
    },
    // The question about remote unlock after a restart is asked only once a
    // restart obeys the answer (review, 2026-12-23): until then it would
    // promise a protection nobody enforces. The Autonomy Network path then
    // shows the explanation alone, as "This computer only" does, and no
    // answer is stored. The operator's text stays in the page, word for word.
    vaultAsks() {
      if (!this.vaultQuestionLive) return false;
      var st = this.reachStatus || this.reach || {};
      return st.mode === 'autonomy';
    },
    vaultOnTailnet() {
      var st = this.reachStatus || this.reach || {};
      return st.mode === 'tailscale';
    },
    _vaultSeenKey() { return 'autonomy.welcome.vaultSeen:' + location.host; },
    vaultContinue() {
      if (this.vaultAsks()) { this.saveVault(); return; }
      try { localStorage.setItem(this._vaultSeenKey(), '1'); } catch (e) {}
      this.vaultRemote = 'seen';
    },
    displayNo(n) {
      if (n === 'reach-wait') return 2;
      if (n === 'ways') return 3;
      if (n === 'vault') return 4;
      return n >= 4 && this.showVault() ? n + 1 : n;
    },
    stepTotal() {
      return this.showVault() ? 6 : 5;
    },
    // The list beside each step: every step by its name, the ones before
    // the current one ticked, in the order they come.
    railRows() {
      var order = this.newOrder && this.step !== 3 ? [1, 2, 'ways', 'vault', 4, 5] : [1, 2, 3, 'vault', 4, 5];
      var labels = { 1: 'You', 2: 'A home for your dashboard', 3: 'Secure your account', ways: 'Three ways back in',
                     vault: 'Your vault', 4: 'Create an organization', 5: 'Software updates' };
      var self = this, now = order.indexOf(this.step);
      return order.filter(function (id) { return id !== 'vault' || self.showVault(); }).map(function (id) {
        var i = order.indexOf(id);
        var state = i < now ? 'done' : i === now ? 'now' : 'next';
        if (id === 5 && self.step === 5 && self.assistantReady) state = 'done';
        return { id: String(id), label: labels[id], no: self.displayNo(id), state: state };
      });
    },
    // One count across the identity overlay and this page (auto-ft7nt).
    stepCount() {
      return 'Step ' + this.displayNo(this.step) + ' of ' + this.stepTotal();
    },
    async saveVault() {
      if (!this.vaultChoice) return;
      var choice = this.vaultChoice;
      this.vaultNote = '';
      try {
        var response = await fetch('/api/onboarding/state', {
          method: 'POST', cache: 'no-store', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ vault_remote_unlock: choice }),
        });
        if (!response.ok) throw new Error(String(response.status));
      } catch (e) {
        this.vaultNote = 'Couldn\u2019t save';
      }
      this.vaultRemote = choice;
    },
    // The address in pieces that break only after a dot, never mid-name.
    reachOriginParts() {
      var origin = this.reachSummary();
      if (!origin) return [];
      // The persona's long digest is shortened for reading (e8e5…6e55), so
      // a long name still fits a phone; the full address is the tooltip.
      origin = origin.replace(/-([0-9a-f]{12,})\./, function (m, hex) {
        return '-' + hex.slice(0, 4) + '\u2026' + hex.slice(-4) + '.';
      });
      return origin.split(/(?<=\.)/);
    },
    // Setting up is visibly working, and says roughly how long it takes
    // (operator, Mac run 3).
    reachWorking() {
      var st = this.reachStatus || this.reach || {};
      return st.mode === 'autonomy' && !this.reachLive() && st.certificate !== 'failed';
    },
    reachProgress() {
      var st = this.reachStatus || {};
      var failed = st.failed_stage || '';
      var rows = [
        { name: 'reservation', label: 'Address reserved', done: !!st.reservation_id, bad: failed === 'reservation' },
        { name: 'certificate', label: st.certificate === 'retrying' ? 'Certificate issued (retrying)' : 'Certificate issued',
          done: st.certificate === 'ok', bad: st.certificate === 'failed' },
        { name: 'route', label: 'Route live on the relay', done: !!st.advertised, bad: false },
        { name: 'gate', label: 'Passkey gate ready', done: st.gate === 'up', bad: false },
      ];
      return rows.map(function (row) {
        return { name: row.name, label: row.label, tone: row.bad ? 'bad' : (row.done ? 'ok' : ''),
                 mark: row.bad ? '✗' : (row.done ? '✓' : '…') };
      });
    },
    // Said while the publish converges, so the hand-off is announced before
    // it happens: once the route is live with its gate up, this page
    // continues at the new address, where the gate passkey is enrolled
    // (Windows run 10: the local tab left with no word).
    // Said while the address is being set up, so the hand-off is announced
    // before the button appears.
    // The address alone, on its own line; what is happening and what went
    // wrong each get their own line below it (Mac run 2026-12-03, U10).
    reachSummary() {
      var st = this.reachStatus || this.reach || {};
      return st.origin || '';
    },
    // What setting up is doing right now, phase by phase, with the detail
    // the operator asked for (Mac run 4): the tunnel first, then the
    // certificate with its attempt and next try, then the route and gate.
    reachStateLine() {
      var st = this.reachStatus || this.reach || {};
      if (!st.origin) return '';
      if (st.mode === 'tailscale') return st.origin_verified === false ? 'Not confirmed by this computer’s certificate.' : '';
      if (st.mode !== 'autonomy') return '';
      if (this.reachLive()) return '';   // the tick and the address say it
      if (st.certificate === 'failed') return '';
      // A status without the tunnel field (an older dashboard) reads as up.
      if (st.tunnel === 'connecting') return 'Opening the encrypted tunnel';
      if (st.certificate !== 'ok') return 'Getting a security certificate';
      if (!st.advertised) return 'Putting your address online';
      if (st.gate !== 'up') return 'Starting the passkey check';
      return 'Almost ready';
    },
    // Setting up as a checklist that keeps every step (operator, Mac run
    // 5): finished steps stay as green checks, and the next one is added
    // below, never swapped in place. The status's ordered `phases` list is
    // used when present; otherwise the same four are derived from its
    // fields.
    reachPhaseLabels: {
      // Short lines that say what the system does in that moment.
      tunnel: 'Opening the encrypted tunnel',
      certificate: 'Getting a security certificate',
      publish: 'Putting your address online',
      gate: 'Starting the passkey check',
    },
    reachPhases() {
      var st = this.reachStatus || this.reach || {};
      if (st.mode !== 'autonomy' || !st.origin) return [];
      // Once the address is live, the step shows the address and its tick
      // only (review, 2026-12-23).
      if (this.reachLive()) return [];
      var rows;
      if (Array.isArray(st.phases) && st.phases.length) {
        rows = st.phases.map(function (p) { return { id: p.id, state: p.state, detail: p.detail || '' }; });
      } else {
        var tunnelUp = st.tunnel !== 'connecting';
        var certOk = st.certificate === 'ok';
        var live = this.reachLive();
        rows = [
          { id: 'tunnel', state: tunnelUp ? 'done' : 'active', detail: '' },
          { id: 'certificate', state: certOk ? 'done' : st.certificate === 'failed' ? 'failed'
              : !tunnelUp ? 'waiting' : this.reachRetryWaiting(st) ? 'retry' : 'active',
            detail: certOk ? '' : this.reachRetryLine(st) },
          { id: 'publish', state: st.advertised ? 'done' : certOk ? 'active' : 'waiting', detail: '' },
          { id: 'gate', state: (st.gate === 'up' && live) ? 'done' : st.advertised ? 'active' : 'waiting', detail: '' },
        ];
      }
      var labels = this.reachPhaseLabels;
      var shown = [];
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i];
        if (row.state === 'waiting') break;   // the next step appears when it starts
        shown.push({ id: row.id, state: row.state, label: labels[row.id] || row.id, detail: row.detail });
        if (row.state !== 'done') break;
      }
      return shown;
    },
    // A retried certificate: no counting, no brackets; on its own quiet line
    // under the step, when the next try is (the ring stands still meanwhile).
    reachRetryWaiting(st) {
      var next = st.certificate_next_attempt_at;
      return st.certificate === 'retrying' && st.certificate_waiting_for !== 'weekly_limit'
        && !!next && next * 1000 > Date.now();
    },
    reachRetryLine(st) {
      if (st.certificate !== 'retrying' || st.certificate_waiting_for === 'weekly_limit') return '';
      if (!this.reachRetryWaiting(st)) return 'Retrying\u2026';
      return 'Retrying at ' + new Date(st.certificate_next_attempt_at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    },
    reachErrorLine() {
      var st = this.reachStatus || this.reach || {};
      if (st.mode !== 'autonomy') return '';
      // A retried certificate is the normal first race with the connector,
      // still "Setting up" above, never an error (Mac run 2026-12-03, M6).
      if (st.certificate === 'failed') return 'Certificate not issued';
      return '';
    },

    // Started with an install code that couldn't be used yet, or not at all.
    // The words belong to the state; nothing here begins a new person.
    get codeWaiting() {
      // newCode, again: the template's own lines, with how to get a new one.
      var e = this.fleetEnrollment;
      return !e ? null : {
        asking: { title: 'Connecting to your other computer', line: '' },
        unreachable: { title: e.where ? e.where + ' isn\u2019t responding' : 'Your other computer isn\u2019t responding',
          line: 'Make sure it\u2019s on' },
        unknown: { title: 'Install code not accepted', again: 60000 },
        expired: { title: 'Install code expired', newCode: true },
        unreadable: { title: 'Install code incomplete', newCode: true },
        mismatch: { title: 'Install code doesn\u2019t match', newCode: true },
        declined: { title: 'Request declined', newCode: true },
      }[e.status] || null;
    },
    newPerson: false, newPersonBusy: false, newPersonError: '',
    async setUpAsNewPerson() {
      if (this.newPersonBusy) return;
      this.newPersonBusy = true; this.newPersonError = '';
      try {
        var response = await fetch('/api/fleet/enrollment/set-aside', { method: 'POST', cache: 'no-store' });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        location.reload();
      } catch (error) {
        this.newPersonError = 'Couldn\u2019t start the set-up';
        this.newPersonBusy = false;
      }
    },

    // 'complete' | 'incomplete' | '' for an address's query and fragment,
    // with the same parts and forms as network-join.js's looksComplete.
    invitationLink(search, hash) {
      var q = new URLSearchParams(search || ''), f = new URLSearchParams(String(hash || '').replace(/^#/, ''));
      var parts = { org: q.get('org'), invite_ref: q.get('invite_ref'), relay_host: q.get('relay_host'),
                    channel_token: f.get('channel_token'), k: f.get('k'), t: f.get('t') };
      var given = Object.keys(parts).filter(function (k) { return parts[k] !== null; });
      if (!given.length) return '';
      var ok = /^[0-9a-f-]{32,36}$/.test(parts.org || '') && /^[0-9a-f]{64}$/.test(parts.invite_ref || '') &&
        /^https?:\/\/[^/]+$/.test(parts.relay_host || '') && /^[0-9a-f]{32}$/.test(parts.channel_token || '') &&
        !!parts.k && /^[0-9a-f]{64}$/.test(parts.t || '');
      return ok ? 'complete' : 'incomplete';
    },
    async resumeFleetEnrollment() {
      var waits = this.codeWaiting;
      if (!this.fleetEnrollment || (this.fleetEnrollment.status !== 'pending' && !waits) ||
          this.fleetResumeBusy || this.newPersonBusy) return;
      // Nobody answered: not again within ten seconds, and a relay that
      // doesn't know the code is asked less often.
      // The same code has the same answer: a page opened anew asks once more.
      if (waits && waits.newCode) return;
      if (waits && this.fleetAskedAt && Date.now() - this.fleetAskedAt < (waits.again || 10000)) return;
      this.fleetAskedAt = Date.now();
      this.fleetResumeBusy = true;
      try {
        var response = await fetch('/api/fleet/enrollment/local-resume', {
          method: 'POST', cache: 'no-store',
        });
        var body = await response.json().catch(function () { return {}; });
        if (body.status === 'unavailable') {
          // The home dashboard reached us and named the invitation fault
          // (e.g. the link was deactivated). Show the exact cause + fix, and
          // KEEP waiting — the moment the link is reactivated there, the next
          // check finishes the join automatically. Do not throw a generic
          // "check failed" for this: it is a specific, actionable state.
          this.fleetEnrollment.error = body.message ||
            'This invitation link is not active on the home dashboard — reactivate it there to finish setup.';
          return;
        }
        if (!response.ok || body.ok === false) {
          throw new Error(body.error || ('Enrollment check failed (' + response.status + ').'));
        }
        if (waits) {
          // Used meanwhile, on another page of this computer: draw it anew.
          if (body.status === 'none') { location.reload(); return; }
          this.fleetEnrollment = body;
          if (body.status === 'declined' && this.fleetResumeTimer) { clearInterval(this.fleetResumeTimer); this.fleetResumeTimer = null; }
          return;
        }
        if (body.status === 'approved' || body.status === 'declined' ||
            body.status === 'expired') {
          this.fleetEnrollment.status = body.status;
          if (this.fleetResumeTimer) clearInterval(this.fleetResumeTimer);
          this.fleetResumeTimer = null;
        }
      } catch (error) {
        // A transient relay outage does not discard the request. Keep the
        // waiting state and expose the last check failure without spinning.
        this.fleetEnrollment.error = this.saidPlainly(error);
      } finally {
        this.fleetResumeBusy = false;
      }
    },

    async refreshFleetSync() {
      if (!this.fleetSync || this.fleetSyncStatus === 'complete') return;
      try {
        var response = await fetch('/api/fleet/enrollment/local-sync-status', {
          cache: 'no-store', credentials: 'same-origin',
        });
        var body = await response.json().catch(function () { return {}; });
        if (!response.ok || body.ok === false) return;
        if (body.status === 'complete') {
          this.fleetSyncStatus = 'complete';
          if (this.fleetSyncTimer) clearInterval(this.fleetSyncTimer);
          this.fleetSyncTimer = null;
          setTimeout(() => location.replace('/'), 1400);
        }
      } catch (e) { /* the compact row stays synchronizing */ }
    },

    // A fault in Autonomy itself: trying again may not help, so its cause can be
    // read and copied under Technical detail.
    faultDetail: '',
    errDo: '',                 // the button of the message shown: 'again', 'reload' or none
    faultCopied: false,
    fault(sentence, where, response, body) {
      var cause = body && [body.error, body.detail].filter(Boolean).join(': ');
      return Object.assign(new Error(sentence), { fault: [where, 'HTTP ' + response.status, cause, new Date().toISOString()].filter(Boolean).join(' \u00b7 ') });
    },
    async copyFault() {
      try { await navigator.clipboard.writeText(this.faultDetail); this.faultCopied = true; } catch (e) { /* it stands there to be selected */ }
    },
    // The key's part rejects with a sentence to show; a broken connection
    // (a TypeError from fetch) gets the pages' own.
    saidPlainly(e) {
      this.faultDetail = (e && e.fault) || '';
      this.faultCopied = false;
      // What the button beside the message does: nothing where the person has to change something first.
      this.errDo = !e || !e.message || e.name === 'TypeError' || e.fault || /^Couldn/.test(e.message) ? 'again' : e.does || '';
      var none = !e || !e.message || e.name === 'TypeError';
      return (window.AutonomyLine && window.AutonomyLine.unanswered(e)) || (none ? 'Couldn\u2019t connect' : e.message);
    },
    // New order: back from the choice to the name, while nothing is made.
    backToName() {
      if (this.hasIdentity) return;
      this.nameDraft = this.heldName;
      this.heldName = '';
      this.keepBegun();
    },
    // What was given before there is an account to keep it: the name, the
    // picture and the ticked way in, in this browser only, so that a page
    // loaded anew doesn't ask again. Gone once the account exists.
    _begunKey() { return 'autonomy.welcome.begun:' + location.host; },
    keepBegun() {
      if (!this.newOrder || this.hasIdentity) return;
      var kept = { name: this.heldName || this.nameDraft || '', on: !!this.heldName, way: this.reachChoice || '', picture: this.picture || null, auto: this.auto || null,
        at: { under: this.reachUnder || '', name: this.reachNameTyped ? this.reachName : '', machine: this.reachMachineTyped ? this.reachMachine : '' } };
      try { localStorage.setItem(this._begunKey(), JSON.stringify(kept)); } catch (e) {
        // A photo may be too large to be kept; the rest isn't.
        if (kept.picture) kept.picture = Object.assign({}, kept.picture, { own: '', photo: false });
        try { localStorage.setItem(this._begunKey(), JSON.stringify(kept)); } catch (again) { /* it is asked again */ }
      }
    },
    takeUpBegun() {
      if (!this.newOrder) return;
      var kept = null;
      try { kept = JSON.parse(localStorage.getItem(this._begunKey()) || 'null'); } catch (e) { /* none */ }
      var a = kept && kept.auto;
      if (a && typeof a.figure === 'string' && typeof a.voice === 'string') this.auto = { figure: a.figure, voice: a.voice };
      if (!kept || typeof kept.name !== 'string' || !kept.name) return;
      this.nameDraft = kept.name;
      if (kept.on === true) { this.heldName = kept.name; this.userName = kept.name; }
      if (['autonomy', 'local', 'tailscale'].indexOf(kept.way) !== -1) this.reachChoice = kept.way;
      var at = kept.at || {}, text = function (v) { return typeof v === 'string' ? v : ''; };
      if (text(at.under)) this.reachUnder = at.under;
      if (text(at.name)) { this.reachName = at.name; this.reachNameTyped = true; }
      if (text(at.machine)) { this.reachMachine = at.machine; this.reachMachineTyped = true; }
      var P = window.AutonomyInitialsPicture, was = kept.picture;
      if (P && was && typeof was === 'object') {
        var own = /^data:image\/[a-z+.-]+;base64,[A-Za-z0-9+/=]+$/.test(was.own || '') ? was.own : '';
        this.picture = Object.assign(P.defaults(kept.name), { own: own, photo: !!own && was.photo === true });
        ['hue', 'size', 'type'].forEach((k) => { if (typeof was[k] === 'number' && isFinite(was[k])) this.picture[k] = was[k]; });
      }
    },
    forgetBegun() { try { localStorage.removeItem(this._begunKey()); } catch (e) { /* nothing is kept there */ } },
    // New order, step 1: the name (and the picture) only; nothing is made yet.
    nameContinue() {
      var name = (this.nameDraft || '').trim();
      if (!name) return;
      this.heldName = name;
      this.userName = name;
      if (this._auto) this._auto.stop();
      if (this.picture) this.picture.name = name;
      this.keepBegun();
      this.loadNames();
      // What the choice proposes (this computer's name, the address) is asked
      // for now; before there is a key the step stays the choice either way.
      if (!this.reach) this.refreshReach();
    },
    mountPicture(host) {
      var P = window.AutonomyInitialsPicture;
      if (!P || !host) return;
      if (!this.picture) this.picture = P.defaults(this.nameDraft);
      var drawn = P.mount(host, this.picture);
      this.$watch('nameDraft', (v) => { this.picture.name = v; drawn.show(); });
    },
    // Its files are loaded only where it is shown, while the splash stands,
    // so that it is there at the tap. One that doesn't come: no Auto.
    loadAuto() {
      if (!this._autoLoads) this._autoLoads = new Promise(function (done) {
        var own = document.querySelector('script[src*="/js/initials-picture.js"]');
        var v = own && own.src.indexOf('?') > 0 ? own.src.slice(own.src.indexOf('?')) : '';
        var style = document.createElement('link');
        style.rel = 'stylesheet'; style.href = '/static/css/your-auto.css' + v;
        document.head.appendChild(style);
        ['lib/auto-moves.js', 'your-auto.js'].forEach(function (file) {
          var s = document.createElement('script');
          s.async = false; s.src = '/static/js/' + file + v; s.onload = s.onerror = file === 'your-auto.js' ? done : null;
          document.head.appendChild(s);
        });
      });
      return this._autoLoads;
    },
    // Auto on the name page (your-auto.js). It is made inside the tap on Get
    // started, before the page it stands on is drawn: no browser lets it
    // speak later. Without its script the page is the page without it.
    makeAuto(speaks) {
      var A = window.AutonomyYourAuto;
      if (!this.yourAuto || !A || !window.AutoMoves || this._auto) return;
      if (!this.auto) this.auto = A.defaults();
      var host = document.createElement('div');
      this._auto = A.mount(host, this.auto, () => this.keepBegun(), true);
      this._auto.host = host;
      if (speaks) this._auto.greet();
    },
    // It stands above the question, its choice folded away.
    async placeAuto(place) {
      if (this.yourAuto && !this._auto) { await this.loadAuto(); this.makeAuto(false); }
      if (this._auto && place) place.appendChild(this._auto.host);
    },
    // The key, held until the password is saved (the key's part,
    // network-onboarding.js); the picture is stored once it exists.
    async beginHeld() {
      var ob = window.AutonomyOnboarding;
      if (!ob || !ob.beginHeld) throw Object.assign(new Error('Page didn\u2019t load'), { does: 'reload' });
      // Before there is a key nothing can be recorded. Said before it is made:
      // making it lets the page look again, and the choice has to stay where
      // it is (never 'One moment…' in the middle of the tap). What it proposes
      // is asked for behind it.
      if (!this.reach) this.reach = { recorded: false };
      await ob.beginHeld({ name: this.heldName });
      this.reachCheckAgain();       // between the key and its sign-in nobody was there to ask
      this.refreshReach();
      this.hasIdentity = true;
      this.heldUnfinished = true;
      this.forgetBegun();
      var P = window.AutonomyInitialsPicture;
      if (P && this.picture) {
        this.picture.name = this.heldName;
        P.save(this.picture).catch(function () { P.noteNotKept(true); });
      }
      // Not kept, it is the one everybody begins with.
      if (this.yourAuto && this.auto && window.AutonomyYourAuto) window.AutonomyYourAuto.save(this.auto).catch(function () {});
    },

    // Step 1 → the delivered identity ceremony (network-onboarding.js).
    beginIdentity() {
      return this.withScript('AutonomyOnboarding', 'begin', function (ob) { return ob.open({ step: 1 }); }, this.overlayStands);
    },
    // Step 2 create → the delivered create-org screen (create-org.js).
    createOrg() {
      var count = this.newOrder && this.walkCount ? this.walkCount() : '';
      return this.withScript('AutonomyCreateOrg', 'create', function (co) { return co.open({ entry: 'standalone', count: count }); });
    },
    // Step 2 join → the delivered stepped accept flow, carrying whatever
    // invitation context the URL holds (the bearer in #t= rides along and
    // never touches this shell).
    joinOrg() {
      location.assign('/network/join' + location.search + location.hash);
    },
    // Step 3 finishes onboarding: it starts the first session in the
    // Getting Started workspace through the ordinary session-create path
    // and lands on it (design of record graph://5f2f5a49-00d v11 §10.6).
    // This step runs once, so nothing records that the session started.
    async loadUpdatePref() {
      try {
        var res = await fetch('/api/software/preference', { cache: 'no-store' });
        if (!res.ok) return;
        var body = await res.json();
        this.updatePref = { auto_check: !!body.auto_check, auto_install: !!body.auto_install };
      } catch (e) { /* the defaults shown stay the server's defaults */ }
    },

    async saveUpdatePref(next) {
      var before = Object.assign({}, this.updatePref);
      this.updatePref = Object.assign({}, this.updatePref, next);
      this.updatePrefSaving = true;
      this.updatePrefNext = next;
      this.updatePrefError = '';
      try {
        var res = await fetch('/api/software/preference', {
          method: 'PUT', headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin', body: JSON.stringify(next),
        });
        if (!res.ok) {
          throw this.fault('Couldn\u2019t save', 'updates', res, await res.json().catch(function () { return {}; }));
        }
        var body = await res.json();
        this.updatePref = { auto_check: !!body.auto_check, auto_install: !!body.auto_install };
      } catch (e) {
        this.updatePref = before;
        this.updatePrefError = this.saidPlainly(e);
      } finally {
        this.updatePrefSaving = false;
      }
    },

    startError: '',
    startDetails: [],
    startBusy: false,
    // Choose your assistant (operator, 2026-12-03; supersedes the silent
    // import of record v12 FR7a): Get started scans this computer for
    // sign-ins, shows what it found as branded choices, and imports only the
    // one the person picks. Nothing found, or "Set up a different one", shows
    // the assistants to sign in to, and the harness's own sign-in runs on
    // this dashboard.
    assistantOpen: false,
    assistantMode: 'found',    // 'found' | 'setup'
    assistantScan: [],         // the scan's harness rows
    assistantPick: '',
    assistantBusy: false,
    assistantError: '',
    assistantNames: { claude: 'Claude', codex: 'Codex', grok: 'Grok' },
    // The in-dashboard sign-in (the mechanics session's runner, 8515e0846):
    // the harness's own login runs on this dashboard, so nothing is
    // installed on the person's computer.
    renewing: null,            // {harness, account}: opened to renew this one
    signin: null,              // the runner's view {id, harness, state, link, code, needs_paste, account, detail}
    // The assistant that is ready (connected or imported). Then the sheet
    // closes, every step shows checked, and the last button launches the
    // first session on it (operator, Mac run 5).
    assistantReady: '',
    // The session images (GET /api/session-images): null until known, or on
    // a dashboard without the route, where the launch goes on as before.
    images: null,
    imagesTimer: null,
    imagesBusy: false,
    imagesTryNote: '',       // "Try now" couldn't start a build (503)
    assistantReturn: false,  // opened by /welcome?assistant=1 after setup: leave to the front page
    assistantStart: false,   // /welcome?start=1: once chosen, the session starts
    setupOpen: true,         // the server's gate (data-setup): only then is a finish recorded
    imagesChecked: false,    // GET /api/session-images has answered (or isn't there)
    launchWhenReady: false,  // asked to start while the images are prepared: starts by itself
    firstSession: null,      // {name, since, misses} while the first session starts
    firstTimer: null,
    firstSlow: false,        // a minute, or no answer: "longer than usual" and the way out
    firstFailure: null,      // why it didn't start, in words for people
    signinTimer: null,
    signinPaste: '',
    assistantIcon(h) {
      return '/static/img/providers/' + ({ claude: 'claude-32.png', codex: 'openai-32.svg', grok: 'grok-32.svg' }[h] || 'claude-32.png');
    },
    // The operator's own sentence (2026-12-04).
    assistantKeepLine() {
      return 'Your sign-in is kept in a secure vault on your own machine.';
    },
    assistantFound() {
      return this.assistantScan.filter(function (h) { return h.found; });
    },
    assistantLine(h) {
      return h.account || 'Signed in';
    },
    assistantWhere(h) {
      var where = h.where ? 'Found on ' + h.where : 'Found';
      return h.usable ? where : where + ' · needs signing in again';
    },
    assistantBlurb(h) {
      return { claude: 'Claude Code, by Anthropic', codex: 'By OpenAI', grok: 'Grok Build, by xAI' }[h] || '';
    },
    async scanAssistants() {
      this.assistantError = '';
      var response = await fetch('/api/plugins/getting_started/harnesses', { cache: 'no-store', credentials: 'same-origin' });
      var body = await response.json().catch(function () { return {}; });
      if (!response.ok) throw this.fault('Couldn\u2019t load your agents', 'assistants', response, body);
      this.assistantScan = (body && body.harnesses) || [];
      this.startDetails = noSignInDetails(body);
      return body;
    },
    async goToWorkspace() {
      if (this.startBusy) return;
      this.startBusy = true;
      this.startError = '';
      try {
        await this.scanAssistants();
        var found = this.assistantFound();
        var usable = found.filter(function (h) { return h.usable; });
        this.assistantMode = found.length ? 'found' : 'setup';
        this.assistantPick = usable.length ? usable[0].harness : '';
        await this.resumeSignin();
        this.assistantOpen = true;
      } catch (e) {
        this.startError = this.saidPlainly(e);
      } finally {
        this.startBusy = false;
      }
    },
    assistantSetUp() {
      this.assistantMode = 'setup';
      this.assistantPick = this.assistantPick || 'claude';
      this.assistantError = '';
    },
    async assistantBack() {
      if (this.renewing) { await this.cancelSignin(); location.assign('/summary'); return; }
      if (this.signin) { this.cancelSignin(); return; }
      if (this.assistantMode === 'setup' && this.assistantFound().length) {
        this.assistantMode = 'found';
        this.assistantError = '';
        return;
      }
      this.assistantOpen = false;
      // Opened by /welcome?assistant=1 after setup: Back returns to the front
      // page, not to the finished set-up list.
      if (this.assistantReturn) location.assign('/summary');
    },
    // ── one account's sign-in, renewed ──
    // Straight to the assistant's own sign-in. Nothing found on this computer
    // is offered: that may be the very one that was refused.
    async goRenew(harness, account) {
      this.renewing = { harness: harness, account: account };
      this.assistantMode = 'setup';
      this.assistantPick = harness;
      this.assistantOpen = true;
      await this.resumeSignin();              // a page read anew goes on with its own
      if (this.renewing && !this.signin) await this.startSignin();
    },
    renewName() {
      return (this.signin && this.signin.renews && this.signin.renews.name) || '';
    },
    // Only when the server knows it; where the provider didn't say whose
    // sign-in it is, nothing is claimed.
    renewOther() {
      return !!(this.renewing && this.signin && this.signin.state === 'connected' && this.signin.same === false);
    },
    // Being opened, or waiting for the code: one view, the button off until
    // there is a link. One that gives a code to enter there (Codex, Grok)
    // keeps the view that shows it.
    renewLink() {
      var st = this.signin && this.signin.state;
      if (this.signin && this.signin.code) return false;
      return !!this.renewing && (this.signin ? st === 'starting' || st === 'link' : this.assistantBusy);
    },
    // Claude always gives a code: its field stands there from the start.
    renewPastes() {
      return this.renewLink() && (this.renewing.harness === 'claude' || !!(this.signin && this.signin.needs_paste));
    },
    renewTitle() {
      var st = this.signin && this.signin.state;
      if (this.renewOther()) return 'You signed in to a different account';
      if (st === 'expired') return 'That sign-in expired';
      if (st === 'failed') return this.signin.reason ? 'Not ready yet' : this.signinName() + ' didn\u2019t finish signing in';
      return 'Sign in to ' + this.signinName();
    },
    signinName() {
      if (this.renewing) return this.renewing.harness === 'claude' ? 'Claude' : this.assistantNames[this.renewing.harness];
      return (this.signin && this.assistantNames[this.signin.harness]) || '';
    },
    signinOver() {
      var st = this.signin && this.signin.state;
      return st === 'connected' || st === 'expired' || st === 'failed' || st === 'cancelled';
    },
    signinRefusal(response, body) {
      var said = {
        429: 'Another sign-in is open\nFinish or cancel it first',
        403: 'Owner only\nSign in as the owner of this dashboard',
        409: 'Sign-in expired',
      }[response.status] || (body && (body.detail || body.error));
      return said ? new Error(said) : this.fault('Couldn\u2019t start the sign-in', 'sign-in', response, body);
    },
    async startSignin() {
      if (this.assistantBusy || !this.assistantPick) return;
      this.assistantBusy = true;
      this.assistantError = '';
      this.signinPaste = '';
      try {
        var response = await fetch('/api/plugins/getting_started/signin', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(this.renewing ? { harness: this.renewing.harness, purpose: 'renew', account: this.renewing.account }
            : { harness: this.assistantPick, purpose: 'onboarding' }),
        });
        var body = await response.json().catch(function () { return {}; });
        if (this.renewing && response.status === 404) {
          // That account isn't here (any more): the choice, as without it.
          this.renewing = null;
          this.assistantOpen = this.assistantBusy = false;
          return this.goToWorkspace();
        }
        if (!response.ok) throw this.signinRefusal(response, body);
        this.signin = body;
        this.watchSignin();
      } catch (e) {
        this.assistantError = this.saidPlainly(e);
      } finally {
        this.assistantBusy = false;
      }
    },
    // A page that was closed or read anew: the sign-in under way goes on in it.
    async resumeSignin() {
      if (this.signin) return;
      try {
        var response = await fetch('/api/plugins/getting_started/signin' + (this.renewing ? '?account=' + encodeURIComponent(this.renewing.account) : ''), { cache: 'no-store', credentials: 'same-origin' });
        var body = response.ok ? await response.json() : null;
        if (!body || !body.id || this.signin) return;
        this.assistantMode = 'setup';
        this.assistantPick = body.harness;
        this.signin = body;
        this.watchSignin();
      } catch (e) { /* none is known: the choice stands as it is */ }
    },
    watchSignin() {
      var self = this;
      this.stopSigninWatch();
      if (!this.signin || this.signinOver()) return;
      this.signinTimer = setInterval(function () { self.pollSignin(); }, 1000);
    },
    stopSigninWatch() {
      if (this.signinTimer) clearInterval(this.signinTimer);
      this.signinTimer = null;
    },
    async pollSignin() {
      if (!this.signin) { this.stopSigninWatch(); return; }
      try {
        var response = await fetch('/api/plugins/getting_started/signin/' + encodeURIComponent(this.signin.id), { cache: 'no-store', credentials: 'same-origin' });
        var body = await response.json().catch(function () { return {}; });
        // The dashboard started anew meanwhile and knows nothing of one that
        // only waited: it is begun again, and waits on.
        if (response.status === 404 && this.signin && this.signin.state === 'preparing' && !this.assistantBusy) {
          this.assistantPick = this.signin.harness;
          await this.startSignin();
          return;
        }
        if (!response.ok || !this.signin) return;
        this.signin = body;
        if (this.signinOver()) this.stopSigninWatch();
        // Connected is not a screen (operator, Mac run 5): back to the step
        // list, everything checked, ready to launch.
        if (body.state === 'connected' && !this.renewOther()) this.assistantConnected(body.harness);
      } catch (e) { /* the next tick may answer */ }
    },
    async pasteSignin() {
      var code = (this.signinPaste || '').trim();
      if (!this.signin || !code || this.assistantBusy) return;
      this.assistantBusy = true;
      this.assistantError = '';
      try {
        var response = await fetch('/api/plugins/getting_started/signin/' + encodeURIComponent(this.signin.id) + '/paste', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ code: code }),
        });
        var body = await response.json().catch(function () { return {}; });
        if (!response.ok) throw response.status === 400 ? new Error('Code incomplete\nPaste the whole code') : this.signinRefusal(response, body);
        this.signinPaste = '';
        this.signin = body;
        this.watchSignin();
      } catch (e) {
        this.assistantError = this.saidPlainly(e);
      } finally {
        this.assistantBusy = false;
      }
    },
    // Back, Start over, and Choose a different one all cancel the running
    // sign-in first, so nothing is left half-connected.
    async cancelSignin() {
      var running = this.signin && !this.signinOver() ? this.signin.id : null;
      this.stopSigninWatch();
      this.signin = null;
      this.signinPaste = '';
      this.assistantError = '';
      if (running) {
        try {
          await fetch('/api/plugins/getting_started/signin/' + encodeURIComponent(running) + '/cancel', {
            method: 'POST', credentials: 'same-origin',
          });
        } catch (e) { /* best effort: it also expires on its own */ }
      }
    },
    async signinStartOver() {
      await this.cancelSignin();
      this.startSignin();
    },
    copySigninCode() {
      var self = this;
      var cant = function () { self.signinCopied = 'Couldn\u2019t copy'; };
      if (!(this.signin && this.signin.code) || !navigator.clipboard) { cant(); return; }
      navigator.clipboard.writeText(this.signin.code).then(function () { self.signinCopied = 'Copied'; }, cant);
    },
    // "This computer" only when the page is open on it; a device setting
    // the dashboard up from elsewhere reads "the computer it runs on".
    onItsComputer() {
      var host = (location.hostname || '').toLowerCase();
      return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
    },
    assistantConnected(harness) {
      this.stopSigninWatch();
      this.signin = null;
      this.assistantError = '';
      this.assistantReady = harness;
      this.assistantOpen = false;
      // From the front page's Start a session: start it now, as step 6 does.
      if (this.assistantStart) { this.launchFirstSession(); return; }
      // Signed in again from /welcome?assistant=1: done, back to the front page.
      if (this.assistantReturn) location.assign('/summary');
    },
    // The last button: the first session, on the assistant that is ready.
    // On a new machine the images sessions run in take minutes to build and
    // may fail once without a network; step 6 says so before the launch
    // (auto-g5pi0). Asked every 5 seconds while it is working.
    async loadImages() {
      var self = this;
      try {
        var r = await fetch('/api/session-images', { cache: 'no-store', credentials: 'same-origin' });
        if (r.status === 404) {   // no such route here: launch as before
          this.images = null;
          this.imagesChecked = true;
          if (this.launchWhenReady) { this.launchWhenReady = false; this.launchFirstSession(); }
          return;
        }
        if (r.ok) { this.images = await r.json(); this.imagesChecked = true; }
      } catch (e) { /* a lost reply: asked again below while it was still working */ }
      clearTimeout(this.imagesTimer);
      this.imagesTimer = null;
      var st = this.images && this.images.state;
      // Asked for a session while they were prepared: it starts by itself now.
      if (st === 'ready' && this.launchWhenReady) { this.launchWhenReady = false; this.launchFirstSession(); }
      // While the last thing known is building or failed, keep asking, also
      // after a lost reply: otherwise "being prepared" could stay for ever.
      if (st === 'building' || st === 'failed') {
        this.imagesTimer = setTimeout(function () { self.loadImages(); }, 5000);
      }
    },
    // The way out when preparing goes on failing: finish onboarding without
    // a session and open the dashboard (the menu is hidden until then).
    async goOnWithoutSession() {
      this.forgetFirstSession();
      this.launchWhenReady = false;
      clearTimeout(this.imagesTimer);
      this.imagesTimer = null;
      await this.recordFinished();
      // The front page itself: '/' opens the last page used.
      location.assign('/summary');
    },
    imagesReady() { return !this.images || this.images.state === 'ready'; },
    imagesNextTry() {
      var at = this.images && this.images.next_try_at;
      if (!at) return '';
      var t = new Date(at);
      if (isNaN(t)) return '';
      return 'Retrying at ' + t.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    },
    async tryImagesNow() {
      if (this.imagesBusy) return;
      this.imagesBusy = true;
      try {
        var r = await fetch('/api/session-images/try', { method: 'POST', cache: 'no-store', credentials: 'same-origin' });
        this.imagesTryNote = '';
        if (r.ok) this.images = await r.json();
        else if (r.status === 503) {
          // Nothing is there to prepare them: say so, with its state.
          this.imagesTryNote = 'Couldn\u2019t start';
          var body = await r.json().catch(function () { return null; });
          if (body && body.state) this.images = body;
        }
      } catch (e) { /* the next check says how it stands */ }
      this.imagesBusy = false;
      this.loadImages();
    },
    async launchFirstSession() {
      if (this.startBusy || !this.assistantReady) return;
      // Not known yet (null before the first answer) is not ready: ask first.
      if (!this.imagesChecked) await this.loadImages();
      if (!this.imagesReady()) {
        // "Start a session" while the images are still prepared: say so, and
        // start by itself once they are ready (the person has asked already).
        this.launchWhenReady = true;
        if (!this.imagesTimer) this.loadImages();
        return;
      }
      this.startBusy = true;
      this.startError = '';
      try {
        await this.startAssistantSession(this.assistantReady);
      } catch (e) {
        this.startError = this.saidPlainly(e);
        this.startBusy = false;
      }
    },
    // The first session: started, then watched until it runs. "Finished" is
    // recorded only once it runs (or by the way out), so whatever keeps it
    // from starting (images, folder, container, sign-in) is said here, in
    // step 6, and set-up is never called finished before (review B,
    // 2026-12-23). A reload finds the same session again.
    _firstKey() { return 'autonomy.welcome.firstSession:' + location.host; },
    async startAssistantSession(harness) {
      var response = await fetch('/api/session/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ project: 'getting-started', harness: harness }),
      });
      var body = await response.json().catch(function () { return {}; });
      if (body.needs === 'assistant-sign-in') { await this.needSignIn(body.error); return; }
      if (!response.ok || !body.tmux_name) {
        throw body.error ? new Error(body.error) : this.fault('Couldn\u2019t start Auto', 'session', response, body);
      }
      // The name and the assistant: a reload watches the same session, and its
      // Try again starts one with the same assistant.
      try { localStorage.setItem(this._firstKey(), JSON.stringify({ name: body.tmux_name, harness: harness })); }
      catch (e) { /* a reload starts anew */ }
      this.firstSession = null;
      await this.watchFirstSession(body.tmux_name);
    },
    async needSignIn(reason) {
      this.forgetFirstSession();
      this.assistantReady = '';
      this.startBusy = false;
      await this.goToWorkspace();
      this.assistantError = reason || 'No assistant is signed in on this computer yet.';
    },
    forgetFirstSession() {
      clearTimeout(this.firstTimer);
      this.firstTimer = null;
      this.firstSession = null;
      try { localStorage.removeItem(this._firstKey()); } catch (e) { /* nothing kept */ }
    },
    async watchFirstSession(name) {
      var self = this;
      this.startBusy = true;
      this.startError = '';
      this.firstFailure = null;
      if (!this.firstSession || this.firstSession.name !== name) {
        this.firstSession = { name: name, since: Date.now(), misses: 0 };
        this.firstSlow = false;
      }
      var r, info = null;
      try {
        r = await fetch('/api/session/' + encodeURIComponent(name), { cache: 'no-store', credentials: 'same-origin' });
        if (r.status === 404) {
          this.forgetFirstSession();
          this.startBusy = false;
          this.startError = 'Session not found';
          return;
        }
        if (r.ok) info = await r.json();
      } catch (e) { /* asked again below */ }
      // The way out (or another try) was taken while this ask was on its way.
      if (!this.firstSession || this.firstSession.name !== name) return;
      if (info && !('state' in info)) {
        // A dashboard without these fields: as before, the session's own
        // page says whether it started.
        this.forgetFirstSession();
        await this.recordFinished();
        location.assign('/session/' + encodeURIComponent(name));
        return;
      }
      if (info && info.state === 'ACTIVE') {
        // The first session puts its first question on the front page, so
        // that is where the person goes, not the session's own view.
        this.forgetFirstSession();
        await this.recordFinished();
        location.assign('/summary');
        return;
      }
      if (info && info.state === 'FAILED' && info.start_failure) {
        var failure = info.start_failure;
        if (failure.needs === 'assistant-sign-in') { await this.needSignIn(failure.reason); return; }
        this.forgetFirstSession();
        this.startBusy = false;
        this.firstFailure = failure.reason || 'Couldn\u2019t start your session';
        return;
      }
      if (info && info.state === 'ENDED') {
        // Ended before it could be opened (closed elsewhere, or it stopped).
        this.forgetFirstSession();
        this.startBusy = false;
        this.firstFailure = 'Session ended';
        return;
      }
      // LAUNCHING, STOPPING (a failure being cleaned up), or no answer: wait.
      // After a minute, or ten unanswered asks, the way out stands there too.
      if (!info) this.firstSession.misses += 1;
      this.firstSlow = Date.now() - this.firstSession.since > 60000 || this.firstSession.misses >= 10;
      this.firstTimer = setTimeout(function () { self.watchFirstSession(name); }, 2000);
    },
    async retryFirstSession() {
      this.firstFailure = null;
      this.firstSlow = false;
      await this.launchFirstSession();
    },
    // Import only the chosen sign-in, then start the first session with it.
    async useAssistant() {
      if (this.assistantBusy || !this.assistantPick) return;
      this.assistantBusy = true;
      this.assistantError = '';
      try {
        var imported = await fetch('/api/plugins/getting_started/harnesses/import', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ harness: this.assistantPick }),
        });
        var result = await imported.json().catch(function () { return {}; });
        var usable = (result && result.usable) || [];
        if (!imported.ok || usable.indexOf(this.assistantPick) === -1) {
          throw new Error(imported.ok
            ? 'Sign-in not accepted\nSign in to ' + this.assistantNames[this.assistantPick] + ' again'
            : 'Couldn\u2019t use this sign-in');
        }
        // Imported: back to the step list, ready to launch.
        this.assistantBusy = false;
        this.assistantConnected(this.assistantPick);
      } catch (e) {
        this.assistantError = this.saidPlainly(e);
        this.assistantBusy = false;
      }
    },
  }, (typeof window !== 'undefined' && window.AutonomyWelcomeComeBack) || {},
     (typeof window !== 'undefined' && window.AutonomyWelcomeHome) || {},
     (typeof window !== 'undefined' && window.AutonomyWelcomeWalk) || {},
     (typeof window !== 'undefined' && window.AutonomyWelcomeWays) || {});
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { noSignInMessage: noSignInMessage, noSignInDetails: noSignInDetails, welcomeApp: welcomeApp };
}
