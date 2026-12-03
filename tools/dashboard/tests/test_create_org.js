const { describe, it } = require('node:test');
const assert = require('node:assert/strict');

const org = require('../static/js/create-org.js');

describe('create-org derivations', () => {
  it('slugs a display name', () => {
    assert.equal(org.deriveOrgSlug('Riverside Robotics'), 'riverside-robotics');
  });

  it('collapses punctuation runs and trims edge dashes', () => {
    assert.equal(org.deriveOrgSlug('  --Née: Café & Co.!  '), 'n-e-caf-co');
  });

  it('caps slugs at 40 characters', () => {
    assert.equal(org.deriveOrgSlug('x'.repeat(60)).length, 40);
  });

  it('yields no slug (submit stays disabled) for punctuation-only names', () => {
    assert.equal(org.deriveOrgSlug('!!! ...'), '');
  });

  it('derives the uppercased first character as the initial', () => {
    assert.equal(org.deriveOrgInitial('riverside'), 'R');
  });

  it('has no initial (mark hidden) until a name exists', () => {
    assert.equal(org.deriveOrgInitial('   '), '');
  });

  it('derives a deterministic palette color from the name', () => {
    assert.equal(org.deriveOrgColor('Riverside Robotics'),
                 org.deriveOrgColor('Riverside Robotics'));
    assert.match(org.deriveOrgColor('anything'), /^#[0-9A-F]{6}$/i);
  });

  it('derives different colors for different names (hash spread)', () => {
    const colors = new Set(['a', 'bb', 'ccc', 'dddd', 'eeeee', 'ffffff']
      .map(org.deriveOrgColor));
    assert.ok(colors.size > 1);
  });
});

describe('create-org success screen registration outcome (auto-2vseu)', () => {
  it('renders nothing when there was no ceremony', () => {
    assert.equal(org.renderSetupStatus(null), '');
  });
  // In the person's terms (operator, Mac run 4): what the organization can
  // do, not "registered on auto.network".
  it('says what a connected organization can do', () => {
    const html = org.renderSetupStatus({ ready: true, failed: [] });
    assert.match(html, /data-testid="create-org-registered"/);
    assert.match(html, /People you invite can join it from anywhere/);
    assert.doesNotMatch(html, /Registered on auto\.network/);
    assert.doesNotMatch(html, /create-org-register"/);
  });
  it('says it is ready when only set-up failed, with the steps under Technical detail', () => {
    const html = org.renderSetupStatus({ ready: false, failed: [{ org: 'acme', step: 'serve-cert', error: 'refused' }] });
    assert.match(html, /It’s ready\. A few setup steps will finish the next time you unlock\./);
    assert.match(html, /<details[^>]*>.*serve-cert \(refused\)/s);
    assert.match(html, /id="create-org-register"[^>]*>Try again now</);
  });
  it('offers Connect when it is not connected, naming the failed steps under Technical detail', () => {
    const html = org.renderSetupStatus({ ready: false, failed: [{ org: 'acme', step: 'registration', error: 'registry <down>' }] });
    assert.match(html, /data-testid="create-org-unregistered"/);
    assert.match(html, /It works on this computer\./);
    assert.match(html, /registration \(registry &lt;down&gt;\)/);
    assert.match(html, /id="create-org-register"[^>]*>Connect</);
  });
});

describe('create-org founding failures (auto-awyxd)', () => {
  it('a taken name says so', () => {
    assert.match(org.foundingErrorText({ status: 409, message: 'x' }), /already in use/);
  });
  it('a failure before registration is the plain error: nothing exists', () => {
    assert.equal(org.foundingErrorText(new Error('registry refused the registration (503)')),
      'registry refused the registration (503)');
  });
  it('a founding that stopped after registration names what was done and what failed', () => {
    const text = org.foundingErrorText({ message: 'x', progress: {
      succeeded: ['registry', 'store'], failed: { step: 'sealed-key', error: 'sealed-key: disk' } } });
    assert.match(text, /stopped at sealed-key: disk/);
    assert.match(text, /Done: registry, store/);
    assert.match(text, /Create again to resume/);
  });
});
