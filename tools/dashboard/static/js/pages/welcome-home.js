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
    homePanel: '',             // 'premium': what it gives; 'later': chosen, and not sold yet
    homeFocus: '',             // the part of the address being edited: 'name', 'word', 'base', 'machine'
    homeLooked: false,         // the domains were asked for since the network was chosen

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
      var f = this.homeFocus, name = this.reachNameWanted();
      return [{ id: 'machine', text: (this.reachMachine || '').trim().toLowerCase() || 'home' }, { id: 'name', text: name || 'name', none: !name },
        { id: 'word', text: this.homeWord() }, { id: 'base', text: this.homeBase() }]
        .map(function (p, i, all) { return Object.assign(p, { on: p.id === f, dot: i < all.length - 1 }); });
    },
    // What is known of the name, in the box with the address.
    homeSays() {
      var c = this.reachNameCheck;
      if (!this.reachNameWanted() || !c || c.state === 'not_asked') return this.reachMachineText();
      return this.reachMachineText() || (c.state === 'free' ? 'Available' : this.reachNameText());
    },
    homeTone() { return this.reachMachineText() ? 'bad' : this.reachNameTone(); },
    // The ending a domain begins with: the word chosen already, else home.
    homeEnding(of) {
      var words = this.homeWords(of), now = this.reachUnder ? this.homeWord() : 'home';
      return (words.indexOf(now) >= 0 ? now : words[0]) + '.' + of;
    },
    // Which screen: 'way', 'wait', 'address', 'premium', 'later', 'vpn' or 'local'.
    homeScreen() {
      if (!this.reachChoice) return 'way';
      if (this.reachChoice !== 'autonomy') return this.reachChoice === 'local' ? 'local' : 'vpn';
      if (this.homePanel) return this.homePanel;
      return !this.names && !this.homeLooked ? 'wait' : 'address';
    },
    homeWayLabel() {
      return { autonomy: 'Autonomy Network', tailscale: 'Tailscale / Private VPN', local: 'Local machine only' }[this.reachChoice] || '';
    },
    // Which domains there are is known before the address is drawn.
    async homeWay(way) {
      this.reachError = '';
      this.homeKind = 'free';
      this.homePanel = '';
      this.homeLooked = false;
      this.reachChoice = way;
      this.walkTop();
      if (way === 'autonomy' && !this.names) { await this.loadNames(); this.homeLooked = true; }
      // It begins with home, where the network has it.
      if (way === 'autonomy' && !this.reachUnder && !this.homeMine()) {
        var begins = this.homeEnding(this.homeBase());
        if (begins !== this.reachEnding()) this.chooseEnding(begins);
      }
    },
    homeTab(kind) {
      if (kind === 'premium') { this.homePanel = 'premium'; this.walkTop(); return; }
      this.homeKind = kind;
    },
    homeFree() { this.homeKind = 'free'; this.homePanel = ''; this.walkTop(); },
    homeBack() {
      if (this.reachBusy) return;
      this.reachError = '';
      this.homePanel = '';
      this.reachChoice = '';
    },
  };
})();
