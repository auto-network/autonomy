// github_write in the shared approval control: the operator sees the command
// line and the repository it runs against, each file it reads, and decides
// with an empty decision (tools/dashboard/github_write_central.py).
import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openGithubWriteCentralApproval, githubReview, githubUnavailable} from '../static/js/components/github-write-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM} = createRequire(import.meta.url)('jsdom');
let dom, calls, result;
const q = s => document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick = () => new Promise(r => setTimeout(r, 10));
async function until(fn) { for (let n = 0; n < 250 && !fn(); n++) await tick(); assert.ok(fn()); }
test.beforeEach(() => {
  dom = new JSDOM('<body></body>', {url: 'https://example.test'}); global.window = dom.window; global.document = dom.window.document;
  window.matchMedia = () => ({matches: false}); window.Element.prototype.getAnimations = () => []; window.Element.prototype.animate = () => ({cancel() {}});
  calls = []; result = {state: 'pending', machine_label: 'Home'};
  global.fetch = async (url, options) => {
    calls.push({url: String(url), options});
    const reply = (body, status = 200) => ({ok: status < 400, status, json: async () => body});
    if (String(url).startsWith('/api/session/')) return reply({project: 'sandbox-app-org', session_id: 'auto-1', org: {name: 'Autonomy'}});
    if (options?.method === 'POST') { const b = JSON.parse(options.body); return reply({resolution: {outcome: b.outcome}}); }
    return reply({review: {application_result: result}});
  };
});
test.afterEach(() => { document.querySelector('[data-testid=approval-dialog]')?.remove(); dom.window.close(); });
const posts = () => calls.filter(c => c.options?.method === 'POST').map(c => JSON.parse(c.options.body));
const merge = {requester_label: 'auto-1 · Sandbox app', session: 'auto-1', machine_label: 'Home',
  repository: 'autonomy-sandbox/sandbox-app', command: 'pr merge',
  command_line: 'gh pr merge 7 --merge --body-file m.md',
  files: [{name: 'm.md', size: 9, sha256: 'ab'.repeat(32), lines: ['Merging.'], complete: true}]};
const item = (r, actions = ['granted', 'declined']) => ({id: 'G', actions, safeReview: r});

const field = label => [...q('#fields').querySelectorAll('.field')].find(f => f.querySelector('.label').textContent === label)?.querySelector('.value').textContent.trim();

test('the repository and the fetched pull request title reach the fields; the file it sends is shown', async () => {
  await openGithubWriteCentralApproval(item({...merge, pr: {number: 7, title: 'Fix the release tag'}}));
  assert.equal(field('Repository'), 'autonomy-sandbox/sandbox-app');
  assert.equal(field('Pull request'), '#7 Fix the release tag');
  assert.equal(q('#request-detail pre').textContent, 'm.md (9 B)\nMerging.');
  // The exact command line stays reviewable under the technical details.
  assert.match(q('#technical').textContent, /gh pr merge 7 --merge --body-file m\.md/);
  assert.match(q('#technical').textContent, /sha256 m\.md/);
});

test('a pull request title that could not be fetched shows the number alone', () => {
  const {review} = githubReview({...merge, pr: {number: 7, title: null}});
  assert.deepEqual(review.fields[1], {label: 'Pull request', value: '#7'});
});

test('a workflow run names the workflow and its branch', () => {
  const {review} = githubReview({...merge, command: 'workflow run', command_line: 'gh workflow run release.yml --ref master',
    files: [], workflow: {name: 'release.yml', ref: 'master'}});
  assert.equal(review.fields[1].value, 'release.yml on master');
  assert.match(review.effect, /master/);
});

test('any other command shows the command itself, and a partial file says so', () => {
  const {review} = githubReview({...merge, command: 'api PUT repos/o/r/contents/x', command_line: 'gh api -X PUT repos/o/r/contents/x',
    files: [{name: 'b.json', size: 4096, sha256: 'x', lines: ['{'], complete: false}]});
  assert.deepEqual(review.fields[1], {label: 'Command', value: 'gh api -X PUT repos/o/r/contents/x', mono: true});
  assert.match(review.reviewText, /b\.json \(4\.0 KB, first lines shown\)\n\{/);
});

test('approving grants with an empty decision', async () => {
  await openGithubWriteCentralApproval(item(merge)); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Approved');
  assert.deepEqual(posts(), [{outcome: 'granted', decision: {}}]);
});

test('declining posts the decline', async () => {
  await openGithubWriteCentralApproval(item(merge)); q('#secondary').click(); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Request declined');
  assert.deepEqual(posts(), [{outcome: 'declined', decision: {}}]);
});

test('a decided request says what happened', () => {
  assert.equal(githubUnavailable({state: 'elsewhere', machine_label: 'SJC'}, [], merge), 'Approved; SJC runs it.');
  assert.equal(githubUnavailable({state: 'done', exit_code: 0}, [], merge), 'Done.');
  assert.match(githubUnavailable({state: 'unknown'}, [], merge), /may or may not have reached GitHub/);
  assert.equal(githubUnavailable(null, ['granted'], merge), '');
});
