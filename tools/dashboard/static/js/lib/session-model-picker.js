// Shared by session cards, the board and the session viewer. Delivery is not
// confirmation: a choice reads "Confirmed" only once the session reports it.
(function () {
  window.openSessionModelPicker = function (row) {
    window.dispatchEvent(new CustomEvent('session-model-picker', { detail: row }));
  };
  window.sessionModelPicker = function () {
    return {
      row: null, options: [], efforts: [], loading: false, sending: false, error: '', message: '', pending: null,
      generation: 0,
      get sessionId() {
        if (!this.row) return '';
        var id = this.row.session_id || this.row.tmux_session || this.row.id;
        return this.row.machine && id.indexOf('@') === -1
          ? id + '@' + (this.row.machine_pub || this.row.machine) : id;
      },
      get store() {
        return this.sessionId ? window.getSessionStore(this.sessionId) : null;
      },
      get observedModel() {
        var store = this.store;
        return (store && store.model) || (this.row && this.row.model) || '';
      },
      // Unknown until the session runs /effort: launch defaults are not recorded.
      get observedEffort() {
        var store = this.store;
        var state = (store && store.harnessState) || (this.row && this.row.harness_state) || {};
        return state.effort || '';
      },
      matches(option) {
        if (option.command === '/effort') return option.argument === this.observedEffort;
        var observed = this.observedModel;
        if (!observed) return false;
        if (option.model === observed) return true;
        // Claude aliases follow the installed harness's current version.
        return this.row.harness === 'claude' && (option.command || '/model') === '/model'
          && /^(opus|sonnet|haiku|fable)$/.test(option.argument)
          && observed.indexOf('claude-' + option.argument + '-') === 0;
      },
      observe() {
        if (this.pending && this.matches(this.pending)) {
          this.message = 'Confirmed: ' + (this.pending.command === '/effort'
            ? this.pending.label + ' effort' : this.observedModel);
          this.pending = null;
        }
      },
      async open(row) {
        if (!row || !row.is_live) return;
        this.row = row; this.options = []; this.efforts = []; this.error = ''; this.message = ''; this.pending = null;
        this.loading = true; this.sending = false;
        var generation = ++this.generation;
        this.$refs.dialog.showModal();
        try {
          var res = await fetch('/api/session-models?harness=' + encodeURIComponent(row.harness || ''), { credentials: 'same-origin' });
          var body = await res.json();
          if (!res.ok) throw new Error(body.error || 'Could not load model choices.');
          if (generation !== this.generation) return;
          this.options = body.models || [];
          this.efforts = body.efforts || [];
          if (!this.options.length && !this.efforts.length) this.message = 'Model switching is not available for this harness yet.';
        } catch (e) {
          if (generation === this.generation) this.error = e.message;
        } finally {
          if (generation === this.generation) this.loading = false;
        }
      },
      _send(text) {
        return fetch('/api/session/send', {
          method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ tmux_session: this.sessionId, message: text }),
        }).then(function (res) {
          return res.json().then(function (body) {
            if (!res.ok || body.error) throw new Error(body.error || 'The change could not be sent.');
          });
        });
      },
      async choose(option) {
        if (this.sending || this.pending || this.matches(option)) return;
        var store = this.store;
        if (store && store.activityState && store.activityState !== 'idle') {
          this.error = 'Wait for the session to finish before changing it.';
          return;
        }
        this.sending = true; this.error = ''; this.message = 'Sending…';
        var generation = this.generation;
        try {
          await this._send((option.command || '/model') + ' ' + option.argument);
          // Some choices ask to confirm (Claude's Fable answers with "1").
          // The key is Settings data per choice, as on the board before.
          if (option.confirm_key) {
            await new Promise(function (r) { setTimeout(r, 600); });
            await this._send(option.confirm_key);
          }
          if (generation !== this.generation) return;
          this.pending = option;
          this.message = option.command === '/effort'
            ? 'Sent — awaiting the session to report the new level.'
            : 'Sent — awaiting model confirmation from the next response.';
          this.observe();
        } catch (e) {
          if (generation === this.generation) { this.error = e.message; this.message = ''; }
        } finally {
          if (generation === this.generation) this.sending = false;
        }
      },
      close() { this.generation++; this.$refs.dialog.close(); },
    };
  };
})();
