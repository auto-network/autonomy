(function () {
  'use strict';

  function resolvePresenceRuntime() {
    if (typeof window !== 'undefined' && window.Presence) return window.Presence;
    if (typeof require === 'function') {
      try { return require('../../static/js/surface-presence.js'); }
      catch (_) { return null; }
    }
    return null;
  }

  var _presenceRuntime = resolvePresenceRuntime();
  var PRESENTATIONS_ORG_KEY = 'autonomy.plugin.presentations.organization';

  function readPersistedOrganization() {
    try {
      return (window.localStorage && window.localStorage.getItem(PRESENTATIONS_ORG_KEY)) || '';
    } catch (_) {
      return '';
    }
  }

  function persistOrganization(org) {
    try {
      if (window.localStorage) window.localStorage.setItem(PRESENTATIONS_ORG_KEY, String(org || ''));
    } catch (_) { /* Browser storage may be disabled; keep the in-memory choice. */ }
  }

  function parsePresentPath(pathname) {
    var parts = String(pathname || '').split('/').filter(Boolean);
    if (parts[0] !== 'present' && parts[0] !== 'presentations') {
      return { mode: 'library', designId: '', slideIndex: 0 };
    }
    if (parts[0] === 'presentations' && !parts[1]) {
      return { mode: 'library', designId: '', slideIndex: 0 };
    }
    if (!parts[1]) {
      return { mode: 'library', designId: '', slideIndex: 0 };
    }
    return {
      mode: 'deck',
      designId: decodeURIComponent(parts[1]),
      slideIndex: parseSlideIndex(parts[2]),
    };
  }

  function parseSlideIndex(raw) {
    if (!raw) return 0;
    var value = String(raw).replace(/^slide-?/i, '');
    var num = Number.parseInt(value, 10);
    return Number.isFinite(num) && num > 0 ? num - 1 : 0;
  }

  function presentSurfaceId(pathname) {
    var route = parsePresentPath(pathname);
    return route.mode === 'deck' && route.designId
      ? 'presentations:' + route.designId
      : 'presentations:library';
  }

  function selectedVariant(design) {
    var variants = (design && design.variants) || [];
    if (!variants.length) return null;
    var selected = variants.filter(function (variant) { return !!variant.selected; });
    return selected.length ? selected[selected.length - 1] : variants[variants.length - 1];
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch];
    });
  }

  function extractHtmlParts(html) {
    html = html || '';
    if (!/(<!doctype|<html|<body|<head)/i.test(html)) {
      return { head: '', body: html };
    }
    if (typeof DOMParser === 'undefined') {
      var headMatch = html.match(/<head[^>]*>([\s\S]*?)<\/head>/i);
      var bodyMatch = html.match(/<body[^>]*>([\s\S]*?)<\/body>/i);
      return {
        head: headMatch ? headMatch[1] : '',
        body: bodyMatch ? bodyMatch[1] : html,
      };
    }
    try {
      var doc = new DOMParser().parseFromString(html, 'text/html');
      return {
        head: doc.head ? doc.head.innerHTML : '',
        body: doc.body ? doc.body.innerHTML : html,
      };
    } catch (_) {
      return { head: '', body: html };
    }
  }

  function participantColor(participantId) {
    if (_presenceRuntime && typeof _presenceRuntime.participantColor === 'function') {
      return _presenceRuntime.participantColor(participantId);
    }
    return 'hsl(0 70% 60%)';
  }

  function participantInitial(participant) {
    if (participant && participant.display_initial) {
      return String(participant.display_initial).trim().charAt(0).toUpperCase() || '?';
    }
    var label = (participant && (participant.participant_label || participant.participant_id)) || '?';
    return String(label).trim().charAt(0).toUpperCase() || '?';
  }

  function topbarPresenceHtml(participants, ownerPresence) {
    var rows = Array.isArray(participants) ? participants.filter(Boolean) : [];
    if (ownerPresence && ownerPresence.participant_id) {
      rows = [ownerPresence].concat(rows.filter(function (p) {
        return p && p.participant_id !== ownerPresence.participant_id;
      }));
    }
    if (!rows.length) return '';
    var visible = rows.slice(0, 4);
    var html = '<div class="nx-avatar-stack present-topbar-presence" data-testid="present-topbar-presence">';
    for (var i = 0; i < visible.length; i += 1) {
      var p = visible[i] || {};
      var id = p.participant_id || '';
      var liveText = p.is_owner ? (p.is_live ? (p.is_active ? 'active owner' : 'live owner') : 'owner offline') : (p.state || 'present');
      var title = (p.participant_label || id || 'participant') + ' — ' + liveText;
      if (p.intent) title += ' — ' + p.intent;
      var classes = 'nx-avatar present-topbar-avatar';
      if (p.is_owner) classes += ' present-topbar-owner';
      if (p.is_owner && p.is_live) classes += ' is-live';
      if (p.is_owner && !p.is_live) classes += ' is-offline';
      html += '<span class="' + classes + '" style="background:' + escapeHtml(participantColor(id)) + '" title="' +
        escapeHtml(title) + '">' + escapeHtml(participantInitial(p)) + '</span>';
    }
    if (rows.length > visible.length) {
      html += '<span class="nx-avatar-overflow">+' + String(rows.length - visible.length) + '</span>';
    }
    html += '</div>';
    return html;
  }

  function topbarHtml(deck, activeSlide, slideCount, participants, ownerPresence) {
    deck = deck || {};
    var subtitle = deck.subtitle ? '<span>' + escapeHtml(deck.subtitle) + '</span>' : '';
    return '<div class="present-topbar">' +
      '<a href="/presentations" class="present-topbar-back" title="Slides" aria-label="Back to Slides">' +
      '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 18-6-6 6-6"/></svg>' +
      '</a>' +
      '<div class="present-topbar-title"><strong>' + escapeHtml(deck.name || 'Untitled deck') + '</strong>' + subtitle + '</div>' +
      '<div class="present-topbar-side">' +
      '<div class="present-topbar-count">' + String(Number(activeSlide || 0) + 1) + ' / ' + String(slideCount || 1) + '</div>' +
      '<div class="present-topbar-presence-host" data-testid="present-topbar-presence"></div>' +
      '</div>' +
      '</div>';
  }

  // The identity of what the deck topbar shows: a different deck, or a new
  // revision of it, rebuilds the topbar; anything else updates it in place.
  function topbarDeckKey(deck) {
    deck = deck || {};
    return String(deck.design_id || deck.key || '') + ':' + String(deck.latest_revision_id || '');
  }

  // Sessions for the shared AssetPresence control: the deck's owner first,
  // then every present participant (SurfacePresence rows).
  function presenceSessions(deck, participants, ownerPresence) {
    var rows = [];
    var seen = {};
    var owner = ownerPresence && ownerPresence.participant_id;
    if (owner) {
      seen[owner] = true;
      rows.push({ id: owner, label: ownerPresence.participant_label || owner,
                  participant_kind: ownerPresence.participant_kind || 'agent',
                  last_push: (deck && (deck.modified_at || deck.created_at)) || '', count: 0 });
    } else if (deck && deck.creator_session_id && !seen[deck.creator_session_id]) {
      seen[deck.creator_session_id] = true;
      rows.push({ id: deck.creator_session_id, label: deck.creator_session_label || deck.creator_session_id,
                  last_push: deck.modified_at || deck.created_at || '', count: 0 });
    }
    (Array.isArray(participants) ? participants : []).forEach(function (p) {
      var id = p && p.participant_id;
      if (!id || seen[id]) return;
      seen[id] = true;
      rows.push({ id: id, label: p.participant_label || id, participant_kind: p.participant_kind || 'operator', last_push: p.heartbeat_at || '', count: 0 });
    });
    return rows;
  }

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function progressIndexFromPosition(clientX, rect, slideCount) {
    var count = Math.max(1, Number(slideCount) || 1);
    if (count <= 1) return 0;
    if (!rect || !Number.isFinite(rect.left) || !Number.isFinite(rect.width) || rect.width <= 0) {
      return 0;
    }
    var ratio = clamp((Number(clientX) - rect.left) / rect.width, 0, 1);
    return clamp(Math.round(ratio * (count - 1)), 0, count - 1);
  }

  function fixtureScript(design) {
    var raw = (design && design.fixture) || '{}';
    var parsed = null;
    try {
      parsed = JSON.parse(raw);
    } catch (_) {
      parsed = null;
    }
    if (parsed && parsed.states && typeof parsed.states === 'object') {
      var keys = Object.keys(parsed.states);
      if (keys.length) {
        return '<script>window.FIXTURE=' + JSON.stringify(parsed.states[keys[0]]) +
          ';window.FIXTURE_STATES=' + JSON.stringify(parsed.states) + ';<\/script>';
      }
    }
    return '<script>window.FIXTURE=' + raw + ';<\/script>';
  }

  function runtimeScript(initialIndex) {
    return '<script>(function(){' +
      'var initial=' + Number(initialIndex || 0) + ';' +
      'var slides=[];' +
      'var root=null;' +
      'function meaningful(el){return el&&["SCRIPT","STYLE","TEMPLATE"].indexOf(el.tagName)<0&&((el.textContent||"").trim()||el.children.length);}' +
      'function collect(){' +
      'root=document.getElementById("present-scroll-root")||document.body;' +
      'var found=[].slice.call(root.querySelectorAll("[data-slide],[data-present-slide],.slide,.present-slide,section,article"));' +
      'if(!found.length){found=[].slice.call(root.children).filter(meaningful);}' +
      'slides=found.length?found:[document.body];' +
      'slides.forEach(function(el,i){el.classList.add("present-runtime-slide");el.setAttribute("data-present-index",String(i));});' +
      '}' +
      'function post(type,detail){try{parent.postMessage(Object.assign({type:type},detail||{}),"*");}catch(_){}}' +
      'function activeIndex(){var base=root?root.getBoundingClientRect().top:0;var best=0,bestDist=Infinity;for(var i=0;i<slides.length;i++){var r=slides[i].getBoundingClientRect();if(r.top<=base+1&&r.bottom>base+1){return i;}var d=Math.abs(r.top-base);if(d<bestDist){bestDist=d;best=i;}}return best;}' +
      // Slides taller than the viewport get no snap alignment (free scroll — the
      // reader can rest at the bottom), and their presence relaxes the container
      // from mandatory to proximity snapping: mobile engines otherwise yank the
      // scroller back to the slide top, making tall-slide bottoms unreadable.
      'function applySnapMode(){if(!root)return;var vh=root.clientHeight||window.innerHeight;var anyTall=false;slides.forEach(function(el){var tall=el.offsetHeight>vh+8;if(tall)anyTall=true;el.style.scrollSnapAlign=tall?"none":"";el.style.scrollSnapStop=tall?"normal":"";});root.style.scrollSnapType=anyTall?"y proximity":"";}' +
      'function reveal(index){index=Math.max(0,Math.min(slides.length-1,Number(index)||0));var el=slides[index];if(el){el.classList.add("in");el.classList.add("present-runtime-active");}}' +
      // present:active is posted only when the active slide (or the slide count)
      // actually changed. The scroll listener schedules report() on every scroll
      // frame, and a deck whose content re-lays out under the reader (an image
      // gallery swapping a data-URI image) fires scroll events without moving
      // between slides; posting on each of those made the parent rebuild its
      // topbar and re-read share state per frame (50 requests/s observed
      // 2026-09-30) until the tab froze.
      'var scheduled=false,lastIndex=-1,lastCount=-1;' +
      'function report(){scheduled=false;var index=activeIndex();reveal(index);if(index===lastIndex&&slides.length===lastCount)return;lastIndex=index;lastCount=slides.length;post("present:active",{index:index,count:slides.length});}' +
      'function schedule(){if(scheduled)return;scheduled=true;requestAnimationFrame(report);}' +
      'function go(index,behavior){index=Math.max(0,Math.min(slides.length-1,Number(index)||0));reveal(index);var el=slides[index];if(el&&root){root.scrollTo({top:el.offsetTop||0,behavior:behavior||"smooth"});}setTimeout(report,80);}' +
      'window.__presentGoToSlide=go;' +
      // In-deck anchors: `<a href="#id">` whose target sits inside a slide route
      // through go() instead of native fragment navigation. The document is
      // doc.write()n into the iframe, so a hash change would move the iframe's
      // location without telling the parent; go() is the one path that scrolls
      // the root AND posts present:active so the counter and URL follow.
      'function slideForHash(href){if(!href||href.charAt(0)!=="#"||href.length<2)return null;var id;try{id=decodeURIComponent(href.slice(1));}catch(_){id=href.slice(1);}var t=document.getElementById(id);if(!t)return null;return t.closest?t.closest(".present-runtime-slide"):null;}' +
      'document.addEventListener("click",function(ev){if(ev.defaultPrevented||ev.button)return;var a=ev.target&&ev.target.closest?ev.target.closest("a[href]"):null;if(!a)return;var s=slideForHash(a.getAttribute("href"));if(!s)return;ev.preventDefault();go(Number(s.getAttribute("data-present-index")));},true);' +
      'window.addEventListener("message",function(event){var data=event.data||{};if(data.type==="present:goto")go(data.index);});' +
      'collect();applySnapMode();root.addEventListener("scroll",schedule,{passive:true});' +
      'window.addEventListener("resize",function(){applySnapMode();schedule();});' +
      'window.addEventListener("load",applySnapMode);setTimeout(applySnapMode,600);' +
      'requestAnimationFrame(function(){post("present:ready",{count:slides.length});go(initial,"auto");});' +
      '})();<\/script>';
  }

  function iframeDocument(design, initialIndex) {
    var variant = selectedVariant(design);
    var html = (variant && variant.html) || '<main></main>';
    var parts = extractHtmlParts(html);
    return '<!DOCTYPE html><html><head><meta charset="utf-8">' +
      '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">' +
      // Cosmetic defaults (dark chrome, light ink, sans) go BEFORE the deck's
      // own <head> so an unstyled deck still reads, but any deck stylesheet
      // wins the cascade — injecting these after deck styles silently
      // overrode deck body color/font and made light decks unreadable.
      '<style>' +
      'html,body{background:#020617;color:#e5e7eb;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;}' +
      '</style>' +
      parts.head +
      '<script src="/static/vendor/tailwind-browser-4.3.3.min.js"><\/script>' +
      '<script defer src="/static/vendor/alpine-3.15.12.min.js"><\/script>' +
      // Structural pager rules stay AFTER deck styles — the scroll root and
      // snap mechanics must hold regardless of what the deck ships.
      '<style>' +
      'html,body{height:100%;margin:0;overflow:hidden;}' +
      '#present-scroll-root{height:100%;overflow-y:auto;overflow-x:hidden;scroll-snap-type:y mandatory;scroll-behavior:smooth;}' +
      '.present-runtime-slide{min-height:100svh;scroll-snap-align:start;scroll-snap-stop:always;box-sizing:border-box;}' +
      '.present-runtime-slide+.present-runtime-slide{margin-top:var(--present-slide-gap,48px);}' +
      '@supports not (min-height:100svh){.present-runtime-slide{min-height:100vh;}}' +
      '*{box-sizing:border-box;}' +
      '</style>' +
      fixtureScript(design) +
      '</head><body><main id="present-scroll-root">' + parts.body + '</main>' + runtimeScript(initialIndex) + '</body></html>';
  }

  function setPath(designId, index) {
    if (!designId) return;
    var base = window.location.pathname.indexOf('/presentations/') === 0 ? '/presentations/' : '/present/';
    var path = base + encodeURIComponent(designId) + '/' + (Number(index || 0) + 1);
    if (window.location.pathname !== path) {
      // The query (?machine=) is kept: a reload still reads the deck there.
      history.replaceState(history.state || {}, '', path + window.location.search);
    }
  }

  function maybeRegisterAlpine() {
    if (!window.Alpine || !window.Alpine.data) return false;
    window.Alpine.data('presentationsPage', function () {
      var state = {
        mode: 'library',
        loading: false,
        error: '',
        decks: [],
        org: readPersistedOrganization(),
        organizations: [],
        failedThumbnails: {},
        _destroyed: false,
        _initialized: false,
        _libraryGeneration: 0,
        _librarySubscriptions: [],
        _libraryTimer: null,
        _libraryTopbarHtml: '',
        deck: {},
        ownerPresence: null,
        design: null,
        activeSlide: 0,
        slideCount: 1,
        _messageHandler: null,
        _keydownHandler: null,
        _progressScrubbing: false,
        _progressPointerId: null,
        _progressRect: null,
        _lastHapticSlide: null,

        participantColor: participantColor,
        participantInitial: participantInitial,

        get slideIndexes() {
          return Array.from({ length: Math.max(1, this.slideCount) }, function (_, idx) { return idx; });
        },

        init: function () {
          if (this._initialized || this._destroyed) return;
          this._initialized = true;
          var route = parsePresentPath(window.location.pathname);
          this.mode = route.mode;
          if (route.mode === 'deck') {
            this.loadDeck(route.designId, route.slideIndex);
          } else {
            var self = this;
            this._registryHandler = function () { self.updateTopbar(); };
            this._focusHandler = function () {
              if (document.visibilityState !== 'hidden') self._scheduleLibraryRefresh();
            };
            if (window.registerHandler) window.registerHandler('session:registry', this._registryHandler);
            document.addEventListener('visibilitychange', this._focusHandler);
            window.addEventListener('focus', this._focusHandler);
            if (window.dashboardEvents && window.dashboardEvents.onSettingChanged) {
              this._settingCleanup = window.dashboardEvents.onSettingChanged('dashboard.presentation.deck', function () {
                self._scheduleLibraryRefresh();
              });
            }
            this.loadLibrary();
            this.loadOrganizations();
            if (this.$watch) this.$watch('libraryActivityEntries()', function () { self.updateTopbar(); });
          }
        },

        destroy: function () {
          if (this._activity) { this._activity.destroy(); this._activity = null; }
          if (this._orgPicker) { this._orgPicker.destroy(); this._orgPicker = null; }
          this._destroyed = true;
          this._libraryGeneration += 1;
          clearTimeout(this._libraryTimer);
          this._clearLibrarySubscriptions();
          if (this._registryHandler && window.unregisterHandler) window.unregisterHandler('session:registry', this._registryHandler);
          if (this._settingCleanup) this._settingCleanup();
          if (this._focusHandler) {
            document.removeEventListener('visibilitychange', this._focusHandler);
            window.removeEventListener('focus', this._focusHandler);
          }
          if (this._presence) { this._presence.destroy(); this._presence = null; }
          if (this._messageHandler) window.removeEventListener('message', this._messageHandler);
          if (this._keydownHandler) window.removeEventListener('keydown', this._keydownHandler);
          this._messageHandler = null;
          this._keydownHandler = null;
        },

        loadOrganizations: async function () {
          try {
            var response = await window.Autonomy.fetch('/api/orgs');
            if (!response.ok) return;
            var data = await response.json();
            if (this._destroyed) return;
            this.organizations = window.OrgPicker.normalize(data.orgs || []);
            this.updateTopbar();
          } catch (_) { /* Current organization remains selectable. */ }
        },

        _scheduleLibraryRefresh: function () {
          if (this._destroyed || this.mode !== 'library') return;
          clearTimeout(this._libraryTimer);
          var self = this;
          this._libraryTimer = setTimeout(function () { self.loadLibrary(true); }, 250);
        },

        _clearLibrarySubscriptions: function () {
          if (window.unregisterHandler) this._librarySubscriptions.forEach(function (sub) {
            window.unregisterHandler(sub[0], sub[1]);
          });
          this._librarySubscriptions = [];
        },

        _subscribeLibrary: function () {
          if (!window.registerHandler) return;
          // Retain existing handlers: registering a topic can synchronously
          // replay its last event, so re-registering after every GET loops.
          var self = this;
          var topics = this.decks.map(function (deck) { return 'design:' + (deck.design_id || deck.key); });
          this._librarySubscriptions = this._librarySubscriptions.filter(function (sub) {
            if (topics.indexOf(sub[0]) >= 0) return true;
            window.unregisterHandler(sub[0], sub[1]);
            return false;
          });
          topics.forEach(function (topic) {
            if (self._librarySubscriptions.some(function (sub) { return sub[0] === topic; })) return;
            var handler = function () { self.failedThumbnails = {}; self._scheduleLibraryRefresh(); };
            self._librarySubscriptions.push([topic, handler]);
            window.registerHandler(topic, handler);
          });
        },

        loadLibrary: async function (background) {
          if (this._destroyed) return;
          var generation = ++this._libraryGeneration;
          this.mode = 'library';
          this.loading = !background;
          this.error = '';
          this.updateTopbar();
          try {
            var response = await window.Autonomy.fetch('/api/presentations/decks', this.org ? { headers: { 'X-Graph-Org': this.org } } : {});
            if (!response.ok) throw new Error('Could not load decks');
            var data = await response.json();
            if (this._destroyed || generation !== this._libraryGeneration) return;
            this.org = data.org || this.org;
            this.decks = Array.isArray(data.decks) ? data.decks : [];
            this._subscribeLibrary();
          } catch (err) {
            if (!this._destroyed && generation === this._libraryGeneration) this.error = 'Could not load decks. Reopen Slides to retry.';
          } finally {
            if (!this._destroyed && generation === this._libraryGeneration) {
              this.loading = false;
              this.updateTopbar();
            }
          }
        },

        loadDeck: async function (designId, initialIndex) {
          this.mode = 'deck';
          this.loading = true;
          this.error = '';
          this.activeSlide = Math.max(0, Number(initialIndex) || 0);
          try {
            // A deck made on another machine: ?machine=<machine> reads it there.
            var machine = (new URLSearchParams(window.location.search || '').get('machine') || '').trim();
            var deckUrl = '/api/presentations/deck/' + encodeURIComponent(designId);
            if (/^[A-Za-z0-9._-]{1,128}$/.test(machine)) deckUrl += '?_machine=' + encodeURIComponent(machine);
            var response = await window.Autonomy.fetch(deckUrl);
            var data = await response.json();
            if (response.status === 404 && !machine) {
              // Not on this machine: the one that has it, if any.
              var path = window.location.pathname;
              var found = await window.SessionAddress.findDesign(designId, 'Deck');
              if (this._destroyed || window.location.pathname !== path) return;
              if (!found.machine) throw new Error(found.message);
              var query = new URLSearchParams(window.location.search || '');
              query.set('machine', found.machine);
              history.replaceState(history.state || {}, '', path + '?' + query);
              return await this.loadDeck(designId, initialIndex);
            }
            if (!response.ok) throw new Error(data.error || 'Deck not found');
            this.deck = data.deck || {};
            this.ownerPresence = data.owner_presence || null;
            // A deck read from another machine was made by its sessions.
            if (this.deck.creator_session_id) {
              this.deck.creator_session_id = window.SessionAddress.at(this.deck.creator_session_id, machine);
            }
            if (this.ownerPresence && this.ownerPresence.participant_id) {
              this.ownerPresence.participant_id = window.SessionAddress.at(this.ownerPresence.participant_id, machine);
            }
            this.design = data.design || null;
            this.slideCount = Math.max(1, Number(this.deck.slide_count) || 1);
            await this.$nextTick();
            this.updateTopbar();
            this.injectIframe(this.activeSlide);
          } catch (err) {
            this.error = err && err.message ? err.message : 'Could not load deck';
          } finally {
            this.loading = false;
          }
        },

        injectIframe: function (initialIndex) {
          var iframe = document.getElementById('present-iframe');
          if (!iframe || !this.design) return;
          if (this._messageHandler) window.removeEventListener('message', this._messageHandler);
          if (this._keydownHandler) window.removeEventListener('keydown', this._keydownHandler);
          var self = this;
          this._messageHandler = function (event) {
            if (event.source !== iframe.contentWindow) return;
            var data = event.data || {};
            if (data.type === 'present:ready') {
              self.slideCount = Math.max(1, Number(data.count) || self.slideCount);
              self.updateTopbar();
            } else if (data.type === 'present:active') {
              self.slideCount = Math.max(1, Number(data.count) || self.slideCount);
              self.activeSlide = Math.max(0, Math.min(self.slideCount - 1, Number(data.index) || 0));
              self.updateTopbar();
              setPath(self.deck.design_id, self.activeSlide);
            }
          };
          this._keydownHandler = function (event) {
            if (event.altKey || event.ctrlKey || event.metaKey) return;
            if (event.key === 'ArrowDown' || event.key === 'ArrowRight' || event.key === 'PageDown' || event.key === ' ') {
              event.preventDefault();
              self.nextSlide();
            } else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft' || event.key === 'PageUp') {
              event.preventDefault();
              self.prevSlide();
            }
          };
          window.addEventListener('message', this._messageHandler);
          window.addEventListener('keydown', this._keydownHandler);
          var doc = iframe.contentDocument || iframe.contentWindow.document;
          doc.open();
          doc.write(iframeDocument(this.design, initialIndex));
          doc.close();
        },

        goToSlide: function (index, opts) {
          var next = Math.max(0, Math.min(this.slideCount - 1, Number(index) || 0));
          var changed = next !== this.activeSlide;
          this.activeSlide = next;
          var iframe = document.getElementById('present-iframe');
          if (iframe && iframe.contentWindow) {
            if (typeof iframe.contentWindow.__presentGoToSlide === 'function') {
              iframe.contentWindow.__presentGoToSlide(next);
            } else {
              iframe.contentWindow.postMessage({ type: 'present:goto', index: next }, '*');
            }
          }
          if (!opts || !opts.skipUrl) setPath(this.deck.design_id, next);
          this.updateTopbar();
          if (changed && (!opts || opts.haptic !== false)) this.hapticTick(next);
        },

        hapticTick: function (index) {
          if (this._lastHapticSlide === index) return;
          this._lastHapticSlide = index;
          try {
            if (window.navigator && typeof window.navigator.vibrate === 'function') {
              window.navigator.vibrate(8);
            }
          } catch (_) {}
        },

        startProgressScrub: function (event) {
          var target = event.currentTarget;
          this._progressScrubbing = true;
          this._progressPointerId = event.pointerId;
          this._progressRect = target && target.getBoundingClientRect
            ? target.getBoundingClientRect()
            : null;
          if (target && typeof target.setPointerCapture === 'function') {
            try { target.setPointerCapture(event.pointerId); } catch (_) {}
          }
          this.updateProgressScrub(event);
        },

        moveProgressScrub: function (event) {
          if (!this._progressScrubbing) return;
          if (this._progressPointerId != null && event.pointerId !== this._progressPointerId) return;
          this.updateProgressScrub(event);
        },

        endProgressScrub: function (event) {
          if (this._progressScrubbing
              && (this._progressPointerId == null || event.pointerId === this._progressPointerId)) {
            this.updateProgressScrub(event);
          }
          this._progressScrubbing = false;
          this._progressPointerId = null;
          this._progressRect = null;
        },

        updateProgressScrub: function (event) {
          var rect = this._progressRect;
          if (!rect) {
            var progress = document.querySelector('.present-progress');
            rect = progress && progress.getBoundingClientRect ? progress.getBoundingClientRect() : null;
          }
          var next = progressIndexFromPosition(event.clientX, rect, this.slideCount);
          if (next !== this.activeSlide) {
            this.goToSlide(next);
          }
        },

        updateTopbar: function () {
          if (this._destroyed) return;
          var path = String(window.location.pathname || '');
          if (!/^\/(present|presentations)(\/|$)/.test(path)) return;
          if (parsePresentPath(path).mode !== this.mode) return;
          if (this.mode === 'library') { this.updateLibraryTopbar(); return; }
          if (this._activity) { this._activity.destroy(); this._activity = null; }
          if (this._orgPicker) { this._orgPicker.destroy(); this._orgPicker = null; }
          var deckName = (this.deck && this.deck.name) || '';
          document.title = deckName ? deckName + ' · Slides' : 'Slides';
          if (!window.Autonomy || typeof window.Autonomy.setTopbar !== 'function') return;
          // The topbar is rebuilt only when the deck it shows changes. A slide
          // change updates the counter in place: rebuilding the HTML on every
          // present:active replaced the presence host, and each replacement
          // re-mounted the AssetPresence control, whose mount re-reads share
          // state from the server (one GET per message; 50/s in a scroll
          // storm, 2026-09-30). The control's sessions still refresh through
          // _mountPresence -> update() on the same host.
          var deckKey = topbarDeckKey(this.deck);
          var counter = document.querySelector('.present-topbar .present-topbar-count');
          if (counter && this._topbarDeckKey === deckKey) {
            counter.textContent = String(Number(this.activeSlide || 0) + 1) + ' / ' + String(this.slideCount || 1);
            this._mountPresence();
            return;
          }
          this._topbarDeckKey = deckKey;
          window.Autonomy.setTopbar({
            html: topbarHtml(
              this.deck,
              this.activeSlide,
              this.slideCount,
              this.participants,
              this.ownerPresence,
            ),
          });
          this._mountPresence();
        },

        updateLibraryTopbar: function () {
          document.title = 'Slides';
          this._topbarDeckKey = null;
          if (!window.Autonomy || typeof window.Autonomy.setTopbar !== 'function') return;
          if (this._presence) { this._presence.destroy(); this._presence = null; }
          var self = this;
          var organizations = this.organizations.slice();
          if (this.org && !organizations.some(function (org) { return org.slug === self.org; })) {
            organizations.push({ slug: this.org, name: this.org });
          }
          var root = document.querySelector('[data-testid="present-library-topbar"]');
          if (!root) {
            if (this._orgPicker) this._orgPicker.destroy();
            this._orgPicker = null;
            window.Autonomy.setTopbar({html: '<div class="present-library-topbar" data-testid="present-library-topbar"><div class="present-library-heading"><strong>Slides</strong><span data-library-count></span></div><div class="present-topbar-side"><div class="present-library-org-host"></div><div class="present-library-activity-host"></div></div></div>'});
            root = document.querySelector('[data-testid="present-library-topbar"]');
          }
          if (!root) return;
          root.querySelector('[data-library-count]').textContent = this.loading ? 'Loading…' : this.error ? 'Unavailable' : this.decks.length + (this.decks.length === 1 ? ' deck' : ' decks');
          var activityHost = root.querySelector('.present-library-activity-host');
          if (window.AssetPresence) {
            var activityOpts = {mode:'activity', entries:this.libraryActivityEntries()};
            if (this._activity && this._activity.el === activityHost) this._activity.update(activityOpts);
            else {
              if (this._activity) this._activity.destroy();
              this._activity = window.AssetPresence.mount(activityHost, activityOpts);
            }
          }
          if (!window.OrgPicker) return;
          var host = root.querySelector('.present-library-org-host');
          var opts = {orgs: organizations, value: this.org, compactOnMobile:true, testId: 'present-org', onChange: function (slug) {
            self.org = slug;
            persistOrganization(slug);
            self.decks = [];
            self._clearLibrarySubscriptions();
            self.loadLibrary();
          }};
          if (this._orgPicker && this._orgPicker.el === host) this._orgPicker.update(opts);
          else {
            if (this._orgPicker) this._orgPicker.destroy();
            this._orgPicker = window.OrgPicker.mount(host, opts);
          }
        },

        deckLive: function (deck) {
          var sessions = (window.Alpine && window.Alpine.store('sessions')) || {};
          return !!(deck && sessions[deck.creator_session_id] && sessions[deck.creator_session_id].isLive);
        },

        deckLiveLabel: function (deck) {
          var sessions = (window.Alpine && window.Alpine.store('sessions')) || {};
          var session = sessions[deck.creator_session_id] || {};
          return 'Live session: ' + (session.label || deck.creator_session_label || deck.creator_session_id);
        },

        libraryActivityEntries: function () {
          var self = this, sessions = (window.Alpine && window.Alpine.store('sessions')) || {};
          return this.decks.filter(function (deck) { return self.deckLive(deck); }).map(function (deck) {
            return {session_id:deck.creator_session_id, session_label:sessions[deck.creator_session_id].label || deck.creator_session_label,
              org:deck.org || self.org || 'personal', artifact_id:deck.design_id || deck.key,
              artifact_title:deck.name, artifact_href:self.deckHref(deck), artifact_kind:'Slides'};
          });
        },

        // The shared AssetPresence control (same as Design Studio and Notes)
        // lives in the topbar; setTopbar re-renders the HTML, so re-mount
        // whenever the host element is new.
        _presenceOptions: function () {
          var deck = this.deck || {};
          return {
            org: deck.org || 'personal',
            targetType: 'present',
            targetUuid: deck.design_id || deck.key || '',
            extraIds: [deck.latest_revision_id].filter(Boolean),
            title: deck.name || 'Deck',
            noun: 'deck',
            sessions: presenceSessions(deck, this.participants, this.ownerPresence),
            chat: null,
          };
        },

        _mountPresence: function () {
          if (!window.AssetPresence) return;
          var host = document.querySelector('.present-topbar-presence-host');
          if (!host) return;
          if (this._presence && this._presence.el === host) {
            this._presence.update(this._presenceOptions());
            return;
          }
          if (this._presence) this._presence.destroy();
          this._presence = window.AssetPresence.mount(host, this._presenceOptions());
        },

        nextSlide: function () {
          this.goToSlide(this.activeSlide + 1);
        },

        prevSlide: function () {
          this.goToSlide(this.activeSlide - 1);
        },

        openDeck: function (deck) {
          var id = deck && (deck.design_id || deck.key);
          if (id) navigateTo('/presentations/' + encodeURIComponent(id));
        },

        deckHref: function (deck) {
          return '/presentations/' + encodeURIComponent(deck.design_id || deck.key || '');
        },

        thumbnailUrl: function (deck) {
          var rev = deck && deck.latest_revision_id;
          return rev ? '/api/design-studio/revisions/' + encodeURIComponent(rev) + '/thumbnail' : '';
        },

        openDesign: function (deck) {
          var id = deck && (deck.latest_revision_id || deck.design_id || deck.key);
          if (id) navigateTo('/design/' + encodeURIComponent(id));
        },

        openSession: function (deck) {
          if (deck && deck.creator_session_id) navigateTo(window.SessionAddress.href(deck.creator_session_id, deck.org || 'personal'));
        },

        creatorLabel: function (deck) {
          return (deck && (deck.creator_session_label || deck.creator_session_id)) || '';
        },

        formatDate: function (value) {
          if (!value) return 'Unknown date';
          var raw = String(value);
          var date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(raw) ? raw : raw.replace(' ', 'T') + 'Z');
          if (Number.isNaN(date.getTime())) return value;
          return date.toLocaleString([], {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
          });
        },
      };
      if (_presenceRuntime && typeof _presenceRuntime.alpine === 'function') {
        return _presenceRuntime.alpine({
          surfaceId: presentSurfaceId(window.location && window.location.pathname),
          onParticipantChange: function () {
            this.updateTopbar();
          },
        }, state);
      }
      return state;
    });
    return true;
  }

  if (!maybeRegisterAlpine()) {
    document.addEventListener('alpine:init', maybeRegisterAlpine, { once: true });
  }

  window.PresentationsTest = {
    parsePresentPath: parsePresentPath,
    parseSlideIndex: parseSlideIndex,
    presentSurfaceId: presentSurfaceId,
    progressIndexFromPosition: progressIndexFromPosition,
    iframeDocument: iframeDocument,
    extractHtmlParts: extractHtmlParts,
    topbarHtml: topbarHtml,
  };
})();
