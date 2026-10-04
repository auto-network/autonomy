/**
 * mountTerminal — attach an xterm.js instance to a DOM container and bridge
 * it to the session's terminal routes (openTerminalLink: an event stream out,
 * input posts in -- the same for a session here or on another machine).
 *
 * Extracted from app.js renderTerminal() so the same bridge can be reused
 * by the session viewer's terminal-toggle overlay without duplicating the
 * xterm config, clipboard, paste, and resize wiring.
 *
 * Usage:
 *   const t = window.mountTerminal(container, tmuxName);
 *   // ... later ...
 *   t.fit();
 *   t.dispose();
 *
 * Options:
 *   onStatus(state, message) — fires on 'connecting' | 'connected' |
 *     'disconnected' | 'error' transitions. Callers that want status pills
 *     pass a handler; others ignore.
 *   onOpen() — fires once the terminal stream is attached and initial dimensions are
 *     sent (the /terminal page uses it to refresh the pill bar).
 */
/**
 * ensureTerminalLibs — fetch the terminal emulator the first time one opens.
 *
 * The emulator, its two addons and its stylesheet used to sit in the shell's
 * head, so every page in the dashboard blocked its first paint on them. A
 * mission screen, which has no terminal anywhere on it, waited for a terminal
 * emulator before it could draw, and the emulator is the largest asset the
 * dashboard serves.
 *
 * The shell is one document for every route with a client-side router, so
 * there is no per-page template to move them into. Fetching them on the first
 * mount covers both a cold load and a move between pages that never reloads
 * the shell.
 */
(function () {
  var VENDOR = [
    "/static/vendor/xterm-5.5.0.min.js",
    "/static/vendor/addon-fit-0.11.0.min.js",
    "/static/vendor/addon-clipboard-0.2.0.min.js",
  ];
  var STYLE = "/static/vendor/xterm-5.5.0.min.css";
  var pending = null;

  function version() {
    // The build the page was served from, so a deploy invalidates these too
    // rather than serving a stale emulator. Read from the value the shell
    // publishes; anything fetched after render needs the same one.
    var meta = document.querySelector('meta[name="autonomy-static-version"]');
    var v = meta && meta.getAttribute("content");
    return v ? "?v=" + encodeURIComponent(v) : "";
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var el = document.createElement("script");
      el.src = src;
      el.onload = resolve;
      el.onerror = function () { reject(new Error("failed to load " + src)); };
      document.head.appendChild(el);
    });
  }

  window.ensureTerminalLibs = function () {
    if (window.Terminal && window.FitAddon) return Promise.resolve();
    if (pending) return pending;          // one fetch however many callers
    var v = version();
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = STYLE + v;
    document.head.appendChild(link);
    // Sequential: each addon registers against the emulator's global.
    pending = VENDOR.reduce(function (chain, src) {
      return chain.then(function () { return loadScript(src + v); });
    }, Promise.resolve()).catch(function (err) {
      pending = null;                     // a failed load may be retried
      throw err;
    });
    return pending;
  };
})();

(function () {
  function installTouchScrollBridge(container, term) {
    var lastTouchY = null;
    var pixelRemainder = 0;

    function resetTouch() {
      lastTouchY = null;
      pixelRemainder = 0;
    }

    function rowHeight() {
      var screen = term.element && term.element.querySelector('.xterm-screen');
      var rect = screen && screen.getBoundingClientRect();
      if (rect && rect.height > 0 && term.rows > 0) {
        return rect.height / term.rows;
      }
      return 17; // xterm's approximate row height at the configured 14px font.
    }

    function dispatchWheel(touch, direction, pixels) {
      var init = {
        bubbles: true,
        cancelable: true,
        deltaMode: 0, // WheelEvent.DOM_DELTA_PIXEL
        deltaY: direction * pixels,
        clientX: touch.clientX,
        clientY: touch.clientY,
      };
      var wheel;
      try {
        wheel = new WheelEvent('wheel', init);
      } catch (e) {
        // Older WebKit builds do not expose the WheelEvent constructor.
        wheel = document.createEvent('Event');
        wheel.initEvent('wheel', true, true);
        Object.keys(init).forEach(function (key) {
          try { Object.defineProperty(wheel, key, { value: init[key] }); } catch (err) {}
        });
      }
      term.element.dispatchEvent(wheel);
    }

    function onTouchStart(e) {
      if (e.touches.length !== 1) {
        resetTouch();
        return;
      }
      lastTouchY = e.touches[0].clientY;
      pixelRemainder = 0;
    }

    function onTouchMove(e) {
      if (e.touches.length !== 1 || lastTouchY === null || !term.element) return;

      var touch = e.touches[0];
      pixelRemainder += lastTouchY - touch.clientY;
      lastTouchY = touch.clientY;

      // Own the single-finger vertical gesture before xterm sees it. xterm
      // suppresses its built-in touch scrolling while a TUI has enabled mouse
      // reporting, even though wheel events still work in that mode.
      if (e.cancelable) e.preventDefault();
      e.stopPropagation();

      var pixels = rowHeight();
      var lines = pixelRemainder > 0
        ? Math.floor(pixelRemainder / pixels)
        : Math.ceil(pixelRemainder / pixels);
      if (lines === 0) return;

      pixelRemainder -= lines * pixels;
      var direction = lines > 0 ? 1 : -1;
      for (var i = 0; i < Math.abs(lines); i++) {
        // Reuse xterm's wheel path: it scrolls xterm scrollback normally and
        // forwards mouse-wheel reports to interactive TUIs such as Codex.
        dispatchWheel(touch, direction, pixels);
      }
    }

    var startOptions = { capture: true, passive: true };
    var moveOptions = { capture: true, passive: false };
    container.addEventListener('touchstart', onTouchStart, startOptions);
    container.addEventListener('touchmove', onTouchMove, moveOptions);
    container.addEventListener('touchend', resetTouch, startOptions);
    container.addEventListener('touchcancel', resetTouch, startOptions);

    return function () {
      container.removeEventListener('touchstart', onTouchStart, startOptions);
      container.removeEventListener('touchmove', onTouchMove, moveOptions);
      container.removeEventListener('touchend', resetTouch, startOptions);
      container.removeEventListener('touchcancel', resetTouch, startOptions);
    };
  }

  function b64Bytes(text) {
    var raw = atob(text);
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  }

  // A session's terminal over two plain HTTP routes, the same for a session
  // here or on another machine (name@machine reaches that machine):
  //   GET  /api/terminal/<s>/stream -- server-sent events: `attached` {id},
  //        `data` (base64 output), `exit`. One tmux attach per stream.
  //   POST /api/terminal/<s>/input  -- {id, data} keystrokes, {id, rows, cols}.
  // Keystrokes are batched (~8 ms), numbered, and typed exactly once in order
  // with several posts in flight. A dropped stream reconnects by itself
  // (EventSource) as a fresh attach; tmux redraws.
  // handlers: onOpen(info), onData(Uint8Array), onClose(reason), onStatus(s).
  window.openTerminalLink = function (tmuxName, handlers, dims) {
    handlers = handlers || {};
    var base = '/api/terminal/' + encodeURIComponent(tmuxName);
    var size = dims || { rows: 40, cols: 120 };
    var id = null, closed = false, pending = '', timer = null;
    var es = null;
    // Numbered input: batch n of an attachment is typed exactly once and in
    // order (the server holds early arrivals and ignores repeats), so up to
    // MAX_IN_FLIGHT posts run at once and a post whose answer was lost is
    // simply sent again. Batches never confirmed when the attachment changes
    // are carried to the next one.
    var MAX_IN_FLIGHT = 4;
    var nextSeq = 0, inFlight = 0, unacked = [];

    function post(body, attachment) {
      return fetch(base + '/input', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.assign({ id: attachment || id }, body)),
      });
    }
    // Characters per batch. 16K characters of 4-byte UTF-8 is 64 KiB, which
    // stays under both the server's per-post limit and, base64 inside the
    // forwarded request, the 256 KiB peer message bound -- a batch over it
    // would come back 502 and be retried forever (review of de30f647a).
    var MAX_BATCH = 16 * 1024;
    function flush() {
      timer = null;
      while (id && pending && inFlight < MAX_IN_FLIGHT) {
        var batch = { seq: nextSeq++, data: pending.slice(0, MAX_BATCH), id: id };
        pending = pending.slice(MAX_BATCH);
        unacked.push(batch);
        send(batch);
      }
    }
    function drop(batch) {
      unacked = unacked.filter(function (b) { return b !== batch; });
    }
    function send(batch) {
      inFlight++;
      var retry = false;
      post({ seq: batch.seq, data: batch.data }, batch.id).then(function (res) {
        if (batch.id !== id) return;              // an earlier attachment's
        if (res && res.ok) {
          // Only what was TYPED is confirmed: every batch below the server's
          // next_seq. A "held" batch stays until an earlier one lands.
          return res.json().then(function (body) {
            var typed = Number(body && body.next_seq);
            if (!isFinite(typed)) { drop(batch); return; }
            unacked = unacked.filter(function (b) { return b.seq >= typed; });
          }, function () { drop(batch); });
        }
        var status = res ? res.status : 0;
        if (status === 404) {
          // This attachment is unknown where the post landed (the dashboard
          // process changed hands): attach again; unconfirmed input follows.
          reconnect();
        } else if (status >= 500) {
          retry = true;
        } else if (status === 403) {
          drop(batch);                            // a read-only terminal
        } else {
          // Refused for good (4xx): drop it, and attach again so numbering
          // restarts without a gap the next batches would wait behind.
          drop(batch);
          reconnect();
        }
      }, function () {
        retry = batch.id === id;                  // the network: try again
      }).then(function () {
        inFlight--;
        if (retry) {
          setTimeout(function () { if (batch.id === id) send(batch); }, 150);
        }
        flush();
      });
    }
    function attached(newId) {
      // Unconfirmed batches of the old attachment, then what is still
      // waiting, become the new attachment's first input.
      pending = unacked.map(function (b) { return b.data; }).join('') + pending;
      unacked = [];
      nextSeq = 0;
      id = newId;
      flush();
    }
    function reconnect() {
      if (closed) return;
      id = null;
      if (es) { try { es.close(); } catch (_) {} }
      if (handlers.onStatus) handlers.onStatus('reconnecting');
      connect();
    }

    function connect() {
      es = new EventSource(base + '/stream?rows=' + size.rows + '&cols=' + size.cols);
      es.addEventListener('attached', function (e) {
        var info = {};
        try { info = JSON.parse(e.data); } catch (_) {}
        if (handlers.onOpen) handlers.onOpen(info);
        if (info.id) post({ rows: size.rows, cols: size.cols }, info.id).catch(function () {});
        attached(info.id || null);
      });
      es.addEventListener('data', function (e) {
        if (handlers.onData) handlers.onData(b64Bytes(e.data));
      });
      es.addEventListener('exit', function () {
        closed = true;
        id = null;
        es.close();
        if (handlers.onClose) handlers.onClose('exit');
      });
      es.onerror = function () {
        if (closed) return;
        id = null;             // that attachment is gone; the next one is announced
        if (es.readyState === EventSource.CLOSED) {
          closed = true;
          if (handlers.onClose) handlers.onClose('error');
        } else if (handlers.onStatus) {
          handlers.onStatus('reconnecting');
        }
      };
    }
    connect();

    return {
      send: function (data) {
        if (closed) return;
        pending += data;
        if (!timer) timer = setTimeout(flush, 8);
      },
      resize: function (rows, cols) {
        size = { rows: rows, cols: cols };
        if (id) post({ rows: rows, cols: cols }).catch(function () {});
      },
      isOpen: function () { return !!id && !closed; },
      close: function () {
        closed = true;
        id = null;
        try { if (es) es.close(); } catch (_) {}
      },
    };
  };

  window.mountTerminal = function (container, tmuxName, options) {
    options = options || {};
    var onStatus = options.onStatus || function () {};
    var onOpen = options.onOpen || function () {};

    container.innerHTML = '';
    onStatus('connecting', 'connecting...');

    var term = new Terminal({
      cursorBlink: true,
      fontSize: 14,
      scrollback: 10000,
      fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
      theme: {
        background: '#111827',
        foreground: '#e5e7eb',
        cursor: '#818cf8',
        selectionBackground: '#4f46e580',
      },
    });

    var fitAddon = new FitAddon.FitAddon();
    term.loadAddon(fitAddon);
    if (typeof ClipboardAddon !== 'undefined') {
      term.loadAddon(new ClipboardAddon.ClipboardAddon());
    }
    term.open(container);
    try { fitAddon.fit(); } catch (e) {}
    var removeTouchScrollBridge = installTouchScrollBridge(container, term);

    var link = window.openTerminalLink(tmuxName, {
      onOpen: function (info) {
        onStatus('connected', info && info.read_only ? 'connected (read-only)' : 'connected');
        try { onOpen(); } catch (e) {}
        try { term.focus(); } catch (e) {}
      },
      onData: function (bytes) { term.write(bytes); },
      onStatus: function (state) { onStatus(state, state + '...'); },
      onClose: function () {
        onStatus('disconnected', 'disconnected');
        try {
          term.write('\r\n\x1b[90m--- session ended ---\x1b[0m\r\n');
        } catch (e) {}
      },
    }, fitAddon.proposeDimensions() || undefined);

    term.onData(function (data) { link.send(data); });

    // ── Clipboard: selection → clipboard (Shift-select bypass of tmux mouse) ──
    function copyToClipboard(text) {
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(text).catch(function () {});
      } else {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
    }
    term.onSelectionChange(function () {
      var sel = term.getSelection();
      if (sel) copyToClipboard(sel);
    });

    // ── Paste handling (bracket paste + Ctrl+Shift+V) ──
    function bracketPaste(text) {
      if (text.indexOf('\n') >= 0 || text.indexOf('\r') >= 0) {
        return '\x1b[200~' + text + '\x1b[201~';
      }
      return text;
    }
    function pasteFromClipboard() {
      if (!navigator.clipboard) return;
      navigator.clipboard.readText().then(function (text) {
        if (text) link.send(bracketPaste(text));
      }).catch(function (err) {
        console.warn('Clipboard read failed:', err && err.message);
      });
    }
    // term.onPaste is not part of xterm's public API on this version; the
    // Ctrl+Shift+V keybind + pasteFromClipboard() above handles paste via
    // the browser clipboard path instead.
    term.attachCustomKeyEventHandler(function (e) {
      if (e.type === 'keydown' && e.ctrlKey && e.shiftKey && e.key === 'V') {
        e.preventDefault();
        pasteFromClipboard();
        return false;
      }
      return true;
    });

    // ── Resize: observe the container and forward tmux resize signals ──
    var resizeObs = null;
    if (typeof ResizeObserver !== 'undefined') {
      resizeObs = new ResizeObserver(function (entries) {
        var entry = entries[0];
        if (!entry || entry.contentRect.width === 0 || entry.contentRect.height === 0) return;
        try { fitAddon.fit(); } catch (e) {}
        var dims = fitAddon.proposeDimensions();
        if (dims) link.resize(dims.rows, dims.cols);
      });
      resizeObs.observe(container);
    }

    return {
      term: term,
      link: link,
      isOpen: function () { return link.isOpen(); },
      fitAddon: fitAddon,
      dispose: function () {
        try { removeTouchScrollBridge(); } catch (e) {}
        try { if (resizeObs) resizeObs.disconnect(); } catch (e) {}
        try { link.close(); } catch (e) {}
        try { term.dispose(); } catch (e) {}
      },
      fit: function () {
        try { fitAddon.fit(); } catch (e) {}
        var dims = fitAddon.proposeDimensions();
        if (dims) link.resize(dims.rows, dims.cols);
      },
    };
  };
})();
