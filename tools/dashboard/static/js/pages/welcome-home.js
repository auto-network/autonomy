// Step 1 of the set-up, how one connects to the dashboard: the three ways, and
// on the network one address made of a name, a subdomain, a domain and this
// computer. The choice itself is welcome.js's (reachChoice, reachUnder,
// submitReach()); this is what stands on the screen.
//
// welcomeApp() takes this in with Object.assign.
(function () {
  'use strict';

  // An ending is a word and one of the network's domains: home + uni.lat.
  function word(ending) { return ending.slice(0, ending.indexOf('.')); }
  function base(ending) { return ending.slice(ending.indexOf('.') + 1); }

  window.AutonomyWelcomeHome = {
    homeKind: 'free',          // the tab: 'free', 'premium' or 'own'
    homePanel: '',             // 'premium': what it gives; 'later': chosen, and not sold yet; 'dns': the records of one's own domain
    homeOwn: '',               // one's own domain as typed, and the piece in front of it
    homeOwnWord: 'home',
    homeRecords: null,         // what the dashboard says of the records: {domain, records, state}
    homeRecordsAgain: null,
    homeLooks: 0,              // how often the records were asked for: every 30 s, for ten minutes
    homeUnasked: false,        // the last look got no answer: nothing is known of the records
    homeCopied: '',
    homeGone: false,           // the page was left
    homeFocus: '',             // the part of the address being edited: 'name', 'word', 'base', 'machine'

    homeBases() {
      return this.reachEndings().map(base).filter(function (b, i, all) { return all.indexOf(b) === i; });
    },
    homeBase() { return base(this.reachEnding()); },
    homeWord() { return word(this.reachEnding()); },
    homeWords(of) {
      var under = of || this.homeBase();
      return this.reachEndings().filter(function (e) { return base(e) === under; }).map(word);
    },
    homeMine() { return !!(this.names && this.names.mine); },
    // The address in its pieces; the one being edited is lit.
    homeParts() {
      var f = this.homeFocus, name = this.reachNameWanted(), own = this.homeKind === 'own';
      return [{ id: 'machine', text: (this.reachMachine || '').trim().toLowerCase() || 'home' }, { id: 'name', text: name || 'name', none: !name },
        { id: 'word', text: own ? this.homeOwnPart(this.homeOwnWord) || 'home' : this.homeWord() },
        { id: 'base', text: own ? this.homeOwnTyped() || 'example.com' : this.homeBase(), none: own && !this.homeOwnTyped() }]
        .map(function (p, i, all) { return Object.assign(p, { on: p.id === f, dot: i < all.length - 1 }); });
    },
    homeHalves() { var p = this.homeParts(); return [p.slice(0, 2), p.slice(2)]; },
    // ── one's own domain ──
    homeOwnPart(v) { return String(v || '').trim().toLowerCase(); },
    homeOwnTyped() { return this.homeOwnPart(this.homeOwn).replace(/^https?:\/\//, '').replace(/\/.*$/, '').replace(/\.$/, ''); },
    homeOwnOk() {
      var label = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/, all = [this.reachNameWanted(), this.homeOwnPart(this.homeOwnWord)].concat(this.homeOwnTyped().split('.'));
      return all.length >= 4 && all.every(function (p) { return label.test(p); });
    },
    // The name, the piece and the domain: what the two records hand over.
    homeOwnDomain() { return [this.reachNameWanted(), this.homeOwnPart(this.homeOwnWord), this.homeOwnTyped()].join('.'); },
    // The records' name as a DNS provider wants it: without the domain itself.
    homeOwnRoot() {
      var parts = this.homeOwnTyped().split('.'), two = parts.length > 2 && /^(co|com|org|net|gov|ac|edu)$/.test(parts[parts.length - 2]) && parts[parts.length - 1].length === 2;
      return parts.slice(two ? -3 : -2).join('.');
    },
    homeRecordName() { return this.homeOwnDomain().slice(0, -this.homeOwnRoot().length - 1); },
    // Asked again by itself until they are there, only while this page stands.
    async homeLookForRecords() {
      if (this.homeRecordsAgain) clearTimeout(this.homeRecordsAgain);
      this.homeRecordsAgain = null;
      // Nobody is looking: asked when the page is seen again.
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        document.addEventListener('visibilitychange', () => { if (this.homePanel === 'dns' && !this.homeRecordsStopped()) this.homeLookForRecords(); }, { once: true });
        return;
      }
      this.homeLooks += 1;
      var domain = this.homeOwnDomain(), answer = null;
      if (this.homeRecords && this.homeRecords.domain !== domain) this.homeRecords = null;
      this.homeKeepOwn(true);
      try {
        var response = await fetch('/api/network/remote-access/own-domain', { method: 'POST', cache: 'no-store',
          headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ domain: domain }) });
        answer = await response.json().catch(function () { return null; });
        if (!response.ok) answer = null;
      } catch (e) { /* asked again */ }
      if (this.homePanel !== 'dns' || this.homeOwnDomain() !== domain) return;
      if (answer) this.homeRecords = answer;
      this.homeUnasked = !answer || answer.state === 'unknown' || answer.state === 'not_asked';
      if ((!answer || answer.state !== 'found') && this.homeLooks < 20) this.homeRecordsAgain = setTimeout(() => this.homeLookForRecords(), 30000);
    },
    homeRecordsStopped() { return this.homeLooks >= 20 && !(this.homeRecords && this.homeRecords.state === 'found'); },
    homeCheckAgain() { this.homeLooks = 0; return this.homeLookForRecords(); },
    homeRecordsSay() {
      var s = this.homeRecords && this.homeRecords.state;
      if (this.homeUnasked) return 'Couldn\u2019t reach auto.network';
      return s === 'found' ? 'Records found' : s === 'owned_elsewhere' ? 'Domain already in use' : 'Checking for your records\u2026';
    },
    async homeCopy(value) {
      try { await navigator.clipboard.writeText(value); this.homeCopied = value; } catch (e) { /* it stands there to be selected */ }
    },
    // DNS can take a while: a page loaded anew stands at the records again.
    _ownKey() { return 'autonomy.welcome.own-domain:' + location.host; },
    homeKeepOwn(keep) {
      try {
        if (!keep) localStorage.removeItem(this._ownKey());
        else localStorage.setItem(this._ownKey(), JSON.stringify([this.reachName, this.homeOwnWord, this.homeOwn, this.reachMachine]));
      } catch (e) { /* typed again */ }
    },
    homeTakeUpOwn() {
      var kept = null;
      try { kept = JSON.parse(localStorage.getItem(this._ownKey()) || 'null'); } catch (e) { /* none */ }
      if (!Array.isArray(kept) || kept.length !== 4 || !kept.every(function (v) { return typeof v === 'string'; })) return;
      this.reachName = kept[0]; this.homeOwnWord = kept[1]; this.homeOwn = kept[2]; this.reachMachine = kept[3];
      this.reachNameTyped = true;
      this.reachChoice = 'autonomy'; this.homeKind = 'own'; this.homePanel = 'dns';
      this.checkReachMachine();
    },
    // What is known of the name, in the box with the address.
    homeSays() {
      if (this.homeKind === 'own') return this.reachMachineText();
      var c = this.reachNameCheck;
      if (this.reachMachineText()) return this.reachMachineText();
      // Always one line: what stands below never moves under a finger.
      if (!this.reachNameWanted() || !c || c.state === 'not_asked') return 'Public';
      return c.state === 'free' ? 'Available \u00b7 Public' : this.reachNameText();
    },
    homeTone() { return this.homeKind === 'own' && !this.reachMachineText() ? '' : this.reachMachineText() ? 'bad' : this.reachNameTone(); },
    // The ending a domain begins with: the word chosen already, else home.
    homeEnding(of) {
      var words = this.homeWords(of), now = this.reachEndings().indexOf(this.reachUnder) >= 0 ? this.homeWord() : 'home';
      return (words.indexOf(now) >= 0 ? now : words[0]) + '.' + of;
    },
    // Which screen: 'way', 'wait', 'address', 'premium', 'later', 'vpn' or 'local'.
    homeScreen() {
      if (!this.reachChoice) return 'way';
      if (this.reachChoice !== 'autonomy') return this.reachChoice === 'local' ? 'local' : 'vpn';
      if (this.homePanel) return this.homePanel;
      return this.names ? 'address' : 'wait';
    },
    // Which domains there are is known before the address is drawn.
    async homeWay(way) {
      this.reachError = '';
      this.homeKind = 'free';
      this.homePanel = '';
      this.reachChoice = way;
      this.walkTop();
      // They were asked for while the name was typed. Without an answer nothing
      // is shown that looks like one: it is asked again until the dashboard is back.
      while (way === 'autonomy' && !this.names && this.reachChoice === way && !this.homeGone) {
        await this.loadNames();
        if (this.names) break;
        await new Promise((go) => (this.later || setTimeout)(go, 2000));
      }
      if (this.reachChoice !== way) return;
      var begins = way === 'autonomy' && this.homeBegins();
      if (begins) this.chooseEnding(begins);
    },
    // Until they choose, the address stands under home, where the network has
    // it; '' when it does already, or they have chosen, or have an address.
    homeBegins() {
      if (this.reachEndings().indexOf(this.reachUnder) >= 0 || this.homeMine()) return '';
      var begins = this.homeEnding(this.homeBase());
      return begins !== this.reachEnding() ? begins : '';
    },
    homeTab(kind) {
      if (kind === 'premium') { this.homePanel = 'premium'; this.walkTop(); return; }
      this.homeKind = kind;
    },
    homeFree() { this.homeKind = 'free'; this.homePanel = ''; this.homeKeepOwn(false); this.walkTop(); },
    // One step back, by the arrow at the top: out of a page of its own to the
    // address, and from there to the three ways.
    homeStepBack() {
      if (this.reachBusy || !this.homePanel) return this.homeBack();
      this.homePanel = '';
      this.homeKeepOwn(false);
      this.reachError = '';
    },
    homeBack() {
      if (this.reachBusy) return;
      this.reachError = '';
      this.homePanel = '';
      this.homeKeepOwn(false);
      this.reachChoice = '';
    },
  };
})();
