// Somebody who begins with Autonomy is a new user, on every page and in every guide.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.join(__dirname, '../../..');
const files = (dir, end) => fs.readdirSync(path.join(root, dir), { recursive: true }).filter((f) => end.test(f)).map((f) => path.join(dir, f));

test('no page of the set-up, no guide and not the Network page speaks of a new person or new people', () => {
  const read = ['README.md', ...files('deploy/install', /\.md$/), ...files('tools/dashboard/templates', /welcome.*\.html$|first-setup\.html$/),
    'tools/dashboard/plugins/network_use/page.js', 'tools/dashboard/static/js/registry-offer.js', 'tools/dashboard/static/js/create-org.js', 'tools/dashboard/static/js/network-onboarding.js', ...files('tools/dashboard/static/js/pages', /welcome.*\.js$/)];
  assert.ok(read.length > 15, String(read.length));
  for (const f of read) {
    const shown = fs.readFileSync(path.join(root, f), 'utf8').replace(/<!--[\s\S]*?-->|\{#[\s\S]*?#\}/g, '').replace(/^\s*(\/\/|\*|\/\*).*$/gm, '');
    assert.doesNotMatch(shown.replace(/\s+/g, ' '), /\bnew (person|people)\b|taking new ' \+ \(own \? 'people/i, f);
  }
});
