// Coming back to a set-up that isn't finished (the new order,
// onboarding.new_order): the account's key exists, but it has no password
// yet, so there is nothing one could sign in with. This file says which page
// stands then; the key itself is AutonomyOnboarding's
// (network-onboarding.js): heldState(), resumeWithRecovery(code),
// restartUnfinished().
//
// welcomeApp() takes these in with Object.assign and asks comeBack before
// its steps. Every page here is one of:
//   ''             none: the steps go on
//   'asking'       the first answer isn't there yet: no step can be tapped
//   'here'         at the computer, in the browser it was begun in
//   'at-computer'  at the address, without what the link brought
//   'elsewhere'    at the computer, in another browser
//   'by-code'      the same where Autonomy runs on a server without a screen:
//                  its code lets one do what one may at the computer
//   'code'         the recovery code is asked for
//   'start-again'  the question before everything is made anew
//   'unknown'      no answer: try again
(function () {
  'use strict';

  window.AutonomyWelcomeComeBack = {
    comeBack: '',
    comeBackCode: '',
    comeBackBusy: false,
    comeBackError: '',
    comeBackFrom: '',          // the page the recovery code was asked for on
    comeBackName: 'stays',
    comeBackSaved: undefined,   // whether a recovery code is saved, as heldState() read it

    // Before anything is asked: the steps wait for the first answer.
    comeBackHolds() {
      var ob = window.AutonomyOnboarding;
      if (ob && ob.heldState) this.comeBack = 'asking';
    },
    // Once, when the page opens. Not on every refresh: whoever has just
    // chosen their address isn't coming back.
    async lookWhetherBack() {
      var ob = window.AutonomyOnboarding;
      if (!this.hasIdentity || !ob || !ob.heldState) { this.comeBack = ''; return; }
      var held;
      try {
        // What the link brought comes out of the address line first.
        if (ob.takeHold) await ob.takeHold();
        held = await this.comeBackWithin(ob.heldState(), 30000);
      } catch (e) {
        // Unknown is not "begun elsewhere": from there one can lose an address.
        var said = this.comeBackSays(e);
        this.comeBack = 'unknown';
        this.comeBackError = said === this.comeBackTitle() ? '' : said;
        return;
      }
      this.comeBackError = '';
      this.comeBackSaved = held && held.recoverySaved;
      var state = held && held.state;
      // Asked before the link's hold was taken, the page said 'elsewhere'.
      this.heldUnfinished = state === 'here';
      if (state === 'here') this.comeBack = held.atComputer ? 'here' : '';
      else if (state === 'elsewhere') this.comeBack = held.atComputer ? 'elsewhere' : held.codePage ? 'by-code' : 'at-computer';
      else this.comeBack = '';
    },
    comeBackTryAgain() { this.comeBack = 'asking'; return this.lookWhetherBack(); },
    // An answer that never comes is none.
    comeBackWithin(answer, ms) {
      return Promise.race([answer, new Promise(function (_, no) {
        setTimeout(function () { no(new Error('Couldn’t connect')); }, ms);
      })]);
    },
    // The page stands while the set-up goes on elsewhere: look again when one
    // comes back to it. A question they are in the middle of stays.
    async comeBackLooksAgain() {
      if (['at-computer', 'by-code', 'elsewhere', 'unknown'].indexOf(this.comeBack) !== -1) await this.lookWhetherBack();
    },
    comeBackSays(e) {
      // The key's part says what is wrong; a connection that broke has no words for a person.
      if (!e || !e.message || e.name === 'TypeError') return (window.AutonomyLine && window.AutonomyLine.unanswered(e)) || 'Couldn’t connect';
      return e.message;
    },
    comeBackTitle() {
      if (this.comeBack === 'here') return this.userName ? 'Welcome back, ' + this.userName + '.' : 'Welcome back.';
      if (this.comeBack === 'at-computer') return 'Continue on your computer';
      if (this.comeBack === 'by-code') return 'Set-up open in another browser';
      if (this.comeBack === 'elsewhere') return 'Set-up open in another browser';
      if (this.comeBack === 'code') return 'Your recovery code';
      if (this.comeBack === 'unknown') return 'Couldn’t connect';
      if (this.comeBack === 'start-again') {
        var address = this.comeBackAddress();
        return address ? 'Start again without ' + address + '?' : 'Start again?';
      }
      return '';
    },
    // The address as a person reads it; '' with "This computer only".
    comeBackAddress() {
      var st = this.reachStatus || this.reach || {};
      if (this.comeBackName === 'none' || !st.recorded || st.mode !== 'autonomy' || !st.origin) return '';
      try { return new URL(st.origin).hostname; } catch (e) { return ''; }
    },
    // At the address: a phone isn't the computer the set-up was begun on.
    // Only the sentence hangs on it.
    comeBackOnPhone() {
      try {
        return (navigator.userAgentData && navigator.userAgentData.mobile === true) ||
          (window.matchMedia('(pointer: coarse)').matches && window.matchMedia('(hover: none)').matches);
      } catch (e) { return false; }
    },
    // Known to be saved; and "maybe", when it wasn't said: whoever has a code
    // must find the button.
    comeBackCodeSaved() { return this.comeBackSaved === true; },
    comeBackCodeMaybe() { return this.comeBackSaved !== false; },

    goOn() { this.comeBack = ''; },
    // The way to a ready address is counted down only where that is seen.
    comeBackCountdown() {
      if (this.comeBack) this.stopHandoffCountdown();
      else if (this.reachLive()) this.startHandoffCountdown();
    },
    // Whether the network gives the address back is asked when the question
    // opens, which can take it a while; until it says so, it is lost.
    async askStartAgain() {
      this.comeBackError = '';
      this.comeBackName = 'stays';
      this.comeBack = 'start-again';
      try {
        var response = await fetch('/api/identity/unfinished/start-again', { cache: 'no-store', credentials: 'same-origin' });
        var said = response.ok ? await response.json() : {};
        if (said.name === 'free' || said.name === 'none') this.comeBackName = said.name;
      } catch (e) { /* lost, as it says */ }
    },
    askForCode() { this.comeBackFrom = this.comeBack; this.comeBackError = ''; this.comeBackCode = ''; this.comeBack = 'code'; },
    backFromHere() { this.comeBackError = ''; this.comeBackCode = ''; this.comeBack = this.comeBackFrom || 'elsewhere'; this.comeBackFrom = ''; },

    async useCode() {
      var code = (this.comeBackCode || '').trim();
      if (this.comeBackBusy) return;
      if (!code) { this.comeBackError = 'Enter your recovery code'; return; }
      this.comeBackBusy = true;
      this.comeBackError = '';
      try {
        await window.AutonomyOnboarding.resumeWithRecovery(code);
        this.comeBackCode = '';
        this.comeBack = '';
        await this.refresh();
      } catch (e) {
        this.comeBackError = this.comeBackSays(e);
      } finally { this.comeBackBusy = false; }
    },
    // Resolves once the dashboard has begun anew, which takes some seconds;
    // then everything of the one before goes from this page too.
    async startAgain() {
      if (this.comeBackBusy) return;
      this.comeBackBusy = true;
      this.comeBackError = '';
      try {
        await window.AutonomyOnboarding.restartUnfinished();
        location.replace('/welcome');
      } catch (e) {
        this.comeBackError = this.comeBackSays(e);
        this.comeBackBusy = false;
      }
    },
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = window.AutonomyWelcomeComeBack;
})();
