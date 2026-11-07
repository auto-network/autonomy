import { webcrypto } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
import assert from 'node:assert/strict';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const mode = process.argv[2];
const moduleUrl = pathToFileURL(path.join(
  path.dirname(new URL(import.meta.url).pathname),
  '..',
  '..',
  'static',
  'js',
  'network-signon.mjs',
)).href;

function installIndexedDb() {
  const records = new Map();
  let initialized = false;

  function request(resultOperation) {
    const result = {};
    queueMicrotask(() => {
      try {
        result.result = resultOperation();
        if (result.onsuccess) result.onsuccess();
      } catch (error) {
        result.error = error;
        if (result.onerror) result.onerror();
      }
    });
    return result;
  }

  const objectStore = {
    get(key) {
      return request(() => records.get(key));
    },
    put(value, key) {
      return request(() => {
        records.set(key, value);
        return key;
      });
    },
    clear() {
      return request(() => {
        records.clear();
        return undefined;
      });
    },
    count() {
      return request(() => records.size);
    },
  };
  const database = {
    createObjectStore() {
      initialized = true;
      return objectStore;
    },
    transaction() {
      return {
        objectStore() {
          return objectStore;
        },
      };
    },
    close() {},
  };
  globalThis.indexedDB = {
    open() {
      const openRequest = {};
      queueMicrotask(() => {
        openRequest.result = database;
        if (!initialized && openRequest.onupgradeneeded) {
          openRequest.onupgradeneeded();
        }
        initialized = true;
        if (openRequest.onsuccess) openRequest.onsuccess();
      });
      return openRequest;
    },
  };
  return records;
}

async function browserMode() {
  const records = installIndexedDb();
  const localValues = new Map();
  const fetchCalls = [];
  let requireRuntime = false;
  globalThis.localStorage = {
    getItem(key) {
      return localValues.has(key) ? localValues.get(key) : null;
    },
    setItem(key, value) {
      localValues.set(key, String(value));
    },
  };
  const binding = {
    org_uuid: process.env.AUTONOMY_ORG_UUID,
    root_pub: process.env.AUTONOMY_ROOT_PUB,
    registry_url: 'https://registry.module-load.test',
  };
  globalThis.window = {
    async fetch(url) {
      fetchCalls.push(String(url));
      if (requireRuntime && String(url).startsWith('/api/network/serve-cert')) {
        return Response.json({ status: 'ok', required: false });
      }
      if (String(url) === '/api/fleet/enrollment/local-completion') {
        return Response.json({ pending: false });
      }
      if (String(url) === '/api/fleet/runtime') {
        return Response.json({ enabled: false });
      }
      if (String(url).startsWith('/api/identity/personal')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            armored_private_key: process.env.AUTONOMY_PERSONAL_ARMOR,
            root_pub: process.env.AUTONOMY_PERSONAL_ROOT_PUB,
          }),
        };
      }
      if (String(url).startsWith('/api/network/ledger/heads')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            genesis_id: process.env.AUTONOMY_GENESIS_ID,
            heads: [process.env.AUTONOMY_GENESIS_ID],
          }),
        };
      }
      if (String(url).startsWith('/api/network/binding')) {
        return {
          ok: true,
          status: 200,
          json: async () => binding,
        };
      }
      return {
        ok: false,
        status: 404,
        json: async () => ({ error: 'not found' }),
      };
    },
  };

  // This import is the action under test. No configure call follows it.
  await import(moduleUrl);
  const session = window.AutonomyNetworkSession;
  await session.ready();
  const signOnResult = await session.signOn(
    process.env.AUTONOMY_PASSPHRASE,
    { org: 'module-load-org', ttlSeconds: 3600 },
  );
  const fetchCallsAfterSignOn = fetchCalls.slice();
  // The seed path the approval sheet uses after the shared factor-aware
  // unlock: the SAME persona and certificate chain must come out of an
  // already-open root as out of a passphrase.
  const opened = await session._internals.openPersonalRoot(
    process.env.AUTONOMY_PASSPHRASE);
  const seedCopy = new Uint8Array(opened.seed);
  const seedSignOn = await session.signOnWithRootSeed(
    opened.seed, opened.rootPub, { org: 'module-load-org', ttlSeconds: 3600 },
  );
  const seedSignOnResult = {
    personaPub: seedSignOn.orgs[0].personaPub,
    certWire: seedSignOn.orgs[0].certWire,
    personalRootPub: seedSignOn.personalRootPub,
    // The caller's buffer is the caller's: sign-on copies it and zeroes
    // only its copy.
    callerSeedIntact: opened.seed.every((b, i) => b === seedCopy[i]),
  };
  requireRuntime = true;
  const start = fetchCalls.length;
  await assert.rejects(session.signOnWithRootSeed(opened.seed, opened.rootPub, {
    org: 'module-load-org', requireServingRuntime: true,
  }), /Machine runtime is not ready/);
  const readinessCalls = fetchCalls.slice(start);
  assert.ok(readinessCalls.findIndex(url => url.startsWith('/api/network/serve-cert'))
    < readinessCalls.indexOf('/api/fleet/runtime'), 'serving preparation precedes runtime inputs');
  assert.ok(opened.seed.every((byte, i) => byte === seedCopy[i]));
  opened.seed.fill(0); seedCopy.fill(0);
  // The tunnel PoP bytes every link publish signs (D19/auto-qol1v).
  const envelope = await window.AutonomyNetworkSigner.signRegistryRequest(
    'TUNNEL',
    '/control/create-link',
    {
      org: binding.org_uuid,
      target_uuid: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      target_type: 'present',
    },
    { org: 'module-load-org' },
  );
  const output = {
    signOnResult,
    seedSignOnResult,
    envelope,
    state: session.state(),
    storedSessions: records.size,
    subjectId: localValues.get('autonomy.network.browser-id') || null,
    fetchCalls: fetchCallsAfterSignOn,
  };
  process.stdout.write(JSON.stringify(output), () => process.exit(0));
}

async function nodeMode() {
  delete globalThis.window;
  delete globalThis.indexedDB;
  delete globalThis.localStorage;
  const module = await import(moduleUrl);
  let rejection = null;
  try {
    await module.signRegistryRequest('TUNNEL', '/control/create-link', {});
  } catch (error) {
    rejection = error.message || String(error);
  }
  process.stdout.write(JSON.stringify({
    exports: Object.keys(module).sort(),
    windowType: typeof globalThis.window,
    rejection,
  }));
}

if (mode === 'browser') {
  browserMode().catch((error) => {
    process.stderr.write(`${error.stack || error}\n`);
    process.exit(1);
  });
} else if (mode === 'node') {
  nodeMode().catch((error) => {
    process.stderr.write(`${error.stack || error}\n`);
    process.exit(1);
  });
} else {
  process.stderr.write('expected browser or node mode\n');
  process.exit(2);
}
