// An organization's name is for display: 45 characters, where it is made and where it is changed.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (f) => fs.readFileSync(path.join(__dirname, '../static/js', f), 'utf8');

test('45 characters at both fields, and the new one has a name for screen readers but no grey example', () => {
  const made = read('create-org.js').match(/<input id="create-org-name"[\s\S]*?>'/)[0];
  const changed = read('org-charter.js').match(/<input id="ch-name"[^>]*>/)[0];
  assert.match(made, /maxlength="45"/); assert.match(changed, /maxlength="45"/);
  assert.match(made, /aria-label="Name of the organization"/); assert.doesNotMatch(made, /placeholder/);
});

test('where one way out of several opens something, the ways stand there and no line explains that one is enough', () => {
  for (const f of ['ceremony/open-root.js', 'pages/welcome-ways.js', 'create-org.js']) {
    assert.doesNotMatch(read(f), /one is enough|these is enough|opens your account by itself|Share your work with/i, f);
  }
  assert.match(read('ceremony/open-root.js'), /Both are needed\./, 'more than one: that has to be said');
});
