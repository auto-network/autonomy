/* The front page as it is served, for every browser test: the scripts api.py puts before it, in that order, and the page. A script added
 * there is in every test from then on. again.js, orgs.js and seam.js are left out: they talk to the server,
 * and a test plays that side itself (SUMMARY_TRANSPORT) or takes them from server. */
'use strict';
const fs = require('fs'), path = require('path'), root = path.resolve(__dirname, '../..');
const names = [...fs.readFileSync(path.join(root, 'entrypoints/api.py'), 'utf8').matchAll(/\/static\/plugins\/summary\/page\/([\w-]+\.js)/g)].map(m => m[1]);
if (!names.includes('seam.js') || !names.includes('card-talk.js')) throw new Error('api.py no longer names the page\'s scripts as served.cjs reads them: ' + names);
const SERVER = ['again.js', 'orgs.js', 'seam.js'], code = n => '<script>' + fs.readFileSync(path.join(root, 'page', n), 'utf8') + '</script>';
exports.scripts = names.filter(n => !SERVER.includes(n));
exports.server = names.filter(n => SERVER.includes(n)).map(code).join('');
/* the policy the dashboard sends with the page, first thing in the document: what it forbids there fails here as well */
const py = fs.readFileSync(path.resolve(root, '../../server.py'), 'utf8'), rule = name => { const m = py.match(new RegExp(name + ' = \\(([\\s\\S]*?)\\n {4}\\)')); return [...m[1].matchAll(/"([^"]*)"/g)].map(x => x[1]).join(''); };
exports.csp = rule('_CSP_FRONT_PAGE');
const policy = `<meta http-equiv="Content-Security-Policy" content="${exports.csp.replace(/; frame-ancestors [^;]*/, '')}">`;
const join = list => policy + list.map(code).join('') + fs.readFileSync(path.join(root, 'page/summary-view.html'), 'utf8');
exports.page = join(exports.scripts);
/* Every card was looked at since it last changed, in the order the state lists them: so that is the order they stand in. The section that opens
 * is still the first with a question. For a test that is about something else than the order (that is least_seen.cjs). */
exports.inOrder = given => {
  const state = JSON.parse(JSON.stringify(given)); let n = 0; const from = Date.parse(state.generated_at), look = () => new Date(from + 1000 * ++n).toISOString().slice(0, 19) + 'Z';
  for (const o of state.orgs) for (const t of o.topics) { if (t.status) t.status = {...t.status, looked_at: look()}; if (t.asked) t.looked_at = look(); t.asks = (t.asks || []).map(a => ({looked_at: look(), ...a})); }
  return state;
};
/* for a test that plays one of the scripts itself */
exports.without = name => { if (!exports.scripts.includes(name)) throw new Error('no such script: ' + name); return join(exports.scripts.filter(n => n !== name)); };
