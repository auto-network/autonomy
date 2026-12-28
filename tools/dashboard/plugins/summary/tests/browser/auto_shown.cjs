/* The first session in one's own space is Auto: the set-up said so, and the front page goes on saying it. While it works, somebody is at work. */
'use strict';
const shots = process.env.AUTO_SHOTS || '', BEFORE = !!process.env.AUTO_BEFORE;
require('./closed_world.cjs').play('auto shown', async w => {
  const {out, t, open, text} = w, at = '2026-12-22T22:00:00Z', ref = 's1@a', NAME = BEFORE ? 'A session' : 'Auto', S = {ref, label: NAME};
  let replies = [], busy = 1, started = null;
  const world = s => { const o = s.orgs[0]; o.id = 'o'; o.name = 'Robin Vale'; o.messages = []; o.overview = null; delete o.sessions; o.quiet = {lately: []};
    if (!BEFORE) o.auto = {ref, figure: 'flame'};
    o.box = BEFORE ? null : {looks: true, at_work: busy, busy, one: busy ? null : S, now_names: [S], named: S, holder: S};
    o.talk = {to: null, lines: [{kind: 'comment', id: 'msg:s1@a:1', text: 'Your first app: Plan a trip', files: [], at, updated_at: at, state: replies.length ? 'answered' : 'taken', who: S, replies, can_cancel: false, ...(started && !replies.length ? {started} : {})}]};
    s.selected = {org: 'o', topic: 'quiet'}; o.topics = [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: '', source: {kind: 'session', ref: ''}, asks: []}]; return s; };
  const size = (width, height) => t.send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 900}), all = () => text('#sv');
  const shot = async n => { if (shots) await t.shot(`${shots}/${n}.png`); };
  for (const [name, W, H] of [['phone', 390, 844], ['small', 320, 568], ['wide', 1280, 860]]) {
    const o = (k, v) => { out[name + ': ' + k] = v; }; replies = [{text: 'Gladly. Where would you like to go, and when?', at}]; busy = 1;
    await w.fresh(); w.change = world; await open(); await size(W, H); await t.wait(1500); await shot(name);
    if (BEFORE) continue;
    o('its words are signed with its name', /Auto,? /.test(await all()) && !/A session/.test(await all()));
    o('and its figure stands beside them, whole', await t.js(`(()=>{const f=[...document.querySelectorAll('i.auto_')].filter(x=>x.offsetHeight);return f.length>0&&f.every(x=>x.querySelector('svg')&&x.getBoundingClientRect().width>=26&&x.getBoundingClientRect().left>=0)})()`));
    o('nobody says that nothing runs', !/No session is running|Nothing is running/.test(await all()));
    o('while it works it is not all quiet', /^Auto is working here\./.test(await text('.quiet_')));
    o('nothing is wider than the window', await t.js('document.documentElement.scrollWidth<=innerWidth'));
  }
  if (!BEFORE) { await size(390, 844);
    const look = async () => { await w.fresh(); w.change = world; await open(); await t.wait(1200); return text('.quiet_'); };
    busy = 0; out['its answer waits: that is what stands there'] = /^An answer for you\./.test(await look());
    replies = []; busy = 1; started = {state: 'has'}; const has = await look(); await shot('has'); out['it has the wish, by its name and with its figure'] = /^It.s under way\. .*Auto has it\. The answer comes here\./.test(has) && await t.js(`!!document.querySelector('.state_q i.auto_ svg')`);
  }
  out['no errors'] = !(await t.js('(window.bad||[]).length'));
});
