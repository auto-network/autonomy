/* Words that come back, or that were begun before the page was closed, are for the one they were begun for, also when another session has answered in the
 * same place since. Two sessions answer in one section: s1 first, s2 later. Each way back: opened again, not gone out, left by a closed page, an undo. */
'use strict';
require('./kept_world.cjs').play('kept for', async ({out, t, js, go, fresh, type, to, text, whose, send, said, B, ED}) => {
    for (const [name, p] of [['under a card', ''], ['under a status card', 'status']]) {
      const k = name + ': ';
      await fresh(p); out[k + 'begun for the first one'] = await to() === 's1@a' && await whose() === ''; await type('Begun for the first'); await t.wait(200); out[k + 'its name isn\'t repeated while they write'] = await whose() === '';
      await go(p + 'both'); out[k + 'closed, another one answered, opened: still for the first, and it says so'] = await text() === 'Begun for the first' && await to() === 's1@a' && await whose() === 'To The script desk'; out[k + 'and goes there'] = await send() === 's1@a | Begun for the first';
      await fresh(p + 'both'); out[k + 'an empty box is the newer one\'s'] = await to() === 's2@a' && await whose() === '';
      // not gone out, and meanwhile the other one has answered
      await fresh(p); await js('window.HANG=1'); await type('Did not go out'); await js(`document.querySelector('${ED} .send').click()`); await t.wait(200);
      await js(`(s=>{s.orgs[0].messages.push(${JSON.stringify(said('msg:2', B, 9e5))});s.orgs[0].updated_at='b';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(1500); const between = await to(); await js('window.NO();window.HANG=0'); await t.wait(500);
      out[k + 'refused: back in the box for the first, by name'] = between === 's2@a' && await text() === 'Did not go out' && await to() === 's1@a' && await whose() === 'To The script desk'; out[k + 'sent again: to the first'] = await send() === 's1@a | Did not go out';
      // never mixed with words begun for the other
      await fresh(p); await js('window.HANG=1'); await type('For the first'); await js(`document.querySelector('${ED} .send').click()`); await t.wait(200); await js(`(s=>{s.orgs[0].messages.push(${JSON.stringify(said('msg:2', B, 9e5))});s.orgs[0].updated_at='b';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(1500);
      await type('For the second'); await js('window.NO();window.HANG=0'); await t.wait(1500); out[k + 'words begun for the other: not mixed'] = await text() === 'For the second' && await to() === 's2@a'; const one = await send(); await t.wait(1300);
      out[k + 'one after the other, each to its own'] = one === 's2@a | For the second' && await text() === 'For the first' && await whose() === 'To The script desk' && await send() === 's1@a | For the first'; await t.wait(1300); out[k + 'and then nothing is left'] = await text() === '' && await js(`!Object.keys(JSON.parse(localStorage['autonomy.frontPage.drafts']||'{}')).some(k=>/^(to|for|wait|sent) /.test(k))`);
    }
});
