// The sort's choices in the sheet, and the button that puts the list in order again.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { makeSessionsPage } = require('./sessions_page_harness');

function setup() {
  const page = makeSessionsPage();
  page._updateFromStore = () => {};
  page.interactive = [
    { session_id: 'a', is_live: true, last_activity: 300, entry_count: 1 },
    { session_id: 'b', is_live: true, last_activity: 200, entry_count: 9 },
    { session_id: 'c', is_live: true, last_activity: 100, entry_count: 5 },
  ];
  page.refreshActiveOrder();
  return { page, ids: () => Array.from(page.sortedInteractive, (s) => s.session_id).join('') };
}

test('the list stays where it is, and the button says that the order is old', () => {
  const { page, ids } = setup();
  assert.equal(page.orderStale, false);
  page.interactive[2].last_activity = 400;
  assert.equal(ids(), 'abc');
  assert.equal(page.orderStale, true);
  page.sortAnew();
  assert.equal(ids(), 'cab');
  assert.equal(page.orderStale, false);
});

test('the chosen sort again turns it around; another one begins at its top', () => {
  const { page, ids } = setup();
  page.pickActiveSort('lastActivity');
  assert.equal(page.activeSortDirection, 'asc');
  assert.equal(ids(), 'cba');
  page.pickActiveSort('turns');
  page.refreshActiveOrder();                 // $watch does this on the page
  assert.equal(page.activeSortDirection, 'desc');
  assert.equal(ids(), 'bca');
});

test('a remembered organization that is gone can still be taken off', () => {
  const { page } = setup();
  page.loading = false;
  page.orgFilterList = [{ slug: 'tools', name: 'Tool Library' }];
  page.selectedOrg = 'gone';
  assert.equal(page.lostOrg, 'gone');
  page.pickOrgFilter('');
  assert.equal(page.lostOrg, '');
  page.selectedOrg = 'tools';
  assert.equal(page.lostOrg, '');
});

test("one's own organization stands first, the others as they came", async () => {
  const entry = (slug, type) => ({ org: { slug, type }, identity_resolved: { name: slug } });
  const orgs = [entry('a', 'shared'), entry('b', 'shared'), entry('personal', 'personal'), entry('c', 'shared')];
  const page = makeSessionsPage({ fetch: async () => ({ ok: true, json: async () => ({ orgs }) }) });
  await page._fetchOrgFilterList();
  assert.equal(Array.from(page.orgFilterList, (o) => o.slug).join(), 'personal,a,b,c');
});

test("a tap on one's own shows all of it, then its host terminals, then everything", () => {
  const page = makeSessionsPage();
  const own = { slug: 'personal', personal: true }, other = { slug: 'tools', personal: false };
  page.interactive = [
    { session_id: 'auto-1', is_live: true, type: 'container', org: { slug: 'personal' } },
    { session_id: 'auto-2', is_live: true, type: 'host', org: { slug: 'personal' } },
    { session_id: 'auto-3', is_live: true, type: 'container', org: { slug: 'tools' } },
  ];
  page.recent = [{ id: 'r', session_id: 'host-9@Home', session_type: 'interactive', org: { slug: 'personal' } }];
  const ids = () => Array.from(page.activeInteractive, (s) => s.session_id.slice(-1)).join('');
  page.tapOrg(own); assert.equal(ids(), '12');
  page.tapOrg(own); assert.equal(ids(), '2');
  assert.equal(page._recentBase().length, 1, "an ended host terminal is known by its name");
  page.tapOrg(own); assert.equal(ids(), '123');
  page.tapOrg(own); page.tapOrg(own);
  page.tapOrg(other); assert.equal(ids(), '3', 'another organization starts at its first step');
  page.tapOrg(other); assert.equal(ids(), '123');
  assert.equal(page.orgHosts, false);
});
