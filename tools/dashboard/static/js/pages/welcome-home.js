// "Let's find your dashboard a home" (step 2 of the set-up): one choice on
// each screen. A choice made moves up into the trail at the top, and only what
// matters for it stands beneath. The choice itself is welcome.js's
// (reachChoice, reachUnder, submitReach()); this is the way through it.
//
// welcomeApp() takes this in with Object.assign.
(function () {
  'use strict';

  var WAYS = { autonomy: 'Autonomy Network', tailscale: 'Tailscale / Private VPN', local: 'Local machine only' };
  var KINDS = { free: 'Free', premium: 'Premium', custom: 'Custom' };
  function calm() { return !window.matchMedia || window.matchMedia('(prefers-reduced-motion: reduce)').matches; }
  // An ending is a word and one of the network's domains: home + uni.lat.
  function word(ending) { return ending.slice(0, ending.indexOf('.')); }
  function base(ending) { return ending.slice(ending.indexOf('.') + 1); }

  window.AutonomyWelcomeHome = {
    homeKind: 'free',          // 'free', 'premium' or 'custom', looked at on one screen
    homeKindPicked: false,
    homeBasePicked: false,
    homeLooked: false,        // the domains were asked for since the network was chosen

    homeBases() {
      return this.reachEndings().map(base).filter(function (b, i, all) { return all.indexOf(b) === i; });
    },
    homeBase() { return base(this.reachEnding()); },
    homeWord() { return word(this.reachEnding()); },
    homeWords(of) {
      var under = of || this.homeBase();
      return this.reachEndings().filter(function (e) { return base(e) === under; }).map(word);
    },
    // The address in its pieces, so that a line never breaks inside a domain.
    homeAddressParts() {
      var whole = this.reachNameAddress(), end = this.homeBase();
      if (!whole) return [];
      return whole.slice(0, -end.length - 1).split('.').map(function (p) { return p + '.'; }).concat(end);
    },
    // The ending a domain begins with: the word chosen already, else home.
    homeEnding(of) {
      var words = this.homeWords(of), now = this.reachUnder ? this.homeWord() : 'home';
      return (words.indexOf(now) >= 0 ? now : words[0]) + '.' + of;
    },
    // Which screen: 'way', 'kind', 'wait', 'domain', 'name', 'vpn' or 'local'. With one domain,
    // or a name they have already, there is no domain to choose.
    homeScreen() {
      if (!this.reachChoice) return 'way';
      if (this.reachChoice !== 'autonomy') return this.reachChoice === 'local' ? 'local' : 'vpn';
      if (!this.homeKindPicked && !(this.names && this.names.mine)) return 'kind';
      if (!this.names && !this.homeLooked) return 'wait';
      return this.homeBasePicked || this.homeBases().length < 2 || (this.names && this.names.mine) ? 'name' : 'domain';
    },
    homeTitle() {
      return { way: 'Let\u2019s find your dashboard a home', kind: 'What kind of address?', wait: 'Which domain?', domain: 'Which domain?', name: 'Choose your name',
        vpn: 'Your address in the private network', local: this.onItsComputer() ? 'Your dashboard lives on this computer' : 'Your dashboard lives on the computer it runs on' }[this.homeScreen()];
    },
    homeTrail() {
      if (this.reachChosen() || !this.reachChoice) return [];
      var trail = [{ id: 'way', label: WAYS[this.reachChoice] }];
      if (this.reachChoice === 'autonomy' && this.homeKindPicked) trail.push({ id: 'kind', label: KINDS[this.homeKind] });
      if (this.homeScreen() === 'name' && this.homeBases().length > 1) trail.push({ id: 'domain', label: this.homeBase() });
      return trail;
    },
    homeWay(way, event) {
      this.reachError = '';
      this.homeKindPicked = this.homeBasePicked = false;
      this._homeMoves(event, () => { this.reachChoice = way; });
    },
    // The address an example shows, without this computer's name.
    homeExample() {
      var name = this.reachNameWanted() || 'your-name', bases = this.homeBases();
      if (this.homeKind === 'custom') return 'home.your-domain.com';
      // A premium name stands right under a domain of ours other than the network's own.
      return name + '.' + (this.homeKind === 'premium' ? bases[1] || bases[0] : this.homeEnding(bases[0]));
    },
    // Premium names and domains of one's own can't be had in the set-up: both
    // go on with a free address, and the screen says so before the tap.
    async homeKindChosen(event) {
      this.reachError = '';
      this.homeLooked = false;
      this._homeMoves(event, () => { this.homeKind = 'free'; this.homeKindPicked = true; });
      // Which domains there are decides the next screen: known first.
      if (!this.names) { await this.loadNames(); this.homeLooked = true; }
    },
    homeDomain(of, event) {
      this.reachError = '';
      this._homeMoves(event, () => { this.chooseEnding(this.homeEnding(of)); this.homeBasePicked = true; });
    },
    homeBack(to) {
      if (this.reachBusy || (to === 'domain' && this.names && this.names.mine)) return;
      this.reachError = '';
      this.homeBasePicked = false;
      if (to !== 'domain') this.homeKindPicked = false;
      if (to === 'way') this.reachChoice = '';
    },
    // The tapped choice flies up to its place in the trail. Without movement,
    // or where it can't be drawn, it simply stands there.
    _homeMoves(event, change) {
      var from = event && event.currentTarget, at = from && from.getBoundingClientRect ? from.getBoundingClientRect() : null;
      change();
      if (!at || calm() || !document.body || !document.body.animate) return;
      setTimeout(function () {
        var places = document.querySelectorAll('[data-testid="welcome-home-trail"] button'), place = places[places.length - 1];
        var below = document.querySelector('[data-testid="welcome-home-screen"]');
        if (!place) return;
        var to = place.getBoundingClientRect(), flies = document.createElement('div');
        flies.className = 'home-flies'; flies.textContent = place.textContent; flies.setAttribute('aria-hidden', 'true');
        (place.closest('.welcome') || document.body).appendChild(flies);
        place.style.visibility = 'hidden';
        var box = function (r) { return { left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px' }; };
        var ends = function () { flies.remove(); place.style.visibility = ''; };
        var move = flies.animate([box(at), box(to)], { duration: 380, easing: 'cubic-bezier(.3,.8,.25,1)', fill: 'forwards' });
        move.onfinish = move.oncancel = ends;
        if (below) below.animate([{ opacity: 0, transform: 'scale(.95) translateY(22px)' }, { opacity: 1, transform: 'none' }],
          { duration: 380, delay: 70, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'backwards' });
      }, 30);
    },
  };
})();
