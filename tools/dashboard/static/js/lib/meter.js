// One machine meter, as the launch chooser (sessions.js machineMeter) and the
// Hosts screen (org-hosts.js) draw it (auto-vqd76, Home's Pass A): a size in
// GB or TB, and the used fraction's fill and severity (accent under 70%,
// warning to 90%, danger above).
(function () {
  'use strict';
  function gbText(gb) {
    if (gb == null) return '?';
    return gb >= 1000 ? (gb / 1024).toFixed(1) + ' TB' : (gb >= 100 ? Math.round(gb) : gb.toFixed(1)) + ' GB';
  }
  function fill(used) {
    var pct = Math.max(0, Math.min(100, Math.round(used * 100)));
    var tone = used >= 0.9 ? 'danger' : (used >= 0.7 ? 'warning' : 'accent');
    return { pct: pct, tone: tone };
  }
  window.MachineMeter = { gbText: gbText, fill: fill };
})();
