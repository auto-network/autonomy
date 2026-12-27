// What counts as an invitation on the first page (pages/welcome.js): only an
// invitation's own parts; a setup code, an anchor or anything else after the
// ? or # is none, and a link with some of the parts but not all is incomplete.
const { it } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const welcome = require(path.join(__dirname, '..', 'static', 'js', 'pages', 'welcome.js'));
const page = welcome.welcomeApp();
const ORG = '0123456789abcdef0123456789abcdef', REF = 'a'.repeat(64), TOK = 'b'.repeat(32), T = 'c'.repeat(64);
const FULL_Q = `?org=${ORG}&invite_ref=${REF}&relay_host=https://relay.auto.network`;
const FULL_H = `#channel_token=${TOK}&k=abc&t=${T}`;

it('the installer\'s setup code is no invitation (the printed way through a tunnel)', () => {
  assert.equal(page.invitationLink('', '#code=ABCD-1234'), '');
});
it('an empty or unknown hash, or an anchor, is none', () => {
  for (const h of ['', '#', '#top', '#utm_source=mail']) assert.equal(page.invitationLink('', h), '', h);
  assert.equal(page.invitationLink('?return=summary', ''), '');
});
it('a real invitation is one', () => {
  assert.equal(page.invitationLink(FULL_Q, FULL_H), 'complete');
});
it('a cut-off invitation is said to be incomplete, never "You\'re invited"', () => {
  assert.equal(page.invitationLink(FULL_Q, `#channel_token=${TOK}&k=abc&t=${T.slice(0, 30)}`), 'incomplete');
  assert.equal(page.invitationLink(FULL_Q, ''), 'incomplete');
  assert.equal(page.invitationLink('', FULL_H), 'incomplete');
});
it('the invited step never shows the link\'s organization id as its name', () => {
  // The link's org is an id; the page says "an organization" until the name
  // is known (seen: "You're invited to 12345678-1234-…").
  const fs = require('node:fs');
  const src = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'pages', 'welcome.js'), 'utf8');
  assert.doesNotMatch(src, /inviteName\s*=\s*(org|q\.get\('org'\))/);
  const html = fs.readFileSync(path.join(__dirname, '..', 'templates', 'partials', 'welcome-walk.html'), 'utf8');
  assert.match(html, /'You’re invited to an organization\.'/);
  assert.equal(page.inviteName, '');
});
