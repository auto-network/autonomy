import {
  canonicalJson,
  hexToBytes,
  bytesToHex,
  domainBytes,
  importEd25519RootSigningKey,
  openSealedArmor,
  deriveEncapsulationKeypair,
  sealToEncapsulationKey,
} from './ceremony/primitives.js';
import { derivePersona } from './ceremony/ledger-event.js';
import { createBrowserStorage } from './ceremony/storage.js';
import { wakeVault } from './ceremony/vault-unlock.js';
import { openArmorWithPassword } from './ceremony/root-factor-policy.js';
import { enrollPasskey } from './ceremony/enrollment.js';

var CryptoKeyConstructor = globalThis.CryptoKey;
if (
  !CryptoKeyConstructor
  && typeof process !== 'undefined'
  && process.versions && process.versions.node
) {
  ({ CryptoKey: CryptoKeyConstructor } = (await import('node:crypto')).webcrypto);
}
if (!CryptoKeyConstructor) {
  throw new Error('network sign-on requires WebCrypto CryptoKey support');
}

/* auto.network sign-on ceremony — the C2 session-key surface (spec §6.3).
 *
 * SIGN-ON IS A PERSONAL ACT (design §2, §1c). One passphrase opens the
 * PERSONAL root armor ONCE. From that single unlock the ceremony derives
 * one persona per organization — persona = HKDF(personal_root_seed,
 * info=genesis_id) — and each persona signs a delegation certificate over
 * ONE non-extractable WebCrypto Ed25519 session key. No organization root
 * key is decrypted at sign-on: the actor on an organization action is that
 * organization's persona (§2, "ACTOR IS ALWAYS THE PERSONA"; the personal
 * key is never bound into any action), and authority resolves by walking
 * the delegation chain to a member persona and checking the fold (§7).
 *
 * The personal seed is zeroed the moment the last persona is derived; the
 * per-org persona signing keys are dropped with it. The session key + the
 * per-org certificates live in IndexedDB; routine operations sign with the
 * session key and never see a passphrase again.
 *
 * An organization with no founded ledger has no genesis_id, therefore no
 * persona (§2: "no genesis ⇒ no persona ⇒ FOUNDING IS EAGER + ATOMIC"),
 * and is reported as skipped rather than signed on with a stand-in label.
 *
 * The opportunistic re-key interval (§1d trigger 2) is evaluated PER
 * ORGANIZATION inside this one unlock: a single sign-on can re-key several
 * organizations, and re-keys none whose interval has not elapsed.
 *
 * Installs the seam C3's link approvals build against:
 *
 *   window.AutonomyNetworkSigner = {
 *     available(): boolean,
 *     signRegistryRequest(method, path, payload): Promise<envelope>,
 *   }
 *
 * The envelope matches tools/network/registry/signing.py exactly:
 *   {v, signer, ts, payload, cert, sig} with sig over
 *   REQUEST_DOMAIN + canonical_json({v, method, path, ts, signer, payload}).
 *
 * Canonical JSON here mirrors tools/network/idkit/canonical.py BYTE FOR
 * BYTE (sorted keys, no whitespace, ensure_ascii, ints only) — the
 * registry re-canonicalizes and compares, so any divergence is a signature
 * failure. The L2.B sweep cross-checks a vector against the Python side.
 *
 * Invariants enforced client-side (the registry re-enforces its own):
 *   I1 — root plaintext exists only inside signOn(), serving provisioning,
 *        or revoke step-up; it is zeroed and dropped before those functions
 *        return. Nothing root-shaped is stored.
 *   §6.3 — the session private key is created with extractable:false and
 *        _installSession refuses any key claiming otherwise.
 *   I7 — the cert validity window is enforced on load: an expired or
 *        not-yet-valid cert reads as signed-out and the store is purged.
 */
var configureCore;
var signOnCore;
var signRegistryRequestCore;
// Node callers of signon-phases.prepareSignon pass it as _internals.
var prepareRootMaintenanceCore;

(function () {
  'use strict';

  var _domainBytes = domainBytes;
  var _importRootKey = importEd25519RootSigningKey;

  var CERT_DOMAIN = 'autonomy.idkit.cert.v1\n';
  var REQUEST_DOMAIN = 'autonomy.network.registry.request.v1\n';
  var REVOCATION_DOMAIN = 'autonomy.idkit.revocation.v1\n';
  var CHECKPOINT_DOMAIN = 'autonomy.network.membership.checkpoint.v1\n';

  var DEFAULT_TTL_S = 24 * 3600;          // spec §6.3 default
  var MIN_TTL_S = 60;
  var MAX_TTL_S = 30 * 24 * 3600;
  var NOT_BEFORE_SKEW_S = 60;             // tolerate modest clock skew
  var SESSION_SCOPES = [                  // spec §6.3 defaults; sorted (idkit)
    'delegate:agent', 'link:publish', 'link:revoke', 'tunnel:serve',
    // turn:allocate — EXECUTION. An authenticated session allocating relay
    // capacity for itself, the same shape as tunnel:serve: it grants authority
    // to nobody. It must be carried by the directly persona-signed session
    // certificate, because a certificate cannot later widen its own scope —
    // idkit requires a child's scope to be a strict subset of its parent's.
    'turn:allocate',
    'viewer:identify',
  ];

  var DB_NAME = 'autonomy-network';
  var DB_STORE = 'session';
  var DB_KEY = 'current';

  // ── IndexedDB session store ────────────────────────────────────────

  function _idb() {
    return new Promise(function (res, rej) {
      var req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = function () { req.result.createObjectStore(DB_STORE); };
      req.onsuccess = function () { res(req.result); };
      req.onerror = function () { rej(req.error); };
    });
  }

  async function _idbOp(mode, fn) {
    var db = await _idb();
    try {
      return await new Promise(function (res, rej) {
        var store = db.transaction(DB_STORE, mode).objectStore(DB_STORE);
        var r = fn(store);
        r.onsuccess = function () { res(r.result); };
        r.onerror = function () { rej(r.error); };
      });
    } finally {
      db.close();
    }
  }

  // ── module state ───────────────────────────────────────────────────

  // ONE session record, carrying organization entries by genesis_id and the
  // personal entry by its bound domain UUID (the personal root has no ledger).
  // Not N records, one per organization:
  // sign-on is a personal act, and per-organization session records would
  // re-create per-organization sign-on state under another name. The
  // former top-level `org` / `orgSlug` live INSIDE an entry now, because
  // the top level is no longer about one organization.
  //
  //   {key: CryptoKey, personalRootPub, createdAt,
  //    orgs: {<genesisId>: {genesisId, org, orgSlug, personaPub, certWire,
  //                         cert, registryUrl, rootPub, rekeyedAt}}}
  var _state = {
    session: null,
  };
  var _storage = null;
  var _transport = null;
  var _rekey = null;

  function _nowS() { return Math.floor(Date.now() / 1000); }

  function _certLive(cert) {
    // Both window bounds: a FUTURE not_before is as dead as an expired
    // not_after — the registry 403s either, so the chrome must never
    // claim signed-in for a cert the registry would refuse.
    if (!cert) return false;
    var now = _nowS();
    return typeof cert.not_before === 'number' &&
           typeof cert.not_after === 'number' &&
           now >= cert.not_before && now < cert.not_after;
  }

  function _orgEntries(session) {
    if (!session || !session.orgs) return [];
    return Object.keys(session.orgs).map(function (k) { return session.orgs[k]; });
  }

  // A personal session is live while at least ONE organization entry still
  // holds a cert inside its window. An expired entry alone does not end the
  // session — the other organizations' authority is untouched by it.
  function _sessionLive(session) {
    if (!session || !session.key) return false;
    return _orgEntries(session).some(function (e) { return _certLive(e.cert); });
  }

  // Resolve one organization entry. `ref` is an org slug, a genesis_id, or
  // the cert's `org` value; with no ref, a single-organization session
  // resolves implicitly and an N-organization one refuses rather than
  // guessing which organization an action belongs to.
  function _resolveOrgEntry(session, ref) {
    var entries = _orgEntries(session).filter(function (e) {
      return _certLive(e.cert);
    });
    if (!entries.length) return null;
    if (ref === undefined || ref === null || ref === '') {
      if (entries.length === 1) return entries[0];
      throw new Error('this sign-on covers ' + entries.length +
        ' organizations — name the one to act as (org slug or genesis id)');
    }
    for (var i = 0; i < entries.length; i++) {
      var e = entries[i];
      if (e.orgSlug === ref || e.genesisId === ref || e.org === ref) return e;
    }
    return null;
  }

  function _hydrateEntry(entry) {
    if (!entry || typeof entry.certWire !== 'string' ||
        (entry.orgSlug === 'personal'
          ? (entry.genesisId != null || typeof entry.org !== 'string' || entry.rootPub !== entry.personaPub)
          : typeof entry.genesisId !== 'string') ||
        typeof entry.personaPub !== 'string') {
      return null;
    }
    var cert;
    try { cert = JSON.parse(entry.certWire); } catch (e) { return null; }
    // Organization actors are personas; the personal actor is the root.
    // In either case the stored actor must match the certificate subject.
    if (!cert.subject || cert.subject.id !== entry.personaPub) return null;
    return {
      genesisId: entry.genesisId,
      org: entry.org,
      orgSlug: entry.orgSlug || null,
      personaPub: entry.personaPub,
      certWire: entry.certWire,
      cert: cert,
      registryUrl: entry.registryUrl || null,
      rootPub: entry.rootPub || null,
      rekeyedAt: typeof entry.rekeyedAt === 'number' ? entry.rekeyedAt : null,
    };
  }

  function _hydrateSession(rec) {
    if (!rec || !rec.key || !rec.orgs || typeof rec.orgs !== 'object') return null;
    var orgs = {};
    var keys = Object.keys(rec.orgs);
    for (var i = 0; i < keys.length; i++) {
      var entry = _hydrateEntry(rec.orgs[keys[i]]);
      if (entry) orgs[entry.genesisId || entry.org] = entry;
    }
    return {
      key: rec.key,
      personalRootPub: rec.personalRootPub || null,
      createdAt: rec.createdAt,
      orgs: orgs,
    };
  }

  async function _loadFromStore() {
    var rec = null;
    try {
      rec = await _storage.getSession();
    } catch (e) {
      return null;
    }
    var session = _hydrateSession(rec);
    if (!session) return null;
    // Tested rejection: a session key that is somehow extractable, or a
    // record whose every cert is outside its validity window (expired OR
    // not yet valid), must not come back to life on load.
    if (rec.key.extractable !== false || !_sessionLive(session)) {
      try { await _storage.clearSession(); } catch (e) { /* ignore */ }
      return null;
    }
    return session;
  }

  async function _installSession(record) {
    if (!record || !record.key || record.key.extractable !== false) {
      throw new Error('refusing to install a session key that is not a ' +
        'non-extractable WebCrypto key');
    }
    if (!(record.key instanceof CryptoKeyConstructor) ||
        record.key.type !== 'private') {
      throw new Error('session key must be a private CryptoKey');
    }
    var session = _hydrateSession(record);
    if (!session || !_orgEntries(session).length) {
      throw new Error('refusing to install a session that carries no ' +
        'organization persona');
    }
    var stale = _orgEntries(session).filter(function (e) {
      return !_certLive(e.cert);
    });
    if (stale.length) {
      throw new Error('refusing to install a session certificate outside its ' +
        'validity window (expired or not yet valid)');
    }
    await _storage.putSession(record);
    _state.session = session;
    return _state.session;
  }

  // ── ceremonies ─────────────────────────────────────────────────────

  async function _fetchJson(url, org) {
    // auto.network routes scope by the X-Graph-Org header; a bare ?org= is
    // refused cross-org without it. Plain fetch() carries no header, so pass
    // the org through explicitly.
    var resp = await _transport.fetch(
      url, org ? { headers: { 'X-Graph-Org': org } } : undefined);
    if (!resp.ok) {
      var detail = '';
      try { detail = (await resp.json()).error || ''; } catch (e) { /* ignore */ }
      var error = new Error(detail || ('request failed: ' + url + ' → ' + resp.status));
      error.status = resp.status;
      throw error;
    }
    return resp.json();
  }

  // Open a sealed (revision-2) org root with an ALREADY-OPEN personal seed —
  // the seed the shared factor-aware unlock produced. Revision-1 armor is
  // password-only by construction and cannot be opened this way.
  async function _openOrgRootWithSeed(orgKey, personalSeed) {
    if (orgKey && orgKey.sealed_root_key) {
      var seed = await openSealedArmor(orgKey, personalSeed);
      return { seed: seed, rootPub: orgKey.root_pub };
    }
    throw new Error('this organization\'s signing key uses the retired ' +
      'password-only armor and cannot be opened with your personal ' +
      'identity — register it from the getting-started flow first');
  }

  // Open the org root from either armor generation, one password either
  // way. Revision-1 legacy armor decrypts directly with the entered
  // passphrase. Revision-2 (B4 Option B, what the founding ceremony
  // writes) holds the root as a seal to the owner's personal-derived
  // X25519 key — so the passphrase opens the PERSONAL armor, the derived
  // key opens the seal, and the personal seed dies before returning.
  async function _openOrgRoot(orgKey, passphrase) {
    if (orgKey.armored_private_key) {
      return openArmorWithPassword(orgKey.armored_private_key, passphrase);
    }
    if (orgKey.sealed_root_key) {
      var personal = await _fetchJson('/api/identity/personal');
      if (!personal || !personal.armored_private_key) {
        throw new Error('this organization\'s key is sealed to your ' +
          'personal identity, but no personal identity is stored on this ' +
          'node — set one up from the getting-started flow first');
      }
      var openedPersonal = await openArmorWithPassword(
        personal.armored_private_key, passphrase);
      try {
        var seed = await openSealedArmor(orgKey, openedPersonal.seed);
        return { seed: seed, rootPub: orgKey.root_pub };
      } finally {
        openedPersonal.seed.fill(0);
        openedPersonal.seed = null;
      }
    }
    throw new Error('no identity key is stored for this org yet — create ' +
      'one from the getting-started flow first');
  }

  // D13 — the certificate subject is the ACTOR: the operator's per-org
  // persona, HKDF-derived from the PERSONAL root at the moment of unlock
  // and never stored. The authority ledger's fold authorizes
  // cert.subject.id, so once an org is founded a random browser label
  // authorizes nothing. Resolution is best-effort by design: an unfounded
  // ledger, a missing personal identity, or a passphrase that opens the
  // org armor but not the personal armor all return null and sign-on
  // falls back to the legacy label subject — signing on must never
  // regress for orgs that have no ledger yet.
  // Returns { subject, reason }: subject is null on any fallback, and
  // reason names WHY — the sanctioned degrades get stable names and
  // anything else keeps its message. A swallowed distinction here is how
  // the 2026-07-30 incident started (auto-i3syn); don't reintroduce it.
  async function _resolvePersonaSubject(orgQ, org, passphrase) {
    var heads;
    try {
      heads = await _fetchJson('/api/network/ledger/heads' + orgQ, org);
    } catch (e) {
      if (e && (e.status === 404 || e.status === 409)) {
        return { subject: null, reason: 'ledger-not-founded' };
      }
      return { subject: null,
               reason: 'unexpected:' + String((e && e.message) || e) };
    }
    if (!heads || typeof heads.genesis_id !== 'string') {
      return { subject: null, reason: 'ledger-not-founded' };
    }
    var personal;
    try {
      personal = await _fetchJson('/api/identity/personal');
    } catch (e) {
      if (e && e.status === 404) {
        return { subject: null, reason: 'no-personal-identity' };
      }
      return { subject: null,
               reason: 'unexpected:' + String((e && e.message) || e) };
    }
    if (!personal || !personal.armored_private_key) {
      return { subject: null, reason: 'no-personal-identity' };
    }
    var openedPersonal = null;
    try {
      openedPersonal = await openArmorWithPassword(
        personal.armored_private_key, passphrase);
    } catch (e) {
      // The entered passphrase opens the org armor but not the personal
      // armor — sign-on proceeds, publish authority will not.
      return { subject: null, reason: 'personal-armor-locked' };
    }
    try {
      var persona = await derivePersona(
        openedPersonal.seed, heads.genesis_id);
      // Subject KIND stays 'operator' on the rung-1 HTTP transport: the
      // registry's mutation gate 501s kind 'persona' ("rung-2: persona
      // subjects require viewer authn", registry/app.py) and the gwxfb
      // gate tests pin operator-kind certs carrying the persona in
      // subject.id. The kind upgrades to 'persona' when publish moves
      // onto the org tunnel (D19, auto-zudu9).
      return { subject: { kind: 'operator', id: persona.publicHex },
               reason: null };
    } catch (e) {
      return { subject: null,
               reason: 'unexpected:' + String((e && e.message) || e) };
    } finally {
      // I1: the personal seed follows the same lifecycle as the org root
      // seed — zeroed before this function returns, never stored.
      if (openedPersonal && openedPersonal.seed) {
        openedPersonal.seed.fill(0);
        openedPersonal.seed = null;
      }
    }
  }

  // Like _fetchJson but a 404 reads as "not configured" → null. Used for
  // the OPTIONAL registry binding: unlocking a key is a local act and
  // must not require the org to have registered with any registry (the
  // sovereign model — auto.network is a broker, not part of sign-in).
  async function _fetchJsonOrNull(url, org) {
    var resp = await _transport.fetch(
      url, org ? { headers: { 'X-Graph-Org': org } } : undefined);
    if (resp.status === 404) return null;
    if (!resp.ok) {
      var detail = '';
      try { detail = (await resp.json()).error || ''; } catch (e) { /* ignore */ }
      throw new Error(detail || ('request failed: ' + url + ' → ' + resp.status));
    }
    return resp.json();
  }

  // PERSONA-SIGNED serving credential (revision 3, auto-55vwi,
  // graph://da0dd9fb-e75): the persona signs the registry certificate and
  // the dns01 certificate over one fresh serving child. There is NO viewer
  // certificate — viewers verify the per-link channel key from the link
  // fragment (graph://807b4e11-3e9). The org root is never opened here,
  // which is what lets any MEMBER provision serving.
  async function _mintServeCredentialPersona(personaKey, orgUuid, personaPub) {
    var delegate = await crypto.subtle.generateKey(
      { name: 'Ed25519' }, true, ['sign', 'verify']);
    var childPub = bytesToHex(new Uint8Array(
      await crypto.subtle.exportKey('raw', delegate.publicKey)));
    var pkcs8 = new Uint8Array(
      await crypto.subtle.exportKey('pkcs8', delegate.privateKey));
    var privateKeyHex = bytesToHex(pkcs8.slice(16, 48));
    pkcs8.fill(0);

    var now = _nowS();
    var commonCert = {
      v: 1,
      child_pub: childPub,
      scope: ['tunnel:serve'],
      org: orgUuid,
      subject: { kind: 'persona', id: personaPub },
      not_before: now - NOT_BEFORE_SKEW_S,
      not_after: now + MAX_TTL_S,
    };
    var dns01Payload = Object.assign({}, commonCert, {
      scope: ['serve:dns-01'],
    });
    var registrySig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', personaKey,
      _domainBytes(CERT_DOMAIN, canonicalJson(commonCert)))));
    var dns01Sig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', personaKey,
      _domainBytes(CERT_DOMAIN, canonicalJson(dns01Payload)))));
    return {
      childPub: childPub,
      notAfter: commonCert.not_after,
      body: {
        cert: canonicalJson(Object.assign({}, commonCert, { sig: registrySig })),
        dns01_cert: canonicalJson(Object.assign({}, dns01Payload, { sig: dns01Sig })),
        persona_pub: personaPub,
        private_key: privateKeyHex,
      },
    };
  }

  // LEGACY root-signed mint — retained ONLY for the personal-org bootstrap
  // (fleet tunnel), which predates org personas; collaborative orgs mint
  // persona-signed above. auto-tmers owns retiring this path.
  async function _mintServeCredential(rootKey, orgUuid, personaPub) {
    // One fresh exportable serving key, certified twice for two different
    // disclosure contexts. The registry certificate names the org-scoped
    // persona; the viewer certificate names only its already-public child key.
    var delegate = await crypto.subtle.generateKey(
      { name: 'Ed25519' }, true, ['sign', 'verify']);
    var childPub = bytesToHex(new Uint8Array(
      await crypto.subtle.exportKey('raw', delegate.publicKey)));
    var pkcs8 = new Uint8Array(
      await crypto.subtle.exportKey('pkcs8', delegate.privateKey));
    var privateKeyHex = bytesToHex(pkcs8.slice(16, 48));
    pkcs8.fill(0);

    var now = _nowS();
    var commonCert = {
      v: 1,
      child_pub: childPub,
      scope: ['tunnel:serve'],
      org: orgUuid,
      not_before: now - NOT_BEFORE_SKEW_S,
      not_after: now + MAX_TTL_S,
    };
    var registryPayload = Object.assign({}, commonCert, {
      subject: { kind: 'persona', id: personaPub },
    });
    var viewerPayload = Object.assign({}, commonCert, {
      subject: { kind: 'operator', id: childPub },
    });
    var dns01Payload = Object.assign({}, commonCert, {
      scope: ['serve:dns-01'],
      subject: { kind: 'persona', id: personaPub },
    });
    var registrySig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', rootKey,
      _domainBytes(CERT_DOMAIN, canonicalJson(registryPayload)))));
    var viewerSig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', rootKey,
      _domainBytes(CERT_DOMAIN, canonicalJson(viewerPayload)))));
    var dns01Sig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', rootKey,
      _domainBytes(CERT_DOMAIN, canonicalJson(dns01Payload)))));
    return {
      childPub: childPub,
      notAfter: commonCert.not_after,
      body: {
        cert: canonicalJson(Object.assign({}, registryPayload, { sig: registrySig })),
        viewer_cert: canonicalJson(Object.assign({}, viewerPayload, { sig: viewerSig })),
        dns01_cert: canonicalJson(Object.assign({}, dns01Payload, { sig: dns01Sig })),
        private_key: privateKeyHex,
      },
    };
  }

  async function _postServeCredential(credential, orgSlug) {
    var headers = orgSlug ? { 'X-Graph-Org': orgSlug } : {};
    var body = Object.assign({ org: orgSlug || null }, credential.body);
    try {
      var resp = await _transport.fetch('/api/network/serve-cert', {
        method: 'POST',
        headers: Object.assign({ 'Content-Type': 'application/json' }, headers),
        body: JSON.stringify(body),
      });
      var result = await resp.json().catch(function () { return {}; });
      if (!resp.ok || result.ok === false) {
        throw new Error(result.error ||
          ('serve-cert provisioning was refused (' + resp.status + ')'));
      }
      return { childPub: credential.childPub, notAfter: credential.notAfter };
    } finally {
      credential.body.private_key = null; // JS strings cannot be zeroed; drop it.
      body.private_key = null;
    }
  }

  // Bring the PERSONAL identity online as its OWN auto.network org — the
  // "personal tunnel." A virgin system has zero collaborative orgs, but the
  // fleet is anchored on the personal root (its roster is root-signed, its
  // runtime cert is org=personal:<rootpub>), so the one tunnel it can always
  // serve on is its own. The registry registers principals, not "orgs": the
  // personal root registered as its own org yields a real org_uuid, and the
  // whole per-org serving stack then runs under it unchanged.
  //
  // Unlike provisionServeCert (which opens an ORG root sealed under an org-key
  // and names an org-scoped persona), both acts here are signed by the personal
  // root ALREADY OPEN at unlock — no org-key, no second passphrase — and the
  // registry cert names the personal root as its own persona subject (the
  // registry only requires a canonical pubkey there, not a folded persona).
  // Registration is idempotent (the registry hands back the UUID when the same
  // root re-registers), and the serve-cert is minted only when one is not
  // already provisioned, so re-running this each unlock is a cheap no-op once
  // the tunnel exists. The caller passes a fresh seed copy; this zeroes it at
  // import (I1).
  async function provisionPersonalNetworkIdentity(opts) {
    opts = opts || {};
    var seed = opts.personalRootSeed;
    var orgUuid = opts.orgUuid;
    var rootPub = opts.rootPub;
    // The subject the serving delegate names: the personal scope's persona,
    // which is the personal root itself (decision 2026-09-27: deterministic
    // across every machine of one identity), so the registry lets this tunnel
    // register personal Services' hosts (auto-8sdrr).
    var personaPub = opts.personaPub || rootPub;
    var serve = opts.serve !== false;   // a joiner registers but does not serve
    if (!(seed instanceof Uint8Array) || seed.length !== 32) {
      throw new Error('personalRootSeed must be a 32-byte Uint8Array');
    }
    if (typeof orgUuid !== 'string' || !orgUuid) {
      throw new Error('personal org uuid is required');
    }
    if (typeof rootPub !== 'string' || !/^[0-9a-f]{64}$/.test(rootPub)) {
      throw new Error('rootPub must be the canonical personal root pub');
    }
    if (typeof personaPub !== 'string' || !/^[0-9a-f]{64}$/.test(personaPub)) {
      throw new Error('personaPub must be a canonical persona pub');
    }
    var rootKey;
    try {
      rootKey = await _importRootKey(seed);
    } finally {
      seed.fill(0);                      // I1: root seed gone at import
    }
    try {
      // 1. Register the personal org (root-direct, self-signed; idempotent).
      var regEnv = await _signRootRequest(
        rootKey, rootPub, 'POST', '/v1/orgs',
        { org_uuid: orgUuid, root_pub: rootPub, recovery_policy: 'none' });
      await _postEnvelope('/api/network/register', null, regEnv);
      // 2. Provision the serving delegate — only the serving machine needs one,
      // and only when a usable one is not already in place.
      if (serve) {
        var status = await _fetchJsonOrNull('/api/network/serve-cert', null);
        // serve_cert_requirement is THE rule (required covers expiry, the
        // renewal window, a missing DNS-01 delegate and the persona re-mint).
        if (!status || status.required || status.status !== 'ok') {
          var credential = await _mintServeCredential(rootKey, orgUuid, personaPub);
          await _postServeCredential(credential, null);
        }
      }
    } finally {
      rootKey = null;                    // I1: last root reference dropped
    }
    return { orgUuid: orgUuid, served: serve };
  }

  // Cheap, read-only repair decision shared by ordinary organization sign-on
  // and the dashboard password-unlock hook.  It never opens a root key.
  async function _serveCredentialRepairState(orgSlug, binding) {
    if (!(binding && binding.org_uuid && binding.root_pub &&
          binding.registry_url)) {
      return { required: false, status: 'unregistered' };
    }
    var orgQ = orgSlug ? ('?org=' + encodeURIComponent(orgSlug)) : '';
    return await _fetchJson('/api/network/serve-cert' + orgQ, orgSlug);
  }

  // Renewing a serving credential needs that organization's ROOT key, because
  // the delegate is root-signed (see provisionServeCert). A personal sign-on
  // can do it without a second passphrase: the org root is not derived from the
  // persona -- both are siblings off the personal root -- but it is SEALED to a
  // KEM key derived from the personal root seed, so the seed this unlock is
  // already holding opens it via openSealedArmor.
  //
  // The cheap status check runs FIRST and needs no key at all, so the ordinary
  // sign-on -- every certificate still current -- opens no organization root.
  // A root is opened only for an organization actually due for renewal, and is
  // dropped at import.
  async function _renewServeCredential(slug, binding, personaPub, personalSeed,
                                       genesisId) {
    var state = await _serveCredentialRepairState(slug, binding);
    if (!state.required) {
      return { checked: true, renewed: false, rootOpened: false,
               status: state.status || 'ready' };
    }
    // PERSONA-SIGNED (auto-55vwi): the persona re-derives from the personal
    // seed this sign-on already holds and signs the credential itself. The
    // ORG ROOT IS NOT OPENED — serving provisioning is a member act now.
    var persona = await derivePersona(personalSeed, genesisId);
    var credential;
    try {
      credential = await _mintServeCredentialPersona(
        persona.signingKey, binding.org_uuid, persona.publicHex);
    } finally {
      persona.signingKey = null;
    }
    var posted = await _postServeCredential(credential, slug);
    return { checked: true, renewed: true, rootOpened: false, status: 'renewed',
             notAfter: posted.notAfter };
  }

  // The registry BINDING is a separate 30-day credential from the serving
  // certificate, with its own renewal — and it is the one that was silently
  // never wired to sign-on, so it drifted to expiry and the connector refused
  // to come up ("no live binding for org"). Renew once under this many days
  // remain, so a sign-on in the final stretch always refreshes it before it
  // dies rather than after.
  var BINDING_RENEW_BELOW_DAYS = 20;

  // A ROOT-DIRECT request envelope: signed by the org ROOT, no cert. The
  // registry accepts root-direct or a chain anchored at the org root; a
  // persona-signed session cert does NOT anchor there (D19), so binding
  // maintenance signs with the root the unlock already opens — never the
  // session key. Same shape as network-identity's signRegistration.
  async function _signRootRequest(rootKey, rootPubHex, method, path, payload) {
    var ts = _nowS();
    var signingInput = _domainBytes(REQUEST_DOMAIN, canonicalJson({
      v: 1, method: method.toUpperCase(), path: path, ts: ts,
      signer: rootPubHex, payload: payload,
    }));
    var sig = bytesToHex(await crypto.subtle.sign('Ed25519', rootKey, signingInput));
    return { v: 1, signer: rootPubHex, ts: ts, payload: payload, sig: sig };
  }

  // A MEMBER's binding renewal (auto-bs93h). The registry's renew accepts any
  // key that verifiably belongs to the organization, so a member node keeps
  // the binding alive without the founder: the persona certifies a fresh
  // key for a few minutes, and that key signs the heartbeat. The dashboard's
  // renew proxy attaches the membership rider (it holds the fold); the rider
  // is public proof, not authority. Nothing here outlives the call.
  var MEMBER_RENEW_CERT_TTL_S = 300;
  async function _signMemberRenewal(personaKey, personaPub, orgUuid) {
    var child = await crypto.subtle.generateKey(
      { name: 'Ed25519' }, false, ['sign', 'verify']);
    var childPub = bytesToHex(new Uint8Array(
      await crypto.subtle.exportKey('raw', child.publicKey)));
    var now = _nowS();
    var cert = {
      v: 1,
      child_pub: childPub,
      scope: ['registry:renew'],
      org: orgUuid,
      subject: { kind: 'persona', id: personaPub },
      not_before: now - NOT_BEFORE_SKEW_S,
      not_after: now + MEMBER_RENEW_CERT_TTL_S,
    };
    var certSig = bytesToHex(new Uint8Array(await crypto.subtle.sign(
      'Ed25519', personaKey, _domainBytes(CERT_DOMAIN, canonicalJson(cert)))));
    var envelope = await _signRootRequest(child.privateKey, childPub, 'POST',
      '/v1/orgs/' + orgUuid + '/renew', {});
    envelope.cert = canonicalJson(Object.assign({}, cert, { sig: certSig }));
    return envelope;
  }

  async function _postEnvelope(url, orgSlug, envelope) {
    var headers = { 'Content-Type': 'application/json' };
    if (orgSlug) headers['X-Graph-Org'] = orgSlug;
    var resp = await _transport.fetch(url, {
      method: 'POST', headers: headers,
      body: JSON.stringify({ org: orgSlug || null, envelope: envelope }),
    });
    var result = await resp.json().catch(function () { return {}; });
    if (!resp.ok || result.ok === false) {
      var err = new Error(result.error || ('request refused (' + resp.status + ')'));
      err.expired = !!result.expired;
      throw err;
    }
    return result;
  }

  function _isoSeconds(s) {
    var t = Date.parse(s);
    return Number.isFinite(t) ? Math.floor(t / 1000) : null;
  }

  // Keep the org's registry binding alive across its route authorization
  // window. A live-but-near-expiry binding is heartbeat-renewed (§4.2); an
  // ALREADY-EXPIRED one cannot be — the registry 410s a dead binding — so it
  // is reclaimed by a fresh root-direct registration (§4.1, atomic reclaim)
  // carrying the recovery policy the binding already declared. Both sign with
  // the org root when this personal unlock holds it; a member node with no
  // sealed root renews a live binding with its persona instead (auto-bs93h)
  // and leaves a lapsed one alone. Never disturbs sign-on:
  // the caller reports the outcome rather than failing the session.
  async function _maintainBinding(slug, binding, personalSeed, genesisId) {
    if (!(binding && binding.org_uuid && binding.root_pub && binding.registry_url)) {
      return { checked: false, action: 'unregistered' };
    }
    var expiry = _isoSeconds(binding.binding_expires_at);
    if (expiry === null) return { checked: true, action: 'no-expiry' };
    var now = _nowS();
    var expired = now >= expiry;
    if (!expired && (expiry - now) >= BINDING_RENEW_BELOW_DAYS * 86400) {
      return { checked: true, action: 'current',
               daysRemaining: Math.round((expiry - now) / 86400) };
    }
    var orgQ = slug ? ('?org=' + encodeURIComponent(slug)) : '';
    // A member node holds no org key: the route answers 404, not an error.
    var orgKey = await _fetchJsonOrNull('/api/network/org-key' + orgQ, slug);
    if (!orgKey || !orgKey.sealed_root_key) {
      // A member node (auto-bs93h): renew with this persona while the
      // binding is live. A lapsed binding still needs the root to reclaim.
      if (expired || !genesisId) {
        return { checked: true, action: 'no-sealed-org-key' };
      }
      var persona = await derivePersona(personalSeed, genesisId);
      try {
        var memberEnv = await _signMemberRenewal(
          persona.signingKey, persona.publicHex, binding.org_uuid);
        await _postEnvelope('/api/network/renew' + orgQ, slug, memberEnv);
      } finally {
        persona.signingKey = null;
      }
      return { checked: true, action: 'renewed', rootOpened: false };
    }
    var rootSeed = await openSealedArmor(orgKey, personalSeed);
    var rootKey;
    try {
      rootKey = await _importRootKey(rootSeed);
    } finally {
      rootSeed.fill(0);                    // I1: root seed gone at import
    }
    try {
      if (expired) {
        var policy = binding.recovery_policy || {};
        var regPayload = {
          org_uuid: binding.org_uuid, root_pub: binding.root_pub,
          recovery_policy: policy.mode || 'none',
        };
        if (policy.recovery_pub) regPayload.recovery_pub = policy.recovery_pub;
        var regEnv = await _signRootRequest(
          rootKey, binding.root_pub, 'POST', '/v1/orgs', regPayload);
        await _postEnvelope('/api/network/register' + orgQ, slug, regEnv);
        return { checked: true, action: 'reclaimed', rootOpened: true };
      }
      var renewEnv = await _signRootRequest(
        rootKey, binding.root_pub, 'POST',
        '/v1/orgs/' + binding.org_uuid + '/renew', {});
      await _postEnvelope('/api/network/renew' + orgQ, slug, renewEnv);
      return { checked: true, action: 'renewed', rootOpened: true };
    } finally {
      rootKey = null;                      // I1: last root reference dropped
    }
  }

  // A membership checkpoint keeps the registry's committed view of the org
  // roster current (auto-tmers, graph://da0dd9fb-e75). The server decides
  // locally (fold vs cached-adopted) and returns an UNSIGNED record; the
  // browser signs it — the org ROOT for a seq-0 seed or reset, opened from
  // the sealed key this unlock already holds exactly as _maintainBinding
  // does; the PERSONA for an advance — and POSTs it. It rides sign-on for the
  // same reason binding maintenance does: the seed needs the org root, an
  // advance needs the persona, and both are reachable from the live personal
  // seed. Non-fatal per org; it never disturbs the session.
  async function _publishMembershipCheckpoint(slug, binding, personaPub,
                                              personalSeed, genesisId) {
    var orgQ = slug ? ('?org=' + encodeURIComponent(slug)) : '';
    var decision = await _fetchJsonOrNull(
      '/api/network/membership-checkpoint/decision' + orgQ +
      '&persona=' + encodeURIComponent(personaPub) +
      '&genesis_id=' + encodeURIComponent(genesisId), slug);
    if (!decision || decision.ok !== true) {
      return { checked: true, action: 'unavailable' };
    }
    if (decision.action !== 'assemble') {
      // Not this persona's to publish (not a checkpointer, or one that
      // joined after the last checkpoint): adopt what the registry holds,
      // checked against this node's own ledger, so org sync can prove
      // membership under it.
      if (decision.action === 'not-checkpointer' || decision.action === 'not-eligible') {
        await _adoptRegistryCheckpoint(slug);
      }
      return { checked: true, action: decision.action };
    }
    if (decision.sign_with === 'root') {
      var probeKey = await _fetchJsonOrNull('/api/network/org-key' + orgQ, slug);
      if (!probeKey || !probeKey.sealed_root_key) {
        // A seed is due but this node holds no org root: a joiner. Adopt
        // the registry's checkpoint instead of trying to seed.
        var adopted = await _adoptRegistryCheckpoint(slug);
        return { checked: true, action: adopted ? 'adopted' : 'no-sealed-org-key' };
      }
    }
    var record = decision.record;
    var signingKey = null;
    var persona = null;
    var rootOpened = false;
    try {
      if (decision.sign_with === 'root') {
        var orgKey = await _fetchJson('/api/network/org-key' + orgQ, slug);
        if (!orgKey || !orgKey.sealed_root_key) {
          return { checked: true, action: 'no-sealed-org-key' };
        }
        var rootSeed = await openSealedArmor(orgKey, personalSeed);
        try {
          signingKey = await _importRootKey(rootSeed);
        } finally {
          rootSeed.fill(0);                  // I1: root seed gone at import
        }
        rootOpened = true;
        record.signer = binding.root_pub;    // a seed's signer is the bound root
      } else {
        persona = await derivePersona(personalSeed, genesisId);
        signingKey = persona.signingKey;     // record.signer is already this persona
      }
      // The signing input mirrors membership_commitment._signing_input BYTE
      // FOR BYTE: CHECKPOINT_DOMAIN + canonical_json(record without sig).
      var sig = bytesToHex(await crypto.subtle.sign(
        'Ed25519', signingKey,
        _domainBytes(CHECKPOINT_DOMAIN, canonicalJson(record))));
      record.sig = sig;
      await _postCheckpoint(record, slug);
      return { checked: true, action: 'published', seq: record.seq,
               signWith: decision.sign_with, rootOpened: rootOpened };
    } finally {
      signingKey = null;                      // I1
      if (persona) persona.signingKey = null; // I1
    }
  }

  // Phase 2: prepare the existing maintenance messages, with NO transport.
  async function prepareRootMaintenance(seed, organizations, runtime, personalServe) {
    var posts = [];
    async function rootKeyFor(entry) {
      var raw = await openSealedArmor(entry.org_key, seed);
      try { return await _importRootKey(raw); }
      finally { raw.fill(0); }
    }
    if (runtime && runtime.enabled && runtime.personal_org_uuid && (!runtime.org_uuid || runtime.serves)) {
      var key = await _importRootKey(seed);
      try {
        var registration = await _signRootRequest(key, runtime.personal_root_pub, 'POST', '/v1/orgs', {
          org_uuid: runtime.personal_org_uuid, root_pub: runtime.personal_root_pub, recovery_policy: 'none',
        });
        posts.push({ step: 'binding', url: '/api/network/register', body: { org: null, envelope: registration } });
        if (runtime.serves && (!personalServe || personalServe.status !== 'ok' || personalServe.required || personalServe.remint_required)) {
          // Subject = the personal scope's persona, the root itself (auto-8sdrr);
          // remint_required is the dashboard saying the stored delegate names
          // something else.
          var credential = await _mintServeCredential(key, runtime.personal_org_uuid,
            runtime.personal_persona_pub || runtime.personal_root_pub);
          posts.push({ step: 'serve-cert', url: '/api/network/serve-cert', body: Object.assign({ org: null }, credential.body) });
        }
      } catch (error) {
        posts.push({ step: 'binding', error: error.message || String(error) });
      } finally { key = null; }
    }
    for (var entry of organizations) {
      var slug = entry.slug;
      // The binding first (auto-4xgyi): a lapsed registration's reclaim must
      // reach the registry before this org's checkpoint and serving
      // credential, which the registry refuses (410) while it is expired.
      // Posted after them, the reclaim worked but this sign-on's
      // serve-cert was still refused, so recovery took a second sign-on.
      var expiry = _isoSeconds(entry.binding_expires_at);
      if (expiry !== null && expiry - _nowS() < BINDING_RENEW_BELOW_DAYS * 86400
          && entry.org_key && entry.org_key.sealed_root_key) {
        var bindingKey = null;
        try {
          bindingKey = await rootKeyFor(entry);
          var expired = expiry <= _nowS();
          var policy = entry.recovery_policy || {};
          var payload = expired ? { org_uuid: entry.org_uuid, root_pub: entry.root_pub,
            recovery_policy: policy.mode || 'none' } : {};
          if (expired && policy.recovery_pub) payload.recovery_pub = policy.recovery_pub;
          var envelope = await _signRootRequest(bindingKey, entry.root_pub, 'POST',
            expired ? '/v1/orgs' : '/v1/orgs/' + entry.org_uuid + '/renew', payload);
          posts.push({ step: 'binding', url: expired ? '/api/network/register' : '/api/network/renew', org: slug,
            body: { org: slug, envelope: envelope } });
        } catch (error) {
          posts.push({ step: 'binding', org: slug, error: error.message || String(error) });
        } finally { bindingKey = null; }
      } else if (expiry !== null && expiry > _nowS()
          && expiry - _nowS() < BINDING_RENEW_BELOW_DAYS * 86400
          && entry.genesis_id && entry.org_uuid) {
        // No sealed root here: renew as a member (auto-bs93h). A lapsed
        // binding is left alone; the registry refuses to renew a dead one.
        var renewPersona = null;
        try {
          renewPersona = await derivePersona(seed, entry.genesis_id);
          var memberEnvelope = await _signMemberRenewal(renewPersona.signingKey,
            renewPersona.publicHex, entry.org_uuid);
          posts.push({ step: 'binding', url: '/api/network/renew', org: slug,
            body: { org: slug, envelope: memberEnvelope } });
        } catch (error) {
          posts.push({ step: 'binding', org: slug, error: error.message || String(error) });
        } finally { if (renewPersona) renewPersona.signingKey = null; }
      }
      var cp = entry.checkpoint_work;
      if (cp) {
        var record = Object.assign({}, cp.record);
        var signer = null, persona = null;
        try {
          if (cp.sign_with === 'root') {
            signer = await rootKeyFor(entry);
            record.signer = entry.root_pub;
          } else {
            persona = await derivePersona(seed, entry.genesis_id);
            signer = persona.signingKey;
          }
          record.sig = bytesToHex(await crypto.subtle.sign('Ed25519', signer,
            _domainBytes(CHECKPOINT_DOMAIN, canonicalJson(record))));
          posts.push({ step: 'checkpoint', url: '/api/network/membership-checkpoint', org: slug,
            body: { org: slug, record: record } });
        } catch (error) {
          posts.push({ step: 'checkpoint', org: slug, error: error.message || String(error) });
        } finally { signer = null; if (persona) persona.signingKey = null; }
      }
      if (entry.serve_cert.required) {
        var servingPersona = null;
        try {
          servingPersona = await derivePersona(seed, entry.genesis_id);
          var serving = await _mintServeCredentialPersona(servingPersona.signingKey,
            entry.org_uuid, servingPersona.publicHex);
          posts.push({ step: 'serve-cert', url: '/api/network/serve-cert', org: slug,
            body: Object.assign({ org: slug }, serving.body) });
        } catch (error) {
          posts.push({ step: 'serve-cert', org: slug, error: error.message || String(error) });
        } finally { if (servingPersona) servingPersona.signingKey = null; }
      }
    }
    return posts;
  }

  async function _adoptRegistryCheckpoint(orgSlug) {
    try {
      var resp = await _transport.fetch('/api/network/membership-checkpoint/adopt', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ org: orgSlug || null }),
      });
      var result = await resp.json().catch(function () { return {}; });
      return resp.ok && result.ok === true;
    } catch (e) { return false; }
  }

  async function _postCheckpoint(record, orgSlug) {
    var headers = { 'Content-Type': 'application/json' };
    if (orgSlug) headers['X-Graph-Org'] = orgSlug;
    var resp = await _transport.fetch('/api/network/membership-checkpoint', {
      method: 'POST', headers: headers,
      body: JSON.stringify({ org: orgSlug || null, record: record }),
    });
    var result = await resp.json().catch(function () { return {}; });
    if (!resp.ok || result.ok === false) {
      throw new Error(result.error || ('checkpoint refused (' + resp.status + ')'));
    }
    return result;
  }

  // The ONE unlock. Sign-on is personal, so the only armor it opens is the
  // personal root armor — no organization's key is fetched, and none is
  // decrypted. Every persona below comes out of this single seed.
  async function _openPersonalRoot(passphrase) {
    var personal;
    try {
      personal = await _fetchJson('/api/identity/personal');
    } catch (e) {
      if (e && e.status === 404) {
        throw new Error('signing on is a personal act, but no personal ' +
          'identity is stored on this node — set one up from the ' +
          'getting-started flow first');
      }
      throw e;
    }
    if (!personal || !personal.armored_private_key) {
      throw new Error('signing on is a personal act, but no personal ' +
        'identity is stored on this node — set one up from the ' +
        'getting-started flow first');
    }
    var opened = await openArmorWithPassword(personal.armored_private_key, passphrase);
    return {
      seed: opened.seed,
      rootPub: opened.rootPub || personal.root_pub || null,
    };
  }

  // Which organizations this unlock covers. An explicit list (opts.orgs, or
  // the single-organization opts.org) restricts it; otherwise every
  // organization this node knows about is considered, and the ones with no
  // founded ledger fall out below.
  async function _signOnOrgSlugs(opts) {
    if (Array.isArray(opts.orgs) && opts.orgs.length) return opts.orgs.slice();
    if (opts.org) return [opts.org];
    var listing = await _fetchJson('/api/orgs');
    var rows = (listing && listing.orgs) || [];
    var slugs = [];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i] || {};
      var slug = (row.org && row.org.slug) || row.slug;
      if (typeof slug === 'string' && slug && slugs.indexOf(slug) === -1) {
        slugs.push(slug);
      }
    }
    return slugs;
  }

  // §1d trigger 2 — OPPORTUNISTIC REFRESH, evaluated PER ORGANIZATION under
  // the one unlock. Nothing expires on a clock: this asks the organization
  // how long its interval is and how long it has been, and fires only when
  // the interval has elapsed. The interval is an organization setting (a
  // policy dial), so an organization that publishes none is not evaluated.
  //
  // Firing is delegated to the `rekey` adapter, which runs while the
  // personal root is still open — §1d's re-keys all need the root, which is
  // exactly why they belong at a login. `deriveSeed` is the adapter's only
  // access to root-derived material and stops working the moment sign-on
  // returns; the raw personal seed never leaves this module.
  async function _evaluateRekey(entry, deriveSeed) {
    var orgQ = entry.orgSlug ? ('?org=' + encodeURIComponent(entry.orgSlug)) : '';
    var policy;
    try {
      policy = await _fetchJsonOrNull(
        '/api/network/rekey-policy' + orgQ, entry.orgSlug);
    } catch (e) {
      return { evaluated: false, fired: false, reason: 'policy-unreadable' };
    }
    if (!policy || typeof policy.interval_seconds !== 'number' ||
        policy.interval_seconds <= 0) {
      return { evaluated: false, fired: false, reason: 'no-interval-configured' };
    }
    var last = typeof policy.last_rekey_at === 'number'
      ? policy.last_rekey_at : null;
    // Surface the ELAPSED time, never the configured interval (§1d): the
    // interval is agent-writable, the elapsed time is a measured fact.
    var elapsed = last === null ? null : Math.max(0, _nowS() - last);
    var due = elapsed === null || elapsed >= policy.interval_seconds;
    var decision = {
      evaluated: true, fired: false, due: due, elapsedSeconds: elapsed,
      reason: due ? 'interval-elapsed' : 'interval-not-elapsed',
    };
    if (!due) return decision;
    if (typeof _rekey !== 'function') {
      decision.reason = 'no-rekey-adapter';
      return decision;
    }
    try {
      var result = await _rekey({
        orgSlug: entry.orgSlug,
        genesisId: entry.genesisId,
        org: entry.org,
        personaPub: entry.personaPub,
        reason: 'OPPORTUNISTIC',
        deriveSeed: deriveSeed,
      });
      decision.fired = true;
      decision.result = result === undefined ? null : result;
    } catch (e) {
      // One organization's re-key failing does not un-sign-on the others,
      // and does not cost the operator a second passphrase entry.
      decision.reason = 'rekey-failed:' + String((e && e.message) || e);
    }
    return decision;
  }

  // ONE personal unlock → one persona per organization → one session record.
  //
  // The personal root opens exactly once, at the top. Each organization's
  // persona is derived from that seed with its genesis_id, signs a
  // delegation certificate over the shared non-extractable session key, and
  // is dropped. The organization root key is never fetched and never
  // decrypted (the removed `_openOrgRoot(orgKey, passphrase)` sign-on path).
  async function signOn(passphrase, opts) {
    opts = opts || {};
    var ttl = _sessionTtl(opts);
    var slugs = await _signOnOrgSlugs(opts);
    var opened = await _openPersonalRoot(passphrase);
    return _signOnWithOpenedRoot(opened, slugs, ttl, opts);
  }

  // The SAME sign-on from a personal root the caller has already opened —
  // by the shared factor-aware unlock (ceremony/open-root.js: password,
  // passkey, or both, as the armor requires). This is what lets an approval
  // sheet stop owning a password field: it opens the root with the common
  // control and signs on with the seed. The caller's buffer is copied and
  // the copy dies in the same finally as the password path's seed; the
  // caller zeroes its own.
  async function signOnWithRootSeed(personalRootSeed, rootPub, opts) {
    opts = opts || {};
    if (!(personalRootSeed instanceof Uint8Array) || personalRootSeed.length !== 32) {
      throw new Error('personalRootSeed must be a 32-byte Uint8Array');
    }
    var ttl = _sessionTtl(opts);
    var slugs = await _signOnOrgSlugs(opts);
    var opened = {
      seed: new Uint8Array(personalRootSeed),
      rootPub: typeof rootPub === 'string' && rootPub ? rootPub : null,
    };
    return _signOnWithOpenedRoot(opened, slugs, ttl, opts);
  }

  function _sessionTtl(opts) {
    var ttl = opts.ttlSeconds || DEFAULT_TTL_S;
    if (typeof ttl !== 'number' || !Number.isSafeInteger(ttl) ||
        ttl < MIN_TTL_S || ttl > MAX_TTL_S) {
      throw new Error('session TTL must be between 1 minute and 30 days');
    }
    return ttl;
  }

  async function _signOnWithOpenedRoot(opened, slugs, ttl, opts) {
    var sessionKeys = await crypto.subtle.generateKey(
      { name: 'Ed25519' }, false, ['sign', 'verify']);
    var sessionPub = bytesToHex(
      await crypto.subtle.exportKey('raw', sessionKeys.publicKey));

    var orgs = {};
    var reports = [];
    var skipped = [];
    var orgRootsOpened = 0;
    var rekeys = {};
    var seedDropped = false;
    try {
      // Bound to the live seed, and only to it: the closure stops answering
      // as soon as the finally below zeroes the buffer.
      var deriveSeed = async function (info) {
        if (seedDropped || !opened.seed) {
          throw new Error('the personal root is closed — derive during sign-on');
        }
        var persona = await derivePersona(opened.seed, info);
        return persona;
      };

      for (var i = 0; i < slugs.length; i++) {
        var slug = slugs[i];
        var slugQ = '?org=' + encodeURIComponent(slug);
        if (slug === 'personal') {
          // Same certificate and session key; personal authority is the
          // bound root, not membership in an invented personal ledger.
          var personalBinding = await _fetchJson('/api/network/binding' + slugQ, slug);
          if (!personalBinding.org_uuid || personalBinding.root_pub !== opened.rootPub) {
            throw new Error('Personal binding does not match this identity.');
          }
          var personalNow = _nowS();
          var personalPayload = {
            v: 1, child_pub: sessionPub, scope: ['link:publish', 'link:revoke'],
            org: personalBinding.org_uuid,
            subject: { kind: 'operator', id: opened.rootPub },
            not_before: personalNow - NOT_BEFORE_SKEW_S, not_after: personalNow + ttl,
          };
          var personalKey = await _importRootKey(opened.seed);
          var personalSignature;
          try {
            personalSignature = bytesToHex(await crypto.subtle.sign(
              'Ed25519', personalKey, _domainBytes(CERT_DOMAIN, canonicalJson(personalPayload))));
          } finally { personalKey = null; }
          var personalWire = canonicalJson(Object.assign({}, personalPayload, { sig: personalSignature }));
          orgs[personalBinding.org_uuid] = {
            genesisId: null, org: personalBinding.org_uuid, orgSlug: slug,
            personaPub: opened.rootPub, rootPub: opened.rootPub,
            certWire: personalWire, registryUrl: personalBinding.registry_url, rekeyedAt: null,
          };
          reports.push({
            orgSlug: slug, genesisId: null, org: personalBinding.org_uuid,
            personaPub: opened.rootPub, certWire: personalWire,
            notAfter: personalPayload.not_after, rekey: { fired: false },
          });
          continue;
        }
        var heads = null;
        try {
          heads = await _fetchJsonOrNull('/api/network/ledger/heads' + slugQ, slug);
        } catch (e) {
          skipped.push({ orgSlug: slug, reason: 'ledger-unreadable' });
          continue;
        }
        // §2: no genesis ⇒ no persona. An unfounded organization is
        // reported, never signed on under a stand-in browser label.
        if (!heads || typeof heads.genesis_id !== 'string') {
          skipped.push({ orgSlug: slug, reason: 'ledger-not-founded' });
          continue;
        }
        var genesisId = heads.genesis_id;
        if (orgs[genesisId]) continue;

        var persona = await derivePersona(opened.seed, genesisId);
        var binding = await _fetchJsonOrNull('/api/network/binding' + slugQ, slug);
        var bound = !!(binding && binding.org_uuid && binding.root_pub &&
                       binding.registry_url);
        // The registry binding is OPTIONAL — a sovereign organization that
        // never registered with a broker still signs on. Bound, its coordinates
        // pin the entry; unbound, the genesis_id is the organization's name.
        var orgId = bound ? binding.org_uuid : genesisId;

        var now = _nowS();
        var certPayload = {
          v: 1,
          child_pub: sessionPub,
          scope: SESSION_SCOPES.slice(),
          org: orgId,
          // The ACTOR: this organization's persona public key. Subject KIND
          // stays 'operator' — the settled rung-1 representation the fold
          // gate authorizes (registry/app.py 501s kind 'persona'); the
          // persona rides in subject.id. It upgrades to 'persona' when
          // publish moves onto the org tunnel (D19, auto-zudu9).
          subject: { kind: 'operator', id: persona.publicHex },
          not_before: now - NOT_BEFORE_SKEW_S,
          not_after: now + ttl,
        };
        // The PERSONA signs it. That is what makes the chain resolve to a
        // member persona (§7) without the org root, and it moves the chain's
        // anchor from the org root public key to the persona public key.
        //
        // KNOWN CONSEQUENCE, deliberately not fixed here: the rung-1 HTTP
        // gates still anchor chains at the org root — registry/app.py's
        // _authorize and the dashboard's _verify_local_publish_authority
        // both call verify_chain(cert, <org root>), so they refuse this
        // certificate. Moving those anchors to the acting persona (and
        // checking that persona in the fold, which both already do) is the
        // D19 / auto-zudu9 work of putting publish on the org tunnel, not
        // this ceremony's.
        var sigBytes = await crypto.subtle.sign(
          'Ed25519', persona.signingKey,
          _domainBytes(CERT_DOMAIN, canonicalJson(certPayload)));
        var certWire = canonicalJson(
          Object.assign({}, certPayload, { sig: bytesToHex(sigBytes) }));
        persona.signingKey = null;

        var entry = {
          genesisId: genesisId,
          org: orgId,
          orgSlug: slug,
          personaPub: persona.publicHex,
          certWire: certWire,
          registryUrl: bound ? binding.registry_url : null,
          rootPub: bound ? binding.root_pub : null,
          rekeyedAt: null,
        };
        var rekey = await _evaluateRekey(entry, deriveSeed);
        if (rekey.fired) entry.rekeyedAt = _nowS();
        orgs[genesisId] = entry;
        rekeys[genesisId] = rekey;

        // Sign-on consumes the same ordered maintenance as root unlock.
        // Each step still reports failures without costing the session.
        var serve = { checked: false, renewed: false, status: 'skipped' };
        var bindingMaint = { checked: false, action: 'skipped' };
        var checkpoint = { checked: false, action: 'skipped' };
        if (bound) {
          var outcomes = await _reconcileOrgUnderRoot({
            slug: slug, binding: binding, heads: heads, genesisId: genesisId,
            persona: persona, seed: opened.seed, deriveSeed: deriveSeed,
            rekeyResult: rekey,
          });
          for (var outcome of outcomes) {
            var value = outcome.ok ? outcome.result : {
              checked: true, renewed: false, status: 'failed',
              action: 'failed', error: outcome.error,
            };
            if (value && value.rootOpened) orgRootsOpened += 1;
            if (outcome.step === 'serve-cert') serve = value;
            if (outcome.step === 'binding') bindingMaint = value;
            if (outcome.step === 'checkpoint') checkpoint = value;
          }
        }

        reports.push({
          orgSlug: slug, genesisId: genesisId, org: orgId,
          personaPub: persona.publicHex, notAfter: certPayload.not_after,
          certWire: certWire, registryUrl: entry.registryUrl, rekey: rekey,
          serveCert: serve, binding: bindingMaint, checkpoint: checkpoint,
        });
      }
      // First publication needs runtime activation in this SAME root opening.
      // Collect targets only after organization maintenance has provisioned
      // serving; collecting earlier silently omits a newly registered org.
      if (opts.requireServingRuntime) {
        if (!opts.org || !reports.some(report => report.orgSlug === opts.org)) {
          throw new Error('Serving runtime requires a signed-on organization.');
        }
        var servingState = await _fetchJson(
          '/api/network/serve-cert?org=' + encodeURIComponent(opts.org), opts.org);
        if (servingState.status !== 'ok') {
          throw new Error('Organization serving setup did not complete. The link has not been published.');
        }
        // The SAME mint the sign-on uses (fleet-enrollment.js
        // fleetRuntimePost); there is no second copy of it anywhere.
        var rc = await _fetchJson('/api/fleet/runtime');
        if (!rc.enabled) throw new Error('Machine runtime is not ready.');
        if (opts.org === 'personal' && (!rc.org_uuid || !rc.serves)) {
          throw new Error('Personal serving runtime is not ready.');
        }
        if (opts.org !== 'personal' && !(rc.serving_orgs || []).some(function (t) { return t.scope === opts.org; })) {
          throw new Error('Organization is missing from runtime preparation.');
        }
        var frc = await import('./ceremony/fleet-enrollment.js');
        var fleetPost = await frc.fleetRuntimePost(opened.seed, rc);
        var armResp = await _transport.fetch(fleetPost.url, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(fleetPost.body),
        });
        var armResult = await armResp.json().catch(function () { return {}; });
        if (!armResp.ok || armResult.ok === false) {
          throw new Error(armResult.error || ('runtime activation refused (' + armResp.status + ')'));
        }
      }
    } finally {
      // I1: the personal root plaintext dies here, whatever happened above.
      seedDropped = true;
      if (opened.seed) { opened.seed.fill(0); opened.seed = null; }
    }

    if (!reports.length) {
      throw new Error('this personal identity belongs to no organization ' +
        'with a founded ledger — found or join one first');
    }

    var session = await _installSession({
      key: sessionKeys.privateKey,
      personalRootPub: opened.rootPub,
      createdAt: _nowS(),
      orgs: orgs,
    });
    return {
      sessionPub: sessionPub,
      personalRootPub: session.personalRootPub,
      orgs: reports,
      skipped: skipped,
      diagnostics: {
        personalRootDropped: seedDropped,
        extractable: sessionKeys.privateKey.extractable,
        // Zero on an ordinary unlock: a root is opened only for an org whose
        // serving certificate was actually due, and never to sign on.
        orgRootsOpened: orgRootsOpened,
        personaCount: reports.length,
        rekeyedOrgs: reports.filter(function (r) { return r.rekey.fired; })
          .map(function (r) { return r.orgSlug; }),
        serveCertsRenewed: reports
          .filter(function (r) { return r.serveCert && r.serveCert.renewed; })
          .map(function (r) { return r.orgSlug; }),
        serveCertsFailed: reports
          .filter(function (r) {
            return r.serveCert && r.serveCert.checked && !r.serveCert.renewed &&
              r.serveCert.status !== 'ready' && r.serveCert.status !== 'unregistered';
          })
          .map(function (r) {
            return { org: r.orgSlug, status: r.serveCert.status,
                     error: r.serveCert.error || null };
          }),
        membershipCheckpointsPublished: reports
          .filter(function (r) { return r.checkpoint && r.checkpoint.action === 'published'; })
          .map(function (r) {
            return { org: r.orgSlug, seq: r.checkpoint.seq,
                     signWith: r.checkpoint.signWith };
          }),
        membershipCheckpointsFailed: reports
          .filter(function (r) { return r.checkpoint && r.checkpoint.action === 'failed'; })
          .map(function (r) {
            return { org: r.orgSlug, error: r.checkpoint.error || null };
          }),
        // A 'unavailable' means the decision endpoint 404'd (or was
        // unreachable) — the maintenance call silently did nothing. Surface it
        // so a routing/path regression is visible in the sign-on report rather
        // than swallowed (the 2026-09-07 seed-mint no-op was invisible here).
        membershipCheckpointsUnavailable: reports
          .filter(function (r) { return r.checkpoint && r.checkpoint.action === 'unavailable'; })
          .map(function (r) { return r.orgSlug; }),
      },
    };
  }

  // Explicit serving-credential provisioning seam used by focused tests,
  // recovery tooling, and repairServeCredential(). Normal production repair
  // is reached from both organization sign-on and password-backed dashboard
  // unlock. Each first performs the cheap status check and signs a replacement
  // only when required.
  //
  // The delegate is ROOT-signed: a 30-day serving TTL cannot nest inside the
  // 24h session cert, so a session-key sub-delegate will not do. It signs the
  // SAME properties idkit's issue_cert does — {v, child_pub,
  // scope:['tunnel:serve'], org, subject, not_before, not_after} over
  // CERT_DOMAIN — with the org ROOT, decrypted from the armor with the same
  // approve password and zeroed the instant it is imported (I1).
  //
  // The signed subject is the current organization-scoped persona.  Serving
  // has no legacy browser-label fallback: without the personal armor and the
  // immutable ledger genesis there is no safe routing identity to mint.
  //
  // Its key is the ONE key this system exports: unlike the session key
  // (extractable:false, browser-only), the serving delegate's private half is
  // exported and POSTed to /api/network/serve-cert, because the unattended
  // connector subprocess must sign SERVER_HELLO with it. The server re-verifies
  // the chain to the org's OWN bound root before storing the key 0600.
  async function provisionServeCert(passphrase, opts) {
    // PERSONA-SIGNED (auto-55vwi, graph://da0dd9fb-e75): serving is a member
    // act. The passphrase opens the PERSONAL armor, the persona derives from
    // it, and the persona signs the credential. The org root and the org-key
    // setting are not consulted — a member with no org armor provisions
    // serving exactly like the owner.
    opts = opts || {};
    var orgUuid = opts.orgUuid;
    if (!orgUuid) throw new Error('serve-cert provisioning requires the org uuid');
    var orgSlug = opts.org || null;
    var orgQ = orgSlug ? ('?org=' + encodeURIComponent(orgSlug)) : '';

    var heads = await _fetchJsonOrNull('/api/network/ledger/heads' + orgQ, orgSlug);
    if (!heads || typeof heads.genesis_id !== 'string') {
      throw new Error('this org has no founded ledger — serving needs a persona');
    }
    var personal = await _fetchJson('/api/identity/personal');
    if (!personal || !personal.armored_private_key) {
      throw new Error('no personal identity is stored on this dashboard');
    }
    var openedPersonal = await openArmorWithPassword(
      personal.armored_private_key, passphrase);
    var persona = null;
    try {
      persona = await derivePersona(openedPersonal.seed, heads.genesis_id);
    } finally {
      openedPersonal.seed.fill(0); openedPersonal.seed = null;  // I1
    }
    try {
      var credential = await _mintServeCredentialPersona(
        persona.signingKey, orgUuid, persona.publicHex);
      return await _postServeCredential(credential, orgSlug);
    } finally {
      persona.signingKey = null;
    }
  }

  // Opportunistic maintenance after an ordinary password-backed dashboard
  // unlock.  The common path performs only two local reads (binding + status)
  // and returns.  Root decryption and signing happen only when the stored
  // serving credential is missing, expired, or has the obsolete schema.
  async function repairServeCredential(passphrase, opts) {
    opts = opts || {};
    var orgSlug = opts.org || null;
    var orgQ = orgSlug ? ('?org=' + encodeURIComponent(orgSlug)) : '';
    var binding = await _fetchJsonOrNull(
      '/api/network/binding' + orgQ, orgSlug);
    var state = await _serveCredentialRepairState(orgSlug, binding);
    if (!state.required) {
      return {
        checked: true,
        repaired: false,
        status: state.status || 'ready',
        daysRemaining: state.days_remaining === undefined
          ? null : state.days_remaining,
      };
    }
    await provisionServeCert(passphrase, {
      org: orgSlug,
      orgUuid: binding.org_uuid,
    });
    return {
      checked: true, repaired: true, status: state.status || 'required',
      daysRemaining: state.days_remaining === undefined
        ? null : state.days_remaining,
    };
  }

  // EVERY organization's serving credential, from one unlock.
  //
  // repairServeCredential covers exactly one organization -- the one named in
  // opts.org, or the caller's default. An unlock that calls it once therefore
  // maintains one organization and silently leaves every other one to expire,
  // which is how two of three drifted to within days of expiry while the
  // third stayed healthy. The unlock holds the personal seed, and the seed
  // opens every organization's sealed root, so there is no reason to stop at
  // the first.
  //
  // Per organization, and non-fatal: a registry that is down for one must not
  // cost the others their renewal, and none of it may disturb an unlock that
  // has already granted access.
  async function repairAllServeCredentials(passphrase, opts) {
    opts = opts || {};
    var slugs = await _signOnOrgSlugs(opts);
    var repaired = [];
    var failed = [];
    var ready = [];
    var bindings = [];
    // The registry BINDING is maintained on this same password unlock, not
    // only on a full auto.network sign-on — the gap that let it drift to
    // expiry while serving certs stayed fresh. The org root each heartbeat or
    // reclaim needs is sealed to the personal seed, so open it once here; the
    // per-org check is cheap and opens nothing further when nothing is due.
    var personal = null;
    try { personal = await _openPersonalRoot(passphrase); }
    catch (e) { personal = null; }
    try {
      for (var i = 0; i < slugs.length; i++) {
        var slug = slugs[i];
        try {
          var result = await repairServeCredential(passphrase, { org: slug });
          var label = result.daysRemaining === null ||
                      result.daysRemaining === undefined
            ? slug : (slug + ' (' + result.daysRemaining + 'd)');
          if (result.repaired) repaired.push(label);
          else ready.push(label);
        } catch (e) {
          failed.push({ org: slug, error: (e && e.message) || String(e) });
        }
        if (personal && personal.seed) {
          try {
            var binding = await _fetchJsonOrNull(
              '/api/network/binding?org=' + encodeURIComponent(slug), slug);
            var bm = await _maintainBinding(slug, binding, personal.seed);
            bindings.push({ org: slug, action: bm.action });
          } catch (e) {
            bindings.push({ org: slug, action: 'failed',
                            error: (e && e.message) || String(e) });
          }
        }
      }
    } finally {
      if (personal && personal.seed) { personal.seed.fill(0); personal.seed = null; }
    }
    return { repaired: repaired, ready: ready, failed: failed, bindings: bindings };
  }

  // Passkey root unlock reaches the same maintenance without a password. The
  // WebAuthn PRF has already opened the personal root, so consume a fresh seed
  // copy directly and use the same sealed-org-root renewal primitives as
  // ordinary sign-on. The caller's buffer is always zeroed here.
  // ── The per-org root-authority step registry ────────────────────────────
  //
  // The STRICT list of what happens to one organization while the personal
  // root is warm. Each step is atomic, idempotent, self-gates on the authority
  // it needs (its run may skip and return a benign result), and is ISOLATED:
  // _reconcileOrgUnderRoot runs each in its own try/catch, so one step failing
  // can never skip another. A step that needs a prior step's OUTPUT reads it
  // from ctx (a precondition), never inherits its exception. New root-warm
  // per-org work is added HERE, as a named step — not hand-wired into one
  // unlock path where it silently misses the others (the bug this replaces).
  //
  // Each step declares `when(ctx)` — a KNOW-FIRST precondition answered from
  // the unlock plan already in hand (ctx.plan), with NO network call of its
  // own. A step whose precondition is false is not attempted at all: it never
  // fetches, never signs, and never reports a failure for work it was never
  // entitled to do. Publishing a checkpoint is the case that forced this —
  // it is rare, most personas may not do it at all, and it is meaningless for
  // a local store, so asking the server about it once per org per unlock was
  // both noise and a source of alarming non-failures.
  //
  // NO PLAN, NO GATE: when the plan is absent (an older server, the mock, a
  // failed prefetch) every `when` returns run, and each step falls back to the
  // probe it has always done. The plan can therefore only ever SKIP work that
  // was going to decline itself anyway — it can never invent work, and it can
  // never make an unlock do less than it did before it existed.
  //
  // ctx: { slug, binding, heads, genesisId, persona, seed, deriveSeed, plan }
  function _run() { return { run: true }; }
  function _skip(reason) { return { run: false, reason: reason }; }

  var _ORG_ROOT_STEPS = [
    { name: 'rekey',
      when: function (ctx) {
        var r = ctx.plan && ctx.plan.rekey;
        if (!r) return _run();
        return r.due ? _run() : _skip(r.reason || 'not-due');
      },
      run: function (ctx) {
        if (ctx.rekeyResult) return ctx.rekeyResult;
        return _evaluateRekey(
          { orgSlug: ctx.slug, genesisId: ctx.genesisId,
            org: ctx.binding.org_uuid, personaPub: ctx.persona.publicHex },
          ctx.deriveSeed);
      } },
    { name: 'binding',
      // Cheap and self-gating: _maintainBinding compares the expiry it was
      // handed and opens nothing unless the binding is actually near death.
      when: _run,
      run: function (ctx) {
        return _maintainBinding(ctx.slug, ctx.binding, ctx.seed, ctx.genesisId);
      } },
    { name: 'checkpoint',
      when: function (ctx) {
        var p = ctx.plan;
        if (!p) return _run();
        // Three independent reasons not to attempt one, all knowable up front:
        if (!p.committed_membership_org) return _skip('not-a-committed-org');
        var c = p.checkpoint || {};
        if (!c.needed) return _skip('up-to-date');
        var pubs = c.checkpointer_pubs || [];
        if (pubs.indexOf(ctx.persona.publicHex) === -1) {
          return _skip('not-checkpointer');
        }
        return _run();
      },
      run: function (ctx) {
        return _publishMembershipCheckpoint(
          ctx.slug, ctx.binding, ctx.persona.publicHex, ctx.seed, ctx.genesisId);
      } },
    // A fresh persona credential is accepted only after the registry has
    // adopted membership. All root-unlock callers use this ordering.
    { name: 'serve-cert',
      when: function (ctx) {
        var s = ctx.plan && ctx.plan.serve_cert;
        if (!s) return _run();
        return s.required ? _run() : _skip('current');
      },
      run: function (ctx) {
        return _renewServeCredential(
          ctx.slug, ctx.binding, ctx.persona.publicHex, ctx.seed, ctx.genesisId);
      } },
  ];

  async function _reconcileOrgUnderRoot(ctx) {
    var steps = [];
    for (var s = 0; s < _ORG_ROOT_STEPS.length; s++) {
      var def = _ORG_ROOT_STEPS[s];
      var gate = { run: true };
      try {
        if (def.when) gate = def.when(ctx) || { run: true };
      } catch (e) {
        // A precondition that cannot be evaluated must not silently cancel
        // the step — fall back to running it, which self-gates as it always
        // did. Failing OPEN here is the safe direction: the cost is one
        // redundant probe, where failing closed is skipped maintenance.
        gate = { run: true };
      }
      if (!gate.run) {
        steps.push({ step: def.name, ok: true, skipped: true,
                     reason: gate.reason || 'not-needed' });
        continue;
      }
      try {
        var result = await def.run(ctx);
        steps.push({ step: def.name, ok: true, result: result });
      } catch (e) {
        steps.push({ step: def.name, ok: false,
                     error: (e && e.message) || String(e) });
      }
    }
    return steps;
  }

  // ONE round-trip for the whole ceremony's to-do list. Fetched BEFORE the
  // per-org loop (and cheap enough to prefetch on the signing page's first
  // load) so no step has to ask the server whether it applies. A failure is
  // never fatal: null means every step falls back to its own probe.
  async function _fetchUnlockPlan(slugs) {
    if (!slugs || !slugs.length) return null;
    try {
      var body = await _fetchJsonOrNull(
        '/api/network/unlock-plan?orgs=' +
        encodeURIComponent(slugs.join(',')), null);
      return (body && body.ok === true && body.plan) ? body.plan : null;
    } catch (e) {
      return null;
    }
  }

  async function repairAllServeCredentialsWithRootSeed(personalRootSeed, opts) {
    opts = opts || {};
    if (!(personalRootSeed instanceof Uint8Array) || personalRootSeed.length !== 32) {
      throw new Error('personalRootSeed must be a 32-byte Uint8Array');
    }
    var repaired = [], ready = [], failed = [], bindings = [];
    var checkpoints = [], rekeys = [], orgs = [];
    try {
      var slugs = await _signOnOrgSlugs(opts);
      // The whole ceremony's to-do list, in one call, before any org is
      // touched. opts.plan lets a page that already prefetched it on first
      // load hand it in, so the unlock itself makes zero preparatory calls.
      var plan = opts.plan || await _fetchUnlockPlan(slugs);
      for (var i = 0; i < slugs.length; i++) {
        var slug = slugs[i];
        try {
          // THE PLAN ALREADY CARRIES BOTH OF THESE. It is computed from the
          // same binding row and the same ledger store these two endpoints
          // read, so fetching them again per org asked the server to repeat
          // work it had already done and reported. Sourcing them from the plan
          // removes two round-trips PER ORG from every unlock.
          var entry = (plan && plan[slug]) || null;
          var binding = entry && entry.org_uuid ? {
            org_uuid: entry.org_uuid,
            root_pub: entry.root_pub,
            registry_url: entry.registry_url,
            binding_expires_at: entry.binding_expires_at,
            recovery_policy: entry.recovery_policy,
          } : null;
          var genesisId = entry ? entry.genesis_id : null;
          // NO PLAN, NO SHORTCUT: an older server, the mock, or a failed
          // prefetch falls back to the probes exactly as before, so this can
          // only ever remove work the plan had already answered.
          if (!entry) {
            binding = await _fetchJsonOrNull(
              '/api/network/binding?org=' + encodeURIComponent(slug), slug);
            var headsRow = await _fetchJsonOrNull(
              '/api/network/ledger/heads?org=' + encodeURIComponent(slug), slug);
            genesisId = headsRow && headsRow.genesis_id;
          }
          if (!(binding && binding.org_uuid) ||
              typeof genesisId !== 'string' || !genesisId) {
            ready.push(slug + ' (unregistered)');
            continue;
          }
          var heads = { genesis_id: genesisId };
          var persona = await derivePersona(personalRootSeed, heads.genesis_id);
          var stepOutcomes = await _reconcileOrgUnderRoot({
            slug: slug, binding: binding, heads: heads,
            genesisId: heads.genesis_id, persona: persona, seed: personalRootSeed,
            plan: (plan && plan[slug]) || null,
            deriveSeed: (function (seed) {
              return function (info) { return derivePersona(seed, info); };
            })(personalRootSeed),
          });
          orgs.push({ org: slug, steps: stepOutcomes });
          // Fold each step's outcome back into the arrays existing report
          // consumers read, plus the new per-step surfaces (loud reporting).
          for (var k = 0; k < stepOutcomes.length; k++) {
            var o = stepOutcomes[k];
            // A SKIPPED step reports WHY, not 'unknown'. "skipped:
            // not-a-committed-org" is an answer; 'unknown' reads like a
            // failure and is what sent the last investigation down the wrong
            // path.
            var why = o.skipped ? ('skipped: ' + o.reason) : null;
            if (o.step === 'serve-cert') {
              if (!o.ok) failed.push({ org: slug, error: o.error });
              else if (o.result && o.result.renewed) repaired.push(slug);
              else ready.push(o.skipped ? (slug + ' (' + o.reason + ')') : slug);
            } else if (o.step === 'binding') {
              bindings.push(o.ok
                ? { org: slug,
                    action: why || (o.result && o.result.action) || 'unknown' }
                : { org: slug, action: 'failed', error: o.error });
            } else if (o.step === 'checkpoint') {
              checkpoints.push(o.ok
                ? { org: slug,
                    action: why || (o.result && o.result.action) || 'unknown',
                    seq: o.result && o.result.seq }
                : { org: slug, action: 'failed', error: o.error });
            } else if (o.step === 'rekey') {
              rekeys.push(o.ok
                ? { org: slug, fired: !!(o.result && o.result.fired),
                    reason: o.skipped ? o.reason : (o.result && o.result.reason) }
                : { org: slug, fired: false, error: o.error });
            }
          }
        } catch (e) {
          failed.push({ org: slug, error: (e && e.message) || String(e) });
        }
      }
      return { repaired: repaired, ready: ready, failed: failed,
               bindings: bindings, checkpoints: checkpoints, rekeys: rekeys,
               orgs: orgs };
    } finally {
      personalRootSeed.fill(0);
    }
  }

  // Sign-out destroys the key and cert locally (spec §6.3): the store is
  // CLEARED, not just the current row.
  async function signOut() {
    _state.session = null;
    try { await _idbOp('readwrite', function (s) { return s.clear(); }); } catch (e) { /* ignore */ }
  }

  // Root step-up: revoking a session key is a root-authority act — it
  // takes the passphrase again and publishes to /v1/revocations (§4.5)
  // through the dashboard's forwarding route.
  // The organization to revoke in is named explicitly (opts.org), because
  // one personal sign-on now carries authority in several organizations and
  // a revocation belongs to exactly one of them.
  //
  // Step-up, and PERSONAL: a persona provisions and expires its own
  // delegates (§7), so revoking this session key re-opens the personal
  // armor and re-derives that organization's persona rather than opening
  // the organization root. The persona is the key that issued the
  // certificate being revoked, so it is the key entitled to revoke it.
  async function revokeCurrentKey(passphrase, reason, opts) {
    opts = opts || {};
    var session = _state.session;
    if (!session) throw new Error('no session key to revoke');
    if (!_sessionLive(session)) {
      // Natural expiry already ended this key's life (I7); local cleanup
      // is all that is left to do.
      await signOut();
      return { revoked: false, expired: true };
    }
    var entry = _resolveOrgEntry(session, opts.org);
    if (!entry) throw new Error('no live session authority for that organization');
    var opened = await _openPersonalRoot(passphrase);
    var recordWire;
    try {
      var persona = entry.orgSlug === 'personal'
        ? { publicHex: opened.rootPub, signingKey: await _importRootKey(opened.seed) }
        : await derivePersona(opened.seed, entry.genesisId);
      if (persona.publicHex !== entry.personaPub) {
        throw new Error('that passphrase derives a different persona for ' +
          'this organization — refusing to revoke');
      }
      var payload = {
        v: 1,
        revoked_key_id: entry.cert.child_pub,
        org: entry.org,
        revoked_at: _nowS(),
        expires_at: entry.cert.not_after,   // I7: bounded by natural expiry
        issuer_pub: persona.publicHex,
      };
      if (reason) payload.reason = String(reason).slice(0, 512);
      var sigBytes = await crypto.subtle.sign(
        'Ed25519', persona.signingKey,
        _domainBytes(REVOCATION_DOMAIN, canonicalJson(payload)));
      persona.signingKey = null;
      recordWire = canonicalJson(Object.assign({}, payload, { sig: bytesToHex(sigBytes) }));
    } finally {
      if (opened.seed) { opened.seed.fill(0); opened.seed = null; }
    }

    var revHeaders = { 'Content-Type': 'application/json' };
    if (entry.orgSlug) revHeaders['X-Graph-Org'] = entry.orgSlug;
    var resp = await fetch('/api/network/revocations', {
      method: 'POST', headers: revHeaders,
      body: JSON.stringify({
        org: entry.orgSlug, record: recordWire, revoked_cert: entry.certWire,
      }),
    });
    var body = await resp.json().catch(function () { return {}; });
    if (!resp.ok || body.ok === false) {
      throw new Error(body.error || 'the registry refused the revocation');
    }
    await signOut();
    return { revoked: true, revoked_key_id: body.revoked_key_id };
  }

  // One row per organization the unlock covers: the same session key,
  // acting as a different persona in each.
  function listKeys() {
    var s = _state.session;
    if (!s) return [];
    return _orgEntries(s).map(function (e) {
      return {
        key_id: e.cert.child_pub,
        subject: e.cert.subject,
        scope: e.cert.scope,
        not_after: e.cert.not_after,
        org: e.org,
        org_slug: e.orgSlug,
        genesis_id: e.genesisId,
        persona_pub: e.personaPub,
        this_browser: true,
      };
    });
  }

  // ── the C3 signer seam ─────────────────────────────────────────────

  var _ready = null;

  function configure(adapters) {
    var storage = adapters && adapters.storage;
    var storageMethods = [
      'getSession', 'putSession', 'clearSession', 'getSubjectId', 'setSubjectId',
    ];
    for (var i = 0; i < storageMethods.length; i++) {
      var method = storageMethods[i];
      if (!storage || typeof storage[method] !== 'function') {
        throw new Error('storage adapter is missing method ' + method);
      }
    }
    var transport = adapters && adapters.transport;
    if (!transport || typeof transport.fetch !== 'function') {
      throw new Error('transport adapter is missing method fetch');
    }
    // Optional: the §1d re-key executor. Sign-on always EVALUATES the
    // opportunistic interval per organization; without an adapter it
    // reports the decision and fires nothing (auto-biqme supplies one).
    var rekey = adapters && adapters.rekey;
    if (rekey !== undefined && rekey !== null && typeof rekey !== 'function') {
      throw new Error('rekey adapter must be a function when provided');
    }

    _storage = storage;
    _transport = transport;
    _rekey = rekey || null;
    _ready = _loadFromStore().then(function (session) {
      _state.session = session;
      return session;
    }).catch(function () { return null; });
    return _ready;
  }

  function available() {
    return _sessionLive(_state.session);
  }

  // `opts.org` names which organization to act in — an org slug, genesis id
  // or the cert's org value. A single-organization sign-on resolves without
  // it; an N-organization one refuses to guess.
  async function signRegistryRequest(method, path, payload, opts) {
    await _ready;
    var session = _state.session;
    if (!_sessionLive(session)) {
      throw new Error('no live operator session key — sign on to auto.network first');
    }
    if (typeof method !== 'string' || typeof path !== 'string') {
      throw new Error('signRegistryRequest needs (method, path, payload)');
    }
    var entry = _resolveOrgEntry(session, opts && opts.org);
    if (!entry) {
      throw new Error('no live session authority for that organization — ' +
        'sign on again');
    }
    var ts = _nowS();
    var signer = entry.cert.child_pub;
    var signingInput = _domainBytes(REQUEST_DOMAIN, canonicalJson({
      v: 1,
      method: method.toUpperCase(),
      path: path,
      ts: ts,
      signer: signer,
      payload: payload,
    }));
    var sig = bytesToHex(await crypto.subtle.sign('Ed25519', session.key, signingInput));
    return {
      v: 1, signer: signer, ts: ts, payload: payload,
      cert: entry.certWire, sig: sig,
    };
  }

  // Expiry watchdog: an expired delegation is destroyed locally. This
  // module no longer owns shell chrome; authority is acquired on demand by
  // the action-specific Gate 2 flow.
  if (typeof window !== 'undefined') {
    setInterval(function () {
      if (_state.session && !_sessionLive(_state.session)) {
        signOut();
      }
    }, 30000);
  }

  // ── init + exports ─────────────────────────────────────────────────

  var networkSigner = {
    available: available,
    signRegistryRequest: signRegistryRequest,
  };

  var networkSession = {
    configure: configure,
    ready: function () { return _ready; },
    // Personal state, with one row per organization. There is no top-level
    // `org` any more: the top level of a sign-on is a person, not an
    // organization. Consumers matching an action to authority read `orgs`.
    state: function () {
      var s = _state.session;
      if (!s) return { signedIn: false, orgs: [] };
      var entries = _orgEntries(s);
      return {
        signedIn: available(),
        sessionPub: entries.length ? entries[0].cert.child_pub : null,
        personalRootPub: s.personalRootPub,
        orgs: entries.map(function (e) {
          return {
            org: e.org, orgSlug: e.orgSlug, genesisId: e.genesisId,
            personaPub: e.personaPub, subject: e.cert.subject,
            notAfter: e.cert.not_after, live: _certLive(e.cert),
          };
        }),
      };
    },
    signOn: signOn,
    signOnWithRootSeed: signOnWithRootSeed,
    signOut: signOut,
    provisionServeCert: provisionServeCert,
    provisionPersonalNetworkIdentity: provisionPersonalNetworkIdentity,
    repairServeCredential: repairServeCredential,
    repairAllServeCredentials: repairAllServeCredentials,
    repairAllServeCredentialsWithRootSeed: repairAllServeCredentialsWithRootSeed,
    revokeCurrentKey: revokeCurrentKey,
    listKeys: listKeys,
    // Internals exposed for the L2.B sweep + cross-language vectors; the
    // enforcement they exercise lives in the real paths above.
    _internals: {
      canonicalJson: canonicalJson,
      wakeVault: wakeVault,
      prepareRootMaintenance: prepareRootMaintenance,
      enrollPasskey: enrollPasskey,
      openPersonalRoot: _openPersonalRoot,
      deriveEncapsulationKeypair: deriveEncapsulationKeypair,
      sealToEncapsulationKey: sealToEncapsulationKey,
      openOrgRoot: _openOrgRoot,
      openOrgRootWithSeed: _openOrgRootWithSeed,
      derivePersona: derivePersona,
      resolveOrgEntry: function (ref) {
        return _resolveOrgEntry(_state.session, ref);
      },
      provisionServeCert: provisionServeCert,
      provisionPersonalNetworkIdentity: provisionPersonalNetworkIdentity,
      repairServeCredential: repairServeCredential,
      installSession: _installSession,
      loadFromStore: _loadFromStore,
      hexToBytes: hexToBytes,
      bytesToHex: bytesToHex,
      // The root-ceremony step registry and its runner. Exposed so the
      // preconditions can be exercised directly: which steps a given plan
      // runs is the ceremony's contract, and it must be assertable without
      // driving a whole unlock.
      orgRootSteps: _ORG_ROOT_STEPS,
      reconcileOrgUnderRoot: _reconcileOrgUnderRoot,
      fetchUnlockPlan: _fetchUnlockPlan,
      domains: {
        cert: CERT_DOMAIN, request: REQUEST_DOMAIN, revocation: REVOCATION_DOMAIN,
      },
    },
  };

  configureCore = configure;
  signOnCore = signOn;
  signRegistryRequestCore = signRegistryRequest;
  prepareRootMaintenanceCore = prepareRootMaintenance;

  if (typeof window !== 'undefined') {
    window.AutonomyNetworkSigner = networkSigner;
    window.AutonomyNetworkSession = networkSession;
    configure({
      storage: createBrowserStorage(),
      transport: {
        fetch: function (url, options) {
          return window.fetch(url, options);
        },
      },
    });
  }
})();

export {
  configureCore as configure,
  signOnCore as signOn,
  signRegistryRequestCore as signRegistryRequest,
  prepareRootMaintenanceCore as prepareRootMaintenance,
};
