/**
 * Unified Session Viewer — one component for all 6 surfaces.
 *
 * Replaces three separate renderers: session-viewer.js, chatwith-panel.js,
 * live-panel-viewer.js. Entry point is configure({sessionId, runDir, project}).
 *
 * Modes:
 *   'page'    — session detail page, URL-driven (/session/{project}/{id})
 *   'panel'   — design page chat panel, configure() called by design.js
 *   'overlay' — bottom-docked overlay, controlled via _livePanelLoad/_livePanelReset
 *
 * Usage:
 *   x-data="sessionViewerPage()"             — page mode (default)
 *   x-data="sessionViewerPage({mode:'panel'})"   — panel mode
 *   x-data="sessionViewerPage({mode:'overlay'})" — overlay mode
 */
(function () {
  var FAST_OPEN_TAIL_LINES = 200;
  // A live session with fewer transcript entries than this shows the
  // "New Session" badge in header row 1 (operator decision 2026-09-30:
  // new means under 100 turns; row 1 carries only HOST plus plugin badges).
  var NEW_SESSION_TURN_LIMIT = 100;

  function _formatProject(project) {
    const cleaned = project
      .replace(/^-home-[^-]+-workspace-/, '')
      .replace(/^-home-[^-]+-/, '')
      .replace(/^-+/, '');
    return cleaned || 'home';
  }

  document.addEventListener('alpine:init', () => {
    Alpine.data('sessionViewerPage', (opts) => ({
      // Shared renderer methods (32 methods + constants)
      ...window.SessionRenderer,

      // ── Mode ────────────────────────────────────────────────────
      _mode: (opts && opts.mode) || 'page',
      // Render the live voice buffer as a tile (no composer on this surface).
      _dictationTile: !!(opts && opts.dictationTile),
      // Page-global voice signals (body classes, body.dataset.svComposerSession,
      // voice.setViewedSession) describe "the viewer on this page" and assume
      // there is exactly one. A surface that mounts MANY viewers — the Session
      // Board, one per card — must not write them: every mount overwrote the
      // last, and the capsule reads that dataset to pick a retarget target
      // (voice-shell _capsuleClaimTarget → retargetDelivery), so the most
      // recently mounted card silently stole the microphone.
      _pageSignals: !(opts && opts.pageSignals === false),
      // Entries pulled on first open. 200 suits a full-page viewer the operator
      // scrolls back through; a board card shows ~10 turns in a few hundred
      // pixels, and every card pays this at once. Scroll-back still pages more
      // through _olderTailUrl, so a smaller opening read costs nothing.
      _tailEntries: (opts && opts.tailEntries > 0) ? opts.tailEntries : FAST_OPEN_TAIL_LINES,
      // Panel mode only: whether the design chat overlay is open. Driven by
      // design.js (off its chatOpen). Gates _composerActive so a collapsed
      // chat yields the passive caption instead of the active composer/tile.
      _panelChatOpen: true,

      // ── Page state ──────────────────────────────────────────────
      state: 'loading',   // 'loading' | 'ready' | 'error'
      errorMsg: '',
      errorTitle: '',     // a session that never started says so above its reason
      errorSignIn: false, // …and leads to the assistants' sign-in
      errorSecret: '',    // …or to the step that adds this secret (its vault entry)
      errorAccess: '',   // …or to the organization's workspace access (its short name)
      refusedSignin: null, // { state, text, label, href } (refused_signin.told)
      _signinAsked: '', _signinTries: 0, _signinRestarting: false,   // askSignin
      sentAgain: '',       // the refused line whose message went out once more
      speaker: '',        // who answers here, where that has a name of its own: 'Auto'
      missingKeys: null,  // the keys it runs without: { text, add, again } (missing_keys.told)
      missingSaid: '', missingBusy: false,
      errorAgain: false,  // …and can be started again with what was chosen for it
      againBusy: false,
      endingWait: false,  // a start that waits for its image is being taken back
      againSaid: '',      // why that was refused

      // ── Session identity ────────────────────────────────────────
      sessionKey: '',       // store key (tmux_name)
      pendingApproval: null,
      approvalOpening: false,
      approvalOpenError: '',
      _approvalGeneration: 0,
      _approvalDestroyed: false,
      project: '',
      sessionId: '',
      projectLabel: '',
      _workspacePromise: null,

      // ── Store-backed getters ────────────────────────────────────
      // These read from Alpine.store('sessions')[sessionKey] directly.
      // No duplicated state, no sync watchers needed.

      get entries() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.entries : [];
      },
      get isLive() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.isLive : false;
      },
      // What people read for this session: a remote key name@machine_pub
      // shown as name@<machine's display name>.
      get _sessionDisplayName() {
        var m = this.remoteMachine;
        return window.sessionDisplayName(this.sessionKey, m && m.name);
      },
      get _tmuxSession() {
        // sessionKey is tmux_name — the stable identifier
        return this.sessionKey;
      },
      // The row the shared model picker expects (same shape as a card's).
      get modelRow() {
        var s = Alpine.store('sessions')[this.sessionKey] || {};
        return {
          session_id: this.sessionKey, is_live: this.isLive, harness: s.harness || '',
          model: s.model || '', harness_state: s.harnessState || {}, label: this._label,
        };
      },
      get _toolMap() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.toolMap : {};
      },
      get _resultMap() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.resultMap : {};
      },
      get _resolved() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.resolved : false;
      },
      get _label() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? (s.label || '') : '';
      },
      get sessionType() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.sessionType : '';
      },
      get isClaudeHarness() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return !!(s && s.harness === 'claude');
      },
      get role() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? (s.role || '') : '';
      },
      // A session is "new" while its transcript is still short. Derived
      // from the same entry count the drawer's TURNS stat shows, so the
      // header badge and the stat can never disagree; host sessions carry
      // the HOST badge in that slot instead.
      get isNewSession() {
        return this.isLive && this.sessionType !== 'host'
          && this.entryCount < NEW_SESSION_TURN_LIMIT;
      },
      get activityState() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? (s.activityState || 'idle') : 'idle';
      },
      get isWorking() {
        return this.isLive && this.activityState !== 'idle';
      },
      // auto-7v712 PART 1: build a row-shape compatible with the
      // window.Autonomy.lifecycle.* helpers from the current store
      // entry. Used by the pre-ready loading slot (session-view.html:5-18)
      // to render the SAME phase chip + tone as the list card —
      // visual parity, single derivation source. Returns null when the
      // store hasn't received a registry broadcast yet (the template
      // falls through to the legacy "Connecting to session..." text).
      get loadingPhaseRow() {
        var s = Alpine.store('sessions')[this.sessionKey];
        if (!s) {
          this._lcEmitSlot(null, 'no store row');
          return null;
        }
        var row = {
          is_live: s.isLive,
          harness: s.harness,
          startup_state: s.startupState || null,
          harness_state: s.harnessState,
          resumable: s.resumable,
          phase_progress: s.phaseProgress || null,
        };
        this._lcEmitSlot(row, null);
        return row;
      },
      // The launching row while the session has not started (auto-d5d6g):
      // the ready view's empty transcript shows its phase and upload there,
      // instead of "Session started" before anything runs.
      get launchingPhaseRow() {
        var row = this.loadingPhaseRow;
        var lc = window.Autonomy && window.Autonomy.lifecycle;
        return row && lc && lc.startupVisible(row) && lc.phaseChip(row) ? row : null;
      },
      // The title-bar Resume affordance shows only for a terminated
      // session whose JSONL still exists (mirrors the list card's
      // dead_resumable gate). _resumeMeta.resumable is the authoritative
      // backend signal fetched in configure().
      get canResume() {
        var m = this._resumeMeta;
        return !this.isLive && !!(m && m.resumable);
      },
      // Lifecycle row for the in-viewer resume boot indicator. Identical
      // to loadingPhaseRow EXCEPT resolved is pinned false: a resumed
      // session has historical JSONL, so the registry reports
      // resolved=true, which would short-circuit lifecycleState() straight
      // to "ready" and hide the boot phases entirely. With the unified
      // startup_state FSM, api_session_resume resets startup_state to
      // harness_starting on resume — no synthetic shaping needed in the
      // viewer's row.
      get _resumePhaseRow() {
        var s = Alpine.store('sessions')[this.sessionKey];
        if (!s) return null;
        return {
          is_live: s.isLive,
          harness: s.harness,
          startup_state: s.startupState || null,
          harness_state: s.harnessState,
          resumable: s.resumable,
          phase_progress: s.phaseProgress || null,
        };
      },
      // auto-ja51w C5: launching-until-first-response predicate. Mirrors
      // the lifecycle.js gate: a session is "still launching" while live
      // AND no entries have arrived AND not in a resumed-with-history
      // state. The viewer stays in state='loading' (pre-ready slot
      // rendered) until this predicate flips to false — at which point
      // the configure() flow OR the Alpine $watch in init() promotes
      // state to 'ready'.
      _isStillLaunching: function (store) {
        // Unified startup FSM. NULL = not in launching.
        return !!(store && store.isLive && store.startupState);
      },
      // [lc] viewer-loading slot emit helper. Logs a viewer-slot-render
      // record whenever the *result* of the slot's render condition
      // changes — distinguishes "state===loading but no row yet"
      // (early-mount no-data) from "state===loading and chip rendering"
      // from "state advanced past loading". Memoised on `this` so
      // repeated getter calls within the same Alpine reactivity tick
      // don't spam.
      _lcEmitSlot: function (row, noRowReason) {
        var L = window.Autonomy && window.Autonomy.lifecycle;
        if (!L || !L.emit || !L.phaseChip) return;
        var chip = row ? L.phaseChip(row) : null;
        var tone = row ? L.phaseTone(row) : null;
        var state = this.state;
        var sig = state + '|' + (row ? '1' : '0') + '|' + (chip || '') + '|' + (tone || '');
        if (this._lcSlotSig === sig) return;
        var prevSig = this._lcSlotSig;
        this._lcSlotSig = sig;
        L.emit({
          sid: this.sessionKey || this._tmuxSession || null,
          surface: 'viewer-loading',
          event: 'viewer-slot-render',
          from: prevSig || null,
          to: sig,
          state: state,
          has_row: !!row,
          chip_label: chip,
          chip_tone: tone,
          setup_phase: row ? row.setup_phase : null,
          harness_phase: row ? row.harness_phase : null,
          resolved: row ? row.resolved : null,
          reason: noRowReason || (state !== 'loading' ? 'state past loading' : null),
        });
      },
      // [lc] state-machine transition helper. Wraps every ``this.state =``
      // assignment so the timeline captures EVERY transition with the
      // caller's reason. Single point so we never miss one.
      _lcSetState: function (next, reason) {
        var prev = this.state;
        if (prev === next) return;
        this.state = next;
        if (next === 'ready' && this._loadMissingKeys) this._loadMissingKeys();
        var L = window.Autonomy && window.Autonomy.lifecycle;
        if (L && L.emit) {
          L.emit({
            sid: this.sessionKey || this._tmuxSession || null,
            surface: 'viewer-loading',
            event: 'state-machine',
            from: prev || null,
            to: next,
            reason: reason || null,
          });
        }
      },
      // [lc] viewer-loading slot emit helper. Logs a viewer-slot-render
      // record whenever the *result* of the slot's render condition
      // changes — distinguishes "state===loading but no row yet"
      // (early-mount no-data) from "state===loading and chip rendering"
      // from "state advanced past loading". Memoised on `this` so
      // repeated getter calls within the same Alpine reactivity tick
      // don't spam.
      _lcEmitSlot: function (row, noRowReason) {
        var L = window.Autonomy && window.Autonomy.lifecycle;
        if (!L || !L.emit || !L.phaseChip) return;
        var chip = row ? L.phaseChip(row) : null;
        var tone = row ? L.phaseTone(row) : null;
        var state = this.state;
        var sig = state + '|' + (row ? '1' : '0') + '|' + (chip || '') + '|' + (tone || '');
        if (this._lcSlotSig === sig) return;
        var prevSig = this._lcSlotSig;
        this._lcSlotSig = sig;
        L.emit({
          sid: this.sessionKey || this._tmuxSession || null,
          surface: 'viewer-loading',
          event: 'viewer-slot-render',
          from: prevSig || null,
          to: sig,
          state: state,
          has_row: !!row,
          chip_label: chip,
          chip_tone: tone,
          setup_phase: row ? row.setup_phase : null,
          harness_phase: row ? row.harness_phase : null,
          resolved: row ? row.resolved : null,
          reason: noRowReason || (state !== 'loading' ? 'state past loading' : null),
        });
      },
      // [lc] state-machine transition helper. Wraps every ``this.state =``
      // assignment so the timeline captures EVERY transition with the
      // caller's reason. Single point so we never miss one.
      _lcSetState: function (next, reason) {
        var prev = this.state;
        if (prev === next) return;
        this.state = next;
        if (next === 'ready' && this._loadMissingKeys) this._loadMissingKeys();
        var L = window.Autonomy && window.Autonomy.lifecycle;
        if (L && L.emit) {
          L.emit({
            sid: this.sessionKey || this._tmuxSession || null,
            surface: 'viewer-loading',
            event: 'state-machine',
            from: prev || null,
            to: next,
            reason: reason || null,
          });
        }
      },
      // Authoritative signal for "this viewer's bottom composer surface is
      // active" — the EXACT condition the composer (.sv-input) renders under
      // (session-view.html:289). The pending/outbox tile mounts in this same
      // surface, so this is the single source of truth the voice side keys
      // BOTH its caption-suppression and its send-path branch on (mirrored to
      // document.body via _syncComposerSignal). See contract note cbb8497c-a1f.
      get _composerActive() {
        // Panel mode (Design Studio chat): the composer is "active" only while
        // the chat overlay is actually open. Collapsed, the design page wants
        // the passive caption gutter instead — so the composer-active body
        // signals (caption suppression + the pending tile) must drop. The
        // panel viewer stays mounted while hidden (design.html toggles
        // `invisible h-0`, not unmount), so without this gate _composerActive
        // would stay true and keep `sv-viewer-composer-active` set, hiding the
        // caption in both states. Other modes are unaffected (_panelChatOpen
        // defaults true). design.js drives the flag off its chatOpen.
        if (this._mode === 'panel' && !this._panelChatOpen) return false;
        return !this.showTerminal && this.isLive && !!this._tmuxSession;
      },
      // Cross-session dictation: we're viewing THIS session, but voice is bound to
      // a DIFFERENT one — so anything dictated goes elsewhere. Drives the violet
      // send fill + the "→ ‹target›" tile so it can't be mistaken for local input.
      get _crossSessionDictation() {
        var voice = this.getVoiceStore();
        var delivery = voice && (voice.deliverySessionId || voice.boundSessionId);
        return !!(this._composerActive && voice && voice.enabled && delivery &&
                  delivery !== this._tmuxSession);
      },
      get _crossSessionText() {
        var voice = this.getVoiceStore();
        return (voice && typeof voice.bufferText === 'string') ? voice.bufferText : '';
      },
      get _localDictationText() {
        var voice = this.getVoiceStore();
        var delivery = voice && (voice.deliverySessionId || voice.boundSessionId);
        if (!this._composerActive || !voice || !voice.enabled || !delivery) return '';
        if (delivery !== this._tmuxSession) return '';
        var text = typeof voice.bufferText === 'string' ? voice.bufferText : '';
        return text.trim() ? text : '';
      },
      get _showLocalDictationMirror() {
        var o = this.outbox;
        // Surfaces with no composer (the Session Board's cards) have nowhere
        // else to show the live buffer: the outbox is only staged at SEND
        // time, so while the operator is still speaking the target had
        // nothing to render while every OTHER session rendered the violet
        // "dictating elsewhere" tile off the same buffer. Opt in with
        // sessionViewerPage({dictationTile: true}) and the target mirrors its
        // own buffer. The page viewer is unchanged: its composer shows it.
        if (this._dictationTile && this._localDictationText) return true;
        return !!(this._localDictationText && o && o.state !== 'capturing');
      },
      get _crossSessionTargetTitle() {
        var voice = this.getVoiceStore();
        var bound = voice && (voice.deliverySessionId || voice.boundSessionId);
        if (!bound) return '';
        var sessions = Alpine.store('sessions') || {};
        var s = sessions[bound];
        return (s && s.label) ? s.label : bound;
      },
      // Pending/optimistic message for this session (auto-xkdoi). null when idle.
      get outbox() {
        var s = Alpine.store('sessions')[this.sessionKey];
        var o = (s && s.outbox) || null;
        if (!o) return null;
        if (typeof o.text !== 'string' || !o.text.trim()) return null;
        return o;
      },
      // Skin class for the pending tile, by state.
      outboxTileClass() {
        var o = this.outbox;
        if (!o) return '';
        if (o.state === 'capturing') return 'is-capturing';
        if (o.state === 'unconfirmed') return 'is-unconfirmed';
        return 'is-sending';
      },
      // Re-attempt a message that never reached the log.
      resendOutbox() {
        if (window.resendOutbox) {
          window.resendOutbox(this.sessionKey, { tmuxSession: this._tmuxSession });
        }
      },
      // Discard an unconfirmed message — drop the optimistic tile without
      // resending. The text never reached the log; the operator chose to let it go.
      dismissOutbox() {
        if (window.dismissOutbox) window.dismissOutbox(this.sessionKey);
      },
      // Watch keys: send-key fires when an outbox enters 'sending' (the voice
      // path flips state without going through sendMessage); tail-key fires as
      // entries arrive so we can reconcile the optimistic tile against the log.
      get _outboxSendKey() {
        var o = this.outbox;
        return (o && o.state === 'sending') ? o.localId : null;
      },
      get _entryTailKey() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s && s.entries ? s.entries.length : 0;
      },
      // Delegate a sending outbox to the shared durable outbox engine. The
      // engine owns de-duping, persistence, POST, timeout, and reconciliation.
      _onOutboxSendKey() {
        if (window.sendCurrentOutbox) {
          return window.sendCurrentOutbox(this.sessionKey, { tmuxSession: this._tmuxSession });
        }
        return false;
      },
      // Publish 'sv-outbox-tile-present' on body EXACTLY while the tile is
      // rendered (composer active AND a pending message exists). The voice
      // side gates caption-suppression on this so the caption only hands off
      // once the tile is truly in the DOM (contract cbb8497c-a1f). Guarded so
      // it only clears its own sid.
      // Send the live voice buffer to this session. Used by the dictation
      // tile's Send on composer-less surfaces; the capsule's own Send runs the
      // same store method.
      async _sendDictation() {
        var voice = this.getVoiceStore();
        if (!voice || typeof voice.sendBuffer !== 'function') return false;
        // Delivery and bound can disagree (retargetDelivery moves one without
        // the other). The tile renders off either, but sendBuffer reads ONLY
        // deliverySessionId and returns false with an error that surfaces in
        // the capsule sheet — invisible on a board. Point delivery at the card
        // whose Send was pressed, then send.
        var me = this._tmuxSession || '';
        if (me && voice.deliverySessionId !== me && typeof voice.retargetDelivery === 'function') {
          voice.retargetDelivery(me);
        }
        this.sendTileError = '';
        var ok = false;
        try { ok = await voice.sendBuffer(); } catch (e) { ok = false; }
        if (!ok) this.sendTileError = voice.sheetError || 'Send failed.';
        return ok;
      },
      sendTileError: '',
      loginSaid: false,       // /login was not sent, and why stands under the box

      _syncTilePresent() {
        if (!this._pageSignals) return;
        if (typeof document === 'undefined' || !document.body) return;
        var sid = this._tmuxSession || '';
        if (this._composerActive && this.outbox) {
          document.body.classList.add('sv-outbox-tile-present');
          document.body.dataset.svComposerSession = sid;
        } else if (document.body.dataset.svComposerSession === sid) {
          document.body.classList.remove('sv-outbox-tile-present');
        }
      },

      // Compatibility wrapper for older tests/callers. The durable outbox
      // engine lives in session-store.js so sends do not depend on a mounted
      // session-viewer component.
      async _durableSend(body, localId) {
        var sid = this.sessionKey;
        var s = window.getSessionStore(sid);
        if (s && (!s.outbox || s.outbox.localId !== localId)) {
          s.outbox = {
            localId: localId,
            state: 'sending',
            source: 'manual',
            text: body,
            ts: Date.now(),
          };
        }
        return window.sendCurrentOutbox
          ? window.sendCurrentOutbox(sid, { tmuxSession: this._tmuxSession })
          : false;
      },

      _armOutboxTimeout(localId) {
        if (window.armOutboxTimeout) window.armOutboxTimeout(this.sessionKey, localId);
      },

      _markOutboxUnconfirmed(localId) {
        if (window.markOutboxUnconfirmed) window.markOutboxUnconfirmed(this.sessionKey, localId);
      },

      // Clear the pending tile once the real log entry shows up. JSONL doesn't
      // carry our localId, so match the newest user entries by text within a
      // recency window.
      _tryReconcileOutbox() {
        if (window.tryReconcileOutbox) return window.tryReconcileOutbox(this.sessionKey);
        return false;
      },

      // Restore a mid-flight outbox after a reload/eviction and re-arm.
      _restoreOutbox() {
        if (window.restoreOutbox) return window.restoreOutbox(this.sessionKey);
        return false;
      },
      get contextTokens() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.contextTokens : 0;
      },
      get agentTestProgress() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.agentTestProgress : null;
      },
      get topics() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return (s && s.topics) || [];
      },
      get todos() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return (s && Array.isArray(s.todos)) ? s.todos : [];
      },
      get hasTodos() {
        return this.todos.length > 0;
      },
      get entryCount() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return (s && s.entryCount) || this.entries.length;
      },
      get lastActivity() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return (s && s.lastActivity) || 0;
      },
      get org() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return (s && s.org) || null;
      },
      get workspaceName() {
        if (this.projectLabel) return this.projectLabel;
        if (this.project) return _formatProject(this.project);
        return '';
      },
      get olderCursor() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return s ? s.olderCursor : null;
      },
      get hasMoreHistory() {
        var s = Alpine.store('sessions')[this.sessionKey];
        return !!(s && s.hasMoreHistory);
      },
      get viewportMode() {
        return this.viewportWidth < 768 ? 'mobile' : 'desktop';
      },
      get showInlineComposer() {
        return this.resolveComposerMode() === 'inline';
      },
      get canSendComposer() {
        return this.attachments.length > 0 || this.hasContent;
      },

      // Workspace-changes indicator: derived from the cached
      // ``_workspaceStatus`` (populated by ``_refreshWorkspaceStatus``).
      // Both the overlay title-bar anchor and the page-mode header
      // anchor bind to this getter via ``x-show`` so the indicator
      // stays in lock-step with the underlying state.
      get hasWorkspaceChanges() {
        return !!(this._workspaceStatus && this._workspaceStatus.hasChanges);
      },
      // Dual-state for the ⌥ button: dim when only dirty diffs, lit
      // amber when at least one commit is ready to merge. The button
      // itself shows on either condition (``hasWorkspaceChanges``); this
      // flag drives the colour modifier.
      get hasCommitsAhead() {
        return !!(this._workspaceStatus && this._workspaceStatus.commitsAhead > 0);
      },
      get workspaceStatusTooltip() {
        var ws = this._workspaceStatus;
        if (!ws || !ws.hasChanges) return '';
        var bits = [];
        if (ws.commitsAhead > 0) {
          bits.push(ws.commitsAhead + ' commit' + (ws.commitsAhead === 1 ? '' : 's') + ' to review');
        }
        if (ws.dirtyCount > 0) {
          bits.push(ws.dirtyCount + ' dirty file' + (ws.dirtyCount === 1 ? '' : 's'));
        }
        return 'Workspace: ' + bits.join(', ') + ' — open Worktrees review';
      },

      async openWorkspaceReview() {
        if (!this.sessionKey) return;
        this.workspaceReviewLoading = true;
        try {
          if (window.openWorktreeReviewOverlay) {
            var opened = await window.openWorktreeReviewOverlay(this.sessionKey);
            if (opened) return;
          }
        } catch (_ignored) {
          // Fall through to the route-based deep link.
        } finally {
          this.workspaceReviewLoading = false;
        }
        if (typeof navigateTo === 'function') {
          navigateTo('/worktrees?session=' + encodeURIComponent(this.sessionKey));
        }
      },

      get sessionContributionActions() {
        var service = window.Autonomy && window.Autonomy.sessionContributions;
        return service ? service.forSession(this.sessionKey, 'action') : [];
      },

      get sessionContributionBadges() {
        var service = window.Autonomy && window.Autonomy.sessionContributions;
        return service ? service.forSession(this.sessionKey, 'badge') : [];
      },

      openSessionContribution(item) {
        var service = window.Autonomy && window.Autonomy.sessionContributions;
        if (service) service.open(item);
      },

      // ── View-only state ─────────────────────────────────────────
      displayEntries: [],
      // Monotonic display-revision bookkeeping (auto-16g9t): the merge
      // revision + entry count displayEntries currently reflects.
      _displayedRev: 0,
      _displayedLen: 0,
      autoScroll: true,
      showJumpToBottom: false,
      loadingOlder: false,
      _workspaceStatus: null,
      // True from the moment the ⌥ button is tapped until the worktree
      // review overlay finishes hydrating (or the fetch fails) — drives
      // the spin affordance on the button so a slow fetch isn't silent.
      workspaceReviewLoading: false,
      _storeCleanups: [],
      _expanded: {},
      _expandView: {},
      _groupExpanded: {},
      _groupExpandView: {},
      // ── Turn-correction overlay (auto-edec1.4, delivery auto-hmow2) ──
      // The correction data lives in ONE place — the shared session store's
      // ``_turnCorrections`` map (session-store.js). The renderer joins user
      // tiles to it; the SSE handler, GET hydration, and accept/dismiss all
      // write only that map. The viewer keeps no duplicate correction map.
      // ``_correctionDisplayMode`` is pure view state (accepted-preview raw
      // toggle), not correction data. ``_correctionHydrateToken`` guards
      // against out-of-order GET hydration responses.
      _correctionDisplayMode: {},
      _correctionHydrateToken: 0,

      // Backfill progress (page mode only)
      loadProgress: 0,
      loadedMB: '0',
      totalMB: '0',

      // Input (Tier 3) — contenteditable, no v-model
      viewportWidth: (window.visualViewport && window.visualViewport.width) || window.innerWidth || 0,
      hasContent: false,
      _draftTimer: null,
      sending: false,
      uploading: false,
      attachments: [],
      _nextAttachId: 0,
      _viewportResizeHandler: null,


      // Header expand/collapse
      headerOpen: false,
      // Drawer tab: 'topics' | 'todos'. Only meaningful when hasTodos is true.
      // Auto-resets to 'topics' whenever hasTodos transitions true → false
      // (handled by the $watch in init(), so there's no stuck-tab state).
      selectedDrawerTab: 'topics',
      copiedField: '',
      _copyFeedbackTimer: null,

      // Terminal toggle (full-screen xterm.js swaps the chat body)
      showTerminal: false,
      _termInstance: null,   // result of window.mountTerminal(), or null

      // Identity-refresh nudge: drawer button state machine. 'idle' →
      // 'sending' (POST in flight) → 'sent' (CrossTalk delivered, waiting
      // for the agent to react). When the agent writes set-label or
      // set-topics, the resulting tmux_sessions row update flips _label
      // / topics, the x-if condition on the button collapses, and the
      // button disappears entirely. Reset to 'idle' if the request fails.
      identityRefreshState: 'idle',
      _identityRefreshClearTimer: null,
      async requestIdentityRefresh() {
        if (this.identityRefreshState !== 'idle' || !this._tmuxSession) return;
        this.identityRefreshState = 'sending';
        try {
          const resp = await fetch(
            '/api/session/' + encodeURIComponent(this._tmuxSession) + '/request-identity-refresh',
            { method: 'POST' },
          );
          if (!resp.ok) {
            const body = await resp.json().catch(() => ({}));
            throw new Error(body.error || ('status ' + resp.status));
          }
          this.identityRefreshState = 'sent';
          // If the agent never reacts, recover the button after 60s so
          // the operator can resend rather than being stuck in 'sent'.
          if (this._identityRefreshClearTimer) clearTimeout(this._identityRefreshClearTimer);
          this._identityRefreshClearTimer = window.setTimeout(() => {
            if (this.identityRefreshState === 'sent') this.identityRefreshState = 'idle';
          }, 60000);
        } catch (err) {
          this.identityRefreshState = 'idle';
          if (typeof window.showToast === 'function') {
            window.showToast('Identity refresh failed: ' + (err.message || err), 'error');
          }
        }
      },

      // Viewer-attachment lightbox: when src is set, the overlay shows the
      // full-resolution image; any tap or ESC closes. Pinch-zoom is
      // a multi-touch gesture that doesn't fire click, so it stays.
      lightboxSrc: '',
      lightboxAlt: '',
      // 'image' (default — tap-to-close img) | 'video' (inline player) | 'iframe' (PDF/text/viewable) |
      // 'shortcut' (signed Apple Shortcut installer) | 'download' (binary).
      // File attachments open HERE as an in-page overlay
      // instead of navigating via <a target=_blank>, which on an iOS PWA kicks
      // out to Safari, backgrounds the app, and drops the voice connection.
      lightboxKind: 'image',
      lightboxName: '',
      lightboxFile: null,
      lightboxFileState: 'idle',
      lightboxFileError: '',
      _lightboxFileRequest: 0,
      _lightboxShareRequest: 0,
      // Markdown source when lightboxKind === 'markdown'. Browsers have
      // no native text/markdown renderer, so we fetch the raw bytes and render
      // client-side with marked + DOMPurify rather than dropping the file into
      // an iframe (which white-screens).
      lightboxMarkdown: '',
      _lightboxPrevViewport: null,
      async openOutputLink(src) {
        // Only the existing authorized session-output endpoint may feed this
        // preview. The endpoint retains its organization and traversal guards.
        if (!/^\/api\/session\/[^/]+\/output\//.test(src)) return;
        const request = ++this._lightboxFileRequest;
        let name = src.split('/').pop().split(/[?#]/)[0];
        try { name = decodeURIComponent(name); } catch (_) {}
        this.openLightbox(src, name, { kind: 'markdown', name, loading: true });
        this.lightboxMarkdown = 'Loading…';
        try {
          const response = await fetch(src, { method: 'HEAD', credentials: 'same-origin' });
          if (request !== this._lightboxFileRequest || this.lightboxSrc !== src) return;
          if (!response.ok) throw new Error('File unavailable (HTTP ' + response.status + ')');
          const mime = (response.headers.get('Content-Type') || '').split(';')[0].trim();
          const kind = /\.md$/i.test(name) ? 'markdown' : this.lightboxKindForMime(mime, name);
          this.openLightbox(src, name, { kind, name });
        } catch (err) {
          if (request !== this._lightboxFileRequest || this.lightboxSrc !== src) return;
          this.lightboxMarkdown = String(err.message || 'Could not load this file.');
        }
      },
      lightboxKindForMime(mime, name) {
        if (typeof name === 'string' && /\.shortcut$/i.test(name)) return 'shortcut';
        if (typeof mime !== 'string' || !mime) return 'download';
        if (mime.indexOf('image/') === 0) return 'image';
        if (mime.indexOf('video/') === 0) return 'video';
        if (mime === 'text/markdown' || mime === 'text/x-markdown') return 'markdown';
        if (mime === 'application/pdf' || mime === 'application/json' || mime.indexOf('text/') === 0) return 'iframe';
        return 'download';
      },
      _lightboxDefaultName(src) {
        // An image embedded in the entry (a Read image) is a data: URI: name it
        // by its type, not by the tail of its base64.
        var dataType = /^data:([\w.+-]+\/([\w.+-]+))[;,]/i.exec(String(src || ''));
        if (dataType) return (dataType[1].indexOf('image/') === 0 ? 'image.' : 'file.') +
          dataType[2].replace(/^svg\+xml$/, 'svg').replace(/^jpeg$/, 'jpg');
        var name = String(src || '').split('/').pop().split(/[?#]/)[0] || 'file';
        try { name = decodeURIComponent(name); } catch (_) {}
        return name;
      },
      // Every attachment is prefetched as a File when the overlay opens, so a
      // tap on Save / Share can call navigator.share() synchronously inside
      // the tap's user activation (iOS refuses a share started after an await).
      _prepareLightboxFile(src, name) {
        var request = ++this._lightboxShareRequest;
        this.lightboxFile = null;
        this.lightboxFileState = 'loading';
        this.lightboxFileError = '';
        // A data: URI already holds the bytes, and the page's connect-src
        // refuses to fetch it: build the File directly.
        if (/^data:/i.test(String(src || ''))) {
          try {
            this.lightboxFile = this._fileFromDataUri(src, name || this._lightboxDefaultName(src));
            this.lightboxFileState = 'ready';
          } catch (err) {
            this.lightboxFileState = 'error';
            this.lightboxFileError = 'This file could not be prepared for sharing.';
            console.warn('Attachment preparation failed', err);
          }
          return;
        }
        fetch(src, { credentials: 'same-origin' })
          .then((r) => (r.ok ? r.blob() : Promise.reject(new Error('status ' + r.status))))
          .then((blob) => {
            if (request !== this._lightboxShareRequest || this.lightboxSrc !== src) return;
            if (typeof File !== 'function') throw new Error('file sharing is unavailable');
            this.lightboxFile = new File(
              [blob],
              name || this._lightboxDefaultName(src),
              { type: blob.type || 'application/octet-stream' },
            );
            this.lightboxFileState = 'ready';
          })
          .catch((err) => {
            if (request !== this._lightboxShareRequest || this.lightboxSrc !== src) return;
            this.lightboxFileState = 'error';
            this.lightboxFileError = this.lightboxKind === 'shortcut'
              ? 'The signed file could not be prepared for sharing.'
              : 'This file could not be prepared for sharing.';
            console.warn('Attachment preparation failed', err);
          });
      },
      _fileFromDataUri(src, name) {
        var m = /^data:([^;,]*)((?:;[^;,]*)*),(.*)$/is.exec(String(src));
        if (!m || typeof File !== 'function') throw new Error('unsupported data URI');
        var type = m[1] || 'application/octet-stream';
        var bytes;
        if (/;base64/i.test(m[2])) {
          var bin = atob(m[3].replace(/\s+/g, ''));
          bytes = new Uint8Array(bin.length);
          for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        } else {
          bytes = new TextEncoder().encode(decodeURIComponent(m[3]));
        }
        return new File([bytes], name, { type: type });
      },
      canShareLightboxFile() {
        if (!this.lightboxFile || typeof navigator === 'undefined' ||
            typeof navigator.share !== 'function') return false;
        if (typeof navigator.canShare !== 'function') return true;
        try {
          return navigator.canShare({ files: [this.lightboxFile] });
        } catch (_err) {
          return false;
        }
      },
      openLightboxInNewContext() {
        if (!this.lightboxSrc) return;
        // A real anchor click preserves the initiating user gesture on iOS.
        // target=_blank keeps Quick Look out of the standalone PWA's only
        // history entry; deliberately omit download, which is what replaces
        // the PWA with the system download/preview surface.
        var anchor = document.createElement('a');
        anchor.href = this.lightboxSrc;
        anchor.target = '_blank';
        anchor.rel = 'noopener noreferrer';
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
      },
      openShortcutInstaller() {
        if (this.lightboxFileState === 'loading') return;
        if (!this.canShareLightboxFile()) {
          this.openLightboxInNewContext();
          return;
        }

        // navigator.share() must begin inside this click's transient user
        // activation. The file was prefetched when the sheet opened, so there
        // is no await before invoking the native share controller.
        var result;
        try {
          result = navigator.share({
            files: [this.lightboxFile],
            title: (this.lightboxName || 'Autonomy Capture.shortcut').replace(/\.shortcut$/i, ''),
          });
        } catch (err) {
          this.lightboxFileError = 'Could not open the iOS share sheet.';
          return;
        }
        Promise.resolve(result)
          .then(() => this.closeLightbox())
          .catch((err) => {
            // Cancelling the system sheet is normal; leave our install sheet
            // open so the operator can try again.
            if (err && err.name === 'AbortError') return;
            this.lightboxFileError = 'Could not open the iOS share sheet.';
          });
      },
      // Save / Share for every attachment kind: the native share sheet (where
      // iOS offers Save to Files) when the browser can share files, otherwise
      // the file in a new context, whose viewer has its own share control.
      saveLightboxFile() {
        if (this.lightboxFileState === 'loading') return;
        if (!this.canShareLightboxFile()) {
          // Safari refuses to open a data: URI as a page (it showed an empty
          // "Search or enter website name" view): say how to save it instead.
          if (/^data:/i.test(String(this.lightboxSrc || ''))) {
            this.lightboxFileError = this.lightboxKind === 'image'
              ? 'Sharing is not available here. Press and hold the image to save it.'
              : 'Sharing is not available here.';
            return;
          }
          this.openLightboxInNewContext();
          return;
        }
        var result;
        try {
          result = navigator.share({ files: [this.lightboxFile], title: this.lightboxName || 'file' });
        } catch (err) {
          this.lightboxFileError = 'Could not open the share sheet.';
          return;
        }
        Promise.resolve(result).catch((err) => {
          if (err && err.name === 'AbortError') return;
          this.lightboxFileError = 'Could not open the share sheet.';
        });
      },
      openLightbox(src, alt, opts) {
        if (!src) return;
        opts = opts || {};
        this.lightboxSrc = src;
        this.lightboxAlt = alt || '';
        this.lightboxKind = opts.kind || 'image';
        this.lightboxName = opts.name ||
          (this.lightboxKind === 'shortcut' ? 'Autonomy Capture.shortcut' : this._lightboxDefaultName(src));
        this.lightboxFile = null;
        this.lightboxFileState = 'idle';
        this.lightboxFileError = '';
        // Videos stream through the player (the output route answers Range
        // requests); prefetching the whole file would cost a phone the full
        // download before anything plays. Save / Share on a video therefore
        // opens it in a new context, where iOS offers its own share control.
        if (!opts.loading && this.lightboxKind !== 'video') {
          this._prepareLightboxFile(src, this.lightboxName);
        }
        if (this.lightboxKind === 'markdown' && !opts.loading) {
          const request = ++this._lightboxFileRequest;
          this.lightboxMarkdown = 'Loading…';
          fetch(src, { credentials: 'same-origin' })
            .then((r) => (r.ok ? r.text() : Promise.reject(r.status)))
            .then((md) => {
              if (request !== this._lightboxFileRequest || this.lightboxSrc !== src) return;
              this.lightboxMarkdown = md;
            })
            .catch((err) => {
              if (request !== this._lightboxFileRequest || this.lightboxSrc !== src) return;
              this.lightboxMarkdown = 'Failed to load file (HTTP ' + String(err) + ').';
            });
        }
        // The base layout pins the viewport to maximum-scale=1,
        // user-scalable=no so the chat UI doesn't accidentally zoom on
        // mobile. We want pinch-zoom inside the lightbox though, so swap
        // the meta tag content while it's open and restore on close. iOS
        // re-evaluates the zoom limits on mutation.
        var meta = document.querySelector('meta[name="viewport"]');
        if (meta && this._lightboxPrevViewport === null) {
          this._lightboxPrevViewport = meta.getAttribute('content');
          meta.setAttribute(
            'content',
            'width=device-width, initial-scale=1, maximum-scale=5, user-scalable=yes, viewport-fit=cover',
          );
        }
      },
      closeLightbox() {
        this._lightboxFileRequest += 1;
        this._lightboxShareRequest += 1;
        this.lightboxSrc = '';
        this.lightboxAlt = '';
        this.lightboxKind = 'image';
        this.lightboxName = '';
        this.lightboxMarkdown = '';
        this.lightboxFile = null;
        this.lightboxFileState = 'idle';
        this.lightboxFileError = '';
        var meta = document.querySelector('meta[name="viewport"]');
        if (meta && this._lightboxPrevViewport !== null) {
          meta.setAttribute('content', this._lightboxPrevViewport);
          this._lightboxPrevViewport = null;
        }
      },

      // Elapsed-time tick for running tools (incremented every 1s)
      _tick: 0,
      _tickInterval: null,

      // Screenshot injection indicator
      screenshotInjected: false,
      _screenshotTimer: null,

      // Overlay mode state
      _runDir: '',
      _pollInterval: null,
      _resumeRecoveryInstalled: false,
      _resumeHeartbeatAt: 0,
      _resumeRefreshInFlight: null,
      _resumeHeartbeatInterval: null,

      // ── Resume-from-viewer (terminated → starting → ready in place) ──
      // Distinct from the _resume* connection-recovery fields above: this
      // is the operator action that relaunches a dead session via
      // /api/session/resume, the same call the session-list Resume button
      // makes. _resumeMeta is fetched from /api/session/{name} on load and
      // carries the identity + resumability needed to fire it.
      _resumeMeta: null,        // {resumable, sourceId, sessionUuid, filePath}
      resumeStarting: false,    // boot transition in flight (drives row-1 chip)
      resumeStartErr: '',       // transient error surfaced under the button
      _resumeStartTimer: null,  // polls lifecycle derivation until ready

      // API path
      _tailUrl: '',
      // A session on another fleet machine (<name>@<machine>, auto-mje3g):
      // {name, state: 'reachable'|'timeout'|'unreachable'|'not_enabled', since, reason}.
      // The tail's answer, and the session it is about (remoteMachine).
      _remoteMachine: null,
      _remoteMachineKey: '',
      _timeoutRefetch: null,

      // ── State machine ───────────────────────────────────────────
      // Source of truth: store.loaded, store.isLive, store.resolved
      // Returns: 'connecting' | 'live' | 'unresolved' | 'complete'

      deriveState() {
        var s = Alpine.store('sessions')[this.sessionKey];
        if (!s || !s.loaded) return 'connecting';
        if (!s.isLive) return 'complete';
        if (s.resolved) return 'live';
        return 'unresolved';
      },

      resolveComposerMode() {
        if (this.viewportMode === 'desktop') return 'inline';
        return 'inline';
      },

      refreshViewportWidth() {
        this.viewportWidth = (window.visualViewport && window.visualViewport.width) || window.innerWidth || 0;
        this._scheduleJumpToBottomUpdate();
      },

      getVoiceStore() {
        try {
          if (typeof Alpine === 'undefined' || typeof Alpine.store !== 'function') return null;
          return Alpine.store('voice') || null;
        } catch (_err) {
          return null;
        }
      },

      getComposerStore() {
        if (!this.sessionKey || !window.getSessionStore) return null;
        return window.getSessionStore(this.sessionKey);
      },

      readComposerTextFromElement(el) {
        return el ? el.innerText : '';
      },

      readComposerText() {
        var el = this.$refs.messageInput;
        if (el) return this.readComposerTextFromElement(el);
        var s = this.getComposerStore();
        return s ? (s.draftText || '') : '';
      },

      persistComposerDraft(text) {
        var normalized = text || '';
        this.hasContent = normalized.trim().length > 0;
        var s = this.getComposerStore();
        if (s) s.draftText = normalized;
        // Mirror to localStorage so the draft survives full reload and iOS
        // backgrounding/eviction, not just soft SPA navigation (auto-xkdoi).
        // saveDraft removes the key on empty text, so clearComposer() also
        // clears the persisted draft for free.
        if (window.saveDraft) window.saveDraft(this.sessionKey, normalized);
      },

      writeComposerText(text) {
        var normalized = text || '';
        var el = this.$refs.messageInput;
        if (el && el.innerText !== normalized) el.innerText = normalized;
        this.persistComposerDraft(normalized);
      },

      clearComposer() {
        this.writeComposerText('');
      },

      restoreComposerDraft() {
        var s = this.getComposerStore();
        // Prefer the in-memory draft (survives soft SPA nav); fall back to the
        // localStorage mirror, which survives full reload and iOS eviction
        // where the in-memory store is gone (auto-xkdoi).
        var draft = (s && s.draftText) ? s.draftText
                  : (window.loadDraft ? window.loadDraft(this.sessionKey) : '');
        this.writeComposerText(draft || '');
      },

      _selectComposerContents(el, collapseToEnd) {
        if (!el || typeof document === 'undefined' || typeof document.createRange !== 'function') return false;
        if (typeof window.getSelection !== 'function') return false;
        var sel = window.getSelection();
        if (!sel) return false;
        var range = document.createRange();
        range.selectNodeContents(el);
        if (collapseToEnd) range.collapse(false);
        sel.removeAllRanges();
        sel.addRange(range);
        return true;
      },

      focusComposerAtEnd() {
        var el = this.$refs.messageInput;
        if (!el) return false;
        if (typeof el.focus === 'function') el.focus();
        this._selectComposerContents(el, true);
        return true;
      },

      writeComposerTextWithUndo(text) {
        var normalized = text || '';
        var el = this.$refs.messageInput;
        if (!el) {
          this.writeComposerText(normalized);
          return true;
        }
        if (typeof el.focus === 'function') el.focus();
        var usedExec = false;
        try {
          if (typeof document !== 'undefined' &&
              typeof document.execCommand === 'function' &&
              this._selectComposerContents(el, false)) {
            usedExec = document.execCommand('insertText', false, normalized) === true;
          }
        } catch (_err) {
          usedExec = false;
        }
        if (!usedExec) {
          this.writeComposerText(normalized);
        } else {
          this.persistComposerDraft(this.readComposerTextFromElement(el));
        }
        this.focusComposerAtEnd();
        return true;
      },

      canSendComposerText(text) {
        return this.attachments.length > 0 || !!((text || '').trim());
      },

      get showDesktopVoiceImport() {
        // Superseded. Desktop now uses the same voice-first capsule + dictation
        // tile as mobile (the inline composer is hidden when voice is bound), so
        // the desktop "preview strip + import-to-box" flow no longer renders.
        // Kept as a getter returning false so any remaining references no-op.
        return false;
      },

      get desktopVoicePreview() {
        var voice = this.getVoiceStore();
        var shell = window.Autonomy && window.Autonomy.voice && window.Autonomy.voice.shell;
        if (!shell || typeof shell.previewWords !== 'function') return '';
        return shell.previewWords((voice && voice.bufferText) || '', 12);
      },

      importVoiceBufferToComposer() {
        if (!this.showDesktopVoiceImport) return false;
        var voice = this.getVoiceStore();
        if (!voice) return false;
        var snapshot = typeof voice.bufferText === 'string' ? voice.bufferText : '';
        if (!snapshot.trim()) return false;
        var composerStore = this.getComposerStore();
        var draftText = composerStore ? (composerStore.draftText || '') : this.readComposerText();
        var currentDraft = this.readComposerText();
        var nextDraft = draftText.trim() === '' ? snapshot : ((currentDraft || draftText) + '\n\n' + snapshot);
        // Do NOT auto-mute on import. Muting here forced the operator to click
        // Unmute before dictating again — the third click in the desktop
        // dictate->import->send->unmute slog. Leaving the mic live lets the next
        // utterance keep flowing; Send folds in whatever's accumulated.
        this.writeComposerTextWithUndo(nextDraft);
        if (typeof voice.clearBuffer === 'function') {
          voice.clearBuffer();
        } else if (typeof voice.setBufferText === 'function') {
          voice.setBufferText('');
        }
        return true;
      },

      buildComposerBody(text) {
        var trimmed = (text || '').trim();
        var lines = [];
        for (var ai = 0; ai < this.attachments.length; ai++) {
          var att = this.attachments[ai];
          if (att.path) lines.push(att.path);
        }
        if (trimmed) {
          if (lines.length) lines.push('');
          lines.push(trimmed);
        }
        return lines.join('\n');
      },

      // ── Resume from the viewer ──────────────────────────────────
      // Relaunch a terminated session via the SAME /api/session/resume
      // call the session-list Resume button makes (sessions.js). The
      // difference is the operator is already watching this session, so
      // we keep the conversation on screen and drive the
      // terminated→starting→ready transition in place: prime the store so
      // host-0531's lifecycle phase chip lights up in row 1, then poll the
      // (resolved-neutralised) derivation until the harness reports ready.
      async resumeFromViewer() {
        if (this.resumeStarting) return;
        var m = this._resumeMeta;
        if (!m || !m.resumable) return;
        this.resumeStarting = true;
        this.resumeStartErr = '';

        // By name: the session's own machine resumes it from its own record
        // (name@machine runs the route there), so nothing is sent to forge.
        try {
          var res = await fetch('/api/session/' + encodeURIComponent(this._tmuxSession) + '/resume', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: '{}',
          });
          if (!res.ok) {
            var err = await res.json().catch(function () { return {}; });
            throw new Error(err.error || 'Resume failed');
          }
          var data = await res.json();

          // A dead session found in dashboard.db is relaunched under its
          // ORIGINAL tmux_name, so newKey usually equals sessionKey and the
          // existing store entry simply starts receiving live registry +
          // SSE updates. A generated name (dead row absent) re-points the
          // viewer at the fresh session.
          var newKey = data.tmux_name || this.sessionKey;
          // The far machine answers with its own bare name: the session is
          // still over there, at this viewer's @machine.
          var at = String(this.sessionKey || '').lastIndexOf('@');
          if (at > 0 && newKey.indexOf('@') === -1) newKey += this.sessionKey.slice(at);
          var store = window.getSessionStore(newKey);
          // Deliberately DO NOT set store._resuming / store._launching here.
          // Those are a crutch for the session-LIST create flow, which shows
          // an optimistic ``pending-`` placeholder before any real session
          // exists; the list's tile-expiry reconciler only ever clears flags
          // off ``pending-`` keys (sessions.js). A resumed session is a REAL
          // registry row under its own tmux_name, so pinning those sticky
          // flags here desynced the list from the real lifecycle: the card
          // stuck in LAUNCHING after boot (_launching || startupVisible never
          // went false), became non-tappable (sessions.html gates tap on
          // !_launching), and on Close showed "Launching + Ended + Resume"
          // at once (is_live→false derived dead_resumable while _launching/
          // _resuming kept it pinned in the Launching section). startupVisible
          // + is_live already drive section membership correctly for a real
          // session, so we let the registry own it. (Found in a live
          // test.)
          store.isLive = true;          // optimistic; registry confirms + drives phases
          store.resolved = false;       // show boot phases, not the historical "ready"
          if (!store.setupPhase || store.setupPhase === 'pending') {
            store.setupPhase = 'container_starting';
          }
          store.harnessPhase = 'pending';
          store.label = data.label || store.label || this._label;

          if (newKey !== this.sessionKey) {
            this.sessionKey = newKey;
            this.sessionId = newKey;
            if (this._mode === 'page') {
              history.replaceState(history.state || {}, '',
                '/session/' + encodeURIComponent(this.project) + '/' + encodeURIComponent(newKey));
            }
            this._tailUrl = '/api/session/' + encodeURIComponent(this.project)
              + '/' + encodeURIComponent(newKey) + '/tail';
          }

          // Button is now gated off (isLive true); resumeStarting drives the
          // row-1 boot chip until the harness reports ready.
          this._resumeMeta = { resumable: false, sourceId: m.sourceId,
            sessionUuid: m.sessionUuid, filePath: m.filePath };

          window.ensureSessionMessages();
          this._setupWatchers();
          this._armResumeReadyWatch();
        } catch (e) {
          this.resumeStarting = false;
          this.resumeStartErr = (e && e.message) || 'Resume failed';
          var self = this;
          setTimeout(function () { self.resumeStartErr = ''; }, 4000);
        }
      },

      // Clear resumeStarting once the relaunched harness is genuinely up.
      // Drives off the resolved-neutralised _resumePhaseRow so the
      // historical JSONL can't fake an early "ready"; a 120s safety net
      // guarantees the boot chip never sticks if phase markers never land
      // (e.g. a host session that doesn't emit setup_phase).
      _armResumeReadyWatch() {
        var self = this;
        if (this._resumeStartTimer) clearInterval(this._resumeStartTimer);
        var started = Date.now();
        this._resumeStartTimer = setInterval(function () {
          var L = window.Autonomy && window.Autonomy.lifecycle;
          var row = self._resumePhaseRow;
          var done = false;
          if (L && row && self.isLive && L.lifecycleState(row) === 'ready') done = true;
          if (Date.now() - started > 120000) done = true;
          if (done) {
            clearInterval(self._resumeStartTimer);
            self._resumeStartTimer = null;
            self.resumeStarting = false;
          }
        }, 500);
      },

      // ── Configure ───────────────────────────────────────────────
      // Main entry point. Accepts {sessionId, runDir, project, tmuxSession}.

      async configure(cfgOpts) {
        var sessionId = cfgOpts.sessionId || '';
        var project = cfgOpts.project || '';
        var runDir = cfgOpts.runDir || '';
        var tmuxSession = cfgOpts.tmuxSession || '';
        var isLiveHint = cfgOpts._isLive;
        if (sessionId.indexOf('@') !== -1 && window.ownSessionKey) {
          // Opened by this machine's own address: the session is local.
          await window.remotePresenceReady;
          var own = window.ownSessionKey(sessionId);
          if (own !== sessionId) {
            sessionId = own;
            tmuxSession = window.ownSessionKey(tmuxSession);
            if (this._mode === 'page') {
              history.replaceState(history.state || {}, '', '/session/'
                + encodeURIComponent(project || 'session') + '/' + encodeURIComponent(own));
            }
          }
        }

        // ── RunDir path: fetch dispatch tail to resolve identity ──
        if (runDir && !sessionId) {
          this._runDir = runDir;
          this._lcSetState('loading', 'configure: runDir path begin');
          try {
            var res = await fetch('/api/dispatch/tail/' + encodeURIComponent(runDir) + '?after=0');
            if (!res.ok) {
              try {
                var detailRes = await fetch('/api/session/' + encodeURIComponent(runDir));
                if (detailRes.ok) {
                  var detail = await detailRes.json();
                  await this.configure({
                    sessionId: detail.session_id || runDir,
                    project: detail.project || project,
                    tmuxSession: detail.session_id || tmuxSession || runDir,
                    _isLive: isLiveHint !== undefined ? !!isLiveHint : !!detail.is_live,
                  });
                  return;
                }
              } catch (fallbackErr) {}
              this._lcSetState('error', 'configure: dispatch tail fetch failed');
              this.errorMsg = 'Failed to load dispatch run';
              return;
            }
            var data = await res.json();

            sessionId = data.tmux_name || data.session_id || runDir;
            project = data.project || project;
            tmuxSession = data.tmux_session || tmuxSession || sessionId;

            this.sessionKey = sessionId;
            this.sessionId = sessionId;
            this.project = project;
            this.projectLabel = _formatProject(project);
            this._ensureWorkspaceName(project);
            if (this._mode === 'page') window._diagFocusedViewerId = sessionId;

            var store = window.getSessionStore(sessionId);

            // Uploads hydrate in the background, as on the sessionId path:
            // awaiting them here turned any upload-schema fetch failure into
            // an overlay error state even though the tail itself had loaded.
            // Attachments flush into the store when they resolve.
            this._initUploads().catch(function () {});

            if (data.entries && data.entries.length > 0) {
              window.mergeSessionEntries(store, data, 'fetch');
            }
            if (data.cursor) store.committed = data.cursor;
            this._applyMachine(data);
            store.isLive = isLiveHint !== undefined ? !!isLiveHint : !!data.is_live;
            if (data.resolved !== undefined) store.resolved = !!data.resolved;
            store.sessionType = data.type || '';
            store.role = data.role || '';
            store.activityState = data.activity_state || 'idle';
            if (data.offset !== undefined) store.offset = data.offset;
            if (data.seq !== undefined) store.seq = data.seq;
            store.loaded = true;

            this._rebuildDisplay();
            this._lcSetState('ready', 'configure: dispatch tail loaded');
            this._scrollToBottom();

            // Connect to SSE if session identity is known
            if (data.session_id && data.project) {
              window.ensureSessionMessages();
              this._setupWatchers();
            } else if (store.isLive) {
              // Fallback: poll dispatch tail for live updates
              var self = this;
              var offset = data.offset || 0;
              this._pollInterval = setInterval(function () {
                self._pollTail(offset).then(function (newOffset) {
                  if (newOffset !== undefined) offset = newOffset;
                });
              }, 2000);
            }

            if (this._mode === 'overlay') this._updateHeader();
            // Worktree status is rendered in both modes — page-mode header
            // and overlay title-bar both x-show on ``hasWorkspaceChanges``.
            this._refreshWorkspaceStatus();
            return;
          } catch (e) {
            try {
              var sessionDetailRes = await fetch('/api/session/' + encodeURIComponent(runDir));
              if (sessionDetailRes.ok) {
                var sessionDetail = await sessionDetailRes.json();
                await this.configure({
                  sessionId: sessionDetail.session_id || runDir,
                  project: sessionDetail.project || project,
                  tmuxSession: sessionDetail.session_id || tmuxSession || runDir,
                  _isLive: isLiveHint !== undefined ? !!isLiveHint : !!sessionDetail.is_live,
                });
                return;
              }
            } catch (fallbackErr2) {}
            this._lcSetState('error', 'configure: dispatch tail catch');
            this.errorMsg = 'Failed to load: ' + (e.message || e);
            return;
          }
        }

        // ── SessionId path: standard session connection ──
        if (!sessionId) return;

        this.sessionKey = sessionId;
        this.sessionId = sessionId;
        this.project = project;
        this.projectLabel = _formatProject(project);
        this._ensureWorkspaceName(project);
        // Track the session id the page is currently rendering so /api/diag
        // collectors can flag is_focused_viewer correctly. Page mode owns
        // this; panel/overlay sessions read but do not claim focus.
        if (this._mode === 'page') window._diagFocusedViewerId = sessionId;
        this._tailUrl = '/api/session/' + encodeURIComponent(project) + '/' + encodeURIComponent(sessionId) + '/tail';

        var store = window.getSessionStore(sessionId);

        // Backfill org + resume metadata for dead sessions not seeded by
        // /api/dao/active_sessions. graph_source_id/session_uuid/file_path
        // + resumable drive the title-bar Resume affordance; org keeps the
        // legacy dead-session behaviour. Runs once per mount (guarded on
        // _resumeMeta being unfetched) so cache-hit reopens don't refetch.
        if (!store.org || this._resumeMeta === null) {
          var self0 = this;
          fetch('/api/session/' + encodeURIComponent(sessionId))
            .then(function(r) { return r.ok ? r.json() : null; })
            .then(function(data) {
              if (!data) return;
              if (data.org && !store.org) store.org = data.org;
              self0.speaker = data.auto ? 'Auto' : '';
              if (data.resumable !== undefined) store.resumable = !!data.resumable;
              self0._resumeMeta = {
                resumable: !!data.resumable,
                sourceId: data.graph_source_id || '',
                sessionUuid: data.session_uuid || '',
                filePath: data.file_path || '',
              };
            })
            .catch(function() {});
        }

        if (store.loaded) {
          // Instant render from cache — zero network
          this._rebuildDisplay();
          this._lcSetState('ready', 'configure: cache hit, no fetch');
          this._scrollToBottom();
        } else {
          // First visit — fetch is the authoritative initial render.
          // (With tuple-keyed merge, batch order can no longer invert the
          // buffer — the reset just guarantees a clean cold-open.)
          store.entries = [];
          store.localEntries = [];
          store._byRef = {};
          store.toolMap = {};
          store.resultMap = {};
          store._pendingSSE = [];
          store.chain = [];
          store.committed = null;
          store.olderCursor = null;
          store.hasMoreHistory = false;

          store._loading = true;
          window.ensureSessionMessages();
          try { console.log('[lc] '+JSON.stringify({event:'cfg-before-initUploads',wallt:Date.now()})); } catch(e){}

          // _initUploads only builds the attachments list — it's independent of
          // the message backlog and SSE ordering, but it was awaiting ~4.8s of
          // slow /api/graph/settings schema fetches and blocking the viewer
          // settle for no reason. Run it in the background; attachments render
          // when it resolves. (Verified: this await was ~4.8s of the ~7.5s
          // pre-settle block.)
          this._initUploads().catch(function () {});
          try { console.log('[lc] '+JSON.stringify({event:'cfg-after-initUploads-bg',wallt:Date.now()})); } catch(e){}

          // Fetch a backlog whenever one might EXIST. store.resolved is the
          // fast seeded signal (list/registry). But it defaults false, and a
          // dead session opened COLD — direct URL, source-view crosslink, or
          // the inactive-session list — is never seeded, so resolved stayed
          // false and a session with thousands of turns rendered blank ("0
          // entries / Send a message to begin"). The tail endpoint serves a
          // dead session's history straight from the graph even when no JSONL
          // path is recorded, so the right gate is "resolved OR not live":
          //   • live + starting (isLive=true, resolved=false) → still skipped,
          //     preserving the ~2.6–5s settle optimization (the ONLY case it
          //     was ever meant to cover — a brand-new session has no backlog);
          //   • dead (isLive=false) → fetch, and _fetchBacklog's 404 probe
          //     degrades a genuinely-empty/pruned session to the empty state.
          // A session on another fleet machine (<name>@<machine>): its far
          // machine serves the backlog (auto-fd68i).
          var remoteAddress = String(sessionId).indexOf('@') !== -1;
          if (store.resolved || !store.isLive || remoteAddress) try {
            await this._fetchBacklog(store);
            try { console.log('[lc] '+JSON.stringify({event:'cfg-after-fetchBacklog',wallt:Date.now()})); } catch(e){}
          } catch (e) {
            if (e && e.missingSession) {
              // Pruned or unknown session: surface as an explicit error. One
              // that never started has no transcript either, but a reason.
              store._loading = false;
              var failure = await this._startFailure();
              this._showNotStarted(failure, (e && e.message) || 'Session not found', 'configure: messages fetch failed');
              return;
            }
            // New session with no JSONL yet. auto-ja51w C5: gate the
            // flip-to-ready on _isStillLaunching — if the session is genuinely
            // still booting (live, no resolved JSONL, no entries, harness
            // hasn't reached composer_ready), keep state='loading' so the
            // pre-ready slot's phase chip stays rendered. The Alpine $watch
            // below flips state→'ready' automatically once SSE updates the
            // store to a no-longer-launching condition.
            if (this.sessionKey) {
              store._loading = false;
              store.loaded = true;
              this._rebuildDisplay();
              if (this._isStillLaunching(store)) {
                // Stay in loading — pre-ready slot renders the phase chip.
                this._lcEmitSlot(this.loadingPhaseRow, 'configure: still launching, holding loading state');
              } else {
                this._lcSetState('ready', 'configure: no JSONL yet, but session not launching (composer_ready+entries or resolved)');
              }
            } else {
              if (this.state === 'loading') {
                this.errorMsg = 'Failed to connect to session';
                this._lcSetState('error', 'configure: no sessionKey after no-JSONL branch');
              }
              store._loading = false;
              return;
            }
          }

          // Flush pending SSE events that arrived during fetch — the
          // tuple merge makes replay order irrelevant; spans still
          // advance the committed high-water in arrival order.
          var pending = store._pendingSSE;
          store._pendingSSE = [];
          store._loading = false;
          store.loaded = true;
          for (var i = 0; i < pending.length; i++) {
            if (pending[i].span) window.advanceCommittedSpan(store, pending[i].span);
            window.mergeSessionEntries(store, pending[i], 'sse');
          }

          this._rebuildDisplay();
          if (this.state === 'loading' && !this._isStillLaunching(store)) {
            this._lcSetState('ready', 'configure: messages flushed, exiting loading');
          }
          this._scrollToBottom();
        }

        // Ensure SSE subscription (idempotent)
        window.ensureSessionMessages();

        // Hydrate sparse turn-correction overlay state.
        // Sparse: empty payload → empty map → no overlay rendered.
        this._hydrateCorrections();

        // Set up reactive watchers
        this._setupWatchers();

        // Worktree status — pushed live: this machine's rows on the
        // ``worktrees`` topic, another machine's (name@machine_pub) on
        // ``session:remote-worktrees``. A session reads only its own
        // machine's list: any other list lacks its rows and would read as
        // "no changes". registerHandler immediately replays the cached
        // payload (so the indicator paints on first render without a
        // round-trip) and then runs on every change. The /api/worktrees
        // fallback fires only if SSE hasn't delivered anything yet.
        var self = this;
        this._unregisterWorkspaceHandlers();
        this._workspaceStatus = null;
        this._workspaceHandler = function (rows) { self._onWorktrees(rows); };
        this._remoteWorkspaceHandler = function (data) { self._onRemoteWorktrees(data); };
        if (typeof window.registerHandler === 'function') {
          window.registerHandler('worktrees', this._workspaceHandler);
          window.registerHandler('session:remote-worktrees', this._remoteWorkspaceHandler);
        }
        if (!this._workspaceStatus) this._refreshWorkspaceStatus();

        // Restore draft text into contenteditable + attach file-paste handler
        var self = this;
        this.$nextTick(function() {
          var el = self.$refs.messageInput;
          if (!el) return;
          self.restoreComposerDraft();
          // Capture file pastes (text pastes handled by inline onpaste)
          el.addEventListener('paste', function(e) {
            var items = e.clipboardData && e.clipboardData.items;
            if (!items) return;
            var files = [];
            for (var i = 0; i < items.length; i++) {
              if (items[i].kind === 'file') {
                var f = items[i].getAsFile();
                if (f) files.push(f);
              }
            }
            if (files.length) { e.preventDefault(); self.addFiles(files); }
          });
        });
      },

      // ── Lifecycle ───────────────────────────────────────────────

      _visit: window.Autonomy && window.Autonomy.visit ? window.Autonomy.visit() : 0,
      init() {
        this.refreshViewportWidth();
        // Discovery updates the envelope only. Entering the session must not
        // immediately reopen the approval the operator just navigated away from.
        this._approvalDestroyed = false;
        // sessionKey is empty at init (configure() populates it later), so
        // the durable-field read must also fire when the key lands.
        this._checkPendingApproval();
        this.$watch('sessionKey', (key) => {
          this._approvalGeneration++;
          this.pendingApproval = null;
          this.approvalOpening = false;
          this.approvalOpenError = '';
          if (key) this._checkPendingApproval();
          var service = window.Autonomy && window.Autonomy.sessionContributions;
          if (key && service) service.load([key]);
        });
        var approvalSelf = this;
        this._approvalPendingHandler = function (d) {
          if (!d || d.session !== approvalSelf.sessionKey || !d.id) return;
          approvalSelf._checkPendingApproval();
        };
        this._approvalDecidedHandler = function (d) {
          if (d && d.session === approvalSelf.sessionKey) approvalSelf._checkPendingApproval();
        };
        this._centralApprovalHandler = () => this._recheckAfterCentral();
        window.addEventListener('central:refreshed', this._centralApprovalHandler);
        if (typeof window.registerHandler === 'function') {
          window.registerHandler('approval:pending', this._approvalPendingHandler);
          window.registerHandler('approval:decided', this._approvalDecidedHandler);
        }
        if (!this._viewportResizeHandler) {
          var self = this;
          this._viewportResizeHandler = function() {
            self.refreshViewportWidth();
          };
          if (window.visualViewport) {
            window.visualViewport.addEventListener('resize', this._viewportResizeHandler);
          } else {
            window.addEventListener('resize', this._viewportResizeHandler);
          }
        }

        // Auto-reset the drawer tab to 'topics' whenever the session's todo
        // list empties out. Without this, clearing the final todo would leave
        // the viewer stuck on an empty Todos panel after the tab strip hides.
        this.$watch('hasTodos', (now) => {
          if (!now) this.selectedDrawerTab = 'topics';
        });

        // auto-ja51w C5: promote state→'ready' when launching ends.
        // configure() may have left the viewer in state='loading' because
        // the session was still launching (no entries, harness not yet
        // composer_ready). When SSE later delivers an entry OR resolves
        // the registry to a no-longer-launching condition, the viewer
        // must flip state to 'ready' so the entries view renders.
        // The watched expression evaluates _isStillLaunching against the
        // current session store row on every reactivity tick.
        this.$watch(
          () => {
            var store = Alpine.store('sessions')[this.sessionKey];
            return store ? this._isStillLaunching(store) : false;
          },
          (stillLaunching) => { this._launchChanged(stillLaunching); }
        );

        // Publish the authoritative "composer surface active" signal to
        // document.body so the voice side branches caption-suppression and its
        // send path on the IDENTICAL condition where the outbox tile mounts
        // (contract note cbb8497c-a1f). One source of truth → we can't disagree.
        this._syncComposerSignal();
        this.$watch('_composerActive', () => this._syncComposerSignal());
        this.$watch('_tmuxSession', () => this._syncComposerSignal());
        // Re-sync when the voice binding changes (cross-session flips without any
        // local state change) — the getter reads the reactive voice store.
        this.$watch('_crossSessionDictation', () => this._syncComposerSignal());

        // Durable outbox wiring (auto-xkdoi Phase 2): commit on external
        // send-flip (voice), reconcile the optimistic tile as log entries
        // arrive, and restore a mid-flight outbox after reload/eviction.
        this.$watch('_outboxSendKey', () => this._onOutboxSendKey());
        this.$watch('_entryTailKey', () => this._tryReconcileOutbox());
        this.$watch('sessionKey', () => {
          if (!this._outboxRestored) { this._outboxRestored = true; this._restoreOutbox(); }
        });
        if (this.sessionKey && !this._outboxRestored) {
          this._outboxRestored = true; this._restoreOutbox();
        }

        // Keyboard padding toggle — applies to whichever .sv-input is present in the DOM.
        // Harmless when no .sv-input exists (e.g. overlay mode, pre-ready state).
        if (window.visualViewport && !window._svKeyboardListener) {
          window._svKeyboardListener = true;
          window.visualViewport.addEventListener('resize', function() {
            var bar = document.querySelector('.sv-input');
            if (!bar) return;
            var height = window.visualViewport.height;
            var kbOpen = height > 0 && height < window.screen.height * 0.75;   // iOS has said -62 (keyboard-room.js)
            bar.style.paddingBottom = kbOpen ? '0px' : '';
          });
        }

        // Re-fit the active terminal on viewport resize (keyboard open/close,
        // orientation change). Only one session viewer is mounted at a time in
        // page mode, so we refit whichever component has a live terminal.
        if (window.visualViewport && !window._svTermFitListener) {
          window._svTermFitListener = true;
          window.visualViewport.addEventListener('resize', function () {
            document.querySelectorAll('.session-viewer').forEach(function (el) {
              var cmp = window.Alpine && Alpine.$data(el);
              if (cmp && cmp._termInstance) {
                try { cmp._termInstance.fit(); } catch (e) {}
              }
            });
          });
        }

        if (this._mode === 'overlay') {
          // Overlay: expose globals, wait for configure() calls
          var self = this;
          window._livePanelLoad = function(runDir, isLive) {
            self._reset();
            self.configure({ runDir: runDir, _isLive: isLive });
          };
          window._livePanelReset = function() {
            self._reset();
          };
          return;
        }

        if (this._mode === 'panel') {
          // Panel: wait for configure() from design.js
          return;
        }

        // Page mode: parse URL and configure
        var m = window.location.pathname.match(/^\/session\/([^/]+)\/(.+)$/);
        if (!m) {
          this.errorMsg = 'Invalid session URL';
          this._lcSetState('error', 'init: URL pattern mismatch');
          return;
        }
        this.project = decodeURIComponent(m[1]);
        // name%40machine is the same address as name@machine, its store key.
        this.sessionId = decodeURIComponent(m[2]);
        this.projectLabel = _formatProject(this.project);

        var params = new URLSearchParams(window.location.search);
        var tmuxFromUrl = params.get('tmux') || '';

        this.configure({
          sessionId: this.sessionId,
          project: this.project,
          tmuxSession: tmuxFromUrl,
        });
      },

      // Mirror _composerActive onto document.body as the cross-component
      // signal (class + dataset sid). Guarded so we only clear the flag when
      // it's ours, never stomping another mounted viewer's signal.
      _syncComposerSignal() {
        // The shell mirrors the live buffer into the delivery session's outbox
        // so the capturing tile renders. That is NOT a page-global write, so it
        // runs on every surface — gating it with the body signals below stopped
        // board cards from ever staging a capture tile.
        var shell0 = window.Autonomy && window.Autonomy.voice && window.Autonomy.voice.shell;
        if (!this._pageSignals) {
          if (shell0 && typeof shell0.syncViewerOutboxCapture === 'function') shell0.syncViewerOutboxCapture();
          return;
        }
        if (typeof document === 'undefined' || !document.body) return;
        var sid = this._tmuxSession || '';
        if (this._composerActive) {
          document.body.classList.add('sv-viewer-composer-active');
          document.body.dataset.svComposerSession = sid;
        } else if (document.body.dataset.svComposerSession === sid) {
          document.body.classList.remove('sv-viewer-composer-active');
          delete document.body.dataset.svComposerSession;
        }
        // Cross-session cue — CSS-gated body class so the capsule's send fill
        // reacts across navigation without per-component JS reactivity.
        document.body.classList.toggle('sv-cross-session-dictation', this._crossSessionDictation);
        // Publish the viewed session into the voice store (reactive) so the
        // keyboard sheet — which has no per-viewer context — can show the same
        // cross-session "→ target" banner the dictation tile does (#23).
        var voice = this.getVoiceStore();
        if (voice && typeof voice.setViewedSession === 'function') {
          voice.setViewedSession(this._composerActive ? sid : '');
        }
        var shell = window.Autonomy && window.Autonomy.voice && window.Autonomy.voice.shell;
        if (shell && typeof shell.syncViewerOutboxCapture === 'function') {
          shell.syncViewerOutboxCapture();
        }
      },

      // One-shot durable-field read (viewer mount / reload) — live triggers
      // arrive over SSE, this only recovers a pending request the viewer
      // wasn't connected to see.
      // Central changed. A pending Central request is answered by THIS
      // machine's Central: its resolution exists here the moment the operator
      // decides, while a session on another machine learns of it only when
      // the synced row arrives there, after this refresh (postmortem
      // 2026-10-08: the flag stayed until reload). Ask Central first; only
      // an item still waiting falls back to the session's own answer.
      async _recheckAfterCentral() {
        const pending = this.pendingApproval;
        if (pending && pending.attention_id) {
          const key = this.sessionKey;
          try {
            const r = await fetch('/api/attention/items/' + encodeURIComponent(pending.attention_id));
            const body = r.ok ? await r.json() : null;
            const state = body && body.item && body.item.attention_state;
            if (key === this.sessionKey && this.pendingApproval === pending &&
                (r.status === 404 || (state && state !== 'needs_attention'))) {
              this.pendingApproval = null;
              return true;
            }
          } catch (e) { /* fall through to the session's own answer */ }
        }
        return this._checkPendingApproval();
      },

      async _checkPendingApproval() {
        const key = this.sessionKey;
        if (!key || this._approvalDestroyed) return false;
        const generation = ++this._approvalGeneration;
        try {
          const r = await fetch('/api/session/' + encodeURIComponent(key));
          if (!r.ok) return false;
          const p = (await r.json()).pending_approval || null;
          if(this._approvalDestroyed || key !== this.sessionKey || generation !== this._approvalGeneration) return false;
          this.pendingApproval = p && p.id ? p : null;
          return true;
        } catch (e) { return false; }
      },

      async openPendingApproval() {
        if(this.approvalOpening) return;
        const key = this.sessionKey;
        this.approvalOpening = true;
        this.approvalOpenError = '';
        try {
          if(!await this._checkPendingApproval()) throw Error('Could not load the approval. Tap to try again.');
          if(this._approvalDestroyed || key !== this.sessionKey) return;
          const pending = this.pendingApproval;
          if(!pending) return;
          const open = pending.attention_id ? window.openCentralApproval : window.openApprovalOverlay;
          // A session on another machine: its request is read and decided
          // there (the overlay adds _machine=; the signature is made here).
          const at = String(key || '').lastIndexOf('@');
          if(!open || await open(pending.attention_id || pending.id, {
            isCurrent: () => !this._approvalDestroyed && key === this.sessionKey,
            machine: at > 0 ? key.slice(at + 1) : '',
          }) === false) {
            throw Error('This approval is no longer available.');
          }
        } catch(error) {
          if(key === this.sessionKey && !this._approvalDestroyed) this.approvalOpenError = error.message;
        } finally {
          if(key === this.sessionKey) this.approvalOpening = false;
        }
      },

      destroy() {
        this._approvalDestroyed = true;
        this._approvalGeneration++;
        window.removeEventListener('central:refreshed', this._centralApprovalHandler);
        // Do NOT unregister SSE — store keeps accumulating outside component lifecycle
        for (var i = 0; i < this._storeCleanups.length; i++) {
          if (typeof this._storeCleanups[i] === 'function') this._storeCleanups[i]();
        }
        this._storeCleanups = [];
        // Drop the composer-active body signal if it's ours, so the voice side
        // doesn't keep suppressing the caption / branching its send path after
        // we've left the viewer (stale-flag bug those branches must avoid).
        if (typeof document !== 'undefined' && document.body &&
            document.body.dataset.svComposerSession === (this._tmuxSession || '')) {
          document.body.classList.remove('sv-viewer-composer-active');
          document.body.classList.remove('sv-outbox-tile-present');
          document.body.classList.remove('sv-cross-session-dictation');
          delete document.body.dataset.svComposerSession;
          var voice = this.getVoiceStore();
          if (voice && typeof voice.setViewedSession === 'function' &&
              voice.viewedSessionId === (this._tmuxSession || '')) {
            voice.setViewedSession('');
          }
        }
        if (this._mode === 'page' && window._diagFocusedViewerId === this.sessionKey) {
          window._diagFocusedViewerId = null;
        }
        if (this._pollInterval) {
          clearInterval(this._pollInterval);
          this._pollInterval = null;
        }
        if (this._screenshotTimer) {
          clearTimeout(this._screenshotTimer);
          this._screenshotTimer = null;
        }
        if (this._tickInterval) {
          clearInterval(this._tickInterval);
          this._tickInterval = null;
        }
        if (typeof window.unregisterHandler === 'function') {
          if (this._approvalPendingHandler) {
            window.unregisterHandler('approval:pending', this._approvalPendingHandler);
            this._approvalPendingHandler = null;
          }
          if (this._approvalDecidedHandler) {
            window.unregisterHandler('approval:decided', this._approvalDecidedHandler);
            this._approvalDecidedHandler = null;
          }
        }
        if (this._copyFeedbackTimer) {
          clearTimeout(this._copyFeedbackTimer);
          this._copyFeedbackTimer = null;
        }
        if (this._resumeHeartbeatInterval) {
          clearInterval(this._resumeHeartbeatInterval);
          this._resumeHeartbeatInterval = null;
        }
        if (this._resumeStartTimer) {
          clearInterval(this._resumeStartTimer);
          this._resumeStartTimer = null;
        }
        this._unregisterWorkspaceHandlers();
        if (this._viewportResizeHandler) {
          if (window.visualViewport) {
            window.visualViewport.removeEventListener('resize', this._viewportResizeHandler);
          } else {
            window.removeEventListener('resize', this._viewportResizeHandler);
          }
          this._viewportResizeHandler = null;
        }
        // Dispose terminal WS + xterm if the toggle was active. Leaking these
        // holds a server-side tmux attach and exhausts WebSocket slots.
        this._disposeTerminal();
      },

      // ── Setup helpers ───────────────────────────────────────────

      _setupWatchers() {
        var self = this;
        var sid = this.sessionKey;

        // Use ``Alpine.watch`` (global) rather than ``this.$watch``
        // (magic property): the global form returns a teardown function,
        // the magic property returns ``undefined``. The previous code
        // pushed ``this.$watch(...)``'s return into ``_storeCleanups``,
        // so on _reset() the cleanup loop's ``typeof === 'function'``
        // guard rejected every entry and no watcher was ever
        // unsubscribed. After N opens of the overlay, every new SSE
        // entry got ``appendOne()``'d N times — that was the
        // duplicate-message bug.
        function track(teardown) {
          if (typeof teardown === 'function') self._storeCleanups.push(teardown);
        }

        // Tick interval: bump _tick every second so running-tool elapsed times refresh
        if (!this._tickInterval) {
          this._tickInterval = setInterval(function() {
            if (self.isAgentWorking()) self._tick++;
          }, 1000);
        }

        // Single watcher on the store's monotonic merge revision.
        // The old design watched entries.length and coordinated with the
        // merge through a clearable _displayDirty flag — loadOlder's
        // synchronous rebuild cleared the flag before this watcher ran,
        // so the watcher "incrementally appended" indices that were now
        // the shifted OLD tail: duplicate tail tiles after every
        // scroll-up. Revisions are never cleared, so any interleaving of
        // rebuilds and watcher runs converges via _syncDisplayNow().
        track(Alpine.watch(
          function() {
            var s = Alpine.store('sessions')[sid];
            return s ? (s._mergeRev || 0) : 0;
          },
          function() {
            self._syncDisplayNow();
            // A live entry arrived: the machine is answering again.
            self._refetchAfterTimeout();
            if (self.autoScroll) {
              self._scrollToBottom();
            } else {
              self._scheduleJumpToBottomUpdate();
            }
            // Update overlay header if in overlay mode
            if (self._mode === 'overlay') self._updateHeader();
          }
        ));

        // Watch isLive for overlay header updates
        if (this._mode === 'overlay') {
          track(Alpine.watch(
            function() {
              var s = Alpine.store('sessions')[sid];
              return s ? s.isLive : true;
            },
            function() { self._updateHeader(); }
          ));
        }

        // Dispose terminal only on an isLive true -> false transition.
        // A blanket x-effect on the root reacts to any dep change, which
        // caused a race with toggleTerminal's $nextTick mount on dead
        // sessions (open -> effect-dispose -> nextTick-remount -> stuck).
        track(Alpine.watch(
          function() {
            var s = Alpine.store('sessions')[sid];
            return s ? s.isLive : true;
          },
          function(val) {
            if (val === false && self._termInstance) {
              self._disposeTerminal();
              self.showTerminal = false;
            }
          }
        ));

        // On-the-fly gap detection: an SSE payload whose span starts past
        // the committed high-water (or switches files — rollover) fires
        // the same ranged catch-up immediately. Registered per session in
        // a global map the SSE handler consults; torn down with the rest
        // of the watchers.
        window._sessionGapHandlers = window._sessionGapHandlers || {};
        window._sessionGapHandlers[sid] = function (state, span) {
          var s = Alpine.store('sessions')[sid];
          if (!s) return;
          if (s._counters) s._counters.on_the_fly_catchups += 1;
          self._catchUp(s, 'span_' + state).catch(function (e) {
            console.warn('[sessionViewer] span-gap catch-up failed', e);
          });
        };
        track(function () {
          if (window._sessionGapHandlers &&
              window._sessionGapHandlers[sid]) {
            delete window._sessionGapHandlers[sid];
          }
        });

        this._setupResumeRecovery();
      },

      async _ensureWorkspaceName(workspaceId) {
        if (!workspaceId) return '';
        var fallback = _formatProject(workspaceId);
        if (this.project === workspaceId && this.projectLabel && this.projectLabel !== fallback) {
          return this.projectLabel;
        }
        if (this._workspacePromise && this._workspacePromise.id === workspaceId) {
          return this._workspacePromise.promise;
        }
        var self = this;
        var promise = (async function() {
          try {
            // base.html loads schemas.js before page-init runs; the
            // typeof guards against Schema.of were dead. Failures
            // inside the resolver still fall through to ``fallback``
            // via the catch below.
            var Workspace = await window.Schema.of('autonomy.workspace');
            var row = await Workspace.read(workspaceId);
            var payload = row && row.payload;
            var resolved = (payload && typeof payload.name === 'string' && payload.name.trim())
              ? payload.name.trim()
              : fallback;
            if (self.project === workspaceId) self.projectLabel = resolved;
            return resolved;
          } catch (_) {
            return fallback;
          } finally {
            if (self._workspacePromise && self._workspacePromise.id === workspaceId) {
              self._workspacePromise = null;
            }
          }
        })();
        this._workspacePromise = { id: workspaceId, promise: promise };
        return promise;
      },

      async _copyText(text) {
        if (!text) return false;
        try {
          if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
            return true;
          }
        } catch (_) {}
        try {
          var ta = document.createElement('textarea');
          ta.value = text;
          ta.setAttribute('readonly', '');
          ta.style.position = 'fixed';
          ta.style.left = '-9999px';
          document.body.appendChild(ta);
          ta.select();
          ta.setSelectionRange(0, ta.value.length);
          var ok = document.execCommand('copy');
          document.body.removeChild(ta);
          return !!ok;
        } catch (_) {
          return false;
        }
      },

      _markCopied(field) {
        this.copiedField = field;
        if (this._copyFeedbackTimer) clearTimeout(this._copyFeedbackTimer);
        var self = this;
        this._copyFeedbackTimer = setTimeout(function () {
          if (self.copiedField === field) self.copiedField = '';
        }, 1200);
      },

      async copyTmuxSession() {
        // name@<machine's name> (CrossTalk takes it), not name@<machine key>;
        // the key only until the machine's name is known.
        var tmux = this._tmuxSession;
        var shown = this._sessionDisplayName;
        if (shown && shown.indexOf('@') !== -1) tmux = shown;
        if (!tmux) return;
        var copied = await this._copyText(tmux);
        if (!copied) {
          if (window.showToast) window.showToast('Clipboard copy failed', 'error');
          return;
        }
        this._markCopied('tmux');
        if (window.showToast) window.showToast('Copied teamwork session', 'warning');
      },

      _setupResumeRecovery() {
        if (this._resumeRecoveryInstalled || !this.sessionKey || !this._tailUrl) return;
        this._resumeRecoveryInstalled = true;
        this._resumeHeartbeatAt = Date.now();

        var self = this;
        function onVisibility() {
          if (document.visibilityState === 'visible') {
            self._recoverSessionSync('visibility');
          }
        }
        function onPageShow(ev) {
          if (ev && ev.persisted) {
            self._recoverSessionSync('pageshow');
          }
        }
        function onFocus() {
          self._recoverSessionSync('focus');
        }
        function onOnline() {
          self._recoverSessionSync('online');
        }

        document.addEventListener('visibilitychange', onVisibility);
        window.addEventListener('pageshow', onPageShow);
        window.addEventListener('focus', onFocus);
        window.addEventListener('online', onOnline);
        this._storeCleanups.push(function() {
          document.removeEventListener('visibilitychange', onVisibility);
          window.removeEventListener('pageshow', onPageShow);
          window.removeEventListener('focus', onFocus);
          window.removeEventListener('online', onOnline);
          self._resumeRecoveryInstalled = false;
        });

        if (!this._resumeHeartbeatInterval) {
          this._resumeHeartbeatInterval = setInterval(function() {
            self._checkResumeHeartbeat(Date.now());
          }, 5000);
          this._storeCleanups.push(function() {
            if (self._resumeHeartbeatInterval) {
              clearInterval(self._resumeHeartbeatInterval);
              self._resumeHeartbeatInterval = null;
            }
          });
        }
      },

      _checkResumeHeartbeat(now) {
        var current = now || Date.now();
        if (!this._resumeHeartbeatAt) {
          this._resumeHeartbeatAt = current;
          return;
        }
        var elapsed = current - this._resumeHeartbeatAt;
        this._resumeHeartbeatAt = current;
        if (elapsed > 15000) {
          this._recoverSessionSync('heartbeat');
        }
      },

      // Two-round-trip wake protocol (auto-16g9t). On EVERY wake trigger:
      //   1. Unconditionally tear down and re-open the SSE CONNECTION —
      //      a few hundred bytes. readyState is never consulted: iOS
      //      zombie streams report OPEN while delivering nothing (the
      //      old `readyState === 2` gate was the silent
      //      "foregrounded but never catches up" hole). The buffer is
      //      never discarded.
      //   2. ONE ranged catch-up from the last COMMITTED (file, offset)
      //      pair — never a bare byte count, never advanced past
      //      dropped entries. Happy path: a small response with no
      //      entries and the current (file, size).
      async _recoverSessionSync(reason) {
        if (!this.sessionKey || !this._tailUrl || this.state === 'error') return;
        var store = Alpine.store('sessions')[this.sessionKey];
        if (!store) return;
        var c = store._counters;
        if (c) {
          c.wakeups_by_trigger[reason] = (c.wakeups_by_trigger[reason] || 0) + 1;
        }
        if (this._resumeRefreshInFlight) return this._resumeRefreshInFlight;

        var self = this;
        this._resumeRefreshInFlight = (async function() {
          try {
            if (typeof window.reconnectEvents === 'function') {
              var wasDead = !!(window._es && window._es.readyState === 2);
              window.reconnectEvents();
              if (c) {
                c.stream_rebuilds += 1;
                if (wasDead) c.stream_rebuilds_dead += 1;
              }
            }
            await self._catchUp(store, reason);
          } catch (e) {
            console.warn('[sessionViewer] resume catch-up failed (' + reason + ')', e);
          } finally {
            self._resumeRefreshInFlight = null;
          }
          // Also refresh worktree status — files may have changed while
          // the panel was hidden (operator committed elsewhere, agent
          // wrote new files, etc.). Both modes consume this state.
          self._refreshWorkspaceStatus();
        })();
        return this._resumeRefreshInFlight;
      },

      // A session's attachment and `graph share` tiles live with their files,
      // on the session's own machine: its /uploads route answers for it
      // (name@machine reaches that machine), and its output route serves the
      // bytes. Same path for every session; where it runs does not matter.
      async _fetchUploads() {
        var res = await fetch('/api/session/' + encodeURIComponent(this._tmuxSession) + '/uploads',
                              { cache: 'no-store' });
        if (!res.ok) return [];
        var data = await res.json();
        return (data && data.uploads) || [];
      },

      async _initUploads() {
        if (this._uploadsStarted || !this._tmuxSession) return;
        this._uploadsStarted = true;
        var members;
        try {
          members = await this._fetchUploads();
        } catch (err) { members = []; }
        var store = window.getSessionStore(this.sessionKey);
        store._pendingAttachments = [];
        for (var i = 0; i < members.length; i++) {
          var m = members[i];
          if (!m || !m.payload) continue;
          store._pendingAttachments.push(this._buildUploadEntry(m.payload));
        }
        store._pendingAttachments.sort(function(a, b) {
          return (a.timestamp || '').localeCompare(b.timestamp || '');
        });
        // Flush whether or not the timeline has loaded: tiles live in
        // localEntries and the display interleaves them by timestamp at
        // build time, so arriving first cannot misplace them. Waiting for the
        // timeline left them pending until some later upload event, and a
        // viewer opened after the shares showed none of them.
        if (window.flushPendingSessionAttachments) {
          window.flushPendingSessionAttachments(store, 'fetch');
        }
        // Live tiles arrive as session:attachments events, carrying the row
        // (session-store.js), from this machine or another.
      },

      _buildUploadEntry(p) {
        return window.sessionAttachmentEntry(p, this._tmuxSession || p.target_session);
      },

      // The machine this session runs on. A reopened session skips the tail
      // fetch, and the viewer is reused across sessions, so the tail's answer
      // counts only for the session it came for; otherwise the session's
      // registry row (machine, machineReachable) says it.
      get remoteMachine() {
        var key = this.sessionKey;
        if (this._remoteMachine && this._remoteMachineKey === key) return this._remoteMachine;
        var all = window.Alpine && Alpine.store('sessions');
        var s = key && all && all[key];
        if (!s || !s.machine) return null;
        return {name: s.machine, state: s.machineReachable === false ? 'unreachable' : 'reachable'};
      },
      // A microVM session's host, by its organization's label (auto-q6upb):
      // the VM seam's hostLabel. Display only: never remoteMachine, which
      // names a remote dashboard and keys the session as name@machine.
      get vmHost() {
        var all = window.Alpine && Alpine.store('sessions');
        var s = this.sessionKey && all && all[this.sessionKey];
        return (s && s.backend === 'microvm' && s.hostLabel) || '';
      },
      set remoteMachine(value) {
        this._remoteMachine = value;
        this._remoteMachineKey = this.sessionKey;
      },

      _applyMachine(data) {
        if (!data || !data.machine) return;
        if (data.machine_timed_out) {
          // One request ran out of time: keep what is shown and say so. The
          // tail is fetched again when something shows the machine answering
          // (_refetchAfterTimeout); nothing runs while nothing happens.
          this.remoteMachine = {name: data.machine, state: 'timeout',
                                reason: data.machine_timed_out.reason || null,
                                detail: data.machine_timed_out.detail || null};
          return;
        }
        if (data.machine_unreachable) {
          this.remoteMachine = {name: data.machine, state: 'unreachable',
                                since: data.machine_unreachable.since || null};
        } else if (data.machine_not_enabled) {
          this.remoteMachine = {name: data.machine, state: 'not_enabled',
                                reason: data.machine_not_enabled.reason || null,
                                at: data.machine_not_enabled.at || null,
                                detail: data.machine_not_enabled.detail || null};
        } else {
          this.remoteMachine = {name: data.machine, state: 'reachable'};
        }
      },

      // A <name>@<machine> address runs on another fleet machine; known from
      // the address itself, before the remote row arrives.
      get isRemote() {
        return !!this.remoteMachine || String(this._tmuxSession || this.sessionKey || '').indexOf('@') !== -1;
      },

      get machineDown() {
        return !!(this.remoteMachine && this.remoteMachine.state !== 'reachable'
                  && this.remoteMachine.state !== 'timeout');
      },

      // The machine's last answer ran out of time; it is not down.
      get machineSlow() {
        return !!(this.remoteMachine && this.remoteMachine.state === 'timeout');
      },

      // After a timed-out answer, fetch the tail ONCE when something shows
      // the machine answering again: a live event for this session, or a
      // message sent from this view. (Regaining focus already fetches,
      // through _recoverSessionSync.) Never on a timer.
      _refetchAfterTimeout() {
        if (!this.machineSlow || this._timeoutRefetch) return;
        var store = Alpine.store('sessions')[this.sessionKey];
        if (!store) return;
        var self = this;
        this._timeoutRefetch = this._fetchBacklog(store)
          .catch(function () {})
          .then(function () { self._timeoutRefetch = null; });
      },

      machineText() {
        var m = this.remoteMachine;
        if (!m) return this.vmHost;
        if (m.state === 'timeout') {
          return m.name + ' did not answer in time \u2014 retrying';
        }
        if (m.state === 'unreachable') {
          return m.name + ' unreachable' + (m.since
            ? ' since ' + new Date(m.since * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
            : '');
        }
        if (m.state === 'not_enabled') {
          // The code names the failed check and ``at`` which machine decided.
          return typeof window.describeRefusal === 'function'
            ? window.describeRefusal({reason: m.reason, at: m.at}, {there: m.name})
            : String(m.reason || 'remote sessions refused');
        }
        return 'Runs on ' + m.name;
      },

      _applyTailPayload(store, data) {
        if (!store || !data) return;
        this._applyMachine(data);
        if (data.offset !== undefined) store.offset = data.offset || 0;
        if (data.is_live !== undefined) store.isLive = !!data.is_live;
        if (data.resolved !== undefined) store.resolved = !!data.resolved;
        if (data.type !== undefined) store.sessionType = data.type || '';
        if (data.role !== undefined) store.role = data.role || '';
        if (data.activity_state !== undefined) store.activityState = data.activity_state || 'idle';
        if (data.pending_tool_ids !== undefined) {
          var ptids = {};
          for (var p = 0; p < data.pending_tool_ids.length; p++) {
            ptids[data.pending_tool_ids[p]] = true;
          }
          store.pendingToolIds = ptids;
        }
        // APPLY BEFORE ACK (review B7): merge the served batch first; the
        // committed high-water and scroll cursor advance only when the
        // application succeeded. Ack-before-apply marks progress past
        // unapplied content — the loss invariant.
        var applied = true;
        if (data.entries && data.entries.length > 0) {
          try {
            window.mergeSessionEntries(store, data, 'fetch');
          } catch (e) {
            applied = false;
            console.warn('[sessionViewer] merge failed; cursors not committed', e);
          }
        } else if (Array.isArray(data.chain) && data.chain.length && store.chain.length === 0) {
          store.chain = data.chain.slice();
        }
        if (!applied) return;
        if (data.older_cursor !== undefined) store.olderCursor = data.older_cursor;
        if (data.has_more !== undefined) store.hasMoreHistory = !!data.has_more;
        // Forward-delta cursor advances the committed high-water — a
        // fetch's cursor is complete-line-aligned server truth for
        // "everything up to here has been served AND applied".
        // MONOTONIC (round-1 addendum item 2): two racing catch-ups can
        // resolve out of order; a stale response's cursor must never
        // regress committed (executed race: 900 → 700, self-healing but
        // wasteful). Advance only forward in (chain position, off) order.
        if (data.cursor && data.cursor.file) {
          var curC = store.committed;
          var advance = !curC;
          if (curC) {
            if (data.cursor.file === curC.file) {
              advance = data.cursor.off >= curC.off;
            } else {
              var ci = store.chain.indexOf(curC.file);
              var ni = store.chain.indexOf(data.cursor.file);
              advance = ci !== -1 && ni !== -1 && ni > ci;
            }
          }
          if (advance) {
            store.committed = { file: data.cursor.file, off: data.cursor.off };
          }
        } else if (Array.isArray(data.window_spans) && data.window_spans.length &&
                   !store.committed) {
          // Cold-open reverse window: anchor committed at the newest
          // span's end so the first SSE span has a contiguity baseline.
          var lastSpan = data.window_spans[data.window_spans.length - 1];
          store.committed = { file: lastSpan.file, off: lastSpan.to };
        }
      },

      // Bring displayEntries up to the store's merge revision. Idempotent
      // and monotonic — safe to call from the watcher, loadOlder, and
      // configure in any interleaving (the _displayDirty race is gone).
      _syncDisplayNow() {
        var s = Alpine.store('sessions')[this.sessionKey];
        if (!s) return;
        var rev = s._mergeRev || 0;
        if (rev === (this._displayedRev || 0) &&
            s.entries.length === (this._displayedLen || 0)) return;
        if ((s._structureRev || 0) > (this._displayedRev || 0) ||
            s.entries.length < (this._displayedLen || 0)) {
          this._rebuildDisplay();
          return;
        }
        // Pure tail-appends since the last handled revision.
        for (var i = (this._displayedLen || 0); i < s.entries.length; i++) {
          window.SessionDisplay.appendOne(this.displayEntries, s.entries, i);
        }
        this._displayedRev = rev;
        this._displayedLen = s.entries.length;
      },

      _initialTailUrl() {
        return this._tailUrl + '?tail_entries=' + this._tailEntries;
      },

      _olderTailUrl(cursor) {
        return this._tailUrl
          + '?tail_entries=' + FAST_OPEN_TAIL_LINES
          + '&before_file=' + encodeURIComponent(cursor.file)
          + '&before=' + encodeURIComponent(cursor.off);
      },

      // ── Scroll helpers ──────────────────────────────────────────

      _scrollToBottom() {
        // Double-RAF after $nextTick: ensures Alpine has processed the x-for
        // template AND the browser has laid out all entries before we measure
        // scrollHeight. Critical for initial loads with 1000+ entries.
        // The container can legitimately be missing for a few frames while
        // the ready-state subtree renders, so retry briefly rather than
        // dropping the pin — a silent no-op here is exactly what shipped
        // the open-at-top regression.
        var self = this;
        var attempts = 0;
        function pin() {
          var el = self._entriesEl();
          if (!el) {
            if (attempts++ < 10) { requestAnimationFrame(pin); return; }
            console.warn('[sessionViewer] scroll-to-bottom skipped: entries container never appeared');
            return;
          }
          el.scrollTop = el.scrollHeight;
          self._lastScrollTop = el.scrollTop;
          self.showJumpToBottom = false;
        }
        this.$nextTick(function() {
          requestAnimationFrame(function() {
            requestAnimationFrame(pin);
          });
        });
      },

      async loadOlder() {
        if (this.loadingOlder || !this.hasMoreHistory || !this.olderCursor || !this._tailUrl) return;
        var store = Alpine.store('sessions')[this.sessionKey];
        if (!store) return;
        var el = this._entriesEl();
        var prevHeight = el ? el.scrollHeight : 0;
        var prevTop = el ? el.scrollTop : 0;
        this.loadingOlder = true;
        try {
          var res = await fetch(this._olderTailUrl(this.olderCursor));
          if (!res.ok) {
            throw new Error('History fetch failed (' + res.status + ')');
          }
          var data = await res.json();
          if (data.error) throw new Error(data.error);
          if (data.offset !== undefined) store.offset = data.offset || store.offset || 0;
          if (data.is_live !== undefined) store.isLive = !!data.is_live;
          if (data.resolved !== undefined) store.resolved = !!data.resolved;
          if (data.older_cursor !== undefined) store.olderCursor = data.older_cursor;
          if (data.has_more !== undefined) store.hasMoreHistory = !!data.has_more;
          if (data.entries && data.entries.length > 0) {
            window.mergeSessionEntries(store, data, 'fetch');
            // Bring the display current NOW so the scroll anchor math
            // sees the inserted tiles; the merge-revision watcher will
            // find nothing left to do (idempotent, no cleared flag).
            this._syncDisplayNow();
            var self = this;
            this.$nextTick(function() {
              requestAnimationFrame(function() {
                var scroller = self._entriesEl();
                if (!scroller) return;
                var delta = scroller.scrollHeight - prevHeight;
                scroller.scrollTop = prevTop + delta;
              });
            });
          }
        } catch (err) {
          console.warn('[sessionViewer] older-history fetch failed', err);
        } finally {
          this.loadingOlder = false;
        }
      },

      onScroll() {
        window.SessionRenderer.onScroll.call(this);
        this._updateJumpToBottom();
        var el = this._entriesEl();
        if (!el) return;
        if (el.scrollTop < 80 && this.hasMoreHistory && !this.loadingOlder) {
          this.loadOlder();
        }
      },

      _updateJumpToBottom() {
        // The state guard must come before any $refs read: this runs from
        // init() (via refreshViewportWidth), and touching $refs before the
        // ready subtree has rendered its first x-ref permanently caches an
        // empty $refs proxy for this component's root context — every later
        // read (scroll pin, composer, terminal) then silently fails. That
        // cache poisoning was the open-at-top regression (graph note
        // efb90d5d-f5b).
        if (this.state !== 'ready') {
          this.showJumpToBottom = false;
          return;
        }
        var el = this._entriesEl();
        if (!el || this._mode !== 'page' || this.showTerminal || !this.entries.length) {
          this.showJumpToBottom = false;
          return;
        }
        var distance = el.scrollHeight - el.scrollTop - el.clientHeight;
        this.showJumpToBottom = el.clientHeight > 0 && distance > el.clientHeight * 3;
      },

      _scheduleJumpToBottomUpdate() {
        var self = this;
        this.$nextTick(function () {
          requestAnimationFrame(function () { self._updateJumpToBottom(); });
        });
      },

      jumpToBottom() {
        this.showJumpToBottom = false;
        this.resumeScroll();
      },

      // ── Screenshot injection indicator ──────────────────────────

      showScreenshotInjected() {
        this.screenshotInjected = true;
        if (this._screenshotTimer) clearTimeout(this._screenshotTimer);
        var self = this;
        this._screenshotTimer = setTimeout(function() {
          self.screenshotInjected = false;
          self._screenshotTimer = null;
        }, 3000);
      },

      // ── Label editing ───────────────────────────────────────────

      saveLabel(event) {
        var store = Alpine.store('sessions')[this.sessionKey];
        // name@machine reaches the session's own machine (@remote route).
        if (!store || !this.sessionKey || !store.isLive) return;
        var newLabel = (event.target.textContent || '').trim();
        if (newLabel === this.sessionKey) newLabel = '';
        if (newLabel === (store.label || '')) return;
        store.label = newLabel;
        fetch('/api/session/' + encodeURIComponent(this.sessionKey) + '/label', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ label: newLabel }),
        });
      },

      // ── Page-specific helpers ───────────────────────────────────

      toolLabel(toolId) {
        var info = this._toolMap[toolId];
        return info ? info.tool_name + ' result' : 'result';
      },

      addFiles(fileList) {
        for (var fi = 0; fi < fileList.length; fi++) {
          var file = fileList[fi];
          var id = ++this._nextAttachId;
          var isImage = file.type.startsWith('image/');
          var att = {
            id: id, name: file.name, isImage: isImage, dataUrl: null,
            path: null, rel_path: null, mime: null, size: null,
          };
          this.attachments.push(att);

          if (isImage) {
            (function(attId, self) {
              var reader = new FileReader();
              reader.onload = function(e) {
                var found = self.attachments.find(function(a) { return a.id === attId; });
                if (found) found.dataUrl = e.target.result;
              };
              reader.readAsDataURL(file);
            })(id, this);
          }

          this.uploading = true;
          var form = new FormData();
          form.append('file', file);
          var tmux = this._tmuxSession;
          // The session's own upload route: name@machine lands the file on
          // the session's machine, where the session can read it.
          var uploadUrl = tmux ? '/api/session/' + encodeURIComponent(tmux) + '/upload'
                               : '/api/upload';
          var self = this;
          (function(attId) {
            var doFetch = (window.Autonomy && window.Autonomy.fetch) || fetch;
            doFetch(uploadUrl, { method: 'POST', body: form })
              .then(function(r) { return r.json(); })
              .then(function(data) {
                if (data.ok) {
                  var found = self.attachments.find(function(a) { return a.id === attId; });
                  if (found) {
                    var meta = (data.files && data.files[0]) || data;
                    found.path = meta.path;
                    found.rel_path = meta.rel_path || '';
                    found.mime = meta.mime || '';
                    found.size = meta.size || 0;
                  }
                } else {
                  console.warn('[sessionViewer] upload error:', data.error);
                  self._failAttachment(attId, data.error || 'upload refused');
                }
              })
              .catch(function(e) {
                console.warn('[sessionViewer] upload failed:', e);
                self._failAttachment(attId, 'upload failed');
              })
              .finally(function() { self._settleUploading(); });
          })(id);
        }
      },

      // A refused or failed upload is marked on its chip, never left pending:
      // a pending attachment holds `uploading`, and `uploading` holds Send.
      _failAttachment(attId, error) {
        var found = this.attachments.find(function(a) { return a.id === attId; });
        if (found && !found.path) found.error = String(error);
      },

      // Uploading while any attachment has neither a path nor an error.
      _settleUploading() {
        this.uploading = this.attachments.some(function(a) { return !a.path && !a.error; });
      },

      // Contenteditable input handler — synchronous draft persistence.
      // The previous 300ms debounce raced with sendMessage: the pending timer
      // could fire after send cleared s.draftText, writing the sent text back
      // and resurfacing it as a "ghost" in the input on navigate-back. The
      // store write is a plain in-memory Alpine assignment; no I/O, so the
      // debounce wasn't buying anything. _draftTimer is now unused but left
      // in place to avoid churning the data-fields block.
      onInput(el) {
        this.loginSaid = false;
        this.persistComposerDraft(this.readComposerTextFromElement(el));
      },

      async sendMessage() {
        var el = this.$refs.messageInput;
        if (!el) return;
        // Desktop voice: fold any live dictation into the composer BEFORE
        // reading it, so a single Send click captures speech + typed text. This
        // removes the separate "import to box" click (and, with the auto-mute
        // gone, the unmute click) — desktop dictation is now one click like
        // mobile instead of import->send->unmute.
        if (this.showDesktopVoiceImport) {
          this.importVoiceBufferToComposer();
        }
        var text = this.readComposerText();
        if (!this.canSendComposerText(text) || this.sending) return;
        // Block if any attachment upload is still in flight — sending now
        // would post a body without paths and skip the substrate write.
        if (this.uploading) return;
        // Claude's own /login opens a field in the terminal that this page
        // doesn't show, and the next messages would land in it. The words stay
        // in the box; under it stands the way to the sign-in that can be seen.
        if (this.isClaudeHarness && !this.attachments.length && text.trim().toLowerCase() === '/login') {
          this.loginSaid = true;
          return;
        }
        this.sending = true;
        var tmux = this._tmuxSession;
        try {
          // Compose attachments + text into one tmux paste so the agent's
          // transcript records a single user turn whose content is the
          // image path(s) plus the operator's description, instead of the
          // previous N+1 turns (one per attachment, one for the text). The
          // viewer's user-turn renderer detects ``/tmp/<filename>.<ext>``
          // lines in the body and surfaces inline thumbnails for each.
          var body = this.buildComposerBody(text);
          if (!body) return;

          // Durable optimistic send: stage the message in the outbox (shows the
          // pending tile + persists to localStorage), clear the composer right
          // away (the text is now safely held in the outbox, never the ether),
          // then run the durable send. The composer clears on STAGING, not on
          // HTTP 200 — confirmation is the JSONL log echo (reconciliation), and
          // a failed/timed-out send parks the tile in 'unconfirmed', recoverable.
          var sid = this.sessionKey;
          var s = window.getSessionStore(sid);
          // One message in flight per session. If an outbox is already pending
          // (sending or unconfirmed), do NOT stage a second send — this is the
          // guard the capsule path (_commitBuffer) already has; the viewer Send
          // button was missing it, so repeated taps re-POSTed the same text (the
          // duplicate-send the operator demonstrated). A stuck message is retried
          // explicitly via resendOutbox(), not by tapping Send again.
          if (s && s.outbox && (s.outbox.state === 'sending' || s.outbox.state === 'unconfirmed')) {
            this.sending = false;
            return;
          }
          var localId = window.newOutboxId ? window.newOutboxId() : ('ob_' + (s ? (s.seq || 0) : 0));
          if (!s || !window.stageOutboxSend) {
            console.warn('[sessionViewer] durable outbox engine unavailable; composer left intact');
            return;
          }
          var sendPromise = window.stageOutboxSend(sid, {
            localId: localId,
            state: 'sending',
            source: 'manual',
            text: body,
            ts: Date.now(),
          }, { tmuxSession: tmux });
          this.clearComposer();   // text safely staged in outbox; also clears the persisted draft
          el.blur();

          var ok = await sendPromise;
          if (ok) this._refetchAfterTimeout();

          // Tiles are recorded only after a tmux-accepted send -- so the
          // viewer tile only appears for attachments actually sent -- and on
          // the session's own machine, where the files are.
          var sent = this.attachments.filter(function(a) { return a.rel_path; });
          if (ok && tmux && sent.length) {
            var ts = new Date().toISOString();
            try {
              await fetch('/api/session/' + encodeURIComponent(tmux) + '/uploads', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ uploads: sent.map(function(a) {
                  return { filename: a.name, rel_path: a.rel_path, mime: a.mime || '',
                           size: a.size || 0, timestamp: ts };
                }) }),
              });
            } catch (err) {
              console.warn('[sessionViewer] upload tile record failed:', err);
            }
          }
          var failed = this.attachments.filter(function(a) { return a.error; }).length;
          if (failed && window.showToast) {
            window.showToast('Sent without ' + failed + (failed === 1
              ? ' attachment that' : ' attachments that') + ' failed to upload', 'warning');
          }
          this.clearAttachments();
        } catch (e) {
          console.warn('[sessionViewer] send failed:', e);
        } finally {
          this.sending = false;
        }
      },

      // ── Terminal toggle ──────────────────────────────────────────

      toggleTerminal() {
        if (!this._tmuxSession) return;  // guard: nothing to attach to
        this.showTerminal = !this.showTerminal;
        if (this.showTerminal) {
          var self = this;
          this.$nextTick(function () {
            // State may have flipped back to false between the toggle call
            // and $nextTick (e.g. the isLive-transition watch disposed us
            // after the user tapped a dead session's toggle). Bail cleanly
            // instead of mounting into a hidden/disposed container.
            if (!self.showTerminal) return;
            var container = self.$refs.termContainer;
            if (!container || typeof window.mountTerminal !== 'function') return;
            // The emulator is fetched on first use rather than by every page
            // in the shell, so mounting waits for it. Re-check the toggle
            // afterwards: the wait is a real gap, and the reader may have
            // closed the terminal or left the session inside it.
            var ready = typeof window.ensureTerminalLibs === 'function'
              ? window.ensureTerminalLibs()
              : Promise.resolve();
            ready.then(function () {
              if (!self.showTerminal || !self.$refs.termContainer) return;
              self._termInstance = window.mountTerminal(container, self._tmuxSession);
              // Fit after mount — the grid row is now sized and the terminal can measure
              setTimeout(function () {
                if (self._termInstance) self._termInstance.fit();
              }, 50);
            }).catch(function (err) {
              console.warn('terminal libraries failed to load', err);
            });
          });
        } else {
          if (this._termInstance) {
            try { this._termInstance.dispose(); } catch (e) {}
            this._termInstance = null;
          }
          // The composer is behind x-if while the terminal is open, so Alpine
          // creates a fresh (empty) contenteditable when this flips back. Its
          // draft is still durable in the session store/localStorage; hydrate
          // the replacement element once the DOM has been remounted.
          var self = this;
          this.$nextTick(function () {
            if (!self.showTerminal) self.restoreComposerDraft();
          });
        }
      },

      _disposeTerminal() {
        if (this._termInstance) {
          try { this._termInstance.dispose(); } catch (e) {}
          this._termInstance = null;
        }
        this.showTerminal = false;
      },

      // ── Interrupt (Escape key) ────────────────────────────────────

      async interrupt() {
        var tmux = this._tmuxSession;
        if (!tmux) return;
        try {
          await fetch('/api/session/' + encodeURIComponent(tmux) + '/interrupt', {
            method: 'POST',
          });
        } catch (e) {
          console.warn('[sessionViewer] interrupt failed:', e);
        }
      },

      // ── Background (Ctrl-B) — Claude harness only ───────────────
      // Claude reads Ctrl-B as "background the running tool" rather
      // than cancelling it (which is what Escape does).

      async background() {
        var tmux = this._tmuxSession;
        if (!tmux) return;
        try {
          await fetch('/api/session/' + encodeURIComponent(tmux) + '/background', {
            method: 'POST',
          });
        } catch (e) {
          console.warn('[sessionViewer] background failed:', e);
        }
      },

      // ── Turn-correction overlay hydration / mutation ───────────
      //
      // All correction state lives in the shared session store's single
      // ``_turnCorrections`` map, written through ``window.applyTurnCorrection``.
      // Hydration seeds it from persisted rows; accept/dismiss update it
      // optimistically and reconcile against the server row. The viewer holds
      // no duplicate map, appends nothing to ``entries``, and never emits a
      // synthetic message entry — the renderer joins tiles to this one map.

      // Pull persisted correction rows for this session and seed the store
      // map. Sparse: empty response → empty map. Failures are swallowed so a
      // transient persistence outage doesn't block the rest of the viewer.
      async _hydrateCorrections(opts) {
        if (!this.sessionKey) return;
        var token = ++this._correctionHydrateToken;
        try {
          var url = '/api/session/' + encodeURIComponent(this.sessionKey) + '/turn-corrections';
          if (opts && opts.fresh) {
            url += '?_=' + Date.now();
          }
          var res = await fetch(url, {
            cache: 'no-store',
            headers: { 'Cache-Control': 'no-cache' },
          });
          if (!res.ok) return;
          var data = await res.json();
          if (token !== this._correctionHydrateToken) return;
          var ss = window.getSessionStore(this.sessionKey);
          if (!ss) return;
          var rows = (data && data.corrections) || [];
          for (var i = 0; i < rows.length; i++) {
            window.applyTurnCorrection(ss, rows[i]);
          }
        } catch (e) {
          // best-effort
        }
      },

      async acceptCorrection(entry) {
        return this._transitionCorrection(entry, 'accept', 'accepted');
      },

      async dismissCorrection(entry) {
        return this._transitionCorrection(entry, 'dismiss', 'dismissed');
      },

      async _transitionCorrection(entry, action, terminalStatus) {
        if (!entry || !entry.message_id) return;
        var ss = window.getSessionStore(this.sessionKey);
        if (!ss) return;
        var c = (ss._turnCorrections || {})[entry.message_id];
        if (!c) return;
        // Optimistic UI: flip the store state immediately so the tile reacts
        // without a round-trip; the network call confirms or rolls back.
        var prev = c.status;
        window.applyTurnCorrection(ss, Object.assign({}, c, { status: terminalStatus }));
        try {
          var url = '/api/session/' + encodeURIComponent(this.sessionKey)
            + '/turn-corrections/' + encodeURIComponent(entry.message_id)
            + '/' + action;
          var res = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ original_sha256: c.original_sha256 || '' }),
          });
          if (!res.ok) {
            if (res.status === 409) {
              // Server rejected our transition (stale/already-terminal) —
              // rehydrate the authoritative row rather than guess.
              await this._hydrateCorrections({ fresh: true });
              return;
            }
            // Roll back on failure so the operator can retry.
            window.applyTurnCorrection(ss, Object.assign({}, c, { status: prev }));
            return;
          }
          var body = await res.json();
          var serverRow = body && body.correction;
          if (serverRow) {
            window.applyTurnCorrection(ss, serverRow);
          }
        } catch (e) {
          window.applyTurnCorrection(ss, Object.assign({}, c, { status: prev }));
        }
      },

      // ── Backfill fetch ──────────────────────────────────────────

      // Taken back while it waits for its image: as closing any session.
      async endWait() {
        if (this.endingWait) return;
        this.endingWait = true;
        var done = await fetch('/api/terminal/' + encodeURIComponent(this.sessionId) + '/kill', { method: 'POST' })
          // 404: the session had ended a moment before, which is done too.
          .then(function (r) { return r.ok || r.status === 404; }, function () { return false; });
        if (done) window.location.assign('/sessions'); else this.endingWait = false;
      },

      // The secrets step closed with this one stored: now the start is the way on.
      secretStored(entry) {
        if (!entry || entry !== this.errorSecret) return;
        this.errorSecret = '';
        this.errorMsg = 'It’s added. Start the session again.';
      },

      // The card's Retry: the same session again, under its name. The page is
      // read anew and follows the start as it does any other.
      async startAgain() {
        if (this.againBusy) return;
        this.againBusy = true;
        this.againSaid = await window.Autonomy.lifecycle.retry({ tmux_name: this.sessionId });
        if (this.againSaid) this.againBusy = false;
        else window.location.reload();
      },

      // The keys it started without: asked once it runs, when a secret was
      // added, and now and then while the line stands, because one may have
      // arrived meanwhile. No answer: what stood there stays.
      async _loadMissingKeys() {
        var key = this.sessionKey, self = this;
        clearTimeout(this._missingTimer);
        try {
          var res = await fetch('/api/session/' + encodeURIComponent(this.sessionId || key));
          var info = res.ok ? await res.json() : null;
          if (this.sessionKey !== key) return;
          if (info) { this.missingKeys = info.missing_keys || null; this.missingSaid = ''; this.refusedSignin = info.refused_signin || null; }
        } catch (e) { /* as above */ }
        clearTimeout(this._missingTimer);
        var state = (this.refusedSignin || {}).state, out = this.signinRefused() && !this.signinReady(), soon = out && this._signinTries > 0 && state !== 'refused' && (state !== 'restart' || this._signinRestarting);
        if (soon) this._signinTries--;
        if (this._signinRestarting && (!soon || state === 'ready')) this._signinRestarting = this.missingBusy = false;
        if ((this.missingKeys || out) && this.sessionKey === key) {
          this._missingTimer = setTimeout(function again() {
            if (document.hidden) self._missingTimer = setTimeout(again, 20000);
            else self._loadMissingKeys();
          }, soon ? 3000 : 20000);
        }
      },

      // For the line of a refused sign-in, while it stands: once for each
      // refusal the page has no way out of yet. It may be noted a moment later,
      // and a restart takes one, so the first few times follow quickly.
      askSignin() {
        if (!this.signinRefused()) return;
        var i = this.entries.length - 1, r = this.refusedSignin;
        while (!this.isRefusedSignin(this.entries[i])) i--;
        var line = this.entries[i].timestamp || 'now';
        if (r && r.state !== 'ready' || this._signinAsked === line) return;
        this._signinAsked = line;
        this._signinTries = 5;
        this._loadMissingKeys();
      },

      // Whether the last thing this session has to say is that its sign-in was
      // refused. Read off the conversation, so it goes with the next answer.
      signinRefused() {
        for (var i = this.entries.length - 1; i >= 0; i--) {
          var e = this.entries[i];
          if (e && (e.type === 'assistant_text' || e.type === 'tool_use')) return this.isRefusedSignin(e);
        }
        return false;
      },

      // An answer is possible again: a real one came since the last refusal, or
      // the session started anew after it, so it has the sign-in as it is now.
      // "ready" alone can come before the refusal is noted.
      signinReady() {
        var i = this.entries.length - 1, r = this.refusedSignin;
        while (i >= 0 && !this.isRefusedSignin(this.entries[i])) i--;
        return i >= 0 && (!this.signinRefused() || !!r && r.state === 'ready' && !!r.since && r.since * 1000 > Date.parse(this.entries[i].timestamp || ''));
      },
      // What the person wrote: not what we say to a session that starts.
      _personsWords(e) {
        return e && e.type === 'user' && typeof e.content === 'string' && !this.isUserNoise(e) && !/^Session \S+ (?:started in workspace|resumed at) /.test(e.content) ? e.content.trim() : '';
      },
      // The message a refused line was the answer to, when a person wrote it.
      _refusedWords(entry) {
        for (var i = this.entries.indexOf(entry) - 1; i >= 0; i--) {
          var e = this.entries[i];
          if (e.type === 'assistant_text' || e.type === 'crosstalk' || e.type === 'tool_use') return '';
          if (e.type === 'user' && !this.isUserNoise(e)) return this._personsWords(e);
        }
        return '';
      },
      // Sent once more since: then nothing stands under it any longer.
      refusedIsOver(entry) {
        var words = this._refusedWords(entry), self = this;
        return words !== '' && this.entries.slice(this.entries.indexOf(entry) + 1).some(function (e) { return self._personsWords(e) === words; });
      },
      // Under the person's last message, when the refusal was its answer and
      // they have written nothing since.
      canSendAgain(entry) {
        if (!this.isLive || !this.isRefusedSignin(entry) || !this._refusedWords(entry) || !this.signinReady()) return false;
        var self = this;
        return !this.entries.slice(this.entries.indexOf(entry) + 1).some(function (e) { return self._personsWords(e) !== ''; });
      },
      // The same id from every page that shows it: what is on its way already isn't sent a second time.
      async sendAgain(entry) {
        var words = this._refusedWords(entry), s = window.getSessionStore(this.sessionKey), mark = entry.timestamp || 'now';
        if (!words || !this.canSendAgain(entry) || this.sentAgain === mark || s.outbox && (s.outbox.state === 'sending' || s.outbox.state === 'unconfirmed')) return;
        this.sentAgain = mark;
        var ok = await window.stageOutboxSend(this.sessionKey, { localId: 'again_' + String(entry.timestamp || '').replace(/\W/g, ''), state: 'sending', source: 'manual', text: words, ts: Date.now() }, { tmuxSession: this._tmuxSession });
        if (ok) this._refetchAfterTimeout(); else this.sentAgain = '';
      },
      async restartSignedIn() {
        if (await this._missingPost('/restart')) { this._signinRestarting = true; this._signinAsked = ''; this.refusedSignin = null; this.askSignin(); }
      },

      addMissingKey(entry) {
        this.missingSaid = '';
        var self = this;
        return window.AutonomyOnboarding.openSecret(entry).catch(function (e) { self.missingSaid = e.message + ' Try again.'; });
      },

      async _missingPost(path) {
        this.missingBusy = true;
        this.missingSaid = '';
        try {
          var res = await fetch('/api/session/' + encodeURIComponent(this.sessionId || this.sessionKey) + path, { method: 'POST' });
          if (res.ok) return true;
          var body = await res.json().catch(function () { return {}; });
          this.missingSaid = body.error || 'That didn’t work. Try again.';
        } catch (e) { this.missingSaid = 'That didn’t work. Try again.'; }
        this.missingBusy = false;
        return false;
      },

      async putMissingKeysAway() {
        if (await this._missingPost('/missing-keys/put-away')) { this.missingKeys = null; this.missingBusy = false; clearTimeout(this._missingTimer); }
      },

      async restartForKeys() {
        if (await this._missingPost('/restart')) { this.missingKeys = null; clearTimeout(this._missingTimer); }
      },

      async _launchChanged(stillLaunching) {
        if (!stillLaunching && this.state === 'ready') this._loadMissingKeys();
        if (!stillLaunching && this.state === 'loading') {
          // It may have failed while the page waited: the reason then, not an
          // empty session. The store can't say: a failed start still counts as
          // running while it is cleaned up. With an entry it started.
          var ended = Alpine.store('sessions')[this.sessionKey];
          if (!ended || !(ended.entries || []).length) {
            var key = this.sessionKey;
            var failure = await this._startFailure();
            if (this.sessionKey !== key || this.state !== 'loading') return;
            if (failure) { this._showNotStarted(failure, '', 'watch: the start failed'); return; }
          }
          this._lcSetState('ready', 'watch: launching ended (entries arrived or session resolved)');
          // Repaint so the entries view replaces the loading slot.
          this._rebuildDisplay();
          this._scrollToBottom();
        }
      },

      _showNotStarted(failure, otherwise, why) {
        var needs = String((failure && failure.needs) || '');
        this.errorMsg = (failure && failure.reason) || otherwise;
        this.errorTitle = failure ? 'This session didn’t start' : '';
        this.errorSignIn = needs === 'assistant-sign-in';
        this.errorSecret = needs.startsWith('secret:') ? needs.slice(7) : '';
        this.errorAccess = needs.startsWith('workspace-access:') ? needs.slice(17) : '';
        this.errorAgain = !!(failure && failure.start_again) && this._mode === 'page'
          && String(this.sessionId).indexOf('@') === -1;
        this._lcSetState('error', why);
      },

      // Why it did not start, or null. A failed start is cleaned up before it
      // is called failed again; that is waited for, a minute at most.
      async _startFailure() {
        try {
          for (var i = 0; i < 60; i++) {
            var res = await fetch('/api/session/' + encodeURIComponent(this.sessionId || this.sessionKey));
            var info = res.ok ? await res.json() : null;
            if (!info || info.state !== 'STOPPING') return (info && info.start_failure) || null;
            await new Promise(function (go) { setTimeout(go, 1000); });
          }
        } catch (e) { /* no answer: nothing to say */ }
        return null;
      },

      async _fetchBacklog(store) {
        // Probe first: 404 means the session does not exist and the viewer
        // must surface an error state (auto-ylj6r test #19). We do a HEAD-
        // equivalent lightweight GET so we can inspect response.status.
        var probe = await fetch(this._initialTailUrl());
        if (probe.status === 404) {
          var err = new Error('Session not found');
          err.missingSession = true;
          try {
            var body = await probe.json();
            if (body && body.error) err.message = body.error;
          } catch (e) { /* best-effort */ }
          throw err;
        }
        if (!probe.ok) {
          var perr = new Error('Tail request failed (' + probe.status + ')');
          perr.failed = true;
          throw perr;
        }
        var data = await probe.json();

        if (data.error) throw new Error(data.error);

        this._applyTailPayload(store, data);

        this._rebuildDisplay();
      },

      // Ranged catch-up from the committed (file, offset) high-water.
      // Bounded per wake: responses are server-byte-capped and this loop
      // runs at most _CATCHUP_MAX_ROUNDS before rescheduling itself on a
      // fresh task — a huge backlog never blocks the UI.
      async _catchUp(store, why) {
        var c = store._counters;
        var t0 = Date.now();
        var committedAtStart = store.committed
          ? { file: store.committed.file, off: store.committed.off }
          : null;
        var fetchedEntries = 0;
        var fetchedBytes = 0;
        var rounds = 0;
        var hasMore = false;
        var MAX_ROUNDS = 6;
        do {
          var url;
          if (store.committed && store.committed.file) {
            url = this._tailUrl
              + '?after_file=' + encodeURIComponent(store.committed.file)
              + '&after=' + encodeURIComponent(store.committed.off);
          } else {
            // No committed anchor yet (never-loaded store): the initial
            // reverse window is the right first fetch, not a full replay.
            url = this._initialTailUrl();
          }
          var res = await fetch(url);
          if (!res.ok) throw new Error('Tail request failed (' + res.status + ')');
          var data = await res.json();
          if (data.error) throw new Error(data.error);
          var insertedBefore = (c && c.merge_inserted) || 0;
          var prevCommitted = store.committed;
          this._applyTailPayload(store, data);
          var inserted = ((c && c.merge_inserted) || 0) - insertedBefore;
          fetchedEntries += inserted;
          if (Array.isArray(data.window_spans)) {
            for (var si = 0; si < data.window_spans.length; si++) {
              fetchedBytes += Math.max(0,
                data.window_spans[si].to - data.window_spans[si].from);
            }
          }
          // Conclusion-contradicted: this fetch inserted entries at or
          // below the position we already believed committed — we held a
          // hole we thought was closed. Must trend to zero.
          if (c && inserted > 0 && committedAtStart && store._lastMinInsertRef) {
            var ref = store._lastMinInsertRef;
            var refIdx = store.chain.indexOf(ref.file);
            var comIdx = store.chain.indexOf(committedAtStart.file);
            if (refIdx !== -1 && comIdx !== -1 &&
                (refIdx < comIdx ||
                 (refIdx === comIdx && ref.off < committedAtStart.off))) {
              c.conclusion_contradicted += 1;
            }
          }
          hasMore = !!data.has_more_forward;
          // Progress guard: a capped response that failed to advance the
          // cursor must not spin (the server guarantees whole-line
          // progress now; this is defense in depth).
          if (hasMore && prevCommitted && store.committed &&
              store.committed.file === prevCommitted.file &&
              store.committed.off <= prevCommitted.off) {
            store._catchupStall = (store._catchupStall || 0) + 1;
            if (c) c.catchup_stalls += 1;
            break;
          }
          store._catchupStall = 0;
          rounds++;
        } while (hasMore && rounds < MAX_ROUNDS);

        if (c) {
          c.catchup_count += 1;
          c.catchup_latency_ms_total += Date.now() - t0;
          if (fetchedEntries === 0) c.wake_happy += 1;
          else {
            c.wake_gap += 1;
            c.gap_entries_total += fetchedEntries;
            c.gap_bytes_total += fetchedBytes;
          }
        }
        if (hasMore) {
          // Reschedule the remainder — never block this task on a huge
          // backlog (the server caps each response's bytes). Review B2:
          // a stalled cursor must NOT hot-loop at zero delay — back off
          // exponentially and, past the attempt bound, hand responsibility
          // back to the wake triggers (heartbeat fires within 15s) rather
          // than chaining forever.
          var stalls = store._catchupStall || 0;
          if (stalls > 6) {
            console.warn('[sessionViewer] catch-up stalled repeatedly; deferring to next wake');
            return fetchedEntries;
          }
          var delay = stalls > 0 ? Math.min(500 * Math.pow(2, stalls - 1), 15000) : 0;
          var self = this;
          setTimeout(function () {
            self._catchUp(store, 'continuation').catch(function (e) {
              console.warn('[sessionViewer] catch-up continuation failed', e);
            });
          }, delay);
        }
        return fetchedEntries;
      },

      // ── Overlay: dispatch tail polling ──────────────────────────

      async _pollTail(currentOffset) {
        if (!this._runDir) return;
        try {
          var res = await fetch('/api/dispatch/tail/' + encodeURIComponent(this._runDir) + '?after=' + currentOffset);
          if (!res.ok) return currentOffset;
          var data = await res.json();
          var store = Alpine.store('sessions')[this.sessionKey];
          if (!store) return currentOffset;

          var wasLive = store.isLive;
          store.isLive = !!data.is_live;

          if (data.entries && data.entries.length > 0) {
            window.mergeSessionEntries(store, data, 'fetch');
            this._syncDisplayNow();
            if (this.autoScroll) this._scrollToBottom();
          }

          if (wasLive !== store.isLive || (data.entries && data.entries.length > 0)) {
            if (this._mode === 'overlay') this._updateHeader();
          }

          // Stop polling if session completed and no new data
          if (!data.is_live && currentOffset > 0 && (!data.entries || data.entries.length === 0)) {
            if (this._pollInterval) {
              clearInterval(this._pollInterval);
              this._pollInterval = null;
            }
            if (this._mode === 'overlay') this._updateHeader();
          }
          return data.offset;
        } catch (_) {
          return currentOffset;
        }
      },

      // ── Overlay: reset ──────────────────────────────────────────

      _reset() {
        // Tear down every watcher registered by _setupWatchers. Each
        // entry is the teardown function returned by Alpine.watch().
        for (var i = 0; i < this._storeCleanups.length; i++) {
          if (typeof this._storeCleanups[i] === 'function') this._storeCleanups[i]();
        }
        this._storeCleanups = [];
        if (this._pollInterval) {
          clearInterval(this._pollInterval);
          this._pollInterval = null;
        }
        if (this._tickInterval) {
          clearInterval(this._tickInterval);
          this._tickInterval = null;
        }
        this._disposeTerminal();
        // Reset view state
        this._lcSetState('loading', '_reset: viewer dismounted/recycled');
        clearTimeout(this._missingTimer);
        this.missingKeys = null;
        this.refusedSignin = null;
        this._signinAsked = ''; this._signinTries = 0; this._signinRestarting = false;
        this.missingSaid = '';
        this.missingBusy = false;
        this.sessionKey = '';
        this.displayEntries = [];
        this._displayedRev = 0;
        this._displayedLen = 0;
        this._expanded = {};
        this._expandView = {};
        this._groupExpanded = {};
        this._groupExpandView = {};
        this._correctionDisplayMode = {};
        this._correctionHydrateToken = 0;
        this.autoScroll = true;
        this.showJumpToBottom = false;
        this._runDir = '';
        this._tailUrl = '';
        this._tick = 0;
        this._resumeRecoveryInstalled = false;
        this._resumeHeartbeatAt = 0;
        this._resumeRefreshInFlight = null;
      },

      // ── Overlay: header sync (imperative — outside Alpine scope) ──

      _updateHeader() {
        var statusEl = document.getElementById('live-panel-status');
        var pulseEl = document.getElementById('live-pulse');
        var badgeEl = document.getElementById('live-panel-badge');
        if (!statusEl) return;

        if (this.isLive) {
          statusEl.textContent = 'streaming';
          statusEl.className = 'text-xs text-green-400 ml-auto';
          if (pulseEl) { pulseEl.style.background = '#22c55e'; pulseEl.style.animation = ''; }
          if (badgeEl) { badgeEl.textContent = 'Live'; badgeEl.className = 'badge badge-open'; }
        } else {
          statusEl.textContent = this.entries.length + ' entries';
          statusEl.className = 'text-xs text-gray-500 ml-auto';
          if (pulseEl) { pulseEl.style.background = '#6b7280'; pulseEl.style.animation = 'none'; }
          if (badgeEl) { badgeEl.textContent = 'Complete'; badgeEl.className = 'badge badge-closed'; }
        }
      },

      // Update ``_workspaceStatus`` from a worktree-rows payload (either
      // pushed via the ``worktrees`` SSE topic or fetched as a one-shot
      // fallback). Both the overlay title-bar anchor and the page-mode
      // header anchor bind to ``hasWorkspaceChanges`` /
      // ``workspaceStatusTooltip`` via Alpine, so updating the cache
      // is the only thing this method needs to do — the DOM follows.
      _applyWorkspaceRows(rows) {
        if (!this.sessionKey || !Array.isArray(rows)) return;
        var sid = this.sessionKey;
        var matching = rows.filter(function (r) { return r.session_name === sid; });
        var dirtyCount = 0;
        var commitsAhead = 0;
        var unread = false;
        for (var i = 0; i < matching.length; i++) {
          var r = matching[i];
          if (r.is_dirty) dirtyCount += (typeof r.dirty_count === 'number')
            ? r.dirty_count
            : (r.dirty_files || []).length;
          commitsAhead += r.commits_ahead || 0;
          if (r.unread) unread = true;
        }
        this._workspaceStatus = {
          // One that couldn't be read is worth a look; it is never "nothing".
          hasChanges: (dirtyCount + commitsAhead) > 0 || unread,
          dirtyCount: dirtyCount,
          commitsAhead: commitsAhead,
        };
      },
      // ``worktrees``: this machine's list, so only a session it runs.
      _onWorktrees(rows) {
        if (this.sessionKey && this.sessionKey.lastIndexOf('@') <= 0) this._applyWorkspaceRows(rows);
      },
      // ``session:remote-worktrees``: {machines: {machine_pub: rows}}; a
      // name@machine_pub session reads its machine's list, if it has come.
      _onRemoteWorktrees(data) {
        var key = this.sessionKey || '';
        var at = key.lastIndexOf('@');
        var machines = data && data.machines;
        if (at > 0 && machines && Object.prototype.hasOwnProperty.call(machines, key.slice(at + 1))) {
          this._applyWorkspaceRows(machines[key.slice(at + 1)]);
        }
      },
      _unregisterWorkspaceHandlers() {
        if (typeof window.unregisterHandler !== 'function') return;
        if (this._workspaceHandler) window.unregisterHandler('worktrees', this._workspaceHandler);
        if (this._remoteWorkspaceHandler) {
          window.unregisterHandler('session:remote-worktrees', this._remoteWorkspaceHandler);
        }
        this._workspaceHandler = null;
        this._remoteWorkspaceHandler = null;
      },
      async _refreshWorkspaceStatus() {
        if (!this.sessionKey) return;
        try {
          // From the session's own machine, named by this viewer's address.
          var rows = await window.sessionWorktreeRows(this.sessionKey);
          // Still reading since a restart: the 'worktrees' topic brings them.
          if (!rows.reading) this._applyWorkspaceRows(rows);
        } catch (e) {
          // Best-effort; don't poison the session viewer on fetch failure.
        }
      },

    }));
  });
})();
