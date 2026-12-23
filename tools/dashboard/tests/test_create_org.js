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
  it('a founding that stopped after registration names what was done and what failed', () => {
    const text = org.foundingErrorText({ message: 'x', progress: {
      succeeded: ['registry', 'store'], failed: { step: 'sealed-key', error: 'sealed-key: disk' } } });
    assert.match(text, /stopped at sealed-key: disk/);
    assert.match(text, /Done: registry, store/);
    assert.match(text, /Create again to resume/);
  });
});

describe('create-org without auto.network (round 4, D)', () => {
  const raw = '/api/network/founding/registry failed with 502: could not reach the registry at https://registry.auto.network: All connection attempts failed';
  it('knows an unreachable registry, and nothing else, as unreachable', () => {
    assert.equal(org.unreachable(new Error(raw)), true);
    assert.equal(org.unreachable(new Error('Failed to fetch')), true);
    assert.equal(org.unreachable({ status: 409, message: 'taken' }), false);
  });
  it('says it in words, with the raw line only under Technical detail', () => {
    const html = org.offlineHtml(raw);
    const shown = html.replace(/<details[\s\S]*?<\/details>/g, '').replace(/<[^>]+>/g, ' ');
    assert.match(shown, /Not created yet/);
    assert.match(shown, /auto\.network couldn\u2019t be reached from this computer\./);
    assert.match(shown, /Try again/);
    assert.match(shown, /Continue without it/);
    for (const bad of ['/api/', 'failed with', '502', 'root']) assert.ok(!shown.includes(bad), bad);
    assert.match(html, /<details class="ob-tech"><summary>Technical detail<\/summary>/);
    assert.ok(html.includes('failed with 502'));
  });
});
