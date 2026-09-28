// An approval from a session on another machine is read, signed for and
// decided on that machine (operator, 2026-10-05): every approval call in the
// review overlay goes through _approvalFetch, which adds _machine= for it,
// and the viewer passes the session's machine when it opens one.
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');

const WORKTREES_JS = path.join(__dirname, '../static/js/pages/worktrees.js');
const VIEWER_JS = path.join(__dirname, '../static/js/pages/session-viewer.js');

describe('approvals on another machine', () => {
  it('no approval call in the overlay bypasses _approvalFetch', () => {
    const src = fs.readFileSync(WORKTREES_JS, 'utf8');
    assert.doesNotMatch(src, /[^_A-Za-z]fetch\(\s*'\/api\/approvals/);
    assert.ok((src.match(/_approvalFetch\(/g) || []).length >= 6);
    assert.match(src, /openApprovalRequest\(id, options\) \{\s*_approvalMachine = \(options && options\.machine\) \|\| '';/);
  });

  // A commit to sign is a Central item (auto-fkhq0.8): it is synced to every
  // machine, so the review names the item, and the dashboard itself forwards
  // the diff (and the key, when it holds none) to the session's machine.
  it('a commit to sign names the Central item, never a machine', () => {
    const src = fs.readFileSync(WORKTREES_JS, 'utf8');
    assert.match(src, /fetch\('\/api\/sign-key\?attention='/);
    assert.doesNotMatch(src, /Sign this on /);
  });

  it('the viewer opens a remote session\'s approval on its machine', () => {
    const src = fs.readFileSync(VIEWER_JS, 'utf8');
    assert.match(src, /machine: at > 0 \? key\.slice\(at \+ 1\) : '',/);
  });

  it('a live pending notice from a remote session opens it on its machine', () => {
    const src = fs.readFileSync(WORKTREES_JS, 'utf8');
    assert.match(src, /openApprovalOverlay\(d\.id, \{machine: at > 0 \? d\.session\.slice\(at \+ 1\) : ''\}\)/);
  });

  it('a request this machine cannot read is an error, never marked decided', () => {
    const src = fs.readFileSync(WORKTREES_JS, 'utf8');
    const i = src.indexOf("if (!response.ok) throw new Error");
    assert.ok(i > 0 && i < src.indexOf('if (r.result !== null) { this._markApprovalDecided(id); return; }'));
  });
});
