// Autonomy Dashboard — client-side routing and rendering
// Every view is a function that fetches JSON from the API and renders it.

const content = document.getElementById('content');
const pageTitle = document.getElementById('page-title');
const statsSummary = document.getElementById('stats-summary');
const harnessUsage = document.getElementById('harness-usage');
const globalSearch = document.getElementById('global-search');
const globalSearchIcon = document.getElementById('global-search-icon');
const globalSearchControl = document.getElementById('global-search-control');
const appTopbarSlot = document.getElementById('app-topbar-slot');
const sessionViewLayer = document.getElementById('session-view-layer');
const sessionViewHost = document.getElementById('session-view-host');
const HARNESS_USAGE_SETTINGS_SET_ID = 'dashboard.harness.usage';
// (The 15-minute HARNESS_USAGE_STALE_MS account filter is gone —
// operator directive: never hide accounts by age; see
// freshHarnessUsageSettings and harnessWindowStale.)
let _currentContentPath = null;
let _sessionOverlayBasePath = null;

// ── Screenshot Capture (Design Studio) ───────────────────────
// Persistent MediaStream for tab capture; survives page navigations within SPA.
let _displayStream = null;
let _captureVideo = null;
let _displayCapturePending = false;
let _harnessUsageMode = 'fallback';
let _harnessUsageSchema = null;
let _harnessUsageUnsub = null;
let _harnessUsagePage = 0;

// ── Markdown Rendering ───────────────────────────────────────

// DOMPurify config — mirrors SECURE_CONFIG in markdown.js.
// Defined here so renderMd() doesn't depend on markdown.js load order.
const MARKDOWN_SECURE_CONFIG = {
  ALLOWED_TAGS: ['h1','h2','h3','h4','h5','h6','p','br','hr','ul','ol','li',
                 'blockquote','pre','code','em','strong','del','a','img',
                 'table','thead','tbody','tr','th','td','sup','sub','details','summary'],
  ALLOWED_ATTR: ['href','src','alt','title','class','id','colspan','rowspan','align'],
  ALLOW_DATA_ATTR: false,
  ADD_ATTR: ['target'],
  FORBID_TAGS: ['script','style','iframe','object','embed','form','input',
                'textarea','select','meta','link'],
  FORBID_ATTR: ['onerror','onload','onclick','onmouseover','onfocus','onblur','style'],
};

function renderMd(md) {
  const html = DOMPurify.sanitize(marked.parse(md || ''), MARKDOWN_SECURE_CONFIG);
  const el = document.createElement('div');
  el.className = 'markdown-body';
  el.innerHTML = html;
  el.querySelectorAll('pre code').forEach(block => hljs.highlightElement(block));
  return el;
}

// ── API Helpers ──────────────────────────────────────────────

// Active org for any in-flight fetch. Two slots:
//
//   _activeShellOrg   — the deployment's default org. Stamped once at
//                       module load from the server-injected meta tag
//                       ``<meta name="autonomy-shell-org">``. Applies
//                       to every shell route (``/``, ``/beads``,
//                       ``/timeline``, etc.) so non-plugin consumers
//                       like ``Schema.of(...)`` resolve against the
//                       right org slice instead of falling through to
//                       the server's scopeless default.
//   _activePluginOrg  — set in ``renderPluginFragment`` to the plugin's
//                       effective install org and cleared on every
//                       ``route()`` call. Wins over the shell default
//                       so plugin pages talk to their own org.
//
// `_withOrgHeader` consults both: plugin org first (override), shell
// org as fallback. Bead auto-t0auy fixed the prior behavior where the
// shell sent no header at all, leaving Schema.of(...) silently empty.
window.Autonomy = window.Autonomy || {};
window.Autonomy._activePluginOrg = null;
window.Autonomy._activeShellOrg = null;
// Active plugin id during a plugin's page render. Set alongside
// ``_activePluginOrg`` in ``renderPluginFragment``; consumed by
// ``Schema.alpine`` (bead auto-2D) so plugin pages can self-identify
// without the shell threading the id through manually. Cleared on
// every ``route()`` call before the next fragment renders.
window.Autonomy._activePluginId = null;

(function _bootstrapShellOrg() {
  if (typeof document === 'undefined') return;
  const meta = document.querySelector('meta[name="autonomy-shell-org"]');
  const value = meta && meta.getAttribute('content');
  if (typeof value === 'string' && value) {
    window.Autonomy._activeShellOrg = value;
  }
})();

async function api(path) {
  const res = await fetch(path, _withOrgHeader());
  return res.json();
}

function _withOrgHeader(opts) {
  const org = window.Autonomy._activePluginOrg
           || window.Autonomy._activeShellOrg;
  if (!org) return opts || undefined;
  const init = Object.assign({}, opts || {});
  const headers = new Headers(init.headers || {});
  // Caller-supplied X-Graph-Org wins. The shell/plugin default is just
  // that — a default for callers that don't specify. Cross-org reads
  // (e.g. Schema.prototype.all({headers: {'X-Graph-Org': org}}) from
  // agent-actions.js) need their own org to land on the wire intact.
  if (!headers.has('X-Graph-Org')) headers.set('X-Graph-Org', org);
  init.headers = headers;
  return init;
}

window.Autonomy.fetch = function (path, opts) {
  return fetch(path, _withOrgHeader(opts));
};

function _escapeTopbarHtml(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, ch => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

function _setTopbarHtml(opts) {
  closeGlobalSearch();
  const header = document.querySelector('header[data-app-chrome]');
  if (!header || !appTopbarSlot) return;
  appTopbarSlot.innerHTML = opts && opts.html ? opts.html : '';
  header.classList.add('app-topbar-active');
  header.classList.toggle('app-topbar-has-search', !!(opts && opts.hasSearch));
}

window.Autonomy.resetTopbar = function () {
  if (window.Autonomy._activeTopbarHandle
      && typeof window.Autonomy._activeTopbarHandle.destroy === 'function') {
    const handle = window.Autonomy._activeTopbarHandle;
    window.Autonomy._activeTopbarHandle = null;
    handle.destroy();
  }
  const header = document.querySelector('header[data-app-chrome]');
  if (header) {
    header.classList.remove('app-topbar-active');
    header.classList.remove('app-topbar-has-search');
  }
  if (appTopbarSlot) appTopbarSlot.innerHTML = '';
};

window.Autonomy.setTopbar = function (opts) {
  if (window.Autonomy._activeTopbarHandle
      && typeof window.Autonomy._activeTopbarHandle.destroy === 'function') {
    const handle = window.Autonomy._activeTopbarHandle;
    window.Autonomy._activeTopbarHandle = null;
    handle.destroy();
  }
  _setTopbarHtml(opts || {});
  return {
    update(nextOpts) { window.Autonomy.setTopbar(nextOpts || opts || {}); },
    destroy() {
      const header = document.querySelector('header[data-app-chrome]');
      if (header) header.classList.remove('app-topbar-has-search');
      if (appTopbarSlot) appTopbarSlot.innerHTML = '';
    },
  };
};

window.Autonomy.topbar = window.Autonomy.topbar || {};
window.Autonomy.topbar.set = function (initialOptions) {
  let options = Object.assign({}, initialOptions || {});
  const state = { searchOpen: {} };
  let cleanupFns = [];
  let destroyed = false;

  function cleanupBindings() {
    cleanupFns.forEach(fn => fn());
    cleanupFns = [];
  }

  function allControls() {
    return []
      .concat(options.left || [])
      .concat(options.controls || []);
  }

  function searchControls() {
    return allControls().filter(c => c && c.type === 'search');
  }

  function controlId(control, index) {
    return String(control.id || `${control.type || 'control'}-${index}`);
  }

  function optionRows(control) {
    return (control.options || []).map(opt => {
      const value = typeof opt === 'string' ? opt : opt.value;
      const label = typeof opt === 'string' ? opt : (opt.label || opt.value);
      const selected = String(value) === String(control.value) ? ' selected' : '';
      return '<option value="' + _escapeTopbarHtml(value) + '"' + selected + '>'
        + _escapeTopbarHtml(label) + '</option>';
    }).join('');
  }

  function searchIconSvg() {
    return '<svg aria-hidden="true" viewBox="0 0 24 24" width="15" height="15"'
      + ' fill="none" stroke="currentColor" stroke-width="2"'
      + ' stroke-linecap="round" stroke-linejoin="round">'
      + '<circle cx="11" cy="11" r="8"></circle>'
      + '<path d="m21 21-4.35-4.35"></path>'
      + '</svg>';
  }

  function renderControl(control, index, region) {
    if (!control || typeof control !== 'object') return '';
    const id = controlId(control, index);
    const domId = `app-topbar-${region}-${id}`;
    if (control.type === 'html') {
      return '<span class="app-topbar-control app-topbar-html-control"'
        + ' data-topbar-control-id="' + _escapeTopbarHtml(id) + '">'
        + (control.html || '') + '</span>';
    }
    if (control.type === 'select') {
      const label = control.label
        ? '<label for="' + _escapeTopbarHtml(domId) + '">'
          + _escapeTopbarHtml(control.label) + '</label>'
        : '';
      return '<span class="app-topbar-control app-topbar-select-control"'
        + ' data-topbar-control-id="' + _escapeTopbarHtml(id) + '">'
        + label
        + '<select id="' + _escapeTopbarHtml(domId) + '"'
        + ' class="app-topbar-select" data-testid="' + _escapeTopbarHtml(control.testId || id) + '">'
        + optionRows(control)
        + '</select></span>';
    }
    if (control.type === 'search') {
      const open = !!state.searchOpen[id];
      const actionLabel = open
        ? (control.submitLabel || 'Apply search')
        : (control.openLabel || 'Open search');
      return '<span class="app-topbar-control app-topbar-search-control'
        + (open ? ' is-open' : '') + '"'
        + ' data-topbar-control-id="' + _escapeTopbarHtml(id) + '">'
        + '<input id="' + _escapeTopbarHtml(domId) + '"'
        + ' class="app-topbar-search-input"'
        + ' data-testid="' + _escapeTopbarHtml(control.testId || id) + '"'
        + ' type="text" value="' + _escapeTopbarHtml(control.value || '') + '"'
        + ' aria-hidden="' + (open ? 'false' : 'true') + '"'
        + ' tabindex="' + (open ? '0' : '-1') + '"'
        + ' placeholder="' + _escapeTopbarHtml(control.placeholder || 'Search') + '">'
        + '<button type="button" class="toolbar-icon-button app-topbar-search-button"'
        + ' data-topbar-search-action="' + _escapeTopbarHtml(id) + '"'
        + ' data-testid="' + _escapeTopbarHtml((control.testId || id) + '-toggle') + '"'
        + ' aria-expanded="' + (open ? 'true' : 'false') + '"'
        + ' aria-controls="' + _escapeTopbarHtml(domId) + '"'
        + ' aria-label="' + _escapeTopbarHtml(actionLabel) + '"'
        + ' title="' + _escapeTopbarHtml(actionLabel) + '">'
        + searchIconSvg()
        + '</button>'
        + '</span>';
    }
    if (control.type === 'button') {
      return '<button type="button" class="app-topbar-button"'
        + ' data-topbar-control-id="' + _escapeTopbarHtml(id) + '"'
        + ' data-testid="' + _escapeTopbarHtml(control.testId || id) + '">'
        + _escapeTopbarHtml(control.label || id) + '</button>';
    }
    return '';
  }

  function renderRegion(regionControls, region) {
    return (regionControls || [])
      .map((control, index) => renderControl(control, index, region))
      .join('');
  }

  function html() {
    const subtitle = options.subtitle
      ? '<span>' + _escapeTopbarHtml(options.subtitle) + '</span>'
      : '';
    const left = renderRegion(options.left || [], 'left');
    const controls = renderRegion(options.controls || [], 'controls');
    return '<div class="app-structured-topbar" data-testid="app-structured-topbar">'
      + '<div class="app-topbar-main">'
      + '<div class="app-topbar-title"><strong>'
      + _escapeTopbarHtml(options.title || '')
      + '</strong>' + subtitle + '</div>'
      + (left ? '<div class="app-topbar-left">' + left + '</div>' : '')
      + '</div>'
      + '<div class="app-topbar-controls">' + controls + '</div>'
      + '</div>';
  }

  function bindControls() {
    allControls().forEach((control, index) => {
      if (!control || typeof control !== 'object') return;
      const id = controlId(control, index);
      const escapedId = window.CSS && typeof CSS.escape === 'function'
        ? CSS.escape(id)
        : id.replace(/["\\]/g, '\\$&');
      const root = appTopbarSlot && appTopbarSlot.querySelector(
        `[data-topbar-control-id="${escapedId}"]`
      );
      if (control.type === 'html' && root && typeof control.onMount === 'function') {
        control.onMount(root);
      }
      if (control.type === 'button' && root && typeof control.onClick === 'function') {
        root.onclick = event => control.onClick(event);
      }
      if (control.type === 'select' && root) {
        const select = root.querySelector('select');
        if (select && typeof control.onChange === 'function') {
          select.onchange = event => control.onChange(event.target.value, event);
        }
      }
      if (control.type === 'search' && root) {
        const input = root.querySelector('input');
        const action = root.querySelector('[data-topbar-search-action]');
        const isEmptySearch = () => String(control.value || '').trim() === '';
        const collapseIfEmpty = () => {
          if (!state.searchOpen[id] || !isEmptySearch()) return;
          state.searchOpen[id] = false;
          render();
        };
        const submitSearch = event => {
          if (typeof control.onSubmit === 'function') {
            control.onSubmit(control.value || '', event);
          } else if (input) {
            input.focus({ preventScroll: true });
          }
        };
        root.onfocusout = () => {
          setTimeout(() => {
            if (!root.contains(document.activeElement)) {
              collapseIfEmpty();
            }
          }, 0);
        };
        const onOutsidePointer = event => {
          if (!state.searchOpen[id] || root.contains(event.target)) return;
          setTimeout(collapseIfEmpty, 0);
        };
        document.addEventListener('pointerdown', onOutsidePointer, true);
        cleanupFns.push(() => {
          document.removeEventListener('pointerdown', onOutsidePointer, true);
        });
        if (input) {
          input.oninput = event => {
            control.value = event.target.value;
            if (typeof control.onInput === 'function') {
              control.onInput(event.target.value, event);
            }
          };
          input.onkeydown = event => {
            if (event.key === 'Escape') {
              event.preventDefault();
              state.searchOpen[id] = false;
              control.value = '';
              if (typeof control.onInput === 'function') control.onInput('', event);
              render();
              return;
            }
            if (event.key === 'Enter') {
              event.preventDefault();
              submitSearch(event);
            }
          };
          if (state.searchOpen[id] && control.autoFocus !== false) {
            setTimeout(() => input.focus({ preventScroll: true }), 0);
          }
        }
        if (action) {
          action.onclick = event => {
            if (!state.searchOpen[id]) {
              state.searchOpen[id] = true;
              render();
              return;
            }
            submitSearch(event);
          };
        }
      }
    });
  }

  function render() {
    if (destroyed) return;
    cleanupBindings();
    _setTopbarHtml({ html: html(), hasSearch: false });
    bindControls();
  }

  const handle = {
    update(nextOptions) {
      options = Object.assign({}, options, nextOptions || {});
      render();
      return handle;
    },
    destroy() {
      destroyed = true;
      cleanupBindings();  // always release our own control bindings
      // Only touch the shared topbar DOM if we still own it. A stale handle
      // destroying after another page has taken the topbar (via topbar.set)
      // must not blank the destination page's slot.
      if (window.Autonomy._activeTopbarHandle === handle) {
        const header = document.querySelector('header[data-app-chrome]');
        if (header) header.classList.remove('app-topbar-has-search');
        if (appTopbarSlot) appTopbarSlot.innerHTML = '';
        window.Autonomy._activeTopbarHandle = null;
      }
    },
    openSearch(id) {
      const controls = searchControls();
      const all = allControls();
      const target = id || (
        controls[0] && controlId(controls[0], all.indexOf(controls[0]))
      );
      if (!target) return false;
      state.searchOpen[target] = true;
      render();
      return true;
    },
  };

  if (window.Autonomy._activeTopbarHandle
      && typeof window.Autonomy._activeTopbarHandle.destroy === 'function') {
    window.Autonomy._activeTopbarHandle.destroy();
  }
  window.Autonomy._activeTopbarHandle = handle;
  render();
  return handle;
};

// ── Badge Helpers ────────────────────────────────────────────

function priorityBadge(p) {
  return `<span class="badge badge-p${p}">P${p}</span>`;
}

function statusBadge(s) {
  const cls = s === 'closed' ? 'closed' : s === 'in_progress' ? 'in_progress' : s === 'blocked' ? 'blocked' : 'open';
  return `<span class="badge badge-${cls}">${s}</span>`;
}

function formatRatePercent(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return '--';
  return `${num % 1 === 0 ? num.toFixed(0) : num.toFixed(1)}%`;
}

function formatRateWindowLabel(windowMinutes) {
  const minutes = Number(windowMinutes);
  if (!Number.isFinite(minutes) || minutes <= 0) return '--';
  if (minutes % 1440 === 0) return `${minutes / 1440}d`;
  if (minutes % 60 === 0) return `${minutes / 60}h`;
  return `${minutes}m`;
}

function formatResetLong(epochSeconds) {
  const ts = Number(epochSeconds);
  if (!Number.isFinite(ts) || ts <= 0) return '--';
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return '--';
  return date.toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

function formatUpdatedAt(timestamp) {
  if (!timestamp) return '--';
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '--';
  return date.toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

// A null used_percent is no reading; Number(null) would make it 0% used.
function harnessWindowUsed(windowData) {
  const used = windowData ? windowData.used_percent : null;
  return used === null || used === undefined ? NaN : Number(used);
}

function harnessWindowTone(windowData) {
  const used = harnessWindowUsed(windowData);
  if (!Number.isFinite(used)) return '';
  if (used >= 90) return 'is-hot';
  if (used >= 75) return 'is-warn';
  if (used <= 50) return 'is-cool';
  return '';
}

function formatHarnessUsageCountdown(epochSeconds) {
  const ts = Number(epochSeconds);
  if (!Number.isFinite(ts) || ts <= 0) return '--';
  const diffMs = (ts * 1000) - Date.now();
  if (diffMs <= 0) return '0m';
  const totalMinutes = Math.max(1, Math.ceil(diffMs / 60000));
  if (totalMinutes >= 1440) {
    const days = Math.floor(totalMinutes / 1440);
    const hours = Math.floor((totalMinutes % 1440) / 60);
    return hours > 0 ? `${days}d${hours}h` : `${days}d`;
  }
  if (totalMinutes >= 60) {
    const hours = Math.floor(totalMinutes / 60);
    const minutes = totalMinutes % 60;
    return minutes > 0 ? `${hours}h${minutes}m` : `${hours}h`;
  }
  return `${totalMinutes}m`;
}

function renderHarnessStripWindow(windowData, fallbackLabel) {
  const label = windowData && windowData.window_minutes
    ? formatRateWindowLabel(windowData.window_minutes)
    : fallbackLabel;
  const used = harnessWindowUsed(windowData);
  const pct = Number.isFinite(used) ? Math.max(0, Math.min(100, used)) : 0;
  const duration = formatHarnessUsageCountdown(windowData && windowData.resets_at);
  const rowClass = ['harness-strip-row'];
  if (!Number.isFinite(used)) rowClass.push('is-unavailable');
  const tone = harnessWindowTone(windowData);
  if (tone) rowClass.push(tone);
  return `<div class="${rowClass.join(' ')}">
    <span class="harness-strip-window">${_esc(label)}</span>
    <span class="harness-strip-rail"><span class="harness-strip-fill" style="width:${pct}%"></span></span>
    <span data-resets-at="${_esc(String((windowData && windowData.resets_at) || ''))}" class="harness-strip-reset">${_esc(duration)}</span>
  </div>`;
}

// Each countdown carries its reset timestamp; recompute the text from it so
// the strip stays true between usage readings instead of freezing at render.
setInterval(() => {
  if (!harnessUsage) return;
  harnessUsage.querySelectorAll('.harness-strip-reset[data-resets-at]').forEach((el) => {
    el.textContent = formatHarnessUsageCountdown(el.dataset.resetsAt);
  });
}, 30000);

function renderHarnessUsageDots(count, activeIndex) {
  if (count < 2) return '';
  return `<div class="harness-strip-dots" aria-hidden="true">${Array.from({ length: count }, (_, index) => `
    <span class="harness-strip-dot${index === activeIndex ? ' is-active' : ''}" data-index="${index}"></span>
  `).join('')}</div>`;
}

function clampHarnessUsagePage(index, count) {
  if (!count) return 0;
  return Math.max(0, Math.min(count - 1, index));
}

function syncHarnessUsageScroll(behavior = 'auto') {
  if (!harnessUsage) return;
  const scroller = harnessUsage.querySelector('.harness-strip-scroller');
  if (!scroller) return;
  const width = scroller.clientWidth || 0;
  if (!width) return;
  scroller.scrollTo({ left: width * _harnessUsagePage, behavior });
}

function updateHarnessUsageState(items) {
  if (!harnessUsage) return;
  harnessUsage.querySelectorAll('.harness-strip-page').forEach((page) => {
    const pageIndex = Number(page.dataset.index || 0);
    page.classList.toggle('is-active', pageIndex === _harnessUsagePage);
  });
  harnessUsage.querySelectorAll('.harness-strip-hit').forEach((button) => {
    button.setAttribute('aria-expanded', 'false');
  });
  harnessUsage.querySelectorAll('.harness-strip-dot').forEach((dot) => {
    const dotIndex = Number(dot.dataset.index || 0);
    dot.classList.toggle('is-active', dotIndex === _harnessUsagePage);
  });
}

function attachHarnessUsageInteractions(items) {
  if (!harnessUsage) return;
  const scroller = harnessUsage.querySelector('.harness-strip-scroller');
  if (!scroller) return;

  let pointerId = null;
  let startX = 0;
  let startY = 0;
  let dragDistance = 0;
  let scrollTimer = 0;

  const onScrollSettled = () => {
    const width = scroller.clientWidth || 1;
    const nextPage = clampHarnessUsagePage(
      Math.round(scroller.scrollLeft / width),
      items.length,
    );
    if (nextPage !== _harnessUsagePage) {
      _harnessUsagePage = nextPage;
      updateHarnessUsageState(items);
    }
  };

  scroller.addEventListener('pointerdown', (event) => {
    pointerId = event.pointerId;
    startX = event.clientX;
    startY = event.clientY;
    dragDistance = 0;
  });

  scroller.addEventListener('pointermove', (event) => {
    if (pointerId !== event.pointerId) return;
    dragDistance = Math.max(
      dragDistance,
      Math.abs(event.clientX - startX),
      Math.abs(event.clientY - startY),
    );
  });

  const clearPointer = (event) => {
    if (pointerId !== event.pointerId) return;
    pointerId = null;
    window.setTimeout(() => { dragDistance = 0; }, 0);
  };

  scroller.addEventListener('pointerup', clearPointer);
  scroller.addEventListener('pointercancel', clearPointer);

  scroller.addEventListener('scroll', () => {
    window.clearTimeout(scrollTimer);
    scrollTimer = window.setTimeout(onScrollSettled, 60);
  });

  harnessUsage.querySelectorAll('.harness-strip-hit').forEach((button) => {
    button.addEventListener('click', (event) => {
      if (dragDistance > 8) {
        event.preventDefault();
        return;
      }
      const pageIndex = clampHarnessUsagePage(
        Number(button.dataset.index || 0),
        items.length,
      );
      if (pageIndex !== _harnessUsagePage) {
        _harnessUsagePage = pageIndex;
        updateHarnessUsageState(items);
        syncHarnessUsageScroll('smooth');
      }
    });
  });

  // Chevron nav (auto-j0udw) — desktop affordance for mouse users.
  // Buttons only render when hasMulti so we don't need a count check.
  const goToPage = (pageIndex) => {
    const clamped = clampHarnessUsagePage(pageIndex, items.length);
    if (clamped !== _harnessUsagePage) {
      _harnessUsagePage = clamped;
      updateHarnessUsageState(items);
      syncHarnessUsageScroll('smooth');
    }
  };
  harnessUsage.querySelectorAll('.harness-strip-nav').forEach((btn) => {
    btn.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      const direction = Number(btn.dataset.direction || 0) || 0;
      goToPage(_harnessUsagePage + direction);
    });
  });

  // Dot clicks (auto-j0udw) — wire .harness-strip-dot[data-index] so
  // operators can jump directly to a page. Dots already render with
  // the data-index attribute; this just hooks the click handler.
  harnessUsage.querySelectorAll('.harness-strip-dot').forEach((dot) => {
    dot.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      goToPage(Number(dot.dataset.index || 0));
    });
  });
}

function normalizeLegacyHarnessUsageItem(item) {
  const state = item && item.state ? item.state : {};
  return {
    harness: item && item.harness ? item.harness : 'unknown',
    metaLabel: `${item && item.session_count ? item.session_count : 0} live`,
    status: item && item.available ? 'ok' : 'unavailable',
    source: state.source || null,
    updatedAt: state.updated_at || null,
    accountId: null,
    identityLabel: null,
    planType: state.plan_type || null,
    tier: null,
    limitId: state.limit_id || null,
    limitName: state.limit_name || null,
    rateLimitReachedType: state.rate_limit_reached_type || null,
    note: item && item.reason ? item.reason : null,
    windows: state.windows || {},
  };
}

function normalizeSettingsHarnessUsageItem(item) {
  return {
    harness: item && item.harness ? item.harness : 'unknown',
    metaLabel: item && item.identity_label ? item.identity_label : '',
    status: item && item.status ? item.status : 'unknown',
    source: item && item.source ? item.source : null,
    updatedAt: item && item.updated_at ? item.updated_at : null,
    accountId: item && item.account_id ? item.account_id : null,
    identityLabel: item && item.identity_label ? item.identity_label : null,
    planType: item && item.plan_type ? item.plan_type : null,
    tier: item && item.tier ? item.tier : null,
    limitId: item && item.limit_id ? item.limit_id : null,
    limitName: item && item.limit_name ? item.limit_name : null,
    rateLimitReachedType: item && item.rate_limit_reached_type ? item.rate_limit_reached_type : null,
    note: item && item.note ? item.note : null,
    windows: item && item.windows ? item.windows : {},
  };
}

function normalizeHarnessUsageItems(data) {
  const rawItems = Array.isArray(data && data.harnesses) ? data.harnesses : [];
  return rawItems.map(item => {
    if (item && Object.prototype.hasOwnProperty.call(item, 'status')) {
      return normalizeSettingsHarnessUsageItem(item);
    }
    return normalizeLegacyHarnessUsageItem(item);
  });
}

function renderHarnessUsage(data) {
  if (!harnessUsage) return;
  const items = normalizeHarnessUsageItems(data);
  if (!items.length) {
    harnessUsage.classList.remove('has-tiles');
    _harnessUsagePage = 0;
    harnessUsage.innerHTML = '';
    return;
  }
  _harnessUsagePage = clampHarnessUsagePage(_harnessUsagePage, items.length);
  harnessUsage.classList.add('has-tiles');
  const hasMulti = items.length > 1;
  const navAria = (label) => `aria-label="${_esc(label)}"`;
  harnessUsage.innerHTML = `
    <div class="harness-strip${hasMulti ? ' has-multi' : ''}">
      ${hasMulti ? `<button type="button" class="harness-strip-nav harness-strip-nav-prev" data-direction="-1" ${navAria('Previous identity')}>&lsaquo;</button>` : ''}
      <div class="harness-strip-scroller">
        ${items.map((item, index) => {
          const windows = item.windows || {};
          return `<div class="harness-strip-page${index === _harnessUsagePage ? ' is-active' : ''}" data-index="${index}">
            <button
              type="button"
              class="harness-strip-hit"
              data-index="${index}"
              aria-expanded="false"
            >
              <div class="harness-strip-head">
                <span class="harness-strip-label">${_esc(item.harness || 'unknown')}</span>
                ${renderHarnessUsageDots(items.length, _harnessUsagePage)}
                ${harnessWindowStale(windows.short) || harnessWindowStale(windows.long) ? '<span class="harness-strip-stale">stale</span>' : ''}
              </div>
              <div class="harness-strip-bars">
                ${renderHarnessStripWindow(windows.short, '5h')}
                ${renderHarnessStripWindow(windows.long, '7d')}
              </div>
            </button>
          </div>`;
        }).join('')}
      </div>
      ${hasMulti ? `<button type="button" class="harness-strip-nav harness-strip-nav-next" data-direction="1" ${navAria('Next identity')}>&rsaquo;</button>` : ''}
    </div>`;
  attachHarnessUsageInteractions(items);
  updateHarnessUsageState(items);
  syncHarnessUsageScroll();
}

function harnessWindowStale(win) {
  // Stale = the window's reset moment has already elapsed — the reading
  // predates a reset, so the percentages describe a finished window. A
  // missing or unparsable resets_at is NOT stale (renders '--').
  const ts = win && Number(win.resets_at);
  if (!Number.isFinite(ts) || ts <= 0) return false;
  return (ts * 1000) - Date.now() <= 0;
}

function freshHarnessUsageSettings(members) {
  // NEVER hide an account (operator directive, 2026-08-28): time-based
  // staleness filtering made the strip look arbitrary — idle accounts
  // aged out and "spontaneously switched", and the account nearest its
  // limit is exactly the one most likely idle. Non-ok status rows stay
  // too: an exhausted account is the one you most want on screen (its
  // countdown renders '--'). The ONLY staleness signal is the per-window
  // elapsed-reset badge in the tile head.
  const items = [];
  (Array.isArray(members) ? members : []).forEach(member => {
    const payload = member && member.payload;
    if (!payload || typeof payload !== 'object') return;
    if (payload.harness === 'openrouter') return;   // no sessions run on it; its spend is in Tokens
    const updatedAt = member.updated_at || payload.updated_at;
    items.push({ ...payload, updated_at: updatedAt });
  });
  // Stable identity-first sort: a page position always means the same
  // account. Sorting by updated_at churned the order as accounts
  // refreshed, so page 0 kept showing a different identity.
  items.sort((a, b) => {
    const order = { claude: 0, codex: 1, grok: 2 };
    const byHarness = (order[a.harness] ?? 99) - (order[b.harness] ?? 99);
    if (byHarness) return byHarness;
    return String(a.identity_label || '').localeCompare(String(b.identity_label || ''));
  });
  return items;
}

async function refreshHarnessUsageFromSettings() {
  if (!_harnessUsageSchema) return 0;
  // Claude credential/usage rows are host-local — always read from personal.db,
  // independent of the dashboard shell's org, matching the poller/launcher.
  const members = await _harnessUsageSchema.all({ headers: { 'X-Graph-Org': 'personal' } });
  const items = freshHarnessUsageSettings(members);
  if (items.length) {
    _harnessUsageMode = 'settings';
    renderHarnessUsage({ harnesses: items });
  } else if (_harnessUsageMode === 'settings') {
    renderHarnessUsage({ harnesses: [] });
  }
  return items.length;
}

async function initHarnessUsageSettings() {
  if (!(window.Schema && typeof window.Schema.of === 'function')) return;
  try {
    _harnessUsageSchema = await window.Schema.of(HARNESS_USAGE_SETTINGS_SET_ID);
    if (_harnessUsageUnsub) _harnessUsageUnsub();
    _harnessUsageUnsub = _harnessUsageSchema.onChange(() => {
      refreshHarnessUsageFromSettings().catch(() => {});
    });
    await refreshHarnessUsageFromSettings();
  } catch (_) {
    _harnessUsageSchema = null;
  }
}

// ── Bead Actions ────────────────────────────────────────────

async function approveBead(id, event) {
  if (event) {
    event.preventDefault();
    event.stopPropagation();
  }
  const btn = document.getElementById(`approve-btn-${id}`);
  if (btn) {
    btn.disabled = true;
    btn.textContent = '...';
  }
  const res = await fetch(`/api/bead/${id}/approve`, { method: 'POST' });
  const data = await res.json();
  if (data.ok) {
    if (btn) {
      // Replace button with "Approved" badge inline
      const badge = document.createElement('span');
      badge.className = 'px-2 py-0.5 bg-green-900 text-green-300 text-xs rounded font-semibold';
      badge.textContent = 'Approved';
      btn.replaceWith(badge);
    } else {
      navigateTo(`/bead/${id}`);
    }
  } else {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Approve';
    }
    alert(`Failed to approve: ${data.error}`);
  }
}

// ── Pages ────────────────────────────────────────────────────

// Replace a host element's contents and rebind Alpine, ensuring the
// outgoing tree's components run their destroy() callbacks.
//
// Why this matters: setting `host.innerHTML = ...` removes the prior
// DOM, but Alpine's MutationObserver can race the replacement and skip
// firing destroy() on the components that were attached to the old
// subtree. Anything those components registered against window/document
// (event listeners, intervals, SSE subscriptions) leaks across the
// navigation. After enough page transitions, a single dispatched event
// fires N stacked listeners — which manifests as N parallel API calls
// from one user action.
//
// destroyTree explicitly walks the subtree first and runs every
// component's destroy(), so subsequent initTree starts from a clean
// slate.
function _replaceFragment(host, html) {
  if (window.Alpine) {
    Array.from(host.children).forEach(child => Alpine.destroyTree(child));
  }
  host.innerHTML = html;
  if (window.Alpine) {
    // Some fragments begin with sibling <style> tags before their x-data
    // root. Initialize every top-level child so Alpine doesn't skip the
    // reactive root when it's not the first element.
    Array.from(host.children).forEach(child => Alpine.initTree(child));
  }
}

// ── Beads Page (Jinja2 fragment + Alpine) ────────────────────

async function renderBeadsFragment() {
  pageTitle.textContent = 'Beads';
  let html;
  if (_fragmentCache.has('/pages/beads')) {
    html = _fragmentCache.get('/pages/beads');
  } else {
    const res = await fetch('/pages/beads');
    html = await res.text();
    _fragmentCache.set('/pages/beads', html);
  }
  _replaceFragment(content, html);
}


// ── Bead Detail Page (Jinja2 fragment + Alpine) ─────────────────

async function renderBeadDetailFragment(id) {
  pageTitle.textContent = `Bead: ${id}`;
  let html;
  if (_fragmentCache.has('/pages/bead')) {
    html = _fragmentCache.get('/pages/bead');
  } else {
    const res = await fetch('/pages/bead');
    html = await res.text();
    _fragmentCache.set('/pages/bead', html);
  }
  _replaceFragment(content, html);
}

// ── Dispatch Page (Jinja2 fragment + Alpine) ──────────────────

const _fragmentCache = new Map();
let _serverVersion = null;

async function _checkVersion() {
  try {
    const { version } = await fetch('/api/version').then(r => r.json());
    if (_serverVersion && _serverVersion !== version) {
      _fragmentCache.clear();
    }
    _serverVersion = version;
  } catch (_) {}
}

async function renderDispatchFragment() {
  pageTitle.textContent = 'Dispatch';
  let html;
  if (_fragmentCache.has('/pages/dispatch')) {
    html = _fragmentCache.get('/pages/dispatch');
  } else {
    const res = await fetch('/pages/dispatch');
    html = await res.text();
    _fragmentCache.set('/pages/dispatch', html);
  }
  _replaceFragment(content, html);
}


// ── Timeline Page (Jinja2 fragment + Alpine) ──────────────────

async function renderTimelineFragment() {
  pageTitle.textContent = 'Activity';
  let html;
  if (_fragmentCache.has('/pages/timeline')) {
    html = _fragmentCache.get('/pages/timeline');
  } else {
    const res = await fetch('/pages/timeline');
    html = await res.text();
    _fragmentCache.set('/pages/timeline', html);
  }
  _replaceFragment(content, html);
}

// ── Trace Page (Jinja2 fragment + Alpine) ──────────────────────

async function renderTraceFragment() {
  pageTitle.textContent = 'Trace';
  let html;
  if (_fragmentCache.has('/pages/trace')) {
    html = _fragmentCache.get('/pages/trace');
  } else {
    const res = await fetch('/pages/trace');
    html = await res.text();
    _fragmentCache.set('/pages/trace', html);
  }
  _replaceFragment(content, html);
}




async function renderSessionsFragment() {
  pageTitle.textContent = 'Sessions';
  let html;
  if (_fragmentCache.has('/pages/sessions')) {
    html = _fragmentCache.get('/pages/sessions');
  } else {
    const res = await fetch('/pages/sessions');
    html = await res.text();
    _fragmentCache.set('/pages/sessions', html);
  }
  _replaceFragment(content, html);
  _currentContentPath = '/sessions';
}

async function renderSessionsBoardFragment() {
  pageTitle.textContent = 'Session Board';
  let html;
  if (_fragmentCache.has('/pages/sessions/board')) {
    html = _fragmentCache.get('/pages/sessions/board');
  } else {
    const res = await fetch('/pages/sessions/board');
    html = await res.text();
    _fragmentCache.set('/pages/sessions/board', html);
  }
  _replaceFragment(content, html);
  _currentContentPath = '/sessions/board';
}

async function renderWorktreesFragment() {
  pageTitle.textContent = 'Worktrees';
  let html;
  if (_fragmentCache.has('/pages/worktrees')) {
    html = _fragmentCache.get('/pages/worktrees');
  } else {
    const res = await fetch('/pages/worktrees');
    html = await res.text();
    _fragmentCache.set('/pages/worktrees', html);
  }
  if (window.location.pathname !== '/worktrees') return;
  _replaceFragment(content, html);
}

async function renderSessionViewFragment(host) {
  pageTitle.textContent = 'Session';
  const target = host || content;
  let html;
  if (_fragmentCache.has('/pages/session-view')) {
    html = _fragmentCache.get('/pages/session-view');
  } else {
    const res = await fetch('/pages/session-view');
    html = await res.text();
    _fragmentCache.set('/pages/session-view', html);
  }
  _replaceFragment(target, html);
  if (target === content) _currentContentPath = window.location.pathname;
}

// A link to a session may not say which machine it is on, or name one that
// has it no longer. The server knows (GET /api/session-address, the rule a
// full page load uses too), so a session path is asked about before it is
// drawn. Once settled its history entry is marked sessionKnown: going back to
// it, or opening a card of the Sessions list, which knows, asks nothing.
function _sessionKnown() {
  return !!(history.state && history.state.sessionKnown);
}

function _sessionNotice(lines, links, retry) {
  const box = document.createElement('div');
  box.className = 'text-gray-400 px-4 py-6 space-y-3';
  box.dataset.testid = 'session-address';
  lines.forEach((line) => {
    const p = document.createElement('p');
    p.textContent = line;
    box.appendChild(p);
  });
  // The app's header is hidden on a phone's session page, so the way back is here.
  const way = document.createElement('nav');
  way.dataset.wayBack = 'page';
  way.className = 'way-back';
  way.setAttribute('aria-label', 'Way back');
  box.prepend(way);
  links.forEach((link) => {
    const a = document.createElement('a');
    a.href = link.href;
    a.className = 'block rounded-lg border border-gray-700 px-4 py-3 text-gray-200 hover:border-gray-500';
    a.textContent = link.text;
    box.appendChild(a);
  });
  if (retry) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'rounded-lg border border-gray-700 px-4 py-3 text-gray-200';
    b.textContent = 'Try again';
    b.onclick = () => route();
    box.appendChild(b);
  }
  _replaceFragment(content, '');
  content.appendChild(box);
}

// Going back *n* pages, to the very entry. Others add entries too: the profile
// sheet, and a link inside a design or a deck, which moves only its frame and
// says nothing here. So each page keeps its number (`step`) and its place in the
// history (`pos`), and back is the difference between two places. Should a place
// be off (a browser keeps only so many entries), the number says so, and this
// goes on from there. The browser goes a moment after it is told to; until then
// this page is already left.
let _going = null;                   // on the way: { to, page, state, dir, left, timer }
let _lengthHere = history.length;
let _opened = false;                 // by a push: nothing lies ahead of it
let _visit = 0;                      // each page drawn is one; the profile sheet over it is none
function _step(state) { return (state && state.step) || 0; }
function _hereNow(opened) { _lengthHere = history.length; _opened = opened; }
function _place() {
  const known = history.state && history.state.pos;
  // A history that has grown since was added to by a frame, and this is its end.
  return known === undefined || known === null || _opened || history.length !== _lengthHere ? history.length - 1 : known;
}
function _stopGoing() {
  const was = _going;
  if (was) clearTimeout(was.timer);
  _going = null;
  return was;
}
function _historyBack(n) {
  const to = _step(history.state) - n;
  if (_going && _going.to === to) return;      // tapped twice: it is on its way
  _stopGoing();
  const trail = _trail();
  const page = trail[trail.length - n];
  const before = trail.slice(0, trail.length - n);
  _going = { to, page, left: 8, dir: -1, timer: 0,
    state: { from: before.length ? before[before.length - 1].path || '' : '', trail: before, step: to, ...(page && page.front ? { front: page.front } : {}) } };
  _goOn(page && page.pos < _place() ? page.pos - _place() : -n);
}
// One go. When no page of ours says that it arrived, the entry was a frame's, and
// the next lies in the same direction. All of it has one budget, then it ends.
function _goOn(by) {
  const g = _going;
  clearTimeout(g.timer);
  if (g.left-- <= 0) { _openInstead(); return; }
  g.dir = by < 0 ? -1 : 1;
  g.timer = setTimeout(() => { if (_going === g) _goOn(g.dir); }, 300);
  history.go(by);
}
// The page itself, by its address and at its place, in this entry.
function _openInstead() {
  const g = _stopGoing();
  if (!g || !g.page || !g.page.path) return;
  history.replaceState({ ...g.state, pos: _place() }, '', g.page.path);
  _hereNow(false);
  route();
}
// Is this entry only one on the way? Then it isn't drawn.
function _passingBy(state) {
  if (_going) {
    const off = _going.to - _step(state);
    if (off || (state && state.profileSheet)) { _goOn(off || -1); return true; }
    _stopGoing();
  }
  _hereNow(false);
  return false;
}
// Put away in the middle of it, the app doesn't go on jumping when it is back.
document.addEventListener('visibilitychange', () => { if (document.hidden && _going) _openInstead(); });

async function settleSessionPath(path) {
  pageTitle.textContent = 'Session';
  _sessionNotice(['Opening the session\u2026'], []);
  const asked = window.location.pathname + window.location.search;
  const machine = new URLSearchParams(window.location.search).get('machine') || '';
  let data = null;
  try {
    const res = await fetch('/api/session-address/'
      + encodeURIComponent(window.SessionAddress.inPath(path))
      + (machine ? '?machine=' + encodeURIComponent(machine) : ''));
    if (res.ok) data = await res.json();
  } catch (_e) { /* handled below: the viewer says what it can */ }
  if (_going || window.location.pathname + window.location.search !== asked) return;   // left meanwhile
  const go = (url) => {
    history.replaceState({ ...history.state, sessionKnown: true }, '', url);
    return route();
  };
  const here = asked + window.location.hash;
  const places = (data && data.places) || [];
  if (places.length === 1) {
    const url = new URL(places[0].href, window.location.origin);
    const settled = decodeURIComponent(url.pathname) === decodeURIComponent(path);
    return go(url.pathname + (settled ? window.location.search : url.search) + window.location.hash);
  }
  const links = [{ href: '/sessions', text: 'All sessions' }];
  if (places.length > 1) {
    _sessionNotice([(places.length === 2 ? 'Two' : places.length)
      + ' machines have a session with this name. Which one?'],
    places.map((p) => ({ href: p.href, text: (p.machine || 'This machine')
      + (p.here ? ' (this machine)' : '') + ' \u00b7 ' + (p.live ? 'running' : 'ended')
      + (p.label ? ' \u00b7 ' + p.label : '') })).concat(links));
    return undefined;
  }
  const silent = data && window.SessionAddress.silent(data.unanswered, 'This session');
  if (data && !data.readable && data.source) {
    if (!silent) return go('/graph/' + encodeURIComponent(data.source));
    links.unshift({ href: '/graph/' + encodeURIComponent(data.source), text: 'Read its saved transcript' });
  }
  if (silent && !data.readable) { _sessionNotice([silent], links, true); return undefined; }
  if (_isSessionPath(path) && (!data || data.readable)) return go(here);
  _sessionNotice([data ? 'Session not found' : 'Couldn\u2019t look up this session.'], links, !data);
  return undefined;
}

function _isSessionPath(path) {
  return /^\/session\/[^/]+\/.+$/.test(path || '');
}

// Keep this media query aligned with the session-viewer fullscreen rule in
// templates/base.html. Width alone is not enough: a phone rotated to
// landscape is commonly 800-950 CSS px wide, which used to make the desktop
// sidebar appear and consume the extra reading width. The short landscape +
// coarse pointer clauses identify that phone posture without treating a
// narrow or short mouse-driven desktop window as a phone.
const _COMPACT_SESSION_VIEWPORT_QUERY = [
  '(max-width: 767px)',
  '(max-height: 500px) and (orientation: landscape) and (hover: none) and (pointer: coarse)',
].join(', ');

function _isMobileOverlayViewport() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia(_COMPACT_SESSION_VIEWPORT_QUERY).matches;
}

function _sessionOverlayCanHandle(path) {
  return !!(
    sessionViewLayer
    && sessionViewHost
    && _isMobileOverlayViewport()
    && _isSessionPath(path)
    && _currentContentPath === '/sessions'
  );
}

function _showSessionOverlayChrome() {
  if (!sessionViewLayer) return;
  sessionViewLayer.classList.add('active');
  sessionViewLayer.setAttribute('aria-hidden', 'false');
  document.body.classList.add('session-overlay-active');
  if (content) {
    if ('inert' in content) content.inert = true;
    content.setAttribute('aria-hidden', 'true');
  }
}

function _hideSessionOverlayChrome() {
  if (!sessionViewLayer) return;
  sessionViewLayer.classList.remove('active');
  sessionViewLayer.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('session-overlay-active');
  if (content) {
    if ('inert' in content) content.inert = false;
    content.removeAttribute('aria-hidden');
  }
}

function _closeSessionOverlayToList() {
  const basePath = _sessionOverlayBasePath || '/sessions';
  if (sessionViewLayer && sessionViewLayer.classList.contains('active')) {
    _hideSessionOverlayChrome();
    if (window.location.pathname !== basePath) {
      history.replaceState({ scrollY: window.scrollY }, '', basePath);
    }
    _visit += 1;                     // the list under it is the page now
    pageTitle.textContent = 'Sessions';
    window.dispatchEvent(new CustomEvent('app:navigated', {
      detail: { path: window.location.pathname },
    }));
    return true;
  }
  navigateTo('/sessions');
  return true;
}


function _handleSessionOverlayPopstate(e) {
  const basePath = _sessionOverlayBasePath || '/sessions';
  if (
    !sessionViewLayer ||
    !sessionViewLayer.classList.contains('active') ||
    window.location.pathname !== basePath
  ) {
    return false;
  }
  _closeSessionOverlayToList();
  if (e && e.state && e.state.scrollY !== undefined) {
    requestAnimationFrame(() => window.scrollTo(0, e.state.scrollY));
  }
  return true;
}

function _destroySessionOverlay() {
  if (!sessionViewHost || !window.Alpine) {
    if (sessionViewHost) sessionViewHost.innerHTML = '';
    return;
  }
  Array.from(sessionViewHost.children).forEach(child => Alpine.destroyTree(child));
  sessionViewHost.innerHTML = '';
}

async function _openSessionOverlay(basePath) {
  if (!sessionViewLayer || !sessionViewHost) return false;
  _sessionOverlayBasePath = basePath || _sessionOverlayBasePath || '/sessions';
  await renderSessionViewFragment(sessionViewHost);
  _showSessionOverlayChrome();
  return true;
}

function _closeSessionOverlay() {
  _hideSessionOverlayChrome();
  _destroySessionOverlay();
}

async function renderSourceFragment() {
  const path = window.location.pathname;
  const id = path.split('/graph/')[1] || path.split('/source/')[1] || '';
  pageTitle.textContent = `Source: ${id.slice(0, 12)}`;
  let html;
  if (_fragmentCache.has('/pages/source')) {
    html = _fragmentCache.get('/pages/source');
  } else {
    const res = await fetch('/pages/source');
    html = await res.text();
    _fragmentCache.set('/pages/source', html);
  }
  _replaceFragment(content, html);
}

// ── Search Results Page (Jinja2 fragment + Alpine) ───────────

async function renderSearchFragment() {
  pageTitle.textContent = 'Search';
  let html;
  if (_fragmentCache.has('/pages/search')) {
    html = _fragmentCache.get('/pages/search');
  } else {
    const res = await fetch('/pages/search');
    html = await res.text();
    _fragmentCache.set('/pages/search', html);
  }
  _replaceFragment(content, html);
}

// ── Streams Landing Page (Jinja2 fragment + Alpine) ──────────

async function renderStreamsFragment() {
  pageTitle.textContent = 'Streams';
  let html;
  if (_fragmentCache.has('/pages/streams')) {
    html = _fragmentCache.get('/pages/streams');
  } else {
    const res = await fetch('/pages/streams');
    html = await res.text();
    _fragmentCache.set('/pages/streams', html);
  }
  _replaceFragment(content, html);
}

// ── Collab Hub Page (Jinja2 fragment + Alpine) ──────────────

async function renderCollabFragment() {
  pageTitle.textContent = 'Collab';
  let html;
  if (_fragmentCache.has('/pages/collab')) {
    html = _fragmentCache.get('/pages/collab');
  } else {
    const res = await fetch('/pages/collab');
    html = await res.text();
    _fragmentCache.set('/pages/collab', html);
  }
  _replaceFragment(content, html);
}

// ── Stream Page (Jinja2 fragment + Alpine) ───────────────────

async function renderStreamFragment() {
  const path = window.location.pathname;
  const tag = decodeURIComponent(path.split('/stream/')[1] || '');
  pageTitle.textContent = `#${tag}`;
  let html;
  if (_fragmentCache.has('/pages/stream')) {
    html = _fragmentCache.get('/pages/stream');
  } else {
    const res = await fetch('/pages/stream');
    html = await res.text();
    _fragmentCache.set('/pages/stream', html);
  }
  _replaceFragment(content, html);
}

// ── Chat With Panel ─────────────────────────────────────────

let _chatWithTerm = null;
let _chatWithWs = null;   // the terminal link (openTerminalLink)
let _chatWithFitAddon = null;
let _chatWithResizeObs = null;
let _chatWithCollapsed = false;

function destroyChatWith() {
  if (_chatWithResizeObs) { _chatWithResizeObs.disconnect(); _chatWithResizeObs = null; }
  if (_chatWithWs) { try { _chatWithWs.close(); } catch(e) {} _chatWithWs = null; }
  if (_chatWithTerm) { _chatWithTerm.dispose(); _chatWithTerm = null; }
  _chatWithFitAddon = null;
}

// Called by the design Alpine component when expanding the Chat With panel.
function _fitChatWithAddon() {
  if (_chatWithFitAddon) _chatWithFitAddon.fit();
}

function connectChatWithTerminal(sessionName) {
  destroyChatWith();

  const container = document.getElementById('chatwith-container');
  if (!container) return;

  // Use Alpine bridge if the design Alpine component is active; otherwise
  // fall back to direct DOM manipulation for the legacy (non-Alpine) path.
  const page = window._designPage;
  if (page) {
    page.showChatWithPanel();
    page.setKillVisible(true);
    page.setChatWithStatus('connecting...', 'text-xs text-yellow-400 ml-2');
  } else {
    const panel = document.getElementById('chatwith-panel');
    const body = document.getElementById('chatwith-body');
    const killBtn = document.getElementById('chatwith-kill-btn');
    const statusEl = document.getElementById('chatwith-status');
    if (panel) panel.style.display = '';
    if (body && !_chatWithCollapsed) body.style.display = '';
    if (killBtn) killBtn.style.display = '';
    if (statusEl) { statusEl.textContent = 'connecting...'; statusEl.className = 'text-xs text-yellow-400 ml-2'; }
  }

  const term = new Terminal({
    theme: {background:'#111827',foreground:'#e5e7eb',cursor:'#6366f1',selectionBackground:'rgba(99,102,241,0.3)'},
    fontSize: 13,
    fontFamily: '"JetBrains Mono",ui-monospace,monospace',
    cursorBlink: true,
    scrollback: 5000,
  });
  const fitAddon = new FitAddon.FitAddon();
  _chatWithFitAddon = fitAddon;
  term.loadAddon(fitAddon);
  term.open(container);
  fitAddon.fit();
  _chatWithTerm = term;

  _chatWithResizeObs = new ResizeObserver(() => { if (_chatWithFitAddon) _chatWithFitAddon.fit(); });
  _chatWithResizeObs.observe(container);

  const setStatus = (text, cls, showReconnect) => {
    if (page) {
      page.setChatWithStatus(text, cls);
      page.setReconnectVisible(showReconnect);
    } else {
      const statusEl = document.getElementById('chatwith-status');
      const reconnectBtn = document.getElementById('chatwith-reconnect-btn');
      if (statusEl) { statusEl.textContent = text; statusEl.className = cls; }
      if (reconnectBtn) reconnectBtn.style.display = showReconnect ? '' : 'none';
    }
  };
  const link = window.openTerminalLink(sessionName, {
    onOpen: () => {
      setStatus('connected', 'text-xs text-green-400 ml-2', false);
      term.focus();
    },
    onData: (bytes) => term.write(bytes),
    onStatus: (state) => setStatus(state + '...', 'text-xs text-yellow-400 ml-2', false),
    onClose: () => {
      setStatus('disconnected', 'text-xs text-red-400 ml-2', true);
      term.write('\r\n\x1b[90m--- disconnected ---\x1b[0m\r\n');
    },
  }, fitAddon.proposeDimensions() || undefined);
  _chatWithWs = link;
  _chatWithResizeObs.disconnect();
  _chatWithResizeObs = new ResizeObserver(() => {
    if (!_chatWithFitAddon) return;
    _chatWithFitAddon.fit();
    const dims = _chatWithFitAddon.proposeDimensions();
    if (dims) link.resize(dims.rows, dims.cols);
  });
  _chatWithResizeObs.observe(container);
  term.onData((data) => link.send(data));
}

function toggleChatWithPanel() {
  const body = document.getElementById('chatwith-body');
  const toggleBtn = document.getElementById('chatwith-toggle-btn');
  if (!body) return;
  _chatWithCollapsed = !_chatWithCollapsed;
  body.style.display = _chatWithCollapsed ? 'none' : '';
  if (toggleBtn) toggleBtn.textContent = _chatWithCollapsed ? '▸' : '▾';
  if (!_chatWithCollapsed && _chatWithFitAddon) setTimeout(() => _chatWithFitAddon.fit(), 50);
}

async function killChatWithSession(designId) {
  const sessionName = `chatwith-${designId}`;
  destroyChatWith();
  const panel = document.getElementById('chatwith-panel');
  if (panel) panel.style.display = 'none';
  const btn = document.getElementById('chatwith-btn');
  if (btn) { btn.textContent = 'Chat With'; btn.disabled = false; }
  await fetch(`/api/terminal/${sessionName}/kill`);
}


// ── Terminal ─────────────────────────────────────────────────

let _activeTermInstance = null;  // result of window.mountTerminal(), or null
let activeTerminalId = null;
let _terminalFragmentInit = false;

function destroyTerminal() {
  if (_activeTermInstance) {
    try { _activeTermInstance.dispose(); } catch (e) {}
    _activeTermInstance = null;
  }
}

async function renderTerminalFragment() {
  if (_terminalFragmentInit) {
    // Alpine already initialized — sync state and refresh pills
    if (window._terminalPage) {
      window._terminalPage.activeId = activeTerminalId;
      await window._terminalPage.refresh();
    }
    return;
  }
  let html;
  if (_fragmentCache.has('/pages/terminal')) {
    html = _fragmentCache.get('/pages/terminal');
  } else {
    const res = await fetch('/pages/terminal');
    html = await res.text();
    _fragmentCache.set('/pages/terminal', html);
  }
  const termPage = document.getElementById('terminal-page');
  _replaceFragment(termPage, html);
  _terminalFragmentInit = true;
}

// Map legacy cmd strings to /api/session/create request bodies.
// ws_terminal is attach-only — all creation goes through REST.
function _createBodyForCmd(cmd) {
  if (!cmd) return null;
  if (cmd === 'autonomy-agent-claude') return {};
  if (cmd.startsWith('claude')) return {type: 'host'};
  return null;
}

async function renderTerminal(cmd, attach) {
  // Auto-reconnect to previously active session when navigating back
  if (!cmd && !attach && activeTerminalId) {
    attach = activeTerminalId;
  }

  // When given a cmd, create the session via REST first, then attach.
  if (cmd && !attach) {
    const body = _createBodyForCmd(cmd);
    if (!body) {
      console.warn('[renderTerminal] unsupported cmd:', cmd);
      return;
    }
    try {
      const res = await fetch('/api/session/create', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body),
      });
      if (!res.ok && res.status !== 202) {
        const err = await res.json().catch(() => ({}));
        console.warn('[renderTerminal] create failed:', err);
        return;
      }
      const data = await res.json();
      if (!data.tmux_name) {
        console.warn('[renderTerminal] create returned no tmux_name');
        return;
      }
      attach = data.tmux_name;
      cmd = null;
    } catch (err) {
      console.warn('[renderTerminal] create error:', err);
      return;
    }
  }

  pageTitle.textContent = attach ? `Attached: ${attach}` : 'Terminal';

  // Ensure Alpine chrome is rendered (idempotent after first call)
  await renderTerminalFragment();

  // If we already have an active connection to the requested session, just re-fit
  if (attach && _activeTermInstance && _activeTermInstance.isOpen
      && _activeTermInstance.isOpen()
      && activeTerminalId === attach) {
    _activeTermInstance.fit();
    try { _activeTermInstance.term.focus(); } catch (e) {}
    return;
  }

  // Update active terminal ID
  if (attach) {
    activeTerminalId = attach;
    if (window._terminalPage) window._terminalPage.setActiveId(attach);
  }

  if (!attach) return;

  // Need to create or switch session — destroy previous
  destroyTerminal();

  const termContainer = document.getElementById('terminal-container');

  // The emulator is fetched on first use (aa71cc94); mounting before it
  // loads throws inside mountTerminal and left this page on "connecting..."
  // for every session (Windows test node, 2026-09-27).
  try {
    await window.ensureTerminalLibs();
  } catch (err) {
    console.warn('[renderTerminal] terminal library failed to load:', err);
    if (window._terminalPage) {
      window._terminalPage.setStatus('terminal failed to load', 'text-xs text-red-400');
    }
    return;
  }
  if (activeTerminalId !== attach) return;   // switched away while loading

  _activeTermInstance = window.mountTerminal(termContainer, attach, {
    onStatus: function (state, _msg) {
      if (!window._terminalPage) return;
      if (state === 'connecting') {
        window._terminalPage.setStatus('connecting...', 'text-xs text-yellow-400');
      } else if (state === 'connected') {
        window._terminalPage.setStatus('connected', 'text-xs text-green-400');
      } else if (state === 'disconnected') {
        window._terminalPage.setStatus('disconnected', 'text-xs text-red-400');
      } else if (state === 'error') {
        window._terminalPage.setStatus('error', 'text-xs text-red-400');
      }
    },
    onOpen: function () {
      // Refresh pill bar so the new session appears
      if (window._terminalPage) {
        try { window._terminalPage.refresh(); } catch (e) {}
      }
    },
  });
}

// ── Live Session Panel ───────────────────────────────────────
// Panel shell (show/hide/collapse) is imperative; body is Alpine-managed
// via the unified session viewer (session-viewer.js, overlay mode).

function _showPanel(runDir, isLive) {
  const panel = document.getElementById('live-panel');
  const beadLabel = document.getElementById('live-panel-bead');
  const statusEl = document.getElementById('live-panel-status');
  const pulseEl = document.getElementById('live-pulse');
  const badgeEl = document.getElementById('live-panel-badge');

  // Extract bead ID from run dir name (format: <bead>-YYYYMMDD-HHMMSS)
  const parts = runDir.split('-');
  const beadId = parts.length >= 3 ? parts.slice(0, -2).join('-') : runDir;
  beadLabel.textContent = beadId;

  if (isLive) {
    badgeEl.textContent = 'Live';
    badgeEl.className = 'badge badge-open';
    pulseEl.style.animation = '';
    pulseEl.style.background = '#22c55e';
    statusEl.textContent = 'connecting...';
    statusEl.className = 'text-xs text-gray-500 ml-auto';
  } else {
    badgeEl.textContent = 'Complete';
    badgeEl.className = 'badge badge-closed';
    pulseEl.style.background = '#6b7280';
    pulseEl.style.animation = 'none';
    statusEl.textContent = 'loading...';
    statusEl.className = 'text-xs text-gray-500 ml-auto';
  }

  // Show panel
  panel.style.display = 'flex';
  panel.classList.remove('collapsed');
  document.getElementById('content').style.paddingBottom = '20rem';
  const viewer = panel.querySelector('.session-viewer[data-mode="overlay"]');
  if (viewer) viewer.style.display = '';

  // Delegate to Alpine component
  if (window._livePanelLoad) {
    window._livePanelLoad(runDir, isLive);
  }
}

function showLivePanel(runDir) {
  _showPanel(runDir, true);
}

async function showCompletedPanel(runDir) {
  _showPanel(runDir, false);
}

function hideLivePanel() {
  const panel = document.getElementById('live-panel');
  panel.style.display = 'none';
  panel.classList.add('collapsed');
  document.getElementById('content').style.paddingBottom = '';
  // Also hide the .session-viewer[data-mode="overlay"] mount so external
  // selectors (getComputedStyle(.session-viewer)) treat it as gone.
  const viewer = panel.querySelector('.session-viewer[data-mode="overlay"]');
  if (viewer) viewer.style.display = 'none';
  if (window._livePanelReset) window._livePanelReset();
}

function toggleLivePanel() {
  const panel = document.getElementById('live-panel');
  panel.classList.toggle('collapsed');
}

/**
 * Get a snippet (last assistant text, ~100 chars) for inline display.
 * Returns {text, timestamp, is_live} or null.
 */
async function getLiveSnippet(runDir) {
  try {
    const data = await api(`/api/dispatch/latest/${runDir}`);
    if (data.text || data.file_size_bytes) return data;
    return null;
  } catch {
    return null;
  }
}

// ── Experiment Gallery ────────────────────────────────────────

/**
 * Request a tab display stream once per session.
 * getDisplayMedia requires a user gesture OR page load in some browsers.
 * Falls back gracefully if unavailable or denied.
 */
async function initDisplayCapture(expId) {
  if (_displayStream || _displayCapturePending) return; // already have a live stream or prompt pending
  if (!navigator.mediaDevices?.getDisplayMedia) {
    console.warn('[screenshot] getDisplayMedia not available (non-HTTPS?)');
    _updateScreenshotStatus(expId, 'Auto-capture unavailable — use Capture button');
    return;
  }
  _displayCapturePending = true;
  try {
    _displayStream = await navigator.mediaDevices.getDisplayMedia({
      video: { displaySurface: 'browser' },
      audio: false,
    });
    _captureVideo = document.createElement('video');
    _captureVideo.srcObject = _displayStream;
    _captureVideo.muted = true;
    _captureVideo.play().catch(() => {});
    _displayStream.getVideoTracks()[0]?.addEventListener('ended', () => {
      _displayStream = null;
      _captureVideo = null;
      _updateScreenshotStatus(expId, 'Capture stream ended — click Capture to restart');
      _showCaptureIndicator(false);
      _updateNavIndicators();
    });
    _showCaptureIndicator(true);
    _updateNavIndicators();
    _updateScreenshotStatus(expId, 'Auto-capture active');
    // Stream is now ready — capture after a short delay for rendering
    setTimeout(() => captureTabScreenshot(expId), 1500);
  } catch (e) {
    console.warn('[screenshot] getDisplayMedia denied or failed:', e.message);
    _displayStream = null;
    _captureVideo = null;
    _showCaptureIndicator(false);
    _updateNavIndicators();
    _updateScreenshotStatus(expId, 'Auto-capture denied — use Capture button');
  } finally {
    _displayCapturePending = false;
  }
}

/** Stop display capture: kill the track and clear all global state. */
function stopDisplayCapture() {
  if (_displayStream) {
    _displayStream.getVideoTracks().forEach(t => t.stop());
  }
  _displayStream = null;
  _captureVideo = null;
  _showCaptureIndicator(false);
  _updateNavIndicators();
}

/** Show/hide the REC indicator in the nav toolbar. */
function _showCaptureIndicator(show) {
  const el = document.getElementById('indicator-capture');
  if (!el) return;
  el.style.display = show ? 'flex' : 'none';
}

/** Show nav-indicators toolbar if any child is visible, hide otherwise. */
function _updateNavIndicators() {
  const bar = document.getElementById('nav-indicators');
  if (!bar) return;
  const hasVisible = Array.from(bar.children).some(c => c.style.display !== 'none');
  bar.classList.toggle('active', hasVisible);
}

function _updateScreenshotStatus(expId, msg) {
  Screenshot._updateScreenshotStatus(expId, msg);
}

/**
 * Build screenshot API URL, optionally including tmux_session for two-send injection.
 */
function _screenshotUrl(expId, sessionName) {
  return Screenshot._screenshotUrl(expId, sessionName);
}

/**
 * Handle screenshot response — update status and trigger panel indicator.
 */
function _handleScreenshotResponse(expId, data) {
  Screenshot._handleScreenshotResponse(expId, data);
}

/** Grab a frame from the active display stream and POST to server. */
async function captureTabScreenshot(expId, sessionName) {
  if (!_captureVideo || !_displayStream) return;
  const track = _displayStream.getVideoTracks()[0];
  if (!track || track.readyState !== 'live') return;
  // Wait for video to have dimensions (first frame may not be ready yet)
  for (let i = 0; i < 10 && !_captureVideo.videoWidth; i++) {
    await new Promise(r => setTimeout(r, 300));
  }
  const canvas = document.createElement('canvas');
  canvas.width = _captureVideo.videoWidth;
  canvas.height = _captureVideo.videoHeight;
  if (!canvas.width || !canvas.height) return;
  canvas.getContext('2d').drawImage(_captureVideo, 0, 0);
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
  if (!blob) return;
  try {
    const res = await fetch(_screenshotUrl(expId, sessionName), {
      method: 'POST',
      headers: { 'Content-Type': 'image/png' },
      body: blob,
    });
    if (res.ok) {
      const data = await res.json();
      _handleScreenshotResponse(expId, data);
    }
  } catch (e) {
    console.warn('[screenshot] Upload failed:', e.message);
  }
}

/** Load html2canvas script into a document (parent or iframe). Returns the html2canvas function. */
async function _ensureHtml2Canvas(doc, win) {
  if (win.html2canvas) return win.html2canvas;
  await new Promise((resolve, reject) => {
    const s = doc.createElement('script');
    s.src = '/static/vendor/html2canvas-1.4.1.min.js';
    s.onload = resolve;
    s.onerror = reject;
    (doc.head || doc.documentElement).appendChild(s);
  });
  return win.html2canvas;
}

/**
 * Capture experiment variant by running html2canvas inside the same-origin iframe.
 * Works on mobile (iOS Safari) where getDisplayMedia is unavailable.
 * Returns true on success, false on failure.
 */
async function _captureViaIframeHtml2Canvas(expId, sessionName) {
  const iframe = document.querySelector('iframe.design-variant-iframe[data-variant]') ||
    document.getElementById('design-iframe');
  if (!iframe) return false;
  try {
    const iframeDoc = iframe.contentDocument || iframe.contentWindow?.document;
    const iframeWin = iframe.contentWindow;
    if (!iframeDoc || !iframeWin) return false;
    const h2c = await _ensureHtml2Canvas(iframeDoc, iframeWin);
    if (!h2c) return false;
    const canvas = await h2c(iframeDoc.body, {
      useCORS: true, allowTaint: true, logging: false,
    });
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) return false;
    const res = await fetch(_screenshotUrl(expId, sessionName), {
      method: 'POST',
      headers: { 'Content-Type': 'image/png' },
      body: blob,
    });
    if (res.ok) {
      const data = await res.json();
      _handleScreenshotResponse(expId, data);
    }
    return true;
  } catch (e) {
    console.warn('[screenshot] iframe html2canvas failed:', e.message);
    return false;
  }
}

/** Fallback: capture visible page using html2canvas (same-origin, no getDisplayMedia needed). */
async function _captureWithHtml2Canvas(expId, sessionName) {
  // Try iframe-based capture first (works on mobile where parent can't see into iframes)
  if (await _captureViaIframeHtml2Canvas(expId, sessionName)) return;
  // Fall back to parent-page capture
  try {
    const h2c = await _ensureHtml2Canvas(document, window);
    const canvas = await h2c(document.getElementById('content'), {
      useCORS: true, allowTaint: true, logging: false,
    });
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) return;
    const res = await fetch(_screenshotUrl(expId, sessionName), {
      method: 'POST',
      headers: { 'Content-Type': 'image/png' },
      body: blob,
    });
    if (res.ok) {
      const data = await res.json();
      _handleScreenshotResponse(expId, data);
    }
  } catch (e) {
    console.warn('[screenshot] html2canvas fallback failed:', e.message);
    _updateScreenshotStatus(expId, 'Capture failed — check console');
  }
}

/**
 * Manual capture button handler.
 * Uses active stream if available; otherwise tries to acquire one (user gesture
 * helps on some browsers). Falls back to html2canvas if stream cannot be obtained.
 */
async function manualCaptureScreenshot(expId, sessionName) {
  _updateScreenshotStatus(expId, 'Capturing...');
  if (_displayStream) {
    await captureTabScreenshot(expId, sessionName);
    return;
  }
  // Try to acquire stream via user gesture
  try {
    await initDisplayCapture(expId);
    if (_displayStream) {
      await new Promise(r => setTimeout(r, 300)); // let video initialize
      await captureTabScreenshot(expId, sessionName);
      return;
    }
  } catch (e) { /* fall through */ }
  // Fall back to html2canvas
  await _captureWithHtml2Canvas(expId, sessionName);
}
function _esc(s) {
  if (!s) return '';
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// ── Plugin substrate ─────────────────────────────────────────
// `Autonomy.plugins` mirrors /api/plugins. The router asks
// `Autonomy.matchPlugin(path)` first; legacy if/else ladder runs only
// when no plugin claims the path. See bead auto-a79f6.

window.Autonomy = window.Autonomy || {};
window.Autonomy.plugins = [];

function _pluginScriptSrc(plugin) {
  const rev = plugin && plugin.asset_rev ? `?v=${encodeURIComponent(plugin.asset_rev)}` : '';
  return `/static/plugins/${plugin.id}/page.js${rev}`;
}

function _pluginStyleHref(plugin) {
  const rev = plugin && plugin.asset_rev ? `?v=${encodeURIComponent(plugin.asset_rev)}` : '';
  return `/static/plugins/${plugin.id}/page.css${rev}`;
}

function _dropPluginFragmentCache(pluginId) {
  const prefix = `/pages/${pluginId}`;
  for (const key of _fragmentCache.keys()) {
    if (key === prefix || key.startsWith(prefix + '?')) {
      _fragmentCache.delete(key);
    }
  }
}

function _stampPluginAssetUrls(html, plugin) {
  if (!plugin || !plugin.asset_rev) return html;
  const base = `/static/plugins/${plugin.id}/`;
  const rev = `?v=${encodeURIComponent(plugin.asset_rev)}`;
  return html.replace(
    new RegExp(`${base.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\$&')}([^"'?#]+)(?!\\?v=)`, 'g'),
    `${base}$1${rev}`,
  );
}

window.Autonomy.refreshPlugins = async function () {
  try {
    const res = await fetch('/api/plugins');
    if (!res.ok) {
      window.Autonomy.plugins = [];
      return [];
    }
    const data = await res.json();
    window.Autonomy.plugins = Array.isArray(data.plugins) ? data.plugins : [];
    window.Autonomy.voiceSurfaces = Array.isArray(data.voice_surfaces) ? data.voice_surfaces : [];
    // Lazily inject any newly-enabled plugin's page.js so dynamically
    // toggled plugins (operator flips dashboard.plugin#1 mid-session)
    // get their Alpine factory loaded without a full page reload.
    // Awaiting the script's onload before returning prevents the
    // router from setting innerHTML + calling Alpine.initTree on a
    // fragment whose alpine_root isn't defined yet.
    const pending = [];
    for (const p of window.Autonomy.plugins) {
      const existing = document.querySelector(`script[data-plugin-id="${p.id}"]`);
      if (!(existing && existing.dataset.assetRev === (p.asset_rev || ''))) {
        if (existing) {
          existing.remove();
          _dropPluginFragmentCache(p.id);
        }
        const script = document.createElement('script');
        script.src = _pluginScriptSrc(p);
        script.dataset.pluginId = p.id;
        script.dataset.assetRev = p.asset_rev || '';
        pending.push(new Promise(resolve => {
          script.onload = resolve;
          script.onerror = resolve;
        }));
        document.body.appendChild(script);
      }

      // Plugins declare an optional page.css (manifest `assets.style`) —
      // served as a static file, but nothing linked it into the page
      // until now. Mirrors the script injection above: one <link> per
      // plugin, keyed by data-plugin-id, refreshed when asset_rev changes.
      const existingLink = document.querySelector(`link[data-plugin-id="${p.id}"]`);
      if (!p.has_style) {
        if (existingLink) existingLink.remove();
      } else if (!existingLink || existingLink.dataset.assetRev !== (p.asset_rev || '')) {
        if (existingLink) existingLink.remove();
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = _pluginStyleHref(p);
        link.dataset.pluginId = p.id;
        link.dataset.assetRev = p.asset_rev || '';
        document.head.appendChild(link);
      }
    }
    if (pending.length) {
      await Promise.all(pending);
    }
    window.dispatchEvent(new CustomEvent('autonomy:plugins-changed', {
      detail: { plugins: window.Autonomy.plugins },
    }));
    return window.Autonomy.plugins;
  } catch (e) {
    window.Autonomy.plugins = [];
    return [];
  }
};

window.Autonomy.matchPlugin = function (path) {
  const list = window.Autonomy.plugins || [];
  for (const p of list) {
    const paths = Array.isArray(p.paths) && p.paths.length ? p.paths : [p.path];
    if (paths.some(pluginPath => path === pluginPath || path.startsWith(pluginPath + '/'))) {
      return p;
    }
  }
  return null;
};

function _renderSidebarPlugins() {
  const slot = document.getElementById('sidebar-plugins');
  if (!slot) return;
  slot.innerHTML = '';
  for (const p of window.Autonomy.plugins || []) {
    if (p.sidebar === false) continue;
    const a = document.createElement('a');
    a.href = p.path;
    a.className = 'nav-link';
    a.dataset.page = p.id;
    const paths = Array.isArray(p.paths) && p.paths.length ? p.paths : [p.path];
    a.dataset.activeMatch = paths.map(path => String(path || '').replace(/^\//, '')).join(',');
    a.setAttribute('onclick', 'closeSidebar()');
    a.textContent = p.label + ' ';
    const badge = document.createElement('span');
    badge.id = `badge-plugin-${p.id}`;
    badge.dataset.testid = `badge-plugin-${p.id}`;
    badge.className = `nav-badge nav-badge-${p.badge_color || 'gray'}`;
    a.appendChild(badge);
    slot.appendChild(a);
  }
  if (window._sseCache && window._sseCache.nav) {
    _applyNavBadges(window._sseCache.nav);
  }
  if (window._sseCache && window._sseCache.plugin_badges) {
    _applyPluginBadges(window._sseCache.plugin_badges);
  }
}

async function renderPluginFragment(plugin) {
  pageTitle.textContent = plugin.label;
  // Stamp the plugin's effective org so subsequent api() / Autonomy.fetch
  // calls from inside the page carry X-Graph-Org. The fragment fetch
  // itself goes through the wrapper too so the page shell is scoped.
  window.Autonomy._activePluginOrg = plugin.org || null;
  // Stamp the plugin id so Schema.alpine() (and other plugin-aware
  // helpers) can self-identify without the shell threading it through.
  window.Autonomy._activePluginId = plugin.id || null;
  const fragmentUrl = plugin.asset_rev
    ? `/pages/${plugin.id}?v=${encodeURIComponent(plugin.asset_rev)}`
    : `/pages/${plugin.id}`;
  let html;
  if (_fragmentCache.has(fragmentUrl)) {
    html = _fragmentCache.get(fragmentUrl);
  } else {
    const res = await fetch(fragmentUrl, _withOrgHeader());
    if (!res.ok) {
      _replaceFragment(content, '<div class="text-gray-400">Page not found</div>');
      return;
    }
    html = await res.text();
    html = _stampPluginAssetUrls(html, plugin);
    _fragmentCache.set(fragmentUrl, html);
  }
  _replaceFragment(content, html);
}

// ── Router ───────────────────────────────────────────────────

// Operator-activity heartbeat. Navigation is a REAL operator action — unlike a
// visible tab or a timer, which an abandoned-but-open tab would fake — so it's
// the only honest signal that the operator is actually here. It keeps the 15-min
// idle gate (OperatorActivity, which feeds e.g. the harness-usage strip) from
// marking an active operator idle. Debounced to one POST per window: a single
// write already keeps you non-idle for the full 15 minutes, so writing on every
// navigation would be pointless.
var _ACTIVITY_DEBOUNCE_MS = 60000;
var _lastActivityPing = 0;
function _recordOperatorActivity() {
  var now = Date.now();
  if (now - _lastActivityPing < _ACTIVITY_DEBOUNCE_MS) return;
  _lastActivityPing = now;
  try {
    var f = (window.Autonomy && window.Autonomy.fetch) || window.fetch;
    f('/api/operator/active', { method: 'POST', keepalive: true }).catch(function () {});
  } catch (_e) {}
}

// ── Restoring the last page ──────────────────────────────────
// This device's most recently viewed session (its canonical
// /session/<project>/<name> path) or the front page, whichever came last.
const _LAST_SESSION_KEY = 'lastSessionPath';
const _LAST_SESSION_TS_KEY = 'lastSessionTs';
const _FRONT_PLACE_KEY = 'frontPagePlace';    // where the person is on the front page

function _recordLastSessionView(path) {
  try {
    localStorage.setItem(_LAST_SESSION_KEY, path);
    localStorage.setItem(_LAST_SESSION_TS_KEY, String(Date.now()));
  } catch (_e) { /* private mode / quota — non-fatal */ }
}

function _storedFrontPlace() {
  try { return JSON.parse(localStorage.getItem(_FRONT_PLACE_KEY)) || null; } catch (_e) { return null; }
}

// The installed app may be started again on the front page itself, with no history.
function _frontPlaceOfARestart() {
  if (window.navigator.standalone === true && window.location.pathname === '/summary'
      && !(history.state && history.state.front) && _storedFrontPlace()) {
    history.replaceState({ ...history.state, front: _storedFrontPlace() }, '');
  }
}

// The app opens at home. The server leads '/' (the start of the installed app, the
// Home icon in a new tab, after signing in) to '/summary?home=1': home at the card
// they were on, or back into the most recently viewed session IF that came last and
// is still live, like a native app reopening on its last screen. A link or a
// notification opens its own page and never comes by here; neither does home opened
// by its own address, nor a page reached inside the app and reloaded.
//
// Called once, before the first page is drawn: home remembers itself as the last
// page as soon as it is there. The question whether the session is live doesn't
// hold up the drawing; if it isn't, or there is no answer, they are at home.
async function _landAtHome() {
  if (window.location.pathname !== '/summary' || new URLSearchParams(window.location.search).get('home') !== '1') return;
  const start = !history.state;
  try {
    history.replaceState(start ? { from: '', front: _storedFrontPlace() } : history.state, '', '/summary' + window.location.hash);
  } catch (_e) { /* the address keeps ?home=1 */ }
  if (!start) return;
  // A pending device enrollment OWNS this landing: the unlock flow routed here
  // deliberately so the profile drawer can greet with the enrollment dialog,
  // which immersive session views do not render. Jumping into the last session
  // would bury the greeting — the exact ruled flow: a locked system unlocked by
  // an under-enrolled passkey goes to credentials, not the session.
  try {
    if (sessionStorage.getItem('autonomy.factor.pending-slot')
        || sessionStorage.getItem('autonomy.factor.slot-enrolled')
        || sessionStorage.getItem('autonomy.factor.open-credentials')) {
      return;
    }
  } catch (_e) { /* storage unavailable — restore normally */ }
  let stored;
  try { stored = localStorage.getItem(_LAST_SESSION_KEY); } catch (_e) { return; }
  if (!stored || !_isSessionPath(stored)) return;
  // The answer may take a while. Whoever touches the page or writes on it before that has
  // begun something here, and stays; and nobody is taken away after more than a moment.
  // The page in the frame says so itself, from its first script on (summary_page).
  window.HOME_TOUCHED = false;
  ['pointerdown', 'touchstart', 'keydown'].forEach((what) => window.addEventListener(what, () => { window.HOME_TOUCHED = true; }, { capture: true, once: true, passive: true }));
  // Home is drawn meanwhile, before the scripts after this one are there; an address needs one of them.
  await (document.readyState === 'loading' ? new Promise((ready) => document.addEventListener('DOMContentLoaded', ready, { once: true })) : null);
  // Liveness gate, by the address in the path: decoded, since a path stored
  // earlier may have name%40machine.
  const tmux = window.SessionAddress.inPath(stored);
  const asked = Date.now();
  try {
    const res = await fetch('/api/session/' + encodeURIComponent(tmux));
    if (!res.ok) return;                       // 404 = pruned/unknown session
    const data = await res.json();
    if (!data.is_live) return;                 // dead session — stay home
  } catch (_e) { return; }
  // Bail if the operator navigated away while the check was in flight.
  if (window.HOME_TOUCHED || Date.now() - asked > 1500 || window.location.pathname !== '/summary') return;
  navigateTo(stored, { sessionKnown: true, unasked: true });  // pushState — back returns home
}

// Open the real nav drawer over a covering fragment (the mission screen
// iframe). Only the phone drawer can rise above the frame -- the desktop
// sidebar is static-positioned and z-index cannot lift it -- so the caller
// gets an honest false there and picks its own fallback.
window.Autonomy = window.Autonomy || {};
window.Autonomy.openNav = function () {
  const sb = document.getElementById('sidebar');
  if (!sb || window.innerWidth >= 768) return false;
  document.body.classList.add('nav-above-mission');
  return window.AutonomyShellChrome.setNavOpen(true);
};

// Where the person is on the front page (organization, section, card, opened
// view, scroll), kept in this history entry: coming back to it starts there.
// This tab only; a fresh visit has none and starts as usual.
function _frontPagePlace() {
  const frame = document.getElementById('summary-frame');
  try {
    const place = frame && frame.contentWindow.SUMMARY_VIEW && frame.contentWindow.SUMMARY_VIEW.place();
    return place ? { front: place } : {};
  } catch (_e) { return {}; }
}

// ``from`` in a page's history entry is the page it was opened from
// (goBack). *opts.sessionKnown*: the caller took the address from the
// Sessions list, so nothing has to be asked; nor for a running session this
// page lists, whatever link names it. *opts.unasked*: the app opened it
// by itself, so nothing came before it. *opts.front*: the place to
// start from on the front page.
// A session goes by several addresses, a design or a deck also by one that names its machine or a slide.
function _samePage(a, b) {
  const address = window.SessionAddress;
  const work = (p) => (/^\/(?:design|present|presentations)\/([^/?#]+)/.exec(p) || [])[0];
  return !!a && (a === b || (!!work(a) && work(a) === work(b))
    || !!(address && address.inPath(a) && address.same(address.inPath(a), address.inPath(b))));
}

function navigateTo(path, opts) {
  // Home, at the place they left there, not its top.
  if (path === '/') { path = '/summary'; opts = { ...opts, front: _storedFrontPlace() }; }
  if (path === window.location.pathname + window.location.search) return;
  _recordOperatorActivity();
  const fromPath = window.location.pathname;
  const from = opts && opts.unasked ? '' : fromPath + window.location.search;
  // Going to the page one step up is going back, never one more level.
  if (from && history.state && _samePage(history.state.from, path)) { _historyBack(1); return; }
  _stopGoing();                      // they chose something else while it was still on its way back
  // Where this page is left, its frame as it is now; under the profile sheet, the page itself.
  const left = history.state && history.state.profileSheet && history.state.pos !== undefined ? history.state.pos : _place();
  // From the first page of its kind the way starts anew.
  const trail = opts && opts.unasked ? [] : [...(_belowOf(fromPath) ? _trail() : []), { ..._thisStep(), pos: left, path: fromPath + window.location.search, ..._frontPagePlace() }].slice(-8);
  history.replaceState({ ...history.state, pos: left, scrollY: window.scrollY, ..._frontPagePlace() }, '');
  const sessionKnown = !!(opts && opts.sessionKnown)
    || (_isSessionPath(path.split(/[?#]/)[0]) && !/[?&]machine=/.test(path)
      && window.SessionAddress.listed(window.SessionAddress.inPath(path)));
  const pos = _place() + 1;
  // A link in the profile sheet leaves the sheet as well.
  if (window.AutonomyProfileSheet && window.AutonomyProfileSheet.leave) window.AutonomyProfileSheet.leave();
  history.pushState({ from, trail, step: _step(history.state) + 1, pos, sessionKnown, ...(opts && opts.front ? { front: opts.front } : {}) }, '', path);
  _hereNow(true);
  // Record the most-recently-viewed session here (not only in route()): the
  // mobile overlay branch below returns BEFORE route() runs, so recording in
  // route() alone misses every session opened from the list on mobile — which
  // is the common case on the iOS PWA. window.location.pathname is the clean
  // canonical path (query stripped) now that pushState has applied it.
  if (_sessionKnown() && _isSessionPath(window.location.pathname)) {
    _recordLastSessionView(window.location.pathname);
  }
  if (fromPath === '/sessions' && _sessionKnown() && _sessionOverlayCanHandle(path)) {
    _visit += 1;                     // drawn over the list, without route()
    _openSessionOverlay(fromPath);
    return;
  }
  route();
}

// What a page was opened from, as a back button names it: the first match.
const _BACK_NAMES = [
  [/^\/summary$/, 'Home'], [/^\/sessions$/, 'Sessions'], [/^\/sessions\/board$/, 'Board'],
  [/^\/session\//, 'the session before'], [/^\/bead\//, 'the task'], [/^\/(graph|source)\//, 'the note'],
  [/^\/design\//, 'the design'], [/^\/design$/, 'Design Studio'],
  [/^\/(present|presentations)\//, 'the deck'], [/^\/presentations$/, 'Slides'],
  [/^\/missions?(\/|$)/, 'Mission Control'], [/^\/search$/, 'Search'], [/^\/worktrees$/, 'Worktrees'],
  [/^\/(activity|timeline)$/, 'Activity'], [/^\/dispatch(\/|$)/, 'Dispatch'], [/^\/(beads)?$/, 'Beads'],
];

// ── The way back (lib/way-back.js) ───────────────────────────
// Every page below the first of its kind: what it is, and where back leads when
// nothing came before it (a link, a notification, a reopened app).
const _BELOW = [
  [/^\/session\//, 'Session', '/sessions'], [/^\/bead\//, 'Task', '/beads'], [/^\/(graph|source)\//, 'Note', '/search'],
  [/^\/design\//, 'Design', '/design'], [/^\/(present|presentations)\//, 'Deck', '/presentations'],
  [/^\/stream\//, 'Stream', '/streams'], [/^\/dispatch\/trace\//, 'Run', '/dispatch'],
];
let _pageName = { visit: -1, name: '', home: null };

// A page says what it is called, once it knows; the page after it shows that. *home*,
// { kind, name, path }: where back leads when nothing came before, if the page knows better.
// *visit*: visit(), taken when the page was made. What it needs to know its name may
// arrive after they have gone, and must not name the page they are on then. (Its
// address wouldn't say: a design and a deck change theirs while they are open.)
window.Autonomy.visit = function () { return _visit; };
window.Autonomy.nameThisPage = function (name, home, visit) {
  if (visit !== undefined && visit !== _visit) return;
  _pageName = { visit: _visit, name: name || '', home: home || null };
  _drawWayBack();
};

function _belowOf(path) { return _BELOW.find(([match]) => match.test(path)); }

function _kindOf(path) {
  const below = _belowOf(path);
  const first = below || _BACK_NAMES.find(([match]) => match.test(path));
  return first ? first[1] : 'the page before';
}

// This page as a step: on the front page the section they are in, on Search what they looked for.
function _thisStep() {
  const path = window.location.pathname;
  let name = _pageName.visit === _visit ? _pageName.name : '';
  try {
    if (path === '/summary') name = document.getElementById('summary-frame').contentWindow.SUMMARY_VIEW.where();
    else if (path === '/search') name = new URLSearchParams(window.location.search).get('q') || '';
  } catch (_e) { /* not there yet: its kind says enough */ }
  return { kind: _kindOf(path), name: String(name || '').trim().slice(0, 120) };
}

// The pages left on the way here, first to last. Each is exactly one step in the history.
function _trail() { return (history.state && Array.isArray(history.state.trail) && history.state.trail) || []; }

function _wayHome() {
  const path = window.location.pathname;
  if (_pageName.visit === _visit && _pageName.home) return _pageName.home;
  const below = _belowOf(path);
  return { kind: _kindOf(below[2]), name: '', path: below[2] };
}

function _waySteps() {
  const below = _belowOf(window.location.pathname);
  if (!below) return [];                     // the first page of its kind keeps the menu
  const trail = _trail();
  return [...(trail.length ? trail : [_wayHome()]), _thisStep()];
}

function _wayBack(n) {
  if (_trail().length) { _historyBack(n); return; }
  if (_isSessionPath(window.location.pathname)) { _closeSessionOverlayToList(); return; }
  history.replaceState({}, '', _wayHome().path);
  route();
}

const _wayWide = window.matchMedia ? window.matchMedia('(min-width: 768px)') : { matches: true };

// Every page is drawn after this, and some name themselves on the way to their
// content: a fault in the bar leaves out the bar, never the page.
function _drawWayBack() {
  try {
    if (!window.WayBack) return;
    const steps = _waySteps();
    document.body.classList.toggle('has-way-back', steps.length > 1);
    document.querySelectorAll('[data-way-back]').forEach((host) => {
      // A phone's session page has only the one step, also when it lies on its side.
      window.WayBack.draw(host, steps, { wide: _wayWide.matches && host.dataset.wayBack !== 'page', back: _wayBack,
        home: host.dataset.wayBack === 'page' ? document.getElementById('home-button') : null });
    });
  } catch (e) {
    document.body.classList.remove('has-way-back');      // it hides the menu, and without the bar that is the only way
    console.error('the way back could not be drawn', e);
  }
}
window.addEventListener('app:navigated', _drawWayBack);
if (_wayWide.addEventListener) _wayWide.addEventListener('change', _drawWayBack);

window.Autonomy.goBack = function () { _wayBack(1); };
window.Autonomy.backName = function () { const steps = _waySteps(); return steps.length > 1 ? steps[steps.length - 2].kind : ''; };

// The front page's status, in the app header between the menu and the profile
// button: what's most worth knowing, most urgent first. With more than one
// thing to say it turns through them; a lost connection is said alone. Tapping
// goes to what is showing. Each is one corner of the shape beside the words
// (StatusShape, which has at most five): its color is what it is, and it has a
// ring only while something is really running.
const FRONT_PAGE_COLORS = {
  needs: 'oklch(var(--fp-dot, .8) .13 245)', work: 'oklch(var(--fp-dot, .8) .13 245)', good: 'oklch(calc(var(--fp-dot, .8) - .03) .15 152)',
  bad: 'oklch(calc(var(--fp-dot, .8) - .05) .15 32)', dim: 'color-mix(in oklab, var(--fp-ink) 38%, var(--fp-bg))',
};

function _dashboardStore() {
  try { return window.Alpine.store('app'); } catch (_e) { return null; }   // not started yet
}

function _frontPageStatus(frame) {
  const w = frame && frame.contentWindow;
  // The stream's own word first: the icon beside this says the same, at the same moment.
  if (_dashboardStore()?.connectionLost || navigator.onLine === false || (w && w.SUMMARY_OK_AT && Date.now() - w.SUMMARY_OK_AT > 75000)) {
    return [{ id: 'off', text: 'Not connected', tone: 'off', color: FRONT_PAGE_COLORS.bad }];
  }
  // Something they did or the page asked has had no answer for seconds: a count may be old by now.
  if (w && w.SUMMARY_WAITING && w.SUMMARY_WAITING()) {
    return [{ id: 'wait', text: w.SUMMARY_SIGNED_OUT ? 'Signed out' : 'Waiting for the server', tone: 'clear', hollow: true, color: FRONT_PAGE_COLORS.dim }];
  }
  const root = document.querySelector('[data-testid="central-attention-root"]');
  const many = (n, one, more) => n + ' ' + (n > 1 ? more : one);
  const out = [];
  let approvals = 0;
  try { approvals = Number(window.Alpine.$data(root).badgeCount || 0); } catch (_e) { /* not mounted yet */ }
  if (approvals) out.push({ id: 'approvals', text: many(approvals, 'approval waiting', 'approvals waiting'), tone: 'needs', go: 'approvals', color: FRONT_PAGE_COLORS.needs });
  if (!w || !w.SUMMARY_COUNTS) return out.length ? out : [{ id: 'clear', text: '', tone: 'clear', color: FRONT_PAGE_COLORS.dim }];
  const c = w.SUMMARY_COUNTS();
  if (c.asks) out.push({ id: 'asks', text: many(c.asks, 'question for you', 'questions for you'), tone: 'needs', go: 'ask', color: FRONT_PAGE_COLORS.needs });
  if (c.trouble) out.push({ id: 'trouble', text: c.trouble + (c.trouble > 1 ? ' need a look' : ' needs a look'), tone: 'off', go: 'trouble', color: FRONT_PAGE_COLORS.bad });
  if (c.fresh) out.push({ id: 'fresh', text: many(c.fresh, 'new update', 'new updates'), tone: 'fresh', go: 'new', color: FRONT_PAGE_COLORS.good });
  if (c.working) {
    const v = c.live;
    const text = !v ? c.working + ' under way'
      : v.count > 1 ? v.count + ' running now'
        : v.words + (v.total ? ' \u00b7 ' + v.done + ' of ' + v.total : '');
    out.push({ id: 'working', text, tone: 'busy', go: 'working', hollow: !v,
      color: v ? v.color.replace('--dot', '--fp-dot') : FRONT_PAGE_COLORS.work,
      ring: v ? { color: v.color.replace('--dot', '--fp-dot'), part: v.part } : null });
  }
  // Not all is clear while the set-up was left half-way; the page behind this has the way on.
  if (c.setup && !out.length) out.push({ id: 'setup', text: 'Set-up not finished', tone: 'clear', go: 'setup', hollow: true, color: FRONT_PAGE_COLORS.dim });
  return out.length ? out : [{ id: 'clear', text: 'All clear', tone: 'clear', color: FRONT_PAGE_COLORS.good }];
}

// With the front page's own row of buttons (flag front_page.words_above) the
// capsule doesn't stand over the page. This is looks alone: nothing is claimed,
// stopped or cleared, and a microphone that is on, or words not sent yet, are
// never hidden. Returns what undoes it.
function _quietCapsuleOnFrontPage() {
  let effect = null;
  const watch = () => {
    effect = Alpine.effect(() => {
      const voice = Alpine.store('voice');
      const flags = Alpine.store('flags');
      const atRest = !!voice && !!flags && flags.get('front_page.words_above') === true
        && voice.micMode !== 'listening' && voice.micMode !== 'vad_paused'
        && !String(voice.bufferText || '').trim() && !(voice.attachments || []).length && !voice.sheetOpen;
      document.body.classList.toggle('front-capsule-away', atRest);
    });
  };
  // Opened directly at /summary, this runs before Alpine is loaded (base.html defers it).
  if (window.Alpine) watch();
  else document.addEventListener('alpine:initialized', watch, { once: true });
  return () => {
    document.removeEventListener('alpine:initialized', watch);
    if (effect) Alpine.release(effect);
    document.body.classList.remove('front-capsule-away');
  };
}

function renderSummaryFragment() {
  // The front page is one standalone document (the summary plugin serves it at
  // /summary), hosted in a same-origin iframe for the reasons given for
  // mission screens below: opening it is a history push, leaving is a pop, and
  // the app stays loaded. It sits under the app header, so the menu and the
  // profile button are the app's own; body.front-page dresses the header.
  pageTitle.textContent = 'Home';
  // Its text boxes may use the capsule (voice_surfaces in /api/plugins).
  window.Autonomy._activePluginId = 'summary';
  _recordLastSessionView('/summary');
  window.FRONT_PAGE_PLACE = (history.state && history.state.front) || null;
  // Its own address in the frame: the plain one is this whole app. What a link asks for goes along.
  const inner = new URLSearchParams(window.location.search);
  inner.delete('home');
  inner.set('frame', '1');
  _replaceFragment(content,
    '<div id="summary-frame-host" style="position:fixed;right:0;bottom:0;z-index:10;background:#0f1012">'
    + '<iframe id="summary-frame" title="Home" src="/summary?' + inner.toString().replace(/&/g, '&amp;') + window.location.hash.replace(/["<>&]/g, encodeURIComponent) + '"'
    + ' style="display:block;width:100%;height:100%;border:0"></iframe></div>');
  const host = document.getElementById('summary-frame-host');
  const frame = document.getElementById('summary-frame');
  const header = document.querySelector('header[data-app-chrome]');
  const status = document.getElementById('front-page-status');
  // With the keyboard up, the page fills exactly what is left above it: iOS
  // shrinks only the visual viewport, and pans it, so follow that.
  const vv = window.visualViewport;
  const place = () => {
    const r = header.getBoundingClientRect();
    const keyboard = !!vv && vv.height < window.screen.height * 0.75 && window.innerWidth < 768;
    const above = keyboard ? vv.offsetTop : 0;
    host.style.top = Math.max(r.bottom, above) + 'px';
    host.style.left = r.left + 'px';
    host.style.bottom = keyboard
      ? Math.max(0, document.documentElement.clientHeight - above - vv.height) + 'px' : '0';
    const doc = frame.contentDocument;
    if (doc && doc.documentElement) doc.documentElement.classList.toggle('kb', keyboard);
  };
  const follow = () => { place(); requestAnimationFrame(place); };
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  const shape = window.StatusShape.mount(status.firstElementChild);
  const notices = window.FrontNotices.mount({
    button: document.getElementById('front-page-notices'),
    panel: document.getElementById('front-page-notices-panel'),
    actions: {
      retry: () => window.reconnectEvents(),
      unlock: () => window.location.assign(window.AutonomyVaultLock ? window.AutonomyVaultLock.unlockUrl() : '/unlock'),
      agents: () => navigateTo('/dispatch'),
      reload: () => window.location.reload(),
      dismissReload: () => { _dashboardStore().dismissReload(); paint(); },
    },
  });
  // A session goes by its name; one this tab doesn't know stays unnamed.
  const titleOf = (name) => { try { return window.Alpine.store('sessions')[name].label || ''; } catch (_e) { return ''; } };
  // A tap on the page itself lands in its frame, not here.
  frame.addEventListener('load', () => {
    if (frame.contentDocument) frame.contentDocument.addEventListener('pointerdown', () => notices.close(), true);
  });
  let showing = '';
  let turnedAt = Date.now();
  const paint = () => {
    notices.set(window.FrontNotices.from(_dashboardStore(), titleOf, (window._sseCache || {}).dispatcher_state));
    const items = _frontPageStatus(frame);
    // Hold on to the thing being read, not to its number: others come and go.
    let i = items.findIndex((x) => x.id === showing);
    if (i < 0) { i = 0; turnedAt = Date.now(); }
    else if (items.length > 1 && Date.now() - turnedAt > 4200) { i = (i + 1) % items.length; turnedAt = Date.now(); }
    const s = items[i];
    const moved = s.id !== showing;
    showing = s.id;
    shape.set(items, i);
    const label = status.lastElementChild;
    status.setAttribute('aria-label', items.map((x) => x.text).join(', '));
    if (label.textContent === s.text && status.dataset.tone === s.tone) return;
    const show = () => {
      status.dataset.tone = s.tone;
      status.dataset.go = s.go || '';
      label.textContent = s.text;
    };
    // A count that ticks up in place just changes; only a turn slides.
    if (!label.textContent || !moved || calm.matches || !label.animate) { show(); return; }
    label.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateY(-9px)', opacity: 0 }],
      { duration: 150, easing: 'ease-in' }).onfinish = () => {
      // The words are centered, so a new length moves the shape: slide it there.
      const icon = status.firstElementChild;
      const was = icon.getBoundingClientRect().left;
      show();
      const by = was - icon.getBoundingClientRect().left;
      if (by) {
        icon.animate([{ transform: 'translateX(' + by + 'px)' }, { transform: 'none' }],
          { duration: 380, easing: 'cubic-bezier(.22,.9,.28,1)' });
      }
      label.animate([{ transform: 'translateY(9px)', opacity: 0 }, { transform: 'none', opacity: 1 }],
        { duration: 240, easing: 'cubic-bezier(.22,.9,.28,1)' });
    };
  };
  status.onclick = () => {
    turnedAt = Date.now();
    if (status.dataset.go === 'approvals') {
      document.querySelector('[data-testid="central-attention-button"]').click();
    } else if (status.dataset.go && frame.contentWindow.SUMMARY_NEXT) {
      frame.contentWindow.SUMMARY_NEXT(status.dataset.go);
    }
  };
  // The page says what it looks like now, and the header around it matches.
  window.FRONT_PAGE_LOOK = ({ bg, ink, day }) => {
    // Kept on the device, so the next start has the right colors before the page is there (base.html).
    try { localStorage.setItem('frontPageLook', JSON.stringify({ bg, ink })); } catch (_e) { /* private mode / quota */ }
    document.body.style.setProperty('--fp-bg', bg);
    document.body.style.setProperty('--fp-ink', ink);
    document.body.style.setProperty('--fp-dot', day ? '.6' : '.8');
    document.body.style.setProperty('--fp-shade', day ? '.22' : '.7');
    host.style.background = bg;
  };
  document.body.classList.add('front-page');
  document.body.classList.remove('opening');
  window.closeSidebar();
  window.dispatchEvent(new Event('resize'));   // navigation and profile button move to the header
  place();
  paint();
  const sized = new ResizeObserver(place);
  sized.observe(header);
  window.addEventListener('resize', place);
  if (vv) {
    vv.addEventListener('resize', follow);
    vv.addEventListener('scroll', place);
  }
  const timer = setInterval(paint, 700);
  // Leaving by the browser's own back or forward gives no moment to note the
  // place, so it is noted as it changes (iOS allows 100 writes in 30 seconds).
  // The installed app loses its history when it is restarted, so the place is
  // also kept on the device (_landAtHome).
  let noted = null;      // so the first look always stores it: they may have stepped back to an older place
  const keeper = setInterval(() => {
    const { front } = _frontPagePlace();
    const now = JSON.stringify(front || null);
    if (!front || now === noted || !document.body.contains(frame)) return;
    noted = now;
    history.replaceState({ ...(history.state || {}), front }, '');
    try { localStorage.setItem(_FRONT_PLACE_KEY, now); } catch (_e) { /* private mode / quota */ }
  }, 1000);
  window.addEventListener('app:navigating', () => {
    clearInterval(timer);
    clearInterval(keeper);
    notices.stop();
    shape.stop();
    sized.disconnect();
    window.removeEventListener('resize', place);
    if (vv) {
      vv.removeEventListener('resize', follow);
      vv.removeEventListener('scroll', place);
    }
    window.closeSidebar();
    delete window.FRONT_PAGE_LOOK;
    ['--fp-bg', '--fp-ink', '--fp-dot', '--fp-shade'].forEach((k) => document.body.style.removeProperty(k));
    document.body.classList.remove('front-page');
    window.dispatchEvent(new Event('resize'));
  }, { once: true });
  // Last, so that nothing the page needs for its place depends on it.
  window.addEventListener('app:navigating', _quietCapsuleOnFrontPage(), { once: true });
}

function renderMissionScreenFragment() {
  // Mission screens are deliberately standalone documents — one
  // self-contained artifact serves the dashboard AND the credential-less
  // guest relay frame, so they can never become SPA fragments without
  // forking those two renders. Hosting the same document in a same-origin
  // iframe keeps that contract AND keeps the SPA loaded: entering a
  // mission is a history push, leaving is a pop, and the app never
  // tears down (the teardown was the measured white screen + hung
  // back-swipe on the phone; SSE holds the SPA out of bfcache, so a hard
  // exit always meant a cold reboot on return).
  const src = window.location.pathname + window.location.search
    + window.location.hash;
  _replaceFragment(content,
    '<iframe id="mission-screen-frame" title="Mission screen"'
    + ' style="position:fixed;inset:0;width:100%;height:100%;border:0;'
    + 'z-index:50;background:#0c0f14"></iframe>');
  const frame = document.getElementById('mission-screen-frame');
  if (frame) frame.src = src;
}

// A page that was overtaken while it still waited is not drawn: the address is
// already the next one's, and both would draw it. On the front page that left a
// second status, emptying the words of the first every 0.7 seconds.
let _routeTurn = 0;

async function route({ atOnce = false } = {}) {
  const turn = ++_routeTurn;
  _visit += 1;                       // however the address came to change, the last page's name is not this one's
  _drawWayBack();                    // at once: a tap already leads from the new address, so the bar says so before the page is here
  // Let a writing surface pause its microphone while its lease still exists.
  // Clearing plugin identity/claims first makes safe owner-checked cleanup too late.
  window.dispatchEvent(new CustomEvent('app:navigating'));
  closeGlobalSearch();
  if (window.AutonomyIdentityIndicator
      && typeof window.AutonomyIdentityIndicator.close === 'function') {
    window.AutonomyIdentityIndicator.close();
  }
  // Drop any plugin-org context from the previous render so non-plugin
  // routes (and plugin pages whose load_enabled state changed) don't
  // inherit a stale X-Graph-Org. The plugin handler resets it below
  // when the new path matches a plugin.
  window.Autonomy._activePluginOrg = null;
  window.Autonomy._activePluginId = null;
  // Voice UI replacement is leased only for the lifetime of an active plugin
  // surface. Route changes release the prior claim even if a malformed plugin
  // failed to run its Alpine ``destroy()`` hook.
  if (window.Autonomy.voice
      && typeof window.Autonomy.voice.releaseSurfaceClaim === 'function') {
    window.Autonomy.voice.releaseSurfaceClaim();
  }
  if (!atOnce) {
    await _checkVersion();
    await window.Autonomy.refreshPlugins();
    if (turn !== _routeTurn) return;
    _renderSidebarPlugins();
  }
  const path = window.location.pathname;
  const isTerminalPage = path === '/terminal' || path.startsWith('/terminal/');
  const isSessionViewPage = _isSessionPath(path);
  // Remember the most-recently-viewed session so a cold app restart can drop
  // straight back into it (see _landAtHome). Recorded on the
  // canonical /session/<project>/<name> path so restore needs no extra lookup.
  if (isSessionViewPage && _sessionKnown()) _recordLastSessionView(path);
  const handledBySessionOverlay = _sessionKnown() && _sessionOverlayCanHandle(path);
  const isMobileOverlayViewport = _isMobileOverlayViewport();

  // Toggle between #content and persistent #terminal-page
  const termPage = document.getElementById('terminal-page');
  if (isTerminalPage) {
    content.style.display = 'none';
    termPage.style.display = '';
  } else {
    termPage.style.display = 'none';
    content.style.display = '';
  }

  window.Autonomy.resetTopbar();

  // Hide global header on design pages (control strip replaces it)
  const isDesignPage = path.startsWith('/design/');
  const isPresentDeckPage = path.startsWith('/present/')
    || /^\/presentations\/[^/]+/.test(path);
  const isImmersiveUtilityPage = isSessionViewPage
    || /^\/(?:missions?|design|present(?:ations)?)(?:\/|$)/.test(path);
  const globalHeader = document.querySelector('header[data-app-chrome]');
  if (globalHeader) {
    globalHeader.style.display = isDesignPage ? 'none' : '';
  }
  // Remove content padding for full-bleed design and app-owned deck stages.
  content.style.padding = (isDesignPage || isPresentDeckPage) ? '0' : '';
  content.style.overflow = isPresentDeckPage ? 'hidden' : '';

  // Fullscreen page mode: session viewer owns the viewport (hides sidebar + header)
  document.body.classList.toggle(
    'fullscreen-page',
    isSessionViewPage && !handledBySessionOverlay && isMobileOverlayViewport
  );

  // Per-route body class — currently only used by /search to flush its
  // sticky filter strip against the global header (drops the 24px gap
  // caused by main's pt-6 baseline). See bead auto-kvka6 §7.
  document.body.classList.toggle('route-search', path === '/search');
  document.body.classList.toggle('route-welcome', path === '/welcome');
  document.body.classList.toggle('route-present-deck', isPresentDeckPage);
  document.body.classList.toggle('route-immersive', isImmersiveUtilityPage);

  // Clear header action buttons from previous page
  const headerActions = document.getElementById('header-actions');
  if (headerActions) headerActions.innerHTML = '';

  // Clear any auto-refresh intervals from previous page (managed by Alpine lifecycle)

  // Update active nav. Only the most specific match lights up: /sessions/board
  // also starts with /sessions/, and Sessions must not light up beside Board.
  const navLinks = Array.from(document.querySelectorAll('.nav-link'));
  const navMatch = navLinks.map(el => {
    const raw = el.dataset.activeMatch || el.dataset.page || '';
    const prefixes = raw.split(',').map(s => s.trim()).filter(Boolean);
    return Math.max(0, ...prefixes.filter(prefix => (
      path === '/' + prefix || path.startsWith('/' + prefix + '/')
    )).map(prefix => prefix.length));
  });
  const navBest = Math.max(0, ...navMatch);
  navLinks.forEach((el, i) => el.classList.toggle('active', navBest > 0 && navMatch[i] === navBest));

  // Update global search placeholder based on page
  globalSearch.placeholder = (path === '/' || path === '/beads') ? 'Search beads...'
    : (path === '/sessions' || path === '/sessions/board') ? 'Search sessions...'
    : path === '/worktrees' ? 'Search worktrees...'
    : path === '/streams' ? 'Search streams...'
    : 'Search graph...';

  if (handledBySessionOverlay) {
    await _openSessionOverlay(_sessionOverlayBasePath || '/sessions');
    window.dispatchEvent(new CustomEvent('app:navigated', {
      detail: { path: window.location.pathname },
    }));
    return;
  }

  if (!isSessionViewPage && _sessionOverlayBasePath) {
    _sessionOverlayBasePath = null;
    _closeSessionOverlay();
    if (path === '/sessions' && _currentContentPath === '/sessions') {
      pageTitle.textContent = 'Sessions';
      window.dispatchEvent(new CustomEvent('app:navigated', {
        detail: { path: window.location.pathname },
      }));
      return;
    }
  }

  // Plugin-aware routing — check the substrate before the legacy ladder.
  const matchedPlugin = window.Autonomy.matchPlugin(path);
  if (matchedPlugin) {
    renderPluginFragment(matchedPlugin);
  } else if (path === '/' || path === '/beads') {
    renderBeadsFragment();
  } else if (path.startsWith('/dispatch/trace/')) {
    renderTraceFragment();
  } else if (path === '/dispatch' || path === '/dispatch/alpine' || path === '/dispatch/lit') {
    renderDispatchFragment();
  } else if (path.startsWith('/bead/')) {
    renderBeadDetailFragment(path.split('/bead/')[1]);
  } else if (path === '/timeline' || path === '/activity') {
    renderTimelineFragment();
  } else if (path === '/sessions/board') {
    renderSessionsBoardFragment();
  } else if (path === '/sessions') {
    renderSessionsFragment();
  } else if (path === '/worktrees') {
    renderWorktreesFragment();
  } else if (path.startsWith('/session/')) {
    if (isSessionViewPage && _sessionKnown()) renderSessionViewFragment();
    else settleSessionPath(path);
  } else if (path === '/collab') {
    renderCollabFragment();
  } else if (path === '/streams') {
    renderStreamsFragment();
  } else if (path.startsWith('/stream/')) {
    renderStreamFragment();
  } else if (path.startsWith('/graph/') || path.startsWith('/source/')) {
    renderSourceFragment();
  } else if (isTerminalPage) {
    const sessionId = path.startsWith('/terminal/') ? path.split('/terminal/')[1] : null;
    renderTerminal(null, sessionId);
  } else if (path === '/search') {
    renderSearchFragment();
  } else if (path === '/account/profile') {
    pageTitle.textContent = 'Account settings';
    const response = await fetch('/pages/personal-profile');
    _replaceFragment(content, await response.text());
  } else if (path === '/welcome') {
    // Onboarding rail inside the shell. The fragment carries the server's
    // first-render facts (fleet enrollment, sync) as data attributes.
    pageTitle.textContent = 'Welcome';
    const response = await fetch('/pages/welcome' + window.location.search,
      { cache: 'no-store' });
    _replaceFragment(content, await response.text());
  } else if (path === '/network/join') {
    // Invitation flow inside the shell. The invitation context stays in
    // the URL (query + fragment); network-join.js reads it at render time
    // and never sends the fragment anywhere.
    pageTitle.textContent = 'Accept an invitation';
    const response = await fetch('/pages/network-join', { cache: 'no-store' });
    _replaceFragment(content, await response.text());
    if (window.AutonomyNetworkJoin) window.AutonomyNetworkJoin.render();
  } else if (path.startsWith('/missions/')) {
    renderMissionScreenFragment();
  } else if (path === '/summary') {
    renderSummaryFragment();
  } else {
    _replaceFragment(content, '<div class="text-gray-400">Page not found</div>');
  }
  if (!isTerminalPage) {
    _currentContentPath = path;
  }
  // Notify persistent (un-cleared) header components that the SPA route
  // changed. Used by the agent-actions dropdown — its Alpine root lives
  // outside the per-page fragment so x-init runs once; this event lets
  // it re-derive its asset and refetch members on every nav.
  window.dispatchEvent(new CustomEvent('app:navigated', {
    detail: { path: window.location.pathname },
  }));
}

// ── Event Handlers ───────────────────────────────────────────

// Global search — compact shell control with route-sensitive submission.
//   - On /search: broadcast every input change as a ``global-search:input``
//     CustomEvent so the search-page Alpine component can two-way bind to
//     ``query``, debounce a refetch, and replaceState() the q= in the URL.
//     Enter dispatches ``global-search:enter`` so the page can flush its
//     debounce immediately. The page is the listener; this code stays
//     route-agnostic.
//   - On /beads: the Alpine component listens to native input events on
//     #global-search directly.
//   - On /sessions: the page listens to native input events directly (it
//     narrows the card lists as you type) and Enter dispatches
//     ``global-search:enter`` so it can run the on-screen transcript
//     search. Enter never leaves the page.
//   - Anywhere else: Enter navigates to /search?q=…
globalSearch.addEventListener('input', () => {
  if (window.location.pathname === '/search') {
    window.dispatchEvent(new CustomEvent('global-search:input', {
      detail: { value: globalSearch.value },
    }));
  }
});
function setGlobalSearchOpen(open, options = {}) {
  if (!globalSearchControl || !globalSearchIcon || !globalSearch) return;
  const header = document.querySelector('header[data-app-chrome]');
  const nextOpen = !!open;
  globalSearchControl.classList.toggle('is-open', nextOpen);
  if (header) header.classList.toggle('global-search-open', nextOpen);
  globalSearchIcon.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
  globalSearchIcon.setAttribute('aria-label', nextOpen ? 'Close search' : 'Open search');
  globalSearchIcon.title = nextOpen ? 'Close search' : 'Open search';
  globalSearch.setAttribute('aria-hidden', nextOpen ? 'false' : 'true');
  globalSearch.tabIndex = nextOpen ? 0 : -1;
  if (nextOpen && options.focus !== false) {
    requestAnimationFrame(() => globalSearch.focus({ preventScroll: true }));
  }
}

function closeGlobalSearch() {
  setGlobalSearchOpen(false, { focus: false });
}
window.closeGlobalSearch = closeGlobalSearch;

globalSearch.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    e.preventDefault();
    closeGlobalSearch();
    globalSearchIcon.focus({ preventScroll: true });
    return;
  }
  if (e.key !== 'Enter') return;
  e.preventDefault();
  const q = globalSearch.value.trim();
  const path = window.location.pathname;
  if (path === '/search') {
    window.dispatchEvent(new CustomEvent('global-search:enter', {
      detail: { value: globalSearch.value },
    }));
    closeGlobalSearch();
    return;
  }
  if (path === '/' || path === '/beads') {
    // On beads page: Alpine component reacts to input events — no extra action needed
    closeGlobalSearch();
    return;
  }
  if (path === '/sessions') {
    window.dispatchEvent(new CustomEvent('global-search:enter', {
      detail: { value: globalSearch.value },
    }));
    closeGlobalSearch();
    return;
  }
  closeGlobalSearch();
  if (!q) return;
  navigateTo('/search?q=' + encodeURIComponent(q));
});

if (globalSearchIcon) {
  globalSearchIcon.addEventListener('click', () => {
    const opening = !globalSearchControl.classList.contains('is-open');
    if (opening) {
      window.AutonomyShellChrome.activate('search');
      if (window.AutonomyIdentityIndicator
          && typeof window.AutonomyIdentityIndicator.close === 'function') {
        window.AutonomyIdentityIndicator.close();
      }
    }
    setGlobalSearchOpen(opening);
  });
}

// Client-side nav (no full page reload)
document.addEventListener('click', (e) => {
  if (e.defaultPrevented) return;        // another handler already handled this click
  if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const link = e.target.closest('a[href]');
  if (!link) return;
  // Hash-only links (in-page anchors): let the browser handle native scroll +
  // hash update. Routing through navigateTo would strip the hash and then
  // short-circuit on the matching pathname.
  const rawHref = link.getAttribute('href') || '';
  if (rawHref.startsWith('#')) return;
  if (link.hasAttribute('data-hard-reload')) return;
  if (link.origin === window.location.origin && !link.pathname.startsWith('/api/') && !link.hasAttribute('download')) {
    e.preventDefault();
    navigateTo(link.pathname + link.search + link.hash);
  }
});

window.addEventListener('popstate', (e) => {
  if (_passingBy(e.state)) return;
  // The profile sheet's own history entries step back through the sheet.
  if (window.AutonomyProfileSheet && window.AutonomyProfileSheet.handlePopstate(e)) return;
  if (_handleSessionOverlayPopstate(e)) return;
  route();
  if (e.state && e.state.scrollY !== undefined) {
    requestAnimationFrame(() => window.scrollTo(0, e.state.scrollY));
  }
});

// ── Init ─────────────────────────────────────────────────────

function _applyNavBadges(data) {
  data = data || {};
  const running = data.running_agents || 0;
  const waiting = data.approved_waiting || 0;
  const blocked = data.approved_blocked || 0;

  const dispatchEl = document.getElementById('badge-dispatch');
  if (dispatchEl) {
    let html = '';
    if (running) html += `<span class="nav-badge nav-badge-green">▶${running}</span>`;
    if (waiting) html += `<span class="nav-badge nav-badge-blue">◦${waiting}</span>`;
    if (blocked) html += `<span class="nav-badge nav-badge-amber">⊘${blocked}</span>`;
    dispatchEl.innerHTML = html;
  }

  const worktreesEl = document.getElementById('badge-worktrees');
  if (worktreesEl) {
    // null: the dashboard has just started and is still reading them.
    const reading = data.worktrees_with_commits === null;
    const withCommits = data.worktrees_with_commits || 0;
    const withChanges = data.worktrees_with_changes || 0;
    let html = '';
    if (reading) html = '<span class="nav-badge" title="Still reading the worktrees">\u2026</span>';
    if (withCommits) html += `<span class="nav-badge nav-badge-green">${withCommits}</span>`;
    if (withChanges) html += `<span class="nav-badge nav-badge-amber">${withChanges}</span>`;
    worktreesEl.innerHTML = html;
  }

  const beadsEl = document.getElementById('badge-beads');
  if (beadsEl && data.open_beads != null) beadsEl.textContent = data.open_beads || '';

  const sessionsEl = document.getElementById('badge-sessions');
  if (sessionsEl) sessionsEl.textContent = data.active_sessions || '';

  const activityEl = document.getElementById('badge-activity');
  if (activityEl) activityEl.textContent = data.today_done || '';

  const terminalEl = document.getElementById('badge-terminal');
  if (terminalEl) terminalEl.textContent = data.terminal_count || '';

  const streamsEl = document.getElementById('badge-streams');
  if (streamsEl) streamsEl.textContent = data.stream_count || '';

  _applyPluginBadges(data.plugins);

  // Update pinned beads strip
  if (data.pinned && window.Alpine) {
    Alpine.store('pinned').beads = data.pinned;
  }
  if (_harnessUsageMode !== 'settings' && data.harness_usage) {
    renderHarnessUsage(data.harness_usage);
  }
}

function _applyPluginBadges(plugins) {
  if (!plugins) return;
  if (window._sseCache && window._sseCache.nav) {
    const nav = window._sseCache.nav;
    nav.plugins = Object.assign({}, nav.plugins || {}, plugins);
  }
  Object.keys(plugins).forEach(pluginId => {
    const el = document.getElementById(`badge-plugin-${pluginId}`);
    if (!el) return;
    const badge = plugins[pluginId] && plugins[pluginId].badge;
    el.textContent = badge ? String(badge) : '';
  });
}

// Live dispatch badge via SSE nav topic
connectEvents(['nav', 'dispatch', 'plugin_badges'], {
  dispatch: () => {},  // cache-only — Alpine component handles rendering
  nav: _applyNavBadges,
  plugin_badges: _applyPluginBadges,
});

// Load stats — compact 2x2 grid
api('/api/stats').then(data => {
  const raw = data.results || '';
  // Parse "table  count" lines into key/value pairs
  const entries = [];
  raw.split('\n').forEach(line => {
    const m = line.match(/^\s*(\w+)\s+(\d+)/);
    if (m) entries.push([m[1], parseInt(m[2])]);
  });
  // Show the 4 most important: sources, thoughts, derivations, edges.
  // 'entities' was here until the table was retired; it rendered a hard 0.
  const keys = ['sources', 'thoughts', 'derivations', 'edges'];
  const show = keys.map(k => {
    const e = entries.find(([name]) => name === k);
    return e ? e : [k, 0];
  });
  if (show.length) {
    const fmt = n => n >= 1000 ? (n/1000).toFixed(1) + 'k' : String(n);
    statsSummary.innerHTML = '<div class="kb-stats">' +
      show.map(([k,v]) =>
        `<div class="kb-stat"><span class="kb-stat-label">${k}</span><span class="kb-stat-value">${fmt(v)}</span></div>`
      ).join('') + '</div>';
  } else {
    statsSummary.textContent = raw.trim() ? raw.trim().split('\n').slice(0, 2).join(', ') : '';
  }
});

initHarnessUsageSettings();

// connectEvents() is defined in static/js/events.js (loaded before this file).

// ── Toast notifications ──────────────────────────────────────

// ``fatal``-class toasts escalate to a blocking full-screen modal
// with an explicit Refresh button. Used when the page is in an
// unrecoverable state (e.g. initial load failed and no data reached
// the surface) — a regular toast scrolls away and leaves the page
// silently broken. The modal stays put until the operator acts.
function _showFatalModal(message) {
  // De-dupe: a second fatal call updates the existing message rather
  // than stacking modals on top of each other.
  const existing = document.getElementById('fatal-modal-backdrop');
  if (existing) {
    const msgEl = existing.querySelector('.fatal-modal-message');
    if (msgEl) msgEl.textContent = message || '';
    return;
  }
  const backdrop = document.createElement('div');
  backdrop.id = 'fatal-modal-backdrop';
  backdrop.className = 'fatal-modal-backdrop';
  backdrop.setAttribute('role', 'alertdialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-labelledby', 'fatal-modal-title');
  backdrop.setAttribute('data-testid', 'fatal-modal');

  const card = document.createElement('div');
  card.className = 'fatal-modal-card';

  const title = document.createElement('div');
  title.id = 'fatal-modal-title';
  title.className = 'fatal-modal-title';
  title.textContent = 'Needs refresh';

  const msg = document.createElement('div');
  msg.className = 'fatal-modal-message';
  msg.setAttribute('data-testid', 'fatal-modal-message');
  msg.textContent = message || '';

  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'fatal-modal-button';
  button.setAttribute('data-testid', 'fatal-modal-refresh');
  button.textContent = 'Refresh';
  button.addEventListener('click', () => {
    if (typeof window !== 'undefined' && window.location
        && typeof window.location.reload === 'function') {
      window.location.reload();
    }
  });

  card.appendChild(title);
  card.appendChild(msg);
  card.appendChild(button);
  backdrop.appendChild(card);
  document.body.appendChild(backdrop);
  // Focus the Refresh button so Enter/Space resolves the modal
  // without forcing the operator to mouse over to it.
  if (typeof button.focus === 'function') {
    try { button.focus(); } catch (_) { /* not focusable in test */ }
  }
}

function showToast(message, type) {
  if (type === 'fatal') {
    _showFatalModal(message);
    return;
  }
  const container = document.getElementById('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  el.className = 'toast toast-' + (type || 'error');
  el.textContent = message;
  el.onclick = () => {
    el.style.animation = 'toast-out 0.2s ease-in forwards';
    el.addEventListener('animationend', () => el.remove());
  };
  container.appendChild(el);
  setTimeout(() => {
    if (el.parentNode) {
      el.style.animation = 'toast-out 0.2s ease-in forwards';
      el.addEventListener('animationend', () => el.remove());
    }
  }, 8000);
}

// Expose the modal renderer for tests and any caller that wants to
// trigger the fatal flow without going through showToast.
if (typeof window !== 'undefined') {
  window.showToast = showToast;
  window.showFatalModal = _showFatalModal;
}

// ── Dispatcher state watcher (global, all pages) ─────────────

(function () {
  let _prevPaused = null;
  registerHandler('dispatcher_state', function (state) {
    const nowPaused = !!state.paused;
    // Detect false→true transition (skip first load if already paused)
    if (_prevPaused === false && nowPaused && state.reason) {
      const reason = state.reason;
      let msg = 'Dispatcher paused';
      if (reason.reason === 'auth') {
        msg = 'Dispatcher paused: authentication failed';
      } else if (reason.message) {
        msg = 'Dispatcher paused: ' + reason.message;
      }
      if (!document.body.classList.contains('front-page')) showToast(msg, 'error');   // there it is an icon
    }
    _prevPaused = nowPaused;
  });
})();

// Initial plugin script injection — fetched once at boot. Each enabled
// plugin's page.js is loaded as a <script> tag, so its
// `Alpine.data('<alpine_root>', ...)` factory is registered before the
// router renders any plugin fragment.
(async () => {
  // The front page needs none of the plugins below, so an app that opens on it
  // draws it now. The menu and the profile button take their places in its
  // header again once the scripts that draw them have run.
  const front = window.location.pathname === '/summary';
  if (front) {
    _landAtHome();
    _frontPlaceOfARestart();
    route({ atOnce: true });
    document.addEventListener('DOMContentLoaded', () => window.dispatchEvent(new Event('resize')), { once: true });
  }
  const plugins = await window.Autonomy.refreshPlugins();
  for (const p of plugins) {
    const existing = document.querySelector(`script[data-plugin-id="${p.id}"]`);
    if (existing && existing.dataset.assetRev === (p.asset_rev || '')) continue;
    if (existing) existing.remove();
    const script = document.createElement('script');
    script.src = _pluginScriptSrc(p);
    script.dataset.pluginId = p.id;
    script.dataset.assetRev = p.asset_rev || '';
    document.body.appendChild(script);
  }
  _renderSidebarPlugins();
  if (front) return;
  route();
})();
