// An open app loads newer files at a change of page, and never while something would be lost, nor twice for the same files.
'use strict';
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const SOURCE = fs.readFileSync(path.join(__dirname, '../static/js/lib/newer-files.js'), 'utf8');

function app({ body = '', tried = '', fetch = null, frameFetch = false } = {}) {
  const dom = new JSDOM(`<!doctype html><head><meta name="autonomy-page-version" content="1"></head><body>${body}</body>`, { runScripts: 'outside-only', url: 'https://app.test/sessions' });
  const win = dom.window;
  const stores = { app: { reloadNeeded: '', reloadDismissed: '' }, voice: { micMode: 'idle', bufferText: '', attachments: [] }, sessions: {} };
  win.Alpine = { store: (name) => stores[name] };
  win.HTMLElement.prototype.getClientRects = function () { return this.hidden ? [] : [{}]; };
  if (tried) win.sessionStorage.setItem('autonomy.loaded-for', tried);
  if (fetch) win.fetch = fetch;
  if (frameFetch) win.document.querySelector('iframe').contentWindow.fetch = fetch;
  // jsdom cannot load a document again: the call is counted.
  const loads = [];
  win.eval(SOURCE.replace('window.location.reload();', 'window.__loads.push(1);'));
  win.__loads = loads;
  if (frameFetch) win.document.querySelector('iframe').contentWindow.fetch('/api/x', { method: 'DELETE' });
  return { win, stores, loads, files: win.NewerFiles };
}

describe('newer files', () => {
  it('loads at a change of page once the server has newer files', () => {
    const a = app();
    a.files.told('1');
    assert.equal(a.files.load(), false);
    a.files.told('2');
    assert.equal(a.stores.app.reloadNeeded, '2');
    assert.equal(a.files.load(), true);
    assert.equal(a.loads.length, 1);
  });

  it('never twice for the same files', () => {
    const a = app({ tried: '2' });
    a.files.told('2');
    assert.equal(a.files.load(), false);
    assert.equal(a.stores.app.reloadNeeded, '2');       // it is offered instead
    a.files.told('3');
    assert.equal(a.files.load(), true);
  });

  const held = {
    'a half written comment': { body: '<textarea></textarea>', then: (a) => { a.win.document.querySelector('textarea').value = 'half'; } },
    'a password in its box': { body: '<input type="password">', then: (a) => { a.win.document.querySelector('input').value = 'x'; } },
    'an open dialog': { body: '<div role="dialog">Approve?</div>' },
    'a microphone that is on': { then: (a) => { a.stores.voice.micMode = 'vad_paused'; } },
    'dictated words': { then: (a) => { a.stores.voice.bufferText = 'words'; } },
    'an attachment': { then: (a) => { a.stores.voice.attachments = [{}]; } },
    'a message on its way': { then: (a) => { a.stores.sessions.s = { outbox: { state: 'sending' } }; } },
    'a message not sent, kept on the device': { then: (a) => { a.win.localStorage.setItem('sessionOutbox:s', '{}'); } },
  };
  for (const [name, c] of Object.entries(held)) {
    it('not while there is ' + name, () => {
      const a = app({ body: c.body });
      if (c.then) c.then(a);
      a.files.told('2');
      assert.equal(a.files.load(), false);
      assert.equal(a.loads.length, 0);
    });
  }

  it('not while a request that changes something is under way, and at the next change once it is back', async () => {
    let back = null;
    const a = app({ fetch: () => new Promise((ok) => { back = ok; }) });
    a.files.told('2');
    a.win.fetch('/api/approvals/1/decision', { method: 'POST' });
    assert.equal(a.files.load(), false);
    back({ ok: true });
    await new Promise((ok) => setTimeout(ok, 10));
    const now = a.win.Date.now();
    a.win.Date.now = () => now + 1000;          // the next write of a chain may still come
    assert.equal(a.files.load(), false);
    a.win.Date.now = () => now + 4000;
    assert.equal(a.files.load(), true);
  });

  it('a read, or a request that outlives the page, holds nothing', () => {
    const a = app({ fetch: () => new Promise(() => {}) });
    a.win.fetch('/api/version');
    a.win.fetch('/api/operator/active', { method: 'POST', keepalive: true });
    a.files.told('2');
    assert.equal(a.files.load(), true);
  });

  it('not while words stand in a box of the front page, inside its frame, also while it is being dictated into', () => {
    for (const state of ['true', 'false']) {
      const a = app({ body: '<iframe></iframe>' });
      const inner = a.win.document.querySelector('iframe').contentDocument;
      inner.defaultView.HTMLElement.prototype.getClientRects = () => [{}];
      inner.body.innerHTML = `<div class="dv-tx" role="textbox" contenteditable="${state}">half a thought</div>`;
      a.files.told('2');
      assert.equal(a.files.load(), false, state);
    }
  });

  it('not while something is being read aloud, by the phone or by Auto, also in a frame', () => {
    const phone = app();
    phone.win.speechSynthesis = { speaking: true };
    phone.files.told('2');
    assert.equal(phone.files.load(), false);
    phone.win.speechSynthesis.speaking = false;
    assert.equal(phone.files.load(), true);
    const auto = app({ body: '<iframe></iframe>' });
    let saying = 'doc:abc';
    auto.win.document.querySelector('iframe').contentWindow.AutoVoice = { player: () => ({ says: () => saying }) };
    auto.files.told('2');
    assert.equal(auto.files.load(), false);
    saying = '';
    assert.equal(auto.files.load(), true);
  });

  it('not while a frame of the app is writing', () => {
    const a = app({ body: '<iframe></iframe>', fetch: () => new Promise(() => {}), frameFetch: true });
    a.files.told('2');
    assert.equal(a.files.load(), false);
  });

  it('not while the phone asks for a face or a password, nor right after a tap that asks for the microphone', () => {
    const a = app();
    a.files.told('2');
    a.win.Autonomy = { systemAuth: { active: true } };
    assert.equal(a.files.load(), false);
    a.win.Autonomy.systemAuth.active = false;
    a.files.keep(5000);
    assert.equal(a.files.load(), false);
    a.files.keep(0);                            // never shortens what stands
    assert.equal(a.files.load(), false);
    const now = a.win.Date.now();
    a.win.Date.now = () => now + 6000;
    assert.equal(a.files.load(), true);
  });

  it('a message stuck as not sent holds the load, and the offer to reload stays', () => {
    const a = app();
    a.stores.sessions.s = { outbox: { state: 'unconfirmed', ts: 1 } };
    a.files.told('2');
    assert.equal(a.files.load(), false);
    assert.equal(a.stores.app.reloadNeeded, '2');
  });

  it('a closed or empty thing holds nothing', () => {
    const a = app({ body: '<div role="dialog" hidden></div><div inert><div role="dialog">x</div></div><textarea></textarea><input type="text" value="as it came">' });
    a.files.told('2');
    assert.equal(a.files.load(), true);
  });
});
