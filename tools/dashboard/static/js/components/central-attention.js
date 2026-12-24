(function () {
  'use strict';

  const REFRESH_DELAY_MS = 80;
  const RECONNECT_INITIAL_MS = 2000;
  const RECONNECT_MAX_MS = 60000;
  const APP_META = {
    worktrees: { label: 'Worktrees', glyph: 'W', tone: 'violet' },
    jira: { label: 'Jira', glyph: 'J', tone: 'sky' },
    github: { label: 'GitHub', glyph: 'GH', tone: 'violet' },
    links: { label: 'Links', glyph: 'L', tone: 'emerald' },
    sessions: { label: 'Sessions', glyph: 'S', tone: 'sky' },
    mission_control: { label: 'Mission Control', glyph: 'MC', tone: 'violet' },
    vault: { label: 'Vault', glyph: 'V', tone: 'amber' },
    relay: { label: 'Relay', glyph: 'R', tone: 'emerald' },
    fleet: { label: 'Fleet', glyph: '▣', tone: 'indigo' },
    dropbox: { label: 'Dropbox', glyph: 'D', tone: 'sky' },
    messages: { label: 'Messages', glyph: 'M', tone: 'emerald' },
    photos: { label: 'Photos', glyph: 'P', tone: 'sky' },
    marketplace: { label: 'Market', glyph: '$', tone: 'amber' },
  };

  function emptyCounts() {
    return {
      total_needs_attention: 0,
      categories: { apps: 0, comms: 0, approvals: 0 },
      states: { needs_attention: 0, waiting: 0, resolved: 0 },
      applications: {},
    };
  }

  function jsonError(response, payload) {
    const error = new Error((payload && (payload.message || payload.error)) ||
      ('HTTP ' + response.status));
    error.status = response.status;
    error.payload = payload || {};
    return error;
  }

  async function jsonRequest(url, options) {
    const response = await fetch(url, Object.assign({
      credentials: 'same-origin',
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    }, options || {}));
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw jsonError(response, payload);
    return payload;
  }

  function toneClasses(tone) {
    return tone === 'indigo' ? 'bg-indigo-600' :
      tone === 'emerald' ? 'bg-emerald-600' :
        tone === 'sky' ? 'bg-sky-600' :
          tone === 'amber' ? 'bg-amber-500 text-gray-950' : 'bg-violet-600';
  }

  function relativeTime(value) {
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - Number(value || 0)));
    if (seconds < 60) return 'now';
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return minutes + 'm';
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return hours + 'h';
    const days = Math.floor(hours / 24);
    return days < 14 ? days + 'd' : new Date(Number(value) * 1000).toLocaleDateString();
  }

  function statusLabel(item) {
    if (item.attention_state === 'needs_attention') {
      return item.category === 'approvals' ? 'Approval requested' : 'Needs you';
    }
    if (item.attention_state === 'waiting') return 'Waiting';
    return 'Resolved';
  }

  function normalizeItem(source) {
    const application = source.application || {};
    const scope = application.scope || 'unknown';
    const meta = APP_META[scope] || {
      label: application.label || scope,
      glyph: (application.label || scope || '?').slice(0, 2).toUpperCase(),
      tone: 'violet',
    };
    return {
      id: source.attention_id,
      applicationScope: scope,
      application: application.label || meta.label,
      iconRef: application.icon_ref || '',
      glyph: meta.glyph,
      appTone: meta.tone,
      type: source.category === 'approvals' ? 'approval' :
        (source.category === 'comms' ? 'message' : 'application'),
      category: source.category,
      role: source.participant_role,
      attentionState: source.attention_state,
      title: source.title,
      summary: source.summary || '',
      statusLabel: source.category === 'comms' ?
        (application.label || meta.label) :
        (source.review_unavailable ? CANNOT_SHOW :
          (source.category === 'approvals' && !showable(source.open && source.open.renderer_id)
            ? RESTART_REQUIRED : statusLabel(source))),
      reviewUnavailable: !!source.review_unavailable,
      actionLabel: source.category === 'approvals' ? 'Review approval' :
        ('Open ' + (application.label || meta.label)),
      detail: source.summary || '',
      sourceLabel: scope,
      timeLabel: relativeTime(source.occurred_at),
      occurredAt: source.occurred_at,
      counterpartyRef: source.counterparty_ref || null,
      rendererId: source.open && source.open.renderer_id,
      unavailable: false,
      safeReview: {},
      actions: [],
      authorityRequirement: null,
      resolution: null,
      requester: null,
    };
  }

  function sameItem(left, right) {
    return left && right && left.id === right.id &&
      left.attentionState === right.attentionState;
  }

  // Kinds reviewed in the shared approval dialog, which sits above every page
  // layer, the session viewer included.
  const SHARED_REVIEWS = new Set(['approval.dashboard_access.review',
    'approval.fleet_machine_admission.review', 'approval.email_send.review',
    'approval.vault_open.review', 'approval.link_publish.review', 'approval.link_revoke.review',
    'approval.external_service_access.review', 'approval.mcp_crosstalk.review',
    'approval.visitor_token.review', 'approval.jira_write.review', 'approval.vault_seal.review',
    'approval.serve_publish.review', 'approval.github_write.review', 'approval.org_create.review',
    'approval.org_invite.review', 'approval.org_role_define.review', 'approval.org_join_request.review', 'approval.passkey_gate_enrollment.review', 'approval.shared_folder_commit.review',
    'approval.branch_fetch.review', 'approval.workspace_reach.review']);
  const COMMIT_SIGN_REVIEW = 'approval.commit_sign.review';
  // An approval whose result the server could not read (review_unavailable),
  // or whose review failed to open: its tile says so, and nothing else opens
  // -- never a half screen with Grant (auto-jhf3a).
  const CANNOT_SHOW = "This approval can't be shown here";
  // An approval whose review this page does not have. Every kind the server
  // lists has a review on master (the kind-catalog test), so the page is
  // older than the server: it was loaded before that review landed, and
  // restarting the app loads it (operator, 2026-11-24, after an installed
  // app showed the old label for a kind that had landed a minute earlier).
  const RESTART_REQUIRED = 'Restart required: updated UI pending';
  function showable(rendererId) {
    return SHARED_REVIEWS.has(rendererId) || rendererId === COMMIT_SIGN_REVIEW;
  }
  const POPPED_KEY = 'central.poppedApprovals';
  function poppedApprovals() {
    try { return new Set(JSON.parse(window.sessionStorage.getItem(POPPED_KEY) || '[]')); }
    catch (_) { return new Set(); }
  }
  function rememberPopped(id) {
    try {
      const ids = [...poppedApprovals(), id].slice(-200);
      window.sessionStorage.setItem(POPPED_KEY, JSON.stringify(ids));
    } catch (_) { /* no storage: the pop simply may repeat after a reload */ }
  }

  function canonicalCategory(item) {
    if (!item) return 'apps';
    if (item.category === 'comms' || item.type === 'message') return 'comms';
    if (item.category === 'approvals' || item.type === 'approval') return 'approvals';
    return 'apps';
  }



  function categoryGlyphs() {
    return [
      { key: 'apps', label: 'Apps', glyph: '🌐' },
      { key: 'comms', label: 'Comms', glyph: '💬' },
      { key: 'approvals', label: 'Approvals', glyph: '▣' },
    ];
  }

  window.centralAttentionSurface = function () {
    return {
      inboxOpen: false,
      fullInbox: false,
      settingsOpen: false,
      view: 'needs',
      categoryFilter: 'all',
      categories: categoryGlyphs(),
      items: [],
      apps: [],
      counts: emptyCounts(),
      badgeCount: 0,
      badgePulse: false,
      loading: true,
      unavailable: false,
      message: '',
      pushState: 'loading',
      pushLabel: 'Checking this device…',
      pushBusy: false,
      _events: null,
      _eventsOpened: false,
      _reconnectTimer: null,
      _reconnectDelay: RECONNECT_INITIAL_MS,
      _refreshTimer: null,
      _destroyed: false,
      _popping: false,
      _holdPop: false,

      async init() {
        this._openFromSession = (id, options) => this.openApprovalById(id, options);
        window.openCentralApproval = this._openFromSession;
        this._commitSignClosed = (event) => this._onCommitSignClosed(event);
        window.addEventListener('central:commit-sign-closed', this._commitSignClosed);
        // A link to one approval opens that one, not the next in line.
        const linked = new URLSearchParams(window.location.search);
        this._holdPop = linked.get('focus') === 'approval' && !!linked.get('id');
        await this.refresh();
        this.connectEvents();
        await this.refreshPush();
        const params = new URLSearchParams(window.location.search);
        const focus = params.get('focus');
        const id = params.get('id');
        if (focus === 'approval' && id) {
          this.fullInbox = true;
          const match = this.items.find(item => item.id === id);
          if (match) await this.openItem(match);
        }
        this._holdPop = false;
        if (!this._sharedApprovalItem) this.popNextApproval();
      },

      destroy() {
        if(window.openCentralApproval === this._openFromSession) delete window.openCentralApproval;
        window.removeEventListener('central:commit-sign-closed', this._commitSignClosed);
        this._destroyed = true;
        this._sharedApprovalDialog?.dispose();
        clearTimeout(this._refreshTimer);
        clearTimeout(this._reconnectTimer);
        if (this._events) this._events.close();
      },

      async refresh() {
        this.loading = true;
        try {
          const payload = await jsonRequest('/api/attention/items');
          this.items = (payload.items || []).map(normalizeItem);
          window.dispatchEvent(new window.CustomEvent('central:refreshed'));
          this.counts = payload.counts || emptyCounts();
          this.badgeCount = Number(this.counts.total_needs_attention || 0);
          if (this._sharedApprovalItem && !sameItem(this._sharedApprovalItem,
            this.items.find(item => item.id === this._sharedApprovalItem.id))) {
            // Only a dialog still at its review: an Approve in progress changes
            // this same item, and its own sign step must not be cut off.
            this._sharedApprovalDialog?.closeIdle?.();
          }
          this.syncApplications();
          this.unavailable = false;
          this.message = '';
          this.popNextApproval();
        } catch (error) {
          this.unavailable = true;
          this.message = 'Attention is temporarily unavailable. Your items remain synchronized.';
        } finally {
          this.loading = false;
        }
      },

      syncApplications() {
        const previous = Object.fromEntries(this.apps.map(app => [app.scope, app]));
        const scopes = new Set(Object.keys(this.counts.applications || {}));
        this.items.forEach(item => scopes.add(item.applicationScope));
        this.apps = Array.from(scopes).sort().map(scope => {
          const meta = APP_META[scope] || {
            label: scope, glyph: scope.slice(0, 2).toUpperCase(), tone: 'violet',
          };
          const counts = (this.counts.applications || {})[scope] || {};
          const old = previous[scope] || {};
          return {
            scope,
            label: old.label || meta.label,
            glyph: old.glyph || meta.glyph,
            tone: old.tone || meta.tone,
            needs: Number(counts.needs_attention || 0),
            waiting: Number(counts.waiting || 0),
            foreground: 'quiet',
          };
        });
      },

      // The stream only says "refetch"; anything it carried while it was
      // down is lost. Every (re)open but the first refetches, and a stream
      // the browser gave up on (a 503 while the dashboard restarts, a PWA
      // resumed from the background) is reopened with backoff: without
      // that, no approval popped until the app was restarted.
      connectEvents() {
        if (this._destroyed || !window.EventSource || this._events) return;
        clearTimeout(this._reconnectTimer);
        this._reconnectTimer = null;
        const source = new EventSource('/api/attention/events', { withCredentials: true });
        this._events = source;
        source.addEventListener('attention:ready', () => {
          this._reconnectDelay = RECONNECT_INITIAL_MS;
          if (this._eventsOpened) this.scheduleRefresh();
          this._eventsOpened = true;
        });
        source.addEventListener('attention:refresh', () => this.scheduleRefresh());
        source.onerror = () => {
          if (source.readyState !== EventSource.CLOSED || this._events !== source) return;
          this._events = null;
          if (this._destroyed || this._reconnectTimer) return;
          this._reconnectTimer = setTimeout(() => this.connectEvents(), this._reconnectDelay);
          this._reconnectDelay = Math.min(this._reconnectDelay * 2, RECONNECT_MAX_MS);
        };
      },

      scheduleRefresh() {
        clearTimeout(this._refreshTimer);
        this._refreshTimer = setTimeout(async () => {
          const previous = this.badgeCount;
          await this.refresh();
          if (this.badgeCount !== previous) {
            this.badgePulse = true;
            setTimeout(() => { this.badgePulse = false; }, 650);
          }
        }, REFRESH_DELAY_MS);
      },

      toggleInbox() {
        this.settingsOpen = false;
        if (this.fullInbox) {
          this.fullInbox = false;
          this.inboxOpen = false;
          return;
        }
        this.inboxOpen = !this.inboxOpen;
        if (this.inboxOpen) this.refresh();
      },

      closeInbox() {
        this.inboxOpen = false;
        this.fullInbox = false;
        this.settingsOpen = false;
        this.categoryFilter = 'all';
      },

      escape() {
        if (this.settingsOpen) this.settingsOpen = false;
        else if (this.fullInbox) this.closeInbox();
        else this.inboxOpen = false;
      },

      toggleCategory(key, openFull) {
        this.categoryFilter = this.categoryFilter === key ? 'all' : key;
        if (openFull) {
          this.fullInbox = true;
          this.inboxOpen = false;
        }
      },

      categoryFor: canonicalCategory,
      toneClasses,

      categoryCount(key) {
        return Number((this.counts.categories || {})[key] || 0);
      },

      visibleNeedsCount() {
        return this.categoryFilter === 'all' ? this.badgeCount :
          this.categoryCount(this.categoryFilter);
      },

      needsItems() {
        return this.items.filter(item => item.attentionState === 'needs_attention' &&
          (this.categoryFilter === 'all' || canonicalCategory(item) === this.categoryFilter));
      },

      filteredItems() {
        const items = this.items.filter(item => {
          const categoryMatches = this.categoryFilter === 'all' ||
            canonicalCategory(item) === this.categoryFilter;
          const viewMatches = this.view === 'needs' ? item.attentionState === 'needs_attention' :
            this.view === 'waiting' ? item.attentionState === 'waiting' :
              this.view === 'recent' ? item.attentionState === 'resolved' :
                item.attentionState !== 'resolved';
          return categoryMatches && viewMatches;
        });
        return this.view === 'recent' ? items.slice(0, 100) : items;
      },

      // A waiting approval is the operator's next action wherever they are, so
      // it opens by itself: one at a time, the next when this one closes. Each
      // pops at most once per tab, so closing without deciding never loops.
      popNextApproval() {
        if (this._destroyed || this._holdPop || this._sharedApprovalItem || this._popping) return;
        const popped = poppedApprovals();
        // Only the shared dialog pops: a kind still on the legacy panel keeps
        // its indicator, because that panel sits below the session viewer.
        // A commit signature pops too, into the commit review layer
        // (postmortem 2026-10-08: it never popped after moving to Central).
        const next = this.items.find(item => item.type === 'approval' &&
          item.attentionState === 'needs_attention' &&
          showable(item.rendererId) && !item.reviewUnavailable &&
          !popped.has(item.id));
        if (!next) return;
        rememberPopped(next.id);
        this._popping = true;
        this.inboxOpen = false;
        this.openItem(next).catch(() => {}).finally(() => { this._popping = false; });
      },

      // The commit review layer closed a signature Central opened there.
      _onCommitSignClosed(event) {
        const id = event && event.detail && event.detail.id;
        if (!this._sharedApprovalItem || this._sharedApprovalItem.id !== id) return;
        this._sharedApprovalItem = null;
        this.popNextApproval();
      },

      async openApprovalById(id, {isCurrent = () => true} = {}) {
        const payload = await jsonRequest('/api/attention/items/' + encodeURIComponent(id));
        if(this._destroyed || !isCurrent()) return false;
        const item = normalizeItem(payload.item);
        if(payload.item.attention_state !== 'needs_attention') return false;
        this.inboxOpen = false;
        return await this.openItem(item, isCurrent);
      },

      async openItem(item, isCurrent = () => true) {
        if (!item) return;
        if (this._sharedApprovalItem && this._sharedApprovalItem.id === item.id) return true;
        if (item.type === 'approval' && (item.reviewUnavailable || !showable(item.rendererId))) {
          item.statusLabel = item.reviewUnavailable ? CANNOT_SHOW : RESTART_REQUIRED;
          return false;
        }
        // A commit signature is reviewed in the commit review layer that is
        // mounted on every page (the diff is the decision), where the
        // operator is: never by navigating away (auto-fkhq0.8; postmortem
        // 2026-10-08). Central's click, its automatic pop-up and the session
        // viewer's button all arrive here.
        if (item.rendererId === COMMIT_SIGN_REVIEW) {
          const layer = window._worktreeReviewOverlay;
          if (!layer || typeof layer.openCentralCommitSign !== 'function') {
            item.statusLabel = 'The commit review is not available on this page. Reload and try again.';
            return false;
          }
          this.inboxOpen = false;
          // Held like a shared dialog, so nothing else pops over it; the
          // layer's close releases it (_onCommitSignClosed).
          this._sharedApprovalItem = item;
          try {
            await layer.openCentralCommitSign(item.id);
          } catch (error) {
            this._sharedApprovalItem = null;
            throw error;
          }
          return true;
        }
        const shared = SHARED_REVIEWS.has(item.rendererId);
        try {
          const payload = await jsonRequest('/api/attention/items/' + encodeURIComponent(item.id));
          if(this._destroyed || !isCurrent()) return false;
          if (!sameItem(item, normalizeItem(payload.item))) {
            await this.refresh();
            return;
          }
          const review = payload.review || {};
          item.safeReview = review.safe_review || {};
          item.rendererId = review.renderer_id || item.rendererId;
          item.authorityRequirement = review.authority_requirement || null;
          item.actions = Array.isArray(review.actions) ? review.actions.slice() : [];
          item.resolution = review.resolution || null;
          item.requester = review.requester || null;
          item.detail = item.safeReview.detail || item.safeReview.summary || item.summary;
          item.sourceLabel = [item.applicationScope, review.kind].filter(Boolean).join(' · ');
          item.unavailable = false;
          // Shown in a visible page: the phone push for it is no longer needed.
          if (item.type === 'approval') window.AutonomyWebPush?.acknowledgeApproval?.(item.id)?.catch?.(() => {});
          if (shared) {
            if (item.rendererId === 'approval.jira_write.review') {
              const { openJiraCentralApproval } = await import('./jira-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openJiraCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.github_write.review') {
              const { openGithubWriteCentralApproval } = await import('./github-write-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openGithubWriteCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.visitor_token.review') {
              const { openVisitorCentralApproval } = await import('./visitor-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openVisitorCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.serve_publish.review') {
              const { openServePublishCentralApproval } = await import('./serve-publish-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openServePublishCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.passkey_gate_enrollment.review') {
              const { openPasskeyGateCentralApproval } = await import('./passkey-gate-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openPasskeyGateCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.org_create.review') {
              const { openOrgCreateCentralApproval } = await import('./org-create-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openOrgCreateCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.org_invite.review') {
              const { openOrgInviteCentralApproval } = await import('./org-invite-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openOrgInviteCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.org_role_define.review') {
              const { openOrgRoleDefineCentralApproval } = await import('./org-role-define-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openOrgRoleDefineCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.org_join_request.review') {
              const { openOrgJoinCentralApproval } = await import('./org-join-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openOrgJoinCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.shared_folder_commit.review') {
              const { openSharedFolderCommitCentralApproval } = await import('./shared-folder-commit-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openSharedFolderCommitCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.workspace_reach.review') {
              const { openWorkspaceReachCentralApproval } = await import('./workspace-reach-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openWorkspaceReachCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.branch_fetch.review') {
              const { openBranchFetchCentralApproval } = await import('./branch-fetch-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openBranchFetchCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.mcp_crosstalk.review') {
              const { openCrosstalkCentralApproval } = await import('./crosstalk-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openCrosstalkCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.external_service_access.review') {
              const { openExternalServiceCentralApproval } = await import('./external-service-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openExternalServiceCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.link_publish.review' || item.rendererId === 'approval.link_revoke.review') {
              const { openLinkCentralApproval } = await import('./link-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openLinkCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.vault_seal.review') {
              const { openVaultSealApproval } = await import('./vault-seal-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openVaultSealApproval(item, {
                items: this.items,
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.vault_open.review') {
              const { openVaultCentralApproval } = await import('./vault-central-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openVaultCentralApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.email_send.review') {
              const { openEmailApproval } = await import('./email-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = await openEmailApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.fleet_machine_admission.review') {
              const { openFleetApproval } = await import('./fleet-approval.js');
              this._sharedApprovalItem = item;
              this._sharedApprovalDialog = openFleetApproval(item, {
                onResolved: () => { this._sharedApprovalItem = null; this.refresh().catch(() => {}); },
                onClose: () => { this._sharedApprovalItem = null; this._sharedApprovalDialog = null; this.popNextApproval(); },
              });
            } else if (item.rendererId === 'approval.dashboard_access.review') {
              await this.openDashboardApproval(item);
            } else {
              // Listed, but with no dialog of its own here: never another
              // kind's dialog (auto-jhf3a).
              item.statusLabel = CANNOT_SHOW;
              return false;
            }
          }
          return true;
        } catch (error) {
          // The review could not be read (409 review_unavailable, or the
          // store): the tile says so; nothing half-opens.
          item.unavailable = true;
          item.statusLabel = CANNOT_SHOW;
          return false;
        }
      },

      async openDashboardApproval(item) {
        const { openApprovalDialog, localHref } = await import('./approval-dialog.js');
        const { signDashboardAccessGrant } = await import('../ceremony/dashboard-access.js');
        const grant = item.safeReview.grant;
        const requester = { name: item.safeReview.requester_label,
          href: localHref(item.requester?.href), byline: item.requester?.byline || '' };
        // When the access ends, and for how long from now.
        const ends = new Date(item.safeReview.expires_at * 1000);
        const hours = Math.round((item.safeReview.expires_at * 1000 - Date.now()) / 3600000);
        const until = ends.toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })
          + (hours >= 1 ? ` (${hours} hour${hours === 1 ? '' : 's'})` : '');
        const readResult = async () => {
          const detail = await jsonRequest('/api/attention/items/' + encodeURIComponent(item.id));
          return detail.review?.application_result || null;
        };
        const decide = async (outcome, decision) => {
          const response = await jsonRequest('/api/attention/items/' + encodeURIComponent(item.id) + '/approval-decision', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ outcome, decision }),
          });
          if (response.resolution?.outcome !== outcome) throw new Error('This request was not completed.');
          if (outcome === 'granted') {
            const applied = await readResult();
            // A session on another machine stores its grant there, when the
            // decision reaches it: this dashboard's part (the signed, recorded
            // decision) is what completed.
            const elsewhere = applied?.state === 'elsewhere';
            if(applied?.execution?.ok!==true&&!elsewhere) throw new Error('Your approval was recorded, but dashboard access has not been confirmed.');
            this._sharedApprovalItem = null;
            this.refresh().catch(() => {});
            return elsewhere ? { ...applied, execution: { ok: true } } : applied;
          }
          // Our own resolution keeps its receipt open; only external changes
          // should dismiss a still-pending review during refresh.
          this._sharedApprovalItem = null;
          this.refresh().catch(() => {});
        };
        this._sharedApprovalDialog = openApprovalDialog({
          review: {
            title: 'Allow session dashboard access',
            requester,
            fields: [
              { label: 'Session', value: requester.name || 'A session' },
              { label: 'What it can do', value: 'Use the dashboard in a browser, as you can' },
              { label: 'Until', value: until },
            ],
            effect: 'The session can use the dashboard until the time shown, then its access ends.',
            unavailable: !grant || !item.actions.includes('granted') ? 'This request is no longer available.' : '',
          },
          authorize: options => signDashboardAccessGrant(grant, options),
          execute: decision => decide('granted', decision),
          decline: item.actions.includes('declined') ? () => decide('declined', {}) : null,
          result: { working: 'Allowing access…', success: 'Dashboard access allowed',
            copy: '', fact: { ...requester, byline: '', linkLabel: 'View requesting session' } },
          onClose: () => { this._sharedApprovalDialog = null; this._sharedApprovalItem = null; this.popNextApproval(); },
        });
        this._sharedApprovalItem = item;
      },

      async refreshPush() {
        try {
          if (!window.AutonomyWebPush) {
            this.pushState = 'unsupported';
            this.pushLabel = 'Phone alerts are unavailable in this browser.';
          } else {
            const state = await window.AutonomyWebPush.state();
            this.pushState = state.state;
            this.pushLabel = state.label;
          }
        } catch (error) {
          this.pushState = 'error';
          this.pushLabel = error.message || 'Phone alerts are temporarily unavailable.';
        }
      },

      async enablePush() {
        if (!window.AutonomyWebPush || this.pushBusy) return;
        this.pushBusy = true;
        try {
          const state = await window.AutonomyWebPush.enroll();
          this.pushState = state.state;
          this.pushLabel = state.label;
          await this.refreshPush();
        } catch (error) {
          this.pushLabel = error.message || 'Phone alerts could not be enabled.';
        } finally {
          this.pushBusy = false;
        }
      },

      async disablePush() {
        if (!window.AutonomyWebPush || this.pushBusy) return;
        this.pushBusy = true;
        try {
          await window.AutonomyWebPush.disable();
          await this.refreshPush();
        } catch (error) {
          this.pushLabel = error.message || 'Phone alerts could not be turned off.';
        } finally {
          this.pushBusy = false;
        }
      },
    };
  };
})();
