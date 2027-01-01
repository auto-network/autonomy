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
