// Organization settings → Capabilities (approved design acebc86a), browser-free.
//
// Category B: data -> render -> interact -> assert DOM, against the real
// dialog (org-settings.js) and the real screen (org-capabilities.js), with
// the two API calls answered from a fixture. Exits 0/1.
const { JSDOM } = require("jsdom");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");

const js = (name) => readFileSync(resolve(__dirname, "../../static/js", name), "utf8");

function boot() {
  const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>", {
    runScripts: "dangerously", pretendToBeVisual: true, url: "http://localhost/",
  });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addListener() {}, removeListener() {},
                          addEventListener() {}, removeEventListener() {} });
  const view = {
    capabilities: [
      { contract: "browser", name: "browser", summary: "A shared, visible browser." },
      { contract: "issue_tracker", name: "issue_tracker", summary: "Jira." },
    ],
    workspaces: [
      { id: "dev", name: "Developer", description: "Core platform with Claude",
        capabilities: [{ contract: "browser", state: "off" }, { contract: "issue_tracker", state: "off" }] },
      { id: "ops", name: "Operator",
        capabilities: [{ contract: "browser", state: "enabled", implementation: "autonomy/browser" },
                       { contract: "issue_tracker", state: "off" }] },
    ],
  };
  w.__puts = [];
  w.fetch = async (url, options = {}) => {
    const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
    if (url === "/api/orgs/acme") return reply(200, { identity_resolved: { name: "Acme" } });
    if (url === "/api/orgs/acme/capabilities") return reply(200, JSON.parse(JSON.stringify(view)));
    const m = url.match(/^\/api\/orgs\/acme\/workspaces\/([^/]+)\/capabilities\/([^/]+)$/);
    if (m && options.method === "PUT") {
      const enabled = JSON.parse(options.body).enabled;
      w.__puts.push([m[1], m[2], enabled]);
      if (m[2] === "issue_tracker" && enabled) {
        return reply(200, { contract: "issue_tracker", state: "broken", reason: "Contract version is unavailable" });
      }
      return reply(200, { contract: m[2], state: enabled ? "enabled" : "off" });
    }
    return reply(404, { error: "not found" });
  };
  for (const name of ["org-settings.js", "org-capabilities.js"]) {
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
  w.AutonomyOrgSettings.open("acme", { screen: "capabilities" });
  await settle(10); await settle(10);

  assert.ok(q('[data-testid="orgset-rail-capabilities"]'), "no Capabilities entry in the rail");
  assert.match(q(".orgset-title").textContent, /Workspace capabilities/);
  const rows = qa("[data-workspace-row]");
  assert.equal(rows.length, 2);
  // name on line 1, description on line 2; no id shown
  assert.equal(q('[data-workspace-row="dev"] .mem-line1').textContent, "Developer");
  assert.equal(q('[data-workspace-row="dev"] .mem-line2').textContent, "Core platform with Claude");
  assert.equal(q('[data-workspace-row="ops"] .mem-line2'), null);
  assert.ok(!q('[data-workspace-row="dev"]').textContent.includes("dev"));
  assert.equal(q('[data-workspace-row="ops"] .mem-when').textContent, "1 of 2");

  // choose a workspace, switch a capability on
  q('[data-workspace-row="dev"]').click(); await settle();
  const browser = () => q('[data-workspace="dev"][data-contract="browser"]');
  assert.equal(browser().getAttribute("aria-checked"), "false");
  browser().click();
  assert.ok(browser().disabled, "the switch is locked while saving");
  await settle(10);
  assert.equal(browser().getAttribute("aria-checked"), "true");
  assert.equal(q('[data-workspace-row="dev"] .mem-when').textContent, "1 of 2");
  assert.deepEqual(w.__puts[0], ["dev", "browser", true]);

  // a capability that can't be used shows why, and the row says so
  q('[data-workspace="dev"][data-contract="issue_tracker"]').click(); await settle(10); await settle(10);
  assert.match(q('[data-testid="cap-dev:issue_tracker"] .cap-problem').textContent, /Contract version/);
  assert.ok(q('[data-workspace-row="dev"] .mem-chip-warn'));
  q('[data-workspace="dev"][data-contract="issue_tracker"]').click(); await settle(10); await settle(10);
  assert.equal(q('[data-testid="cap-dev:issue_tracker"] .cap-problem'), null);

  // search narrows by name or description
  const search = q(".mem-search");
  search.value = "claude"; search.dispatchEvent(new w.Event("input")); await settle();
  assert.deepEqual(qa("[data-workspace-row]").map((r) => r.getAttribute("data-workspace-row")), ["dev"]);
  console.log("PASS org_capabilities_screen");
}

main().catch((err) => { console.error(err); process.exit(1); });
