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
const join = list => list.map(code).join('') + fs.readFileSync(path.join(root, 'page/summary-view.html'), 'utf8');
exports.page = join(exports.scripts);
/* for a test that plays one of the scripts itself */
exports.without = name => { if (!exports.scripts.includes(name)) throw new Error('no such script: ' + name); return join(exports.scripts.filter(n => n !== name)); };
