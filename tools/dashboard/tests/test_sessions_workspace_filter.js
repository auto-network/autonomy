/**
 * Sessions launch-menu workspace filtering.
 *
 * Run: node --test tools/dashboard/tests/test_sessions_workspace_filter.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

describe('sessions workspace launch menu', () => {
  it('shows one organization at a time under All Orgs, chosen from the strip', () => {
    const page = makeSessionsPage();
    page.orgGroups = [
      { org: { slug: 'autonomy' }, projects: [{ id: 'autonomy' }] },
      { org: { slug: 'anchore' }, projects: [{ id: 'widgets-ng' }] },
    ];
    page.selectedOrg = '';
    page.interactive = [];

    assert.equal(page.launchOrgStrip, true);
    // No live sessions: the first organization opens.
    assert.deepEqual(Array.from(page.visibleOrgGroups, (g) => g.org.slug), ['autonomy']);

    page.launchOrg = 'anchore';
    assert.deepEqual(Array.from(page.visibleOrgGroups, (g) => g.org.slug), ['anchore']);
  });

  it('opens the strip on the org of the most recently active session', () => {
    const page = makeSessionsPage();
    page.orgGroups = [
      { org: { slug: 'autonomy' }, projects: [{ id: 'autonomy' }] },
      { org: { slug: 'anchore' }, projects: [{ id: 'widgets-ng' }] },
    ];
    page.selectedOrg = '';
    page.interactive = [
      { org: { slug: 'autonomy' }, last_activity: 100, is_live: true },
      { org: { slug: 'anchore' }, last_activity: 200, is_live: true },
    ];
    assert.equal(page.effectiveLaunchOrg, 'anchore');
  });

  it('arrow keys move the strip selection and wrap', () => {
    const page = makeSessionsPage();
    page.orgGroups = [
      { org: { slug: 'a' }, projects: [] }, { org: { slug: 'b' }, projects: [] },
      { org: { slug: 'c' }, projects: [] },
    ];
    page.selectedOrg = '';
    page.interactive = [];
    page.$nextTick = () => {};
    const key = (k) => page.launchOrgKey({ key: k, preventDefault() {} });
    key('ArrowRight'); assert.equal(page.effectiveLaunchOrg, 'b');
    key('End'); assert.equal(page.effectiveLaunchOrg, 'c');
    key('ArrowRight'); assert.equal(page.effectiveLaunchOrg, 'a');
    key('ArrowLeft'); assert.equal(page.effectiveLaunchOrg, 'c');
  });

  it('hides the strip when the page already filters to one organization', () => {
    const page = makeSessionsPage();
    page.orgGroups = [
      { org: { slug: 'autonomy' }, projects: [] }, { org: { slug: 'anchore' }, projects: [] },
    ];
    page.selectedOrg = 'anchore';
    assert.equal(page.launchOrgStrip, false);
  });

  it('shows only workspaces belonging to the selected organization', () => {
    const page = makeSessionsPage();
    page.orgGroups = [
      { org: { slug: 'autonomy' }, projects: [{ id: 'autonomy' }] },
      { org: { slug: 'anchore' }, projects: [{ id: 'widgets-v5' }, { id: 'widgets-ng' }] },
    ];
    page.selectedOrg = 'anchore';

    assert.deepEqual(
      Array.from(page.visibleOrgGroups, (group) => group.org.slug),
      ['anchore'],
    );
    assert.deepEqual(
      Array.from(page.visibleOrgGroups[0].projects, (project) => project.id),
      ['widgets-v5', 'widgets-ng'],
    );
  });

  it('keeps Host Terminal independent from the filtered workspace loop', () => {
    const html = fs.readFileSync(SESSIONS_HTML, 'utf8');
    assert.match(html, /x-for="group in visibleOrgGroups"/);
    assert.match(html, /data-testid="host-terminal-option"/);
    assert.ok(
      html.indexOf('data-testid="host-terminal-option"') > html.indexOf('x-for="group in visibleOrgGroups"'),
      'Host Terminal should remain outside and after the filtered workspace groups',
    );
  });
});

describe('sessions machine filter', () => {
  function pageWith(sessions) {
    const page = makeSessionsPage();
    page.interactive = sessions;
    page.launchTargets = [{ local: true, label: 'Home' }, { local: false, label: 'SJC' }];
    return page;
  }
  const live = [
    { id: 'a', is_live: true }, { id: 'b', is_live: true },
    { id: 'c', is_live: true, machine: 'SJC' },
  ];

  it('offers exactly the machines with a live session, this machine first', () => {
    const page = pageWith(live);
    assert.deepEqual(
      Array.from(page.machineFilterList, (m) => [m.slug, m.name, m.detail]),
      [['@local', 'Home', 'This machine \u00b7 2 live sessions'], ['SJC', 'SJC', '1 live session']],
    );
    assert.deepEqual(Array.from(pageWith(live.slice(0, 2)).machineFilterList, (m) => m.slug), ['@local']);
  });

  it('filters sessions by the machine they run on', () => {
    const page = pageWith(live);
    page.pickMachineFilter('SJC');
    assert.deepEqual(live.filter((s) => page._matchesMachine(s)).map((s) => s.id), ['c']);
    page.pickMachineFilter('@local');
    assert.deepEqual(live.filter((s) => page._matchesMachine(s)).map((s) => s.id), ['a', 'b']);
    page.pickMachineFilter('');
    assert.equal(live.filter((s) => page._matchesMachine(s)).length, 3);
  });

  it('never hides launching or failed rows, whatever machine is chosen', () => {
    const page = pageWith(live);
    page.pickMachineFilter('SJC');
    const ghost = { id: 'g', is_live: true, machine: 'Ashburn', _launching: true };
    const pending = { id: 'p', _launching: true };
    assert.ok(page._matchesMachine(ghost), 'a launching tile on a machine with nothing live must show');
    assert.ok(page._matchesMachine(pending), 'a local launching tile must show under SJC');
    const failed = { id: 'f', is_live: true, machine: 'Ashburn' };
    page._isLaunching = () => false;
    let state = 'setup_failed';
    page.__window.Autonomy = { lifecycle: { lifecycleState: () => state } };
    assert.ok(page._matchesMachine(failed), 'a failed launch must show');
    state = 'active';
    assert.ok(!page._matchesMachine(failed), 'an ordinary row on another machine is filtered');
  });

  it('falls back to all machines when the chosen machine has no live session', () => {
    const page = pageWith(live);
    page.pickMachineFilter('SJC');
    page.interactive = live.slice(0, 2);
    assert.equal(page.effectiveMachine, '');
    assert.ok(page.interactive.every((s) => page._matchesMachine(s)));
  });
});
