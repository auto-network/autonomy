/**
 * code-copy.js: a Copy button on every rendered code block.
 *
 * Sessions quote values and commands in code blocks for the operator to paste
 * somewhere else. On a phone such a line ran off the side and could not be
 * selected (auto-ix2cc). The button copies the whole block, whatever part of
 * it is on the screen. The block keeps its lines and scrolls sideways; a tap
 * on one that runs off the side wraps it to show all of it, and a second tap
 * puts it back.
 *
 * `attach` is called by markdown.js for every <pre> it renders.
 */
(function (root) {
  'use strict';

  var FEEDBACK_MS = 1600;

  function icon(paths) {
    return '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor"'
      + ' stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
      + paths + '</svg>';
  }
  var CLIPBOARD = icon('<rect x="8.5" y="3" width="7" height="4" rx="1.25"/>'
    + '<path d="M15.5 5H17a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h1.5"/>');
  var CHECK = icon('<path d="M5 12.5l4.5 4.5L19 7.5"/>');
  var CROSS = icon('<path d="M7 7l10 10M17 7L7 17"/>');

  // Without the closing newline: pasted into a terminal it would run the line.
  function blockText(pre) {
    return (pre.querySelector('code') || pre).textContent.replace(/\n+$/, '');
  }

  // The highlighter's theme makes the <code> scroll; without it the <pre> does.
  function runsOff(pre) {
    return [pre, pre.querySelector('code')].some(function (el) {
      return el && el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0;
    });
  }

  function copyBySelection(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:-9999px;font-size:16px';
    document.body.appendChild(ta);
    try {
      ta.select();
      ta.setSelectionRange(0, text.length);
      return !!document.execCommand('copy');
    } catch (_) {
      return false;
    } finally {
      ta.remove();
    }
  }

  async function copyText(text) {
    try {
      if (navigator.clipboard && root.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) { /* refused: try the selection */ }
    return copyBySelection(text);
  }

  function attach(pre) {
    var text = blockText(pre);
    if (!text.trim() || !pre.parentNode) return;
    var box = document.createElement('div');
    box.className = 'md-code';
    pre.parentNode.insertBefore(box, pre);
    box.appendChild(pre);
    pre.addEventListener('click', function (event) {
      if (String(root.getSelection() || '')) return; // selecting, not tapping
      if (!box.classList.contains('is-open') && !runsOff(pre)) return;
      event.stopPropagation();
      box.classList.toggle('is-open');
    });

    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'md-code-copy';
    function show(state, drawing, label) {
      button.classList.toggle('is-copied', state === 'copied');
      button.classList.toggle('is-failed', state === 'failed');
      button.innerHTML = drawing;
      button.setAttribute('aria-label', label);
      button.title = label;
    }
    show('', CLIPBOARD, 'Copy');
    var timer = null;
    button.addEventListener('click', async function (event) {
      event.preventDefault();
      event.stopPropagation(); // the message around it may open on a tap
      var ok = await copyText(text);
      if (ok) show('copied', CHECK, 'Copied');
      else show('failed', CROSS, 'Could not copy');
      clearTimeout(timer);
      timer = setTimeout(function () { show('', CLIPBOARD, 'Copy'); }, FEEDBACK_MS);
    });
    box.appendChild(button);
  }

  root.CodeCopy = { attach: attach };
})(window);
