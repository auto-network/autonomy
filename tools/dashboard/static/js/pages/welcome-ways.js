// "Three ways back in" (the set-up's new order, onboarding.new_order): at the
// address one signs in at from then on, a recovery code, a password and a
// passkey, one after the other on one page. The key itself is
// AutonomyOnboarding's (network-onboarding.js): newRecovery(),
// storeRecovery(), savePassword(password), createPasskey(password).
//
// welcomeApp() takes these in with Object.assign; its step 'ways' shows
// partials/welcome-ways.html, and waysDone says that the page is through.
(function () {
  'use strict';

  // The password between "Save password" and the passkey, which needs it once
  // more. Here and not on the page's state, which the page draws from; gone
  // with Continue or the tab.
  var typed = '';
  // passwordStrength(), once it is loaded; without it only the length counts
  // here, and the rule still decides when it is saved.
  var measure = null;

  window.AutonomyWelcomeWays = {
    waysRead: false,          // whether what is there already is known
    waysDone: false,
    waysCode: '',
    waysRenewed: false,
    waysCodeSaved: false,
    waysCodeTick: false,
    waysPassword: '',
    waysMeasured: false,      // set once the meter can measure: draws it anew
    waysShown: false,
    waysPasswordSet: false,
    waysPasskey: '',          // '', 'made', 'later'
    waysPasskeyOpens: false,
    waysSettling: false,      // the passkey's row stands there since a moment
    waysBusy: '',             // 'code', 'password', 'passkey'
    waysSaid: '',
    waysError: '',

    // Each time the page opens: what is there already stays ticked, and a
    // code nobody said they saved is made anew.
    async openWays() {
      var ob = window.AutonomyOnboarding;
      this.waysError = '';
      if (!measure && ob.passwordStrength) ob.passwordStrength().then((m) => { measure = m; this.waysMeasured = true; }, function () { /* the length */ });
      try {
        var held = await ob.heldState();
        this.waysPasswordSet = held.state === 'finished';
        if (this.waysPasswordSet && this.passkeysForHost) this.waysPasskey = 'made';
        this.waysCodeSaved = held.recoverySaved || this.waysPasswordSet;
        if (!this.waysCodeSaved) {
          var made = await ob.newRecovery();
          this.waysCodeSaved = made.saved === true;
          this.waysCode = made.printable || '';
          this.waysRenewed = made.renewed === true;
        }
        this.waysRead = true;
      } catch (e) { this.waysError = this.waysSays(e); }
    },
    waysSays(e) {
      if (!e || !e.message || e.name === 'TypeError') return 'Autonomy didn’t answer. Try again in a moment.';
      var said = e.message.charAt(0).toUpperCase() + e.message.slice(1);
      return /[.!?]$/.test(said) ? said : said + '.';
    },
    // Which of the three is open now; 3: none, all are through.
    waysRow() {
      if (!this.waysCodeSaved) return 0;
      if (!this.waysPasswordSet) return 1;
      return this.waysPasskey ? 3 : 2;
    },
    waysMark(row) {
      if (row === 2 && this.waysPasskey === 'later') return 'later';
      return row < this.waysRow() ? 'ok' : row === this.waysRow() ? 'now' : 'later';
    },
    waysLede() {
      var at = '';
      try { at = this.onItsComputer() ? '' : location.hostname; } catch (e) { /* no address */ }
      if (at) return 'You’re at ' + at + ' now. ' + (this.waysAtTheDoor() && this.waysPasskey !== 'made'
        ? 'From today on, a passkey opens it.' : 'This is where you sign in from today on.');
      // Only when it is so: a passkey that can't hold the key opens nothing by itself.
      return this.waysPasskey === 'made' && this.waysPasskeyOpens ? 'Each one opens your account by itself.' : '';
    },
    waysGroups() { return this.waysCode ? this.waysCode.split('-') : []; },
    // The code with its hyphens, which stay outside what is wrapped.
    waysGroup(i) { return this.waysGroups()[i] + (i < this.waysGroups().length - 1 ? '-' : ''); },

    // ── 1 · the code ──
    waysCopy(node) {
      var self = this;
      var mark = function () {
        self.waysSaid = 'Marked. Copy it from here.';
        try {
          var range = document.createRange(), sel = window.getSelection();
          range.selectNodeContents(node); sel.removeAllRanges(); sel.addRange(range);
        } catch (e) { self.waysSaid = 'It couldn’t be copied. Write it down.'; }
      };
      if (!navigator.clipboard) { mark(); return Promise.resolve(); }
      return navigator.clipboard.writeText(this.waysCode).then(function () { self.waysSaid = 'Copied.'; }, mark);
    },
    async waysPdf() {
      var pdf = window.AutonomyRecoveryPdf;
      if (!pdf) { this.waysSaid = 'The PDF couldn’t be made. Copy the code instead.'; return; }
      try {
        var day = new Date().toLocaleDateString([], { year: 'numeric', month: 'long', day: 'numeric' });
        this.waysSaid = await pdf.save(this.waysCode, day) === 'shared' ? '' : 'Look in your downloads. Print it or move it to a safe place.';
      } catch (e) {
        if (!e || e.name !== 'AbortError') this.waysSaid = 'The PDF couldn’t be made. Copy the code instead.';
      }
    },
    async waysSavedIt() {
      if (!this.waysCodeTick || this.waysBusy) return;
      await this.waysDo('code', async function () {
        await window.AutonomyOnboarding.storeRecovery();
        this.waysCode = '';
        this.waysSaid = '';
        this.waysCodeSaved = true;
      });
      if (!this.waysCodeSaved) this.waysCodeTick = false;
    },

    // ── 2 · the password ──
    // Finished here while the address is still coming: a browser keeps a
    // password for the address it was typed at.
    waysKeeps() {
      var st = this.reachStatus || this.reach || {}, elsewhere = false;
      try { elsewhere = this.staying() && new URL(st.origin).origin !== location.origin; } catch (e) { /* no other address */ }
      return 'We recommend a password manager, like your browser’s or Apple’s Keychain.' + (elsewhere ? ' Your browser saves the password for this address only.' : '');
    },
    // The meter is the rule's own (ceremony/password-policy.js): what it
    // refuses can't be saved, and is said while one types, not afterwards.
    waysMeter() {
      return measure ? measure(this.waysPassword, { name: this.userName }) : { level: 'none', word: '', fill: 0, may: Array.from((this.waysPassword || '').trim()).length >= 12 };
    },
    waysPasswordReady() { return this.waysMeter().may; },
    async waysSavePassword() {
      if (!this.waysPasswordReady()) return;
      await this.waysDo('password', async function () {
        var password = this.waysPassword;
        await window.AutonomyOnboarding.savePassword(password);
        typed = password;
        this.waysPassword = '';
        this.waysShown = false;
        this.waysPasswordSet = true;
        this.waysToPasskey();
      });
    },
    // The page stays where it is. For a moment the new row's buttons are off,
    // so that a second tap meant for "Save password" isn't one on what stands
    // there now; then "Create a passkey" is what Enter presses.
    waysToPasskey() {
      var self = this, at = window.scrollY || 0;
      this.waysSettling = true;
      if (this.$nextTick) this.$nextTick(function () { window.scrollTo(0, at); });
      setTimeout(function () {
        self.waysSettling = false;
        if (self.$nextTick) self.$nextTick(function () {
          var button = self.$refs.waysCreate;
          if (button) button.focus({ preventScroll: true });
        });
      }, 600);
    },

    // ── 3 · the passkey ──
    // The network's address has a door of its own that knows only passkeys
    // (tools/network/passkey_gate.py); whoever comes by the set-up's link is
    // let through for 12 hours. A Tailnet's and the computer itself have none.
    waysAtTheDoor() {
      var st = this.reachStatus || this.reach || {};
      try { return st.mode === 'autonomy' && new URL(st.origin).origin === location.origin; } catch (e) { return false; }
    },
    waysWithout(when) {
      var then = ' This address lets this browser in for 12 hours at most. After that, open it from your computer, with your password.';
      if (when === 'later') return 'Not now.' + (this.waysAtTheDoor() ? then : ' You can add one in your profile.');
      if (when === 'cannot') return this.waysAtTheDoor() ? 'This browser can’t make a passkey.' + then : 'This browser can’t make one here. You sign in with your password.';
      return this.waysAtTheDoor() ? 'This address opens with a passkey: your face, your fingerprint or this device’s lock. Nothing to type or remember. Without one, it lets this browser in for 12 hours at most.'
        : 'Your face, your fingerprint or this device’s lock. Nothing to type or remember.';
    },
    waysPasskeyPossible() {
      var ob = window.AutonomyOnboarding;
      return !!(ob && ob.createPasskey && ob.canCreatePasskey && ob.canCreatePasskey());
    },
    // Come back after the password was made: it is asked for once more.
    waysPasskeyNeedsPassword() { return this.waysPasswordSet && !typed; },
    async waysCreatePasskey() {
      if (this.waysSettling) return;
      if (this.waysPasskeyNeedsPassword() && !this.waysPassword) { this.waysError = 'Type your password.'; return; }
      await this.waysDo('passkey', async function () {
        var made = { opens: false };
        try {
          made = await window.AutonomyOnboarding.createPasskey(typed || this.waysPassword);
        } catch (e) {
          if (e && e.abandoned) return;            // given up by "Not now": no error
          // This device has one for this address already: then it is there.
          if (!/already enrolled/.test((e && e.message) || '')) throw this.waysPasskeySays(e);
        }
        this.waysPassword = '';
        this.waysPasskeyOpens = made.opens === true;
        this.waysPasskey = 'made';
      });
    },
    // Never the browser's own words. A wrong password and a dashboard that
    // doesn't answer are something else than a passkey that wasn't made.
    waysPasskeySays(e) {
      if (e && e.name === 'TypeError') return e;
      if (/password/.test((e && e.message) || '')) return new Error('That password isn’t right. Try again.');
      // Made, but not entered, so it is taken back and never ticked; which of
      // the two happened the key's part says in a sentence.
      if (e && e.name === 'PasskeyNotUsable') return e;
      return new Error('No passkey was made. Try again, or choose Not now.');
    },
    // Also while the device is waited for: a browser that never answers must
    // hold nobody up. One that is made after all still counts.
    waysNotNow() {
      if (this.waysSettling) return;
      var ob = window.AutonomyOnboarding;
      if (this.waysBusy === 'passkey' && ob.abandonPasskey) ob.abandonPasskey();
      this.waysError = ''; this.waysPassword = ''; this.waysPasskey = 'later';
    },

    waysContinue() {
      typed = '';
      // The welcome page remembers for this address that none was wanted.
      if (this.waysPasskey !== 'made') window.dispatchEvent(new Event('autonomy:passkey-skipped'));
      this.waysDone = true;
      window.dispatchEvent(new Event('autonomy:identity-changed'));
    },

    async waysDo(what, act) {
      if (this.waysBusy) return;
      this.waysBusy = what;
      this.waysError = '';
      try { await act.call(this); } catch (e) { this.waysError = this.waysSays(e); } finally { this.waysBusy = ''; }
    },
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = window.AutonomyWelcomeWays;
})();
