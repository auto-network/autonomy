// One tap on a link to another website opens Safari from the iPhone or iPad
// home screen app. iOS keeps such a link inside the app otherwise. The address
// form x-safari-https:// hands it to Safari; Apple does not document it;
// it was seen to work on an iPhone with Safari 27.2 in December 2026, and iOS 17
// is the oldest version reported to take it. The links themselves keep
// their https address, so that holding one still shows and copies the real one.
// Everywhere else this file does nothing.
(function () {
  if (window.__outsideLinks || window.navigator.standalone !== true) return;
  var version = /(?:iPhone OS|CPU OS) (\d+)/.exec(window.navigator.userAgent);
  if (version && +version[1] < 17) return;
  window.__outsideLinks = true;

  function safari(href) {
    var u;
    try { u = new URL(href, location.href); } catch (_) { return ''; }
    return u.protocol === 'https:' && u.host !== location.host ? 'x-safari-' + u.href : '';
  }
  // The top window: the security policy of a page allows its frames no other
  // address than its own.
  function leave(to) { window.top.location.href = to; }

  var open = window.open;
  window.open = function (url) {
    var to = url ? safari(String(url)) : '';
    if (!to) return open.apply(window, arguments);
    leave(to);
    return null;
  };

  // Added to the link while the tap is on its way down, so that it runs after
  // the link's own handlers, also where one of them stops the event there.
  function go(e) {
    if (e.defaultPrevented || e.button || this.hasAttribute('download')) return;
    var to = safari(this.getAttribute('href'));
    if (!to) return;
    e.preventDefault();
    leave(to);
  }
  window.addEventListener('click', function (e) {
    var a = e.target && e.target.closest && e.target.closest('a[href]');
    if (a) a.addEventListener('click', go);
  }, true);
})();
