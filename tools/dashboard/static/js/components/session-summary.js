/* Session summary view — the session's own overview, rendered by the
 * librarian (tools/summaryview, plugin `summary`), shown beside or instead of
 * the turn view.
 *
 * Mixed into sessionViewerPage (session-viewer.js). Layout:
 *   - phone / narrow: the summary REPLACES the transcript (flip);
 *   - wide desktop (>= SPLIT_MIN px): transcript and summary side by side.
 *
 * Containment (operator ruling 2026-12-22 superseding the Aug 2 "model output
 * never becomes markup" ruling for this surface only): the page is model
 * output, so it is rendered from `srcdoc` into an iframe with
 * sandbox="allow-scripts" and NO allow-same-origin — an opaque origin with no
 * access to the dashboard's cookies, storage, DOM or network — under a CSP
 * that runs only the kit script (by nonce) and forbids every fetch. Messages
 * from the frame are untrusted: only two kinds are honoured, a reference to
 * open (validated against a strict grammar, same-origin dashboard paths only)
 * and an answer to put in the composer (never sent automatically).
 */
(function () {
  'use strict';
  var POLL_MS = 4000;
  var SPLIT_MIN = 1100;

  // kind -> [validator, path builder]. Anything else is ignored.
  var REF_RULES = {
    bead: [/^[a-z][a-z0-9]{1,15}-[a-z0-9]{2,12}(\.[0-9]{1,4})*$/, function (r) { return '/bead/' + encodeURIComponent(r); }],
    note: [/^(graph:\/\/)?[0-9a-f]{6,8}-[0-9a-f]{3,4}[0-9a-f-]*$/, function (r) { return '/graph/' + encodeURIComponent(r.replace('graph://', '')); }],
    session: [/^[A-Za-z0-9][A-Za-z0-9_.-]{2,80}(@[A-Za-z0-9_.-]{1,64})?$/, function (r) { return '/session/' + encodeURIComponent(r); }],
    design: [/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/, function (r) { return '/design/' + encodeURIComponent(r); }],
  };

  function refHref(kind, ref) {
    kind = String(kind || '');
    var rule = Object.prototype.hasOwnProperty.call(REF_RULES, kind) ? REF_RULES[kind] : null;
    ref = String(ref || '').trim();
    if (!rule || ref.length > 120 || !rule[0].test(ref)) return null;
    return rule[1](ref);
  }

  function ago(iso) {
    var t = Date.parse(iso || ''); if (!t) return '';
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    return s < 60 ? 'just now' : s < 3600 ? Math.round(s / 60) + 'm ago' : s < 86400 ? Math.round(s / 3600) + 'h ago' : Math.round(s / 86400) + 'd ago';
  }

  function mixin() {
    return {
      summaryOpen: false,
      summaryData: null,
      summaryStamp: '',
      summaryError: '',
      summaryLogOpen: false,
      summaryLog: null,
      summaryVoted: {},
      summaryNotice: '',
      _summaryTimer: null,
      _summaryMsgHandler: null,
      _summaryShownGen: 0,
      _summaryVisHandler: null,

      summaryInit() {
        if (this._mode !== 'page') return;
        var self = this;
        this._summaryMsgHandler = function (ev) { self._onSummaryMessage(ev); };
        window.addEventListener('message', this._summaryMsgHandler);
        this._summaryVisHandler = function () { if (self.summaryOpen && !document.hidden) self.summaryFetch(); };
        document.addEventListener('visibilitychange', this._summaryVisHandler);
        if (/(^|[#&])summary(&|$)/.test((window.location.hash || '').slice(1))) this.toggleSummary(true);
        // The key lands after init (configure), and the ready state re-creates
        // the frame: fetch at once rather than waiting for the next poll.
        if (typeof this.$watch === 'function') {
          this.$watch('sessionKey', function (k) { if (k && self.summaryOpen) self.summaryFetch(); });
          this.$watch('state', function (st) {
            if (st === 'ready' && self.summaryOpen) { self._summaryShownGen = -1; self.summaryStamp = ''; self.$nextTick(function () { self.summaryFetch(); }); }
          });
        }
      },

      summaryStop() {
        if (this._summaryTimer) clearInterval(this._summaryTimer);
        this._summaryTimer = null;
        if (this._summaryMsgHandler) window.removeEventListener('message', this._summaryMsgHandler);
        if (this._summaryVisHandler) document.removeEventListener('visibilitychange', this._summaryVisHandler);
        this._summaryMsgHandler = null;
        this._summaryVisHandler = null;
      },

      summaryLayout() {
        if (!this.summaryOpen || this._mode !== 'page') return 'off';
        return this.viewportWidth >= SPLIT_MIN ? 'split' : 'flip';
      },

      toggleSummary(force) {
        var open = typeof force === 'boolean' ? force : !this.summaryOpen;
        this.summaryOpen = open;
        if (open && this.showTerminal && typeof this.toggleTerminal === 'function') this.toggleTerminal();
        try {
          var h = (window.location.hash || '').replace(/^#/, '').split('&').filter(function (p) { return p && p !== 'summary'; });
          if (open) h.push('summary');
          history.replaceState(history.state, '', window.location.pathname + window.location.search + (h.length ? '#' + h.join('&') : ''));
        } catch (e) { /* ignore */ }
        if (this._summaryTimer) { clearInterval(this._summaryTimer); this._summaryTimer = null; }
        if (open) {
          var self = this;
          this.summaryFetch();
          this._summaryTimer = setInterval(function () { if (!document.hidden) self.summaryFetch(); }, POLL_MS);
        }
      },

      _summaryUrl(suffix) {
        return '/api/summary/session/' + encodeURIComponent(this.sessionKey || this._tmuxSession || '') + (suffix || '');
      },

      async summaryFetch() {
        if (!this.sessionKey) return;
        try {
          var url = this._summaryUrl('') + (this.summaryStamp ? '?known=' + encodeURIComponent(this.summaryStamp) : '');
          var r = await fetch(url, { credentials: 'same-origin' });
          if (!r.ok) { this.summaryError = r.status === 404 ? '' : 'Summary unavailable (' + r.status + ')'; return; }
          var d = await r.json();
          this.summaryError = '';
          if (d.unchanged) { if (this.summaryData) this.summaryData.state = d.state; return; }
          this.summaryStamp = d.stamp || '';
          this.summaryData = d;
          var gen = d.render ? d.render.gen : 0;
          var frame = this.$refs && this.$refs.summaryFrame;
          // The doc carries a fresh CSP nonce on every read, so compare
          // generations, not text; a re-created frame (state flip) is empty.
          if (frame && (gen !== this._summaryShownGen || !frame.getAttribute('srcdoc'))) {
            this._summaryShownGen = gen;
            frame.srcdoc = d.doc || '';
          }
          if (this.summaryLogOpen) this.summaryLoadLog();
        } catch (e) {
          this.summaryError = 'Summary unavailable';
        }
      },

      summaryMetaText() {
        var d = this.summaryData;
        if (!d) return this.summaryError || '';
        if (this.summaryError) return this.summaryError;
        var bits = [];
        if (d.state === 'rendering' || d.state === 'queued') bits.push('Updating…');
        else if (d.state === 'behind') bits.push('Update pending');
        if (d.render) bits.push(ago(d.render.at));
        return bits.join(' · ');
      },

      summaryBusy() {
        var s = this.summaryData && this.summaryData.state;
        return s === 'rendering' || s === 'queued';
      },

      async summaryLoadLog() {
        try {
          var r = await fetch(this._summaryUrl('/log'), { credentials: 'same-origin' });
          if (r.ok) this.summaryLog = await r.json();
        } catch (e) { /* keep the old log */ }
      },

      toggleSummaryLog() {
        this.summaryLogOpen = !this.summaryLogOpen;
        if (this.summaryLogOpen) this.summaryLoadLog();
      },

      summaryLogRows() { return (this.summaryLog && this.summaryLog.generations) || []; },

      summaryLogTotals() {
        var t = this.summaryLog && this.summaryLog.totals;
        if (!t) return '';
        return t.keyframes + ' keyframes · ' + t.deltas + ' deltas · ' + (t.escalations ? t.escalations + ' escalated · ' : '') + '$' + Number(t.cost_usd || 0).toFixed(4);
      },

      summaryRowText(g) {
        var u = g.usage || {};
        return [
          (g.model || g.renderer || '').replace(/^anthropic\//, ''),
          (g.latency_ms / 1000).toFixed(1) + 's',
          (u.input_tokens || 0) + '→' + (u.output_tokens || 0),
          '$' + Number(g.cost_usd || 0).toFixed(4),
        ].join(' · ');
      },

      async summaryVote(verdict) {
        var d = this.summaryData;
        if (!d || !d.render) return;
        var gen = d.render.gen;
        try {
          var r = await fetch(this._summaryUrl('/feedback'), {
            method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ gen: gen, verdict: verdict }),
          });
          if (r.ok) { var v = Object.assign({}, this.summaryVoted); v[gen] = verdict; this.summaryVoted = v; }
        } catch (e) { /* ignore */ }
      },

      summaryVotedFor(verdict) {
        var d = this.summaryData;
        return !!(d && d.render && this.summaryVoted[d.render.gen] === verdict);
      },

      async summaryRedraw() {
        try {
          await fetch(this._summaryUrl('/render'), { method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' }, body: '{"mode":"keyframe"}' });
          this.summaryFetch();
        } catch (e) { /* ignore */ }
      },

      _onSummaryMessage(ev) {
        var frame = this.$refs && this.$refs.summaryFrame;
        if (!frame || ev.source !== frame.contentWindow) return;   // only our frame
        var m = ev.data;
        if (!m || typeof m !== 'object') return;
        if (m.type === 'kit:open') {
          var href = refHref(m.kind, m.ref);
          if (href) window.location.assign(href);
        } else if (m.type === 'kit:answer') {
          var text = String(m.text || '').slice(0, 2000);
          if (!text) return;
          var input = this.$refs && this.$refs.messageInput;
          if (!input) { this.summaryNotice = 'This session is not taking messages.'; return; }
          input.textContent = text;
          if (typeof this.onInput === 'function') this.onInput(input);
          if (this.summaryLayout() === 'flip') this.toggleSummary(false);
          var self = this;
          setTimeout(function () { try { input.focus(); } catch (e) { /* ignore */ } self.summaryNotice = ''; }, 50);
        }
      },
    };
  }

  window.SessionSummary = { mixin: mixin, refHref: refHref, SPLIT_MIN: SPLIT_MIN };
})();
