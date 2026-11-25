// Organization settings → Shared mounts (approved design a2357a71), browser-free.
//
// Category B: data -> render -> interact -> assert DOM, against the real
// dialog (org-settings.js) and the real screen (org-shared-folders.js), with
// the API answered from a fixture and the event bus driven by hand. Exits 0/1.
const { JSDOM } = require("jsdom");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");

const js = (name) => readFileSync(resolve(__dirname, "../../static/js", name), "utf8");
const NOW = Math.floor(Date.now() / 1000);

function view() {
  const head = (generation, minutes, delta, size) =>
    ({ generation, committed_at: NOW - minutes * 60, delta_bytes: delta, folder_bytes: size });
  return {
    service_running: true,
    folders: [
      { id: "librarian-db", name: "Librarian database", description: "The librarian's catalog.",
        workspaces: ["librarian", "research"], head: head(27, 130, 38_400_000, 4_120_000_000),
        lease: null, local: { state: "current", generation: 27, synced_elsewhere: true } },
      { id: "site-data", name: "Home page dataset", workspaces: ["website"],
        head: head(42, 1, 214_000_000, 2_930_000_000), lease: null,
        local: { state: "syncing", generation: 39, transfer: {
          to_generation: 42, received_bytes: 50_000_000, total_bytes: 214_000_000,
          rate_bytes_per_s: 4_400_000, seconds_left: 38, sources: [{}, {}, {}] } } },
      { id: "embeddings", name: "Embedding index", workspaces: ["research"],
        head: head(14, 600, 96_000_000, 3_400_000_000), lease: null,
        local: { state: "suspended", generation: 11, reason: "no_holders" } },
      { id: "notes", name: "Release notes", workspaces: ["release", "docs"],
        head: head(3, 240, 210_000, 18_400_000),
        lease: { session: "auto-1105-185501", persona_name: "Dana Okafor" },
        local: { state: "current", generation: 3, synced_elsewhere: false } },
    ],
  };
}

function boot() {
  const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>", {
    runScripts: "dangerously", pretendToBeVisual: true, url: "http://localhost/",
  });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {},
                          addEventListener() {}, removeEventListener() {} });
  const handlers = {};
  w.registerHandler = (topic, fn) => { (handlers[topic] = handlers[topic] || []).push(fn); };
  w.unregisterHandler = (topic, fn) => { handlers[topic] = (handlers[topic] || []).filter((h) => h !== fn); };
  w.__emit = (topic, data) => (handlers[topic] || []).forEach((h) => h(data));
  w.__calls = [];
  w.__view = view();
  w.fetch = async (url, options = {}) => {
    const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
    w.__calls.push([options.method || "GET", url, options.body || null]);
    if (url === "/api/orgs/acme") return reply(200, { identity_resolved: { name: "Acme" } });
    if (url === "/api/orgs/acme/shared-folders") return reply(200, JSON.parse(JSON.stringify(w.__view)));
    if (url === "/api/orgs/acme/shared-folders/embeddings/resume" && options.method === "POST") {
      return reply(200, { local: { state: "behind", generation: 11 }, resumed: true });
    }
    const toggle = url.match(/^\/api\/orgs\/acme\/shared-folders\/([^/]+)\/enabled$/);
    if (toggle && options.method === "PUT") {
      const on = JSON.parse(options.body).enabled;
      return reply(200, { local: on ? { state: "behind", generation: 0 } : { state: "disabled", generation: 0 } });
    }
    return reply(404, { error: "not found" });
  };
  for (const name of ["org-settings.js", "org-shared-folders.js"]) {
    const s = w.document.createElement("script");
    s.textContent = js(name);
    w.document.head.appendChild(s);
  }
  return w;
}

const settle = (ms = 0) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const w = boot();
  const q = (sel) => w.document.querySelector(sel);
  const qa = (sel) => [...w.document.querySelectorAll(sel)];
  const text = (sel) => q(sel).textContent.replace(/\s+/g, " ").trim();
  w.AutonomyOrgSettings.open("acme", { screen: "shared-folders" });
  await settle(10); await settle(10);

  assert.ok(q('[data-testid="orgset-rail-shared-folders"]'), "no Shared mounts entry in the rail");
  assert.equal(q('[data-testid="orgset-rail-shared-folders"]').textContent.trim(), "Shared mounts");
  assert.equal(qa("[data-folder-row]").length, 4);

  // one row: name, description, status, size, last change, lease, workspaces
  const lib = '[data-folder-row="librarian-db"]';
  assert.equal(text(`${lib} .mem-line1`), "Librarian database");
  assert.equal(text(`${lib} .mem-line2`), "The librarian's catalog.");
  assert.match(text(lib), /4\.1 GB/);
  assert.match(text(lib), /2 hr ago/);
  assert.match(text(lib), /Free/);
  assert.match(text('[data-testid="sf-status-librarian-db"]'), /Up to date/);
  assert.deepEqual(qa(`${lib} .sf-ws span`).map((s) => s.textContent), ["librarian", "research"]);
  assert.ok(!text(lib).includes("27"), "no generation number on screen");
  assert.ok(!text(lib).includes("librarian-db"), "no folder id on screen");

  // a held lease: the holder's name and the session, never '@'
  const notes = text('[data-folder-row="notes"]');
  assert.match(notes, /Dana Okafor/);
  assert.match(notes, /auto-1105-185501/);
  assert.ok(!notes.includes("@"));

  // the switch is on the title row; the status opens the details and nothing
  // is open until it is tapped
  assert.ok(q(`${lib} .sf-switchc [data-switch="librarian-db"]`), "the switch is not beside the title");
  assert.equal(qa(".sf-detail").length, 0);
  assert.equal(q('[data-folder-row="site-data"] .sf-numbers'), null, "transfer numbers shown before a tap");
  assert.match(text('[data-testid="sf-status-site-data"]'), /^Syncing 23%$/);
  // no machine counts or peers from the API: no bar, no such rows
  assert.equal(qa(".sf-mbar").length, 0);
  // with nothing to reveal, the status is not a button
  assert.equal(q('[data-more="librarian-db"]'), null);
  assert.match(text('[data-testid="sf-status-librarian-db"]'), /^Up to date$/);
  q('[data-more="site-data"]').click();
  assert.equal(q('[data-more="site-data"]').getAttribute("aria-expanded"), "true");

  // syncing: received of total, rate, peers, time left; live and forward only
  const numbers = () => text('[data-folder-row="site-data"] .sf-numbers');
  assert.equal(numbers(), "50.0 MB of 214 MB · 4.4 MB/s · 3 peers · 38 s left");
  const progress = (received) => ({ org: "acme", folder: { id: "site-data", local: {
    state: "syncing", generation: 39, transfer: { to_generation: 42, received_bytes: received,
      total_bytes: 214_000_000, rate_bytes_per_s: 4_400_000, seconds_left: 20, sources: [{}, {}, {}] } } } });
  w.__emit("shared-folder.changed", progress(120_000_000));
  assert.match(numbers(), /^120 MB of 214 MB/);
  w.__emit("shared-folder.changed", progress(100_000_000));
  assert.match(numbers(), /^120 MB of 214 MB/, "received bytes went backwards");
  w.__emit("shared-folder.changed", { org: "other", folder: { id: "site-data", local: { state: "current" } } });
  assert.match(text('[data-testid="sf-status-site-data"]'), /Syncing/, "another org's event applied");
  w.__emit("shared-folder.changed", { org: "acme", folder: { id: "site-data", local: { state: "current", generation: 42 } } });
  assert.match(text('[data-testid="sf-status-site-data"]'), /Up to date/);
  assert.equal(q('[data-folder-row="site-data"] .sf-numbers'), null);

  // the organization's machines as counts and the peers in the exchange,
  // when the view carries them: one proportional bar, counts, peers by name
  w.__view.folders[0].machines = { total: 214, current: 171, syncing: 9, behind: 31, failed: 2, disabled: 1 };
  w.__view.folders[0].peers = [{ machine: "SJC-1", direction: "sending", rate_bytes_per_s: 2_100_000, path: "direct" }];
  w.__emit("setting.changed", { set_id: "autonomy.org.shared-folder", org: "acme" });
  await settle(10);
  const bar = q(`${lib} .sf-mbar`);
  assert.equal(bar.getAttribute("aria-label"), "171 of 214 machines up to date");
  assert.deepEqual([...bar.children].map((seg) => [seg.className, seg.style.flexGrow]),
    [["good", "171"], ["busy", "9"], ["warn", "31"], ["bad", "2"], ["off", "1"]]);
  q('[data-more="librarian-db"]').click();
  assert.equal(text(`${lib} .sf-dl`),
    "SJC-1↑ 2.1 MB/s · DirectUp to date171 machinesSyncing9 machinesBehind31 machinesFailed2 machinesOff1 machine");
  assert.ok(!text(lib).includes("27"), "no generation number on screen");
  q('[data-more="librarian-db"]').click();
  assert.equal(q(`${lib} .sf-detail`), null, "a second tap does not close the details");
  delete w.__view.folders[0].machines; delete w.__view.folders[0].peers;
  w.__emit("setting.changed", { set_id: "autonomy.org.shared-folder", org: "acme" });
  await settle(10);

  // suspended: the reason is in the details; Resume calls the folder
  // service's route and takes its answer
  assert.match(text('[data-testid="sf-status-embeddings"]'), /^Suspended/);
  q('[data-more="embeddings"]').click();
  assert.match(text('[data-folder-row="embeddings"] .sf-dl'), /ReasonNo peers/);
  q('[data-more="embeddings"]').click();
  q('[data-resume="embeddings"]').click();
  assert.equal(q('[data-resume="embeddings"]').disabled, true);
  await settle(10);
  assert.deepEqual(w.__calls.at(-1).slice(0, 2), ["POST", "/api/orgs/acme/shared-folders/embeddings/resume"]);
  assert.match(text('[data-testid="sf-status-embeddings"]'), /Behind/);
  assert.equal(q('[data-resume="embeddings"]'), null);

  // this machine's switch: off asks first; Cancel changes nothing; Disable does
  const sw = () => q('[data-switch="librarian-db"]');
  assert.equal(sw().getAttribute("aria-checked"), "true");
  sw().click();
  assert.ok(q('[data-folder-row="librarian-db"] .sf-confirm'), "no confirmation before disabling");
  assert.match(text('[data-folder-row="librarian-db"] .sf-confirm'), /deletes 4\.1 GB here/);
  assert.equal(q(".sf-only"), null, "warned with other copies around");
  q("[data-confirm-cancel]").click();
  assert.equal(q(".sf-confirm"), null);
  const puts = () => w.__calls.filter((c) => c[0] === "PUT").length;
  assert.equal(puts(), 0);
  sw().click(); q('[data-confirm-disable="librarian-db"]').click(); await settle(10);
  assert.deepEqual(w.__calls.at(-1), ["PUT", "/api/orgs/acme/shared-folders/librarian-db/enabled", '{"enabled":false}']);
  assert.match(text('[data-testid="sf-status-librarian-db"]'), /Disabled/);
  assert.equal(sw().getAttribute("aria-checked"), "false");
  sw().click(); await settle(10);                       // enabling does not ask
  assert.deepEqual(w.__calls.at(-1)[2], '{"enabled":true}');

  // at the latest change and not synced anywhere else: the operator's warning, exactly
  q('[data-switch="notes"]').click();
  assert.equal(text('[data-folder-row="notes"] .sf-only'),
    "⚠️ Your latest changes committed 4 hours ago have not finished synchronizing. Disabling the mount now could lose your changes!");
  q("[data-confirm-cancel]").click();
  // no warning when the service doesn't say (suspended, no synced_elsewhere)
  q('[data-switch="embeddings"]').click();
  assert.equal(q(".sf-only"), null);
  q("[data-confirm-cancel]").click();

  // a Settings row arriving by sync (no org on the event) reads the view again
  const gets = () => w.__calls.filter((c) => c[1] === "/api/orgs/acme/shared-folders").length;
  const before = gets();
  w.__view.folders[0].lease = { session: "auto-1105-200000", persona_name: "Sam Reyes" };
  w.__emit("setting.changed", { set_id: "autonomy.org.shared-folder-lease", operation: "sync", keys: ["librarian-db"] });
  await settle(10);
  assert.equal(gets(), before + 1);
  assert.match(text(lib), /Sam Reyes/);
  w.__emit("setting.changed", { set_id: "autonomy.workspace", org: "acme" });
  await settle(10);
  assert.equal(gets(), before + 1, "an unrelated set read the view again");

  // no folder service on this machine
  w.__view = { service_running: false, folders: view().folders };
  w.__emit("setting.changed", { set_id: "autonomy.org.shared-folder", org: "acme" });
  await settle(10);
  assert.match(text('[data-testid="sf-status-librarian-db"]'), /Not running/);
  assert.equal(qa("[data-switch]").length, 0);
  console.log("PASS org_shared_folders_screen");
}

main().catch((err) => { console.error(err); process.exit(1); });
