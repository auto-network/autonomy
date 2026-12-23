/* The page row.cjs and cover.cjs drive: the served page and dictate.js in a frame over the app's real voice store and its own capsule.
 * Words and the engine's states are put into the store; no microphone is opened. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http');
const page = path.resolve(__dirname, '../../page'), dash = path.resolve(__dirname, '../../../..'), read = f => fs.readFileSync(f, 'utf8');
const ask = (id, s, q, why) => ({id, ask: q, why, default: 'y', detail: [], ref: {kind: 'session', ref: s, label: 'Lending desk'}, options: [{id: 'y', label: 'Block them', then: {title: 'Doing it', steps: []}}, {id: 'n', label: 'Allow them', then: {title: 'Leaving it', steps: []}}]});
const topic = (id, s, label, name, ...asks) => ({id, label, title: label, now: '', source: {kind: 'session', ref: s, label: name}, asks});
const fixture = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Tool library', updated_at: '2026-12-22T22:00:00Z', messages: [], topics: [
  topic('a', 's1@alpha', 'Lending rules', 'Lending desk', ask('q1', 's1@alpha', 'Should overdue tools block new checkouts?', 'Four members have overdue drills; the volunteers disagree on the rule.'), ask('q4', 's1@alpha', 'Lend the big saw for a weekend?', 'Two members asked.')),
  topic('b', 's2@beta', 'Front desk', 'Saturday opening hours', ask('q2', 's2@beta', 'Open an hour earlier on Saturday?', 'Nine people waited at the door.')), topic('c', 's3@gamma', 'Workshop', 'Workshop team', {...ask('q3', 's3@gamma', 'Repair the bench?', 'It wobbles.'),
    answer: {option: 'y', label: 'Yes', text: 'Yes', at: '2026-12-22T21:00:00Z', work: {state: 'working', title: 'Repairing the bench', at: '2026-12-22T21:00:00Z', steps: [{text: 'Buy wood', state: 'active'}]}}})]}]};
const inner = '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(fixture) + ';window.sent=[];window.SUMMARY_TRANSPORT={upload:()=>new Promise(()=>{}),message:m=>{sent.push(m);if(window.failOnce){failOnce=false;const e=new Error(`HTTP 400`);e.status=400;e.why=`not_on_page`;return Promise.reject(e)}return new Promise(r=>setTimeout(()=>r({delivered:true}),window.slow||0))},answer:m=>{sent.push(m);return Promise.resolve()}};</script>' + require('./served.cjs').page;
// the app's own capsule, from its template, with the function that puts it out of the way
const base = read(path.join(dash, 'templates/base.html')), app = read(path.join(dash, 'static/app.js')), from = base.indexOf('<div x-data="voiceShell()"');
const capsule = base.slice(from, base.indexOf('<script src="/static/js/lib/fetch-progress.js', from)), quiet = app.slice(app.indexOf('function _quietCapsuleOnFrontPage'), app.indexOf('function renderSummaryFragment'));
const outer = `<!doctype html><meta name="viewport" content="width=device-width"><style>html,body{margin:0;height:100%;overflow:hidden}</style><script>window.Autonomy={_activePluginId:'summary',plugins:[],voiceSurfaces:[{id:'summary',voice:{live_transcript:true,replace_caption:true,replace_controls:true}}]};window.row=true;
  Object.defineProperty(window,'SUMMARY_VIEW',{get(){const f=document.getElementById('f');return window.Alpine&&Alpine.store('voice')&&f&&f.contentWindow.SUMMARY_VIEW}});</script><style>[x-cloak]{display:none!important}${read(path.join(dash, 'static/css/voice-ui.css'))}</style><script src="/voice-store.js"></script><script src="/voice-shell.js"></script><script>${quiet}</script><script defer src="/alpine.js"></script><iframe id="f" src="/inner" style="width:100%;height:100%;border:0;display:block"></iframe>${capsule}`;
const vendor = path.join(dash, 'static/vendor'), alpine = fs.readdirSync(vendor).find(f => /^alpine-.*\.js$/.test(f));
const server = http.createServer((q, r) => {
  const font = /\/fonts\/([\w-]+\.woff2)$/.exec(q.url), js = {'/voice-store.js': path.join(dash, 'static/js/lib/voice-store.js'), '/voice-shell.js': path.join(dash, 'static/js/lib/voice-shell.js'), '/alpine.js': path.join(vendor, alpine)}[q.url];
  if (font) { r.setHeader('Content-Type', 'font/woff2'); return r.end(fs.readFileSync(path.join(page, 'fonts', font[1]))); }
  r.setHeader('Content-Type', js ? 'application/javascript' : 'text/html; charset=utf-8'); r.end(js ? read(js) : q.url === '/inner' ? inner : outer);
});
module.exports = {server};
