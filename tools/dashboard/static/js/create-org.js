/* Create-organization screen (bead auto-yn5yn).
 *
 * The dedicated create-org surface per the approved Design Studio design
 * fe06a4a3 (rev 2bed959b) — NOT the retired C1 identity ceremony. Two
 * entries: the Get-started Organizations step, and any chrome caller via
 * window.AutonomyCreateOrg.open(). Markup mirrors the design byte-for-byte
 * where it can: same Tailwind utilities, same copy, same data-testids.
 *
 * The mark's color derives ONCE when a name first appears and is then
 * pinned; a manual swatch pick or icon upload always wins and is never
 * re-derived (operator ruling, design rev 5).
 */
(function () {
  'use strict';

  var ORG_PALETTE = ['#6C63FF', '#0EA5E9', '#10B981', '#F59E0B', '#EC4899', '#8B5CF6'];
  // The colours to choose from: the derived ones and one more (a derived
  // colour stays what it was for every name).
  var ORG_SWATCHES = ORG_PALETTE.concat(['#EF4444']);

  // ── pure derivations (unit-tested in Node) ─────────────────────────

  function deriveOrgSlug(name) {
    return (name || '').toLowerCase().trim()
      .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40);
  }

  function deriveOrgInitial(name) {
    var n = (name || '').trim();
    return n ? n.charAt(0).toUpperCase() : '';
  }

  function deriveOrgColor(name) {
    var h = 0, s = (name || '');
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return ORG_PALETTE[h % ORG_PALETTE.length];
  }

  // ── state ──────────────────────────────────────────────────────────

  var S = null;   // {entry, phase, name, color, icon, pickerOpen, busy, error}

  function _esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;',
               '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // ── markup (design fe06a4a3/2bed959b, verbatim classes + copy) ─────

  var _ICON_PENCIL =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" ' +
    'class="w-4 h-4 absolute inset-0 m-auto opacity-0 group-hover:opacity-100 transition-opacity drop-shadow">' +
    '<path d="M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';

  var _ICON_UPLOAD =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round" class="w-4 h-4 text-indigo-400" aria-hidden="true">' +
    '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/></svg>';

  var _MARK = (typeof window !== 'undefined' && window.AUTONOMY_MARK) || '';

  function _swatchesHtml() {
    return ORG_SWATCHES.map(function (c) {
      return '<button type="button" data-color="' + c + '" data-testid="create-org-swatch" ' +
        'aria-pressed="' + (c === S.color && !S.icon ? 'true' : 'false') + '" ' +
        'class="w-8 h-8 rounded-lg focus:outline-none focus:ring-2 focus:ring-white/70' +
        (c === S.color ? ' ring-2 ring-white' : '') + '" ' +
        'style="background:' + c + '" aria-label="Use color ' + c + '"></button>';
    }).join('');
  }

  // Its icon, under the name and always in view: the
  // first letter on one of seven colours, or a picture of one's own; stored
  // with the organization (identity color and favicon).
  function _pickerHtml() {
    return '<div id="create-org-mark-picker" data-testid="create-org-mark-picker" class="ob-iconrow">' +
      '<p class="ob-label">Its icon</p>' +
      '<div class="ob-iconpick"><div class="flex gap-2 flex-wrap" id="create-org-swatches">' + _swatchesHtml() + '</div>' +
      '<label class="ob-link ob-iconup" data-testid="create-org-icon-upload">' +
      '<span>Use a picture&hellip;</span>' +
      '<input type="file" accept="image/*" class="hidden" id="create-org-icon-input"></label>' +
      (S.icon ? '<button type="button" id="create-org-icon-remove" data-testid="create-org-icon-remove" ' +
        'class="ob-link">Remove the picture</button>' : '') +
      '</div></div>';
  }

  function _markHtml() {
    var initial = deriveOrgInitial(S.name);
    if (!initial) return '';
    var inner = S.icon
      ? '<img src="' + _esc(S.icon) + '" class="w-full h-full object-cover" alt="">'
      : '<span class="group-hover:opacity-25 transition-opacity">' + _esc(initial) + '</span>';
    return '<button type="button" id="create-org-mark" data-testid="create-org-mark" ' +
      'class="w-11 h-11 rounded-lg flex items-center justify-center font-bold text-base flex-shrink-0 ' +
      'text-white relative group overflow-hidden focus:outline-none focus:ring-2 focus:ring-indigo-500" ' +
      (S.icon ? '' : 'style="background:' + S.color + '" ') +
      'title="Use a picture" aria-label="Its icon: use a picture" ' + '>' +
      inner + _ICON_PENCIL + '</button>';
  }

  // The merged design's look (bead auto-4cjye): ob-* classes from
  // static/css/onboarding.css. What an organization can do is told after it
  // exists (the deck in _doneHtml), so the form asks only for the name.
  // What an organization can do, told before creating one: the page has
  // the room, and somebody deciding needs it. The deck after Create carries
  // the same four.
  var _ORG_FEATURES = [
    ['M9 8a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM3 19c.8-3.2 3.2-5 6-5s5.2 1.8 6 5M16 5.5a3 3 0 0 1 0 5.5M18 14.5c1.6.7 2.6 2.3 3 4.5', 0],
    ['M6 3h8l4 4v14H6zM14 3v4h4M9.5 15.5l5-3M9.5 12.5l5 3', 1],
    ['M4 5h16v11H9l-5 4zM9 10h6', 2],
    ['M5 4h11l3 3v13H5zM9 9h6M9 13h6M9 17h3', 3],
  ];
  function _orgFeaturesHtml() {
    return '<div class="co-feats" data-testid="create-org-features">' + _ORG_FEATURES.map(function (f) {
      var pane = _ORG_SLIDES[f[1]];
      return '<div class="co-feat"><span class="co-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
        'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + f[0] + '"/></svg></span>' +
        '<div><b>' + pane[0] + '</b><span>' + pane[1] + '</span></div></div>';
    }).join('') + '</div>';
  }

  // The title names in turn what an organization can be, and ends where it
  // began. All the words lie in one place as wide as the widest, so nothing
  // moves; a screen reader hears one title that stays.
  var _KINDS = ['organization', 'team', 'group', 'club', 'family', 'company', 'community'];
  var _KIND_MS = 2000;
  function _titleHtml() {
    return '<h1 class="ob-title" data-testid="create-org-title" aria-label="For your organization">' +
      '<span aria-hidden="true">For your <span class="co-kinds">' + _KINDS.map(function (kind, i) {
        return '<span' + (i === (S.kind || 0) ? ' class="on"' : '') + '>' + kind + '</span>';
      }).join('') + '</span></span></h1>';
  }
  // Once round. It stands still from the first letter that is typed on, also
  // when the form is drawn again, and where less motion is asked for.
  function _turnTitle(overlay) {
    var words = overlay.querySelectorAll('.co-kinds > span');
    if (!words.length || S.kindStays || !window.matchMedia || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var mine = S;
    setTimeout(function next() {
      if (S !== mine || S.kindStays || !overlay.isConnected) return;
      var was = S.kind || 0;
      S.kind = (was + 1) % words.length;
      words.forEach(function (word, i) {
        word.className = i === S.kind ? 'on' : i === was ? 'was' : '';
      });
      if (S.kind) setTimeout(next, _KIND_MS); else S.kindStays = true;
    }, _KIND_MS);
  }

  function _formHtml() {
    return _titleHtml() +
      _orgFeaturesHtml() +
      '<label class="ob-label" for="create-org-name">Short and sweet</label>' +
      '<div class="ob-namerow" id="create-org-namerow">' +
      '<span id="create-org-markslot" class="contents">' + _markHtml() + '</span>' +
      '<input id="create-org-name" data-testid="create-org-name" type="text" autocomplete="off" maxlength="45" ' +
      'aria-label="Name of the organization" class="ob-field" value="' + _esc(S.name) + '"' + (S.founding ? ' readonly' : '') + '>' +
      '</div>' +
      '<span id="create-org-pickerslot" class="contents">' + (S.founding ? '' : _pickerHtml()) + '</span>' +
      '<p id="create-org-error" data-testid="create-org-error" class="ob-error' +
      (S.error ? '' : ' hidden') + '">' + _esc(S.error || '') + '</p>' + _detailHtml() +
      '<div class="ob-actions">' +
      '<button type="button" id="create-org-submit" data-testid="create-org-submit" class="ob-btn"' +
      (S.busy || !deriveOrgSlug(S.name) ? ' disabled' : '') + '>' +
      (S.busy ? 'Creating&hellip;' : S.founding ? 'Try again' : 'Create') + '</button>' +
      '<button type="button" id="create-org-dismiss" data-testid="create-org-dismiss" class="ob-link ob-secondary">' +
      (S.entry === 'onboarding' ? 'Later' : 'Not now') + '</button></div>';
  }

  // What the new organization can do, in the person's terms: a bare
  // status ("registered") would not tell them what it means for them. A
  // founded organization that is not connected keeps working on this computer and offers the one
  // action that lets people join from anywhere (auto-2vseu).
  function renderSetupStatus(setup) {
    if (!setup) return '';
    // Connected: nothing more to say; the page before Create told what an
    // organization can do (operator, Mac run 5).
    if (setup.ready) return '';
    var steps = (setup.failed || []).map(function (f) {
      return _esc(f.step) + ' (' + _esc(f.error || 'failed') + ')';
    }).join('; ');
    var bound = setup.failed && setup.failed.length &&
      setup.failed.every(function (f) { return f.step !== 'registration'; });
    var detail = steps ? '<details class="ob-tech"><summary>Technical detail</summary>' +
      '<div>' + steps + '</div></details>' : '';
    if (bound) {
      return '<div data-testid="create-org-unregistered">' +
        detail +
        '<p style="margin:12px 0 0"><button type="button" id="create-org-register" data-testid="create-org-register" ' +
        'class="ob-btn ghost">Finish setup</button></p></div>';
    }
    return '<div data-testid="create-org-unregistered">' +
      '<p class="ob-p">Connect it so the people you invite can join from anywhere.</p>' + detail +
      '<p style="margin:12px 0 0"><button type="button" id="create-org-register" data-testid="create-org-register" ' +
      'class="ob-btn ghost">Connect</button></p></div>';
  }

  // A creation that stopped: what it means for the person; the step and its
  // reason are words for us and sit under Technical detail. Once the store
  // step is done an unfinished organization is there and its name is taken.
  function _partly(e) {
    var progress = e && e.progress;
    return !!progress && progress.succeeded.indexOf('store') >= 0;
  }
  function foundingErrorText(e, name) {
    if (e && e.status === 409) {
      return 'Name taken\nChoose another name';
    }
    if (_partly(e)) {
      return 'Organization not finished';
    }
    if (e && e.progress) return 'Couldn\u2019t create the organization';
    return (typeof window !== 'undefined' && window.AutonomyLine && window.AutonomyLine.unanswered(e)) || (e && e.message) || 'Couldn\u2019t create the organization';
  }
  function foundingErrorDetail(e) {
    var progress = e && e.progress;
    if (!progress) return '';
    return progress.failed.error + '. Done: ' + (progress.succeeded.join(', ') || 'nothing yet') + '.';
  }
  function _detailHtml() {
    return S.errorDetail ? '<details class="ob-tech" data-testid="create-org-error-detail"><summary>Technical detail</summary><div>' +
      _esc(S.errorDetail) + '</div></details>' : '';
  }

  // What an organization can do (operator, Mac run 4, moved before Create
  // in run 5): shown on the create page, so the page after Create is only
  // "<name> is ready" and Continue back to onboarding.
  var _ORG_SLIDES = [
    ['Invite members', 'Everyone keeps their own space and shares what they choose.'],
    ['Share what you make', 'Notes, slides, designs and folders, shared and synchronized between every computer.'],
    ['Agents that work together', 'Your agents share skills and hand work to each other.'],
    ['Knowledge that grows', 'Agents adapt and learn from your preferences and past experiences in your knowledge graph.'],
  ];

  function _doneHtml() {
    var markInner = S.icon
      ? '<img src="' + _esc(S.icon) + '" alt="">'
      : '<span>' + _esc(deriveOrgInitial(S.name)) + '</span>';
    return '<div data-testid="create-org-success">' +
      '<div class="ob-namerow">' +
      '<span class="ob-orgmark"' + (S.icon ? '' : ' style="background:' + S.color + '"') + ' aria-hidden="true">' + markInner + '</span>' +
      '<h1 class="ob-title" style="margin:0">' + _esc(S.name) + ' is ready</h1></div>' +
      renderSetupStatus(S.setup) +
      '<div class="ob-actions">' +
      '<button type="button" id="create-org-finish" data-testid="create-org-finish" class="ob-btn">Continue</button>' +
      '</div></div>';
  }

  // ── rendering ──────────────────────────────────────────────────────
  //
  // Full render happens on phase changes only. Keystrokes touch just the
  // mark slot and the submit button, so the input never loses focus.

  function _render() {
    var existing = document.getElementById('create-org');
    if (existing) existing.remove();
    if (!S) return;
    var overlay = document.createElement('div');
    overlay.id = 'create-org';
    overlay.setAttribute('data-testid', 'create-org');
    overlay.setAttribute('data-phase', S.phase);
    overlay.className = 'ob-theme';
    overlay.innerHTML =
      '<div class="ob-screen">' +
      '<div class="ob-top"><span class="ob-imprint">' + _MARK + ' Autonomy</span>' + (S.count ? '<span class="wk-count">' + _esc(S.count) + '</span>' : '') + '</div>' +
      '<div class="ob-body">' +
      (S.phase === 'form' ? _formHtml() : _doneHtml()) +
      '</div></div>';
    document.body.appendChild(overlay);
    _wire(overlay);
    _turnTitle(overlay);
  }

  function _updateMark() {
    var slot = document.getElementById('create-org-markslot');
    if (slot) slot.innerHTML = _markHtml();
    var submit = document.getElementById('create-org-submit');
    if (submit) submit.disabled = S.busy || !deriveOrgSlug(S.name);
    _wireMark();
  }

  function _updatePicker() {
    var slot = document.getElementById('create-org-pickerslot');
    if (slot) slot.innerHTML = S.founding ? '' : _pickerHtml();
    _wirePicker();
    _updateMark();
  }

  function _setError(message) {
    S.error = message || '';
    var el = document.getElementById('create-org-error');
    if (el) {
      el.textContent = S.error;
      el.classList.toggle('hidden', !S.error);
    }
  }

  // ── wiring ─────────────────────────────────────────────────────────

  function _wireMark() {
    var mark = document.getElementById('create-org-mark');
    if (mark) {
      // The mark beside the name: a tap chooses a picture, as 'Use a picture…' does.
      mark.addEventListener('click', function (event) {
        event.stopPropagation();
        var input = document.getElementById('create-org-icon-input');
        if (input) input.click();
      });
    }
  }

  function _wirePicker() {
    var picker = document.getElementById('create-org-mark-picker');
    if (!picker) return;
    picker.addEventListener('click', function (event) { event.stopPropagation(); });
    picker.querySelectorAll('[data-testid=create-org-swatch]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        S.color = btn.getAttribute('data-color');   // manual pick: pinned for good
        S.pickerOpen = false;
        _updatePicker();
      });
    });
    var input = document.getElementById('create-org-icon-input');
    if (input) {
      input.addEventListener('change', function () {
        var file = input.files && input.files[0];
        if (!file) return;
        var reader = new FileReader();
        reader.onload = function (e) {
          S.icon = e.target.result;
          S.pickerOpen = false;
          _updatePicker();
        };
        reader.readAsDataURL(file);
      });
    }
    var remove = document.getElementById('create-org-icon-remove');
    if (remove) {
      remove.addEventListener('click', function () {
        S.icon = '';
        S.pickerOpen = false;
        _updatePicker();
      });
    }
  }

  async function _submit() {
    if (S.busy) return;
    var slug = deriveOrgSlug(S.name);
    if (!slug) return;
    S.busy = true;
    S.errorDetail = '';
    _setError('');
    var submit = document.getElementById('create-org-submit');
    if (submit) { submit.disabled = true; submit.innerHTML = 'Creating&hellip;'; }
    try {
      var identity = { name: S.name.trim(), color: S.color, type: 'shared' };
      if (S.icon) identity.favicon = S.icon;
      var ceremony = S.ceremony ? [S.ceremony, S.ceremony] : await Promise.all([
        import('./ceremony/founding.js'),
        import('./ceremony/open-root.js'),
      ]);
      var created = await ceremony[0].createOrganization({
        slug: slug,
        type: 'shared',
        identity: identity,
        openRoot: ceremony[1].openRoot,
        transport: { fetch: function (route, options) { return fetch(route, options); } },
        resume: S.founding || null,
        // Registered as well only for someone who said yes before; otherwise
        // it stays on this computer until an invitation or a link needs it.
        register: await window.AutonomyRegistry.saidYes(),
        onRegistering: function () { if (submit) submit.innerHTML = 'Registering&hellip;'; },
      });
      S.founding = null;
      S.setup = created.setup;
      S.slug = slug;
      S.orgId = created.org.id;
      S.busy = false;
      window.dispatchEvent(new Event('autonomy:orgs-changed'));
      // Connected: nothing more to show, back to onboarding. Not connected:
      // the page offers Connect, the one thing left to do (copy rubric #1).
      if (created.setup && created.setup.ready) { close(); return; }
      S.phase = 'done';
      _render();
    } catch (e) {
      S.busy = false;
      S.founding = (e && e.founding) || null;
      if (submit) { submit.disabled = false; submit.innerHTML = 'Create'; }
      S.errorDetail = foundingErrorDetail(e);
      S.error = foundingErrorText(e, S.name.trim());
      _render();
    }
  }

  async function _retryRegistration() {
    var button = document.getElementById('create-org-register');
    if (button) { button.disabled = true; button.textContent = 'Registering\u2026'; }
    try {
      var ceremony = await Promise.all([
        import('./ceremony/founding.js'),
        import('./ceremony/open-root.js'),
      ]);
      var result = await ceremony[0].registerFoundedOrganizationLater({
        org: S.slug, orgId: S.orgId, openRoot: ceremony[1].openRoot,
        transport: { fetch: function (route, options) { return fetch(route, options); } },
      });
      S.setup = result.setup;
    } catch (e) {
      S.setup = { ready: false, failed: [{ org: S.slug, step: 'registration', error: e.message || String(e) }] };
    }
    _render();
  }

  function _dismiss() {
    // 'Later' / 'Not now': the org was NOT created. The organization step
    // lives on the Welcome page (auto-ft7nt), which stays beneath this
    // screen, so closing returns there.
    close();
  }

  function _finish() {
    // 'Finish' / 'Close' on the created page: the org exists — the flow
    // is COMPLETE. Never reopen the Organizations step, which would
    // offer creation again (Codex attack finding 1).
    close();
  }

  function _wire(overlay) {
    _wireMark();
    _wirePicker();
    var name = document.getElementById('create-org-name');
    if (name) {
      name.addEventListener('input', function () {
        S.name = name.value;
        S.kindStays = true;
        if (S.name.trim() && !S.color) { S.color = deriveOrgColor(S.name); _updatePicker(); }  // pin once, and show it chosen
        _updateMark();
      });
      name.focus();
    }
    var on = function (id, fn) {
      var el = document.getElementById(id);
      if (el) el.addEventListener('click', fn);
    };
    on('create-org-dismiss', _dismiss);
    on('create-org-submit', _submit);
    on('create-org-finish', _finish);
    on('create-org-register', _retryRegistration);
    overlay.addEventListener('click', function (event) {
      if (S && S.pickerOpen && !event.target.closest('#create-org-mark-picker')) {
        S.pickerOpen = false;
        _updatePicker();
      }
    });
  }

  if (typeof document !== 'undefined') {
    document.addEventListener('keydown', function (event) {
      if (event.key !== 'Escape' || !S) return;
      if (S.pickerOpen) {
        S.pickerOpen = false;
        _updatePicker();
      } else if (S.phase === 'form') {
        _dismiss();
      } else {
        _finish();
      }
    });
  }

  // ── public API ─────────────────────────────────────────────────────

  function open(opts) {
    opts = opts || {};
    S = { entry: opts.entry === 'onboarding' ? 'onboarding' : 'standalone',
          count: opts.count || '',      // where the set-up stands, as its other pages say it
          phase: 'form', name: '', color: '', icon: '',
          pickerOpen: false, busy: false, error: '',
          // {createOrganization, openRoot}: the founding ceremony, injected
          // only by screen tests (as org-create-central-approval.js takes
          // it); absent, the real modules are imported at submit.
          ceremony: opts.ceremony || null };
    _render();
  }

  function close() {
    // Abandoning a founding that stopped after registration drops its root
    // (auto-awyxd: the accepted cost).
    if (S && S.founding) {
      var f = S.founding;
      if (f.opened && f.opened.seed && f.opened.seed.fill) f.opened.seed.fill(0);
      if (f.opened) f.opened.signingKey = null;
      if (f.generated) f.generated.rootSigningKey = null;
      f.discarded = true;
    }
    S = null;
    var el = document.getElementById('create-org');
    if (el) el.remove();
  }

  if (typeof window !== 'undefined') {
    window.AutonomyCreateOrg = {
      open: open,
      close: close,
      _internals: {
        deriveOrgSlug: deriveOrgSlug,
        deriveOrgInitial: deriveOrgInitial,
        deriveOrgColor: deriveOrgColor,
        renderSetupStatus: renderSetupStatus,
        state: function () { return S; },
      },
    };
  }

  if (typeof module === 'object' && module.exports) {
    module.exports = { deriveOrgSlug: deriveOrgSlug,
                      deriveOrgInitial: deriveOrgInitial,
                      deriveOrgColor: deriveOrgColor,
                      renderSetupStatus: renderSetupStatus,
                      foundingErrorText: foundingErrorText, foundingErrorDetail: foundingErrorDetail };
  }
})();
