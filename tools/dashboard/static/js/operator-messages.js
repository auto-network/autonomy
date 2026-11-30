/* The operator-message catalog in the browser (static/operator-messages.json).
 *
 * Servers and the sign-in step report send {code, params}; every sentence a
 * profile surface shows is the catalog entry for its code, rendered here.
 * A code with no entry renders nothing rather than inventing text.
 */
(function (root) {
  'use strict';
  var catalog = null;
  var loading = null;

  function load() {
    if (catalog) return Promise.resolve(catalog);
    if (!loading) {
      loading = root.fetch('/static/operator-messages.json', { credentials: 'same-origin' })
        .then(function (res) { if (!res.ok) throw new Error('HTTP ' + res.status); return res.json(); })
        .then(function (body) { catalog = (body && body.messages) || {}; return catalog; })
        .catch(function (error) { loading = null; throw error; });
    }
    return loading;
  }

  function render(item) {
    var code = typeof item === 'string' ? item : (item && item.code);
    var entry = catalog && catalog[code];
    if (!entry) return '';
    var params = (item && item.params) || {};
    return String(entry.text).replace(/\{(\w+)\}/g, function (_, name) {
      return Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : '';
    });
  }

  function renderAll(items) {
    return (items || []).map(render).filter(Boolean).join(' ');
  }

  var api = { load: load, render: render, renderAll: renderAll,
    _set: function (value) { catalog = value; } };
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.AutonomyOperatorMessages = api;
})(typeof window !== 'undefined' ? window : null);
