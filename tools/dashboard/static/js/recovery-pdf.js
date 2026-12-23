/* The recovery code as a one-page PDF with its QR code: one maker for the
 * Credentials wizard (factor-management.js) and the set-up's Secure your
 * account (network-onboarding.js). In memory only: the code never leaves
 * the device. Needs the vendored jsPDF and qrcode-generator, loaded here on
 * first use. */
(function (root) {
  'use strict';
  var JSPDF = '/static/vendor/jspdf-2.5.2.min.js';
  var QR = '/static/vendor/qrcode-generator-1.4.4.min.js';
  var loading = {};

  function load(src) {
    if (loading[src]) return loading[src];
    loading[src] = new Promise(function (ok, fail) {
      var el = root.document.createElement('script');
      el.src = src;
      el.onload = function () { ok(); };
      el.onerror = function () { delete loading[src]; fail(new Error('failed to load ' + src)); };
      root.document.head.appendChild(el);
    });
    return loading[src];
  }

  // The page itself: title, QR, the code in groups of four, the date, and
  // what it is and how to use it (no account name, no print time).
  function file(J, qrcode, printable, generated) {
    var doc = new J({ unit: 'pt', format: 'letter' });
    var W = 612;
    doc.setFont('helvetica', 'bold'); doc.setFontSize(20);
    doc.text('Autonomy: your recovery code', W / 2, 88, { align: 'center' });
    var qr = qrcode(0, 'M'); qr.addData(printable); qr.make();
    var n = qr.getModuleCount(), size = 158.4, cell = size / n;
    var x0 = (W - size) / 2, y0 = 118;
    doc.setFillColor(0, 0, 0);
    for (var r = 0; r < n; r += 1) {
      for (var c = 0; c < n; c += 1) {
        if (qr.isDark(r, c)) doc.rect(x0 + c * cell, y0 + r * cell, cell + 0.4, cell + 0.4, 'F');
      }
    }
    var words = String(printable).split(/[\s-]+/).filter(Boolean);
    var lines = [];
    for (var i = 0; i < words.length; i += 4) lines.push(words.slice(i, i + 4).join('   '));
    doc.setFont('courier', 'bold'); doc.setFontSize(16);
    var y = y0 + size + 38;
    lines.forEach(function (ln) { doc.text(ln, W / 2, y, { align: 'center' }); y += 22; });
    doc.setFont('helvetica', 'normal'); doc.setFontSize(9); doc.setTextColor(85, 85, 85);
    doc.text('Generated ' + generated, W / 2, y + 2, { align: 'center' }); y += 30;
    doc.setTextColor(0, 0, 0);
    var heading = function (t) { doc.setFont('helvetica', 'bold'); doc.setFontSize(12); doc.text(t, 72, y); y += 16; };
    var para = function (t) {
      doc.setFont('helvetica', 'normal'); doc.setFontSize(10.5);
      var ls = doc.splitTextToSize(t, W - 144); doc.text(ls, 72, y); y += ls.length * 14 + 10;
    };
    heading('What this is');
    para('This is the recovery code for your Autonomy identity. It is the last way to get back in if every password and passkey is lost. It also gets you back in if somebody else changes your password.');
    heading('How to use it');
    para('On the sign-in screen, choose “Use a recovery code”, then scan this QR code or type the code below. Keep this sheet somewhere safe and offline. Anyone who has it can recover the identity. You can’t make a new one if you lose it.');
    return new File([doc.output('blob')], 'autonomy-recovery-code.pdf', { type: 'application/pdf' });
  }

  // Load both libraries ahead, when the code is shown: on an iPhone the share
  // sheet opens only close to the tap, so nothing may be loaded after it.
  function preload() {
    return Promise.all([root.jspdf ? null : load(JSPDF), root.qrcode ? null : load(QR)]);
  }

  // Save it: the share sheet where there is one for files (iPhone, iPad),
  // else a download.
  async function save(printable, generated) {
    if (!root.jspdf || !root.qrcode) await preload();
    var f = file(root.jspdf.jsPDF, root.qrcode, printable, generated);
    var nav = root.navigator;
    if (nav && nav.canShare && /iPhone|iPad|iPod/.test(nav.userAgent || '') && nav.canShare({ files: [f] })) {
      await nav.share({ files: [f] });
      return 'shared';
    }
    var url = root.URL.createObjectURL(f);
    var a = root.document.createElement('a');
    a.href = url; a.download = f.name;
    root.document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { root.URL.revokeObjectURL(url); }, 10000);
    return 'downloaded';
  }

  var api = { file: file, save: save, preload: preload };
  root.AutonomyRecoveryPdf = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
