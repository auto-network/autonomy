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
  // Connected says nothing more: the create page told what an organization
  // can do (operator, Mac run 5).
  it('says nothing more when the organization is connected', () => {
    assert.equal(org.renderSetupStatus({ ready: true, failed: [] }), '');
  });
  it('says it is ready when only set-up failed, with the steps under Technical detail', () => {
    const html = org.renderSetupStatus({ ready: false, failed: [{ org: 'acme', step: 'serve-cert', error: 'refused' }] });
    assert.doesNotMatch(html, /next time you unlock/);
    assert.match(html, /<details[^>]*>.*serve-cert \(refused\)/s);
    assert.match(html, /id="create-org-register"[^>]*>Finish setup</);
  });
  it('offers Connect when it is not connected, naming the failed steps under Technical detail', () => {
    const html = org.renderSetupStatus({ ready: false, failed: [{ org: 'acme', step: 'registration', error: 'registry <down>' }] });
    assert.match(html, /data-testid="create-org-unregistered"/);
    assert.match(html, /Connect it so the people you invite can join from anywhere\./);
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
  it('a creation that stopped part way says what that means, and keeps our words under Technical detail', () => {
    const stopped = { message: 'x', progress: {
      succeeded: ['store', 'vault-prepare'], failed: { step: 'sealed-key', error: 'sealed-key: disk' } } };
    assert.equal(org.foundingErrorText(stopped, 'Maple Street'), 'Maple Street was only partly created. '
      + 'Try again to finish it. If you leave it, the name stays taken on this computer.');
    assert.equal(org.foundingErrorDetail(stopped), 'sealed-key: disk. Done: store, vault-prepare.');
  });
  it('one that stopped before anything was stored leaves no name taken', () => {
    const first = { progress: { succeeded: [], failed: { step: 'store', error: 'store: disk' } } };
    assert.equal(org.foundingErrorText(first, 'Maple Street'), 'Maple Street could not be created. Try again.');
  });
});

