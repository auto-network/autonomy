// Organization settings → Workspaces: the capability grid, browser-free.
//
// Category B: data -> render -> assert DOM. The grid is drawn from the
// health report's `capabilities` (columns) and each workspace's
// `capabilities` (cells, as the launcher resolves them). Exits 0/1.
const { JSDOM } = require("jsdom");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const assert = require("node:assert/strict");

const source = readFileSync(
  resolve(__dirname, "../../static/js/org-settings.js"), "utf8");

function boot(report) {
  const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>", {
    runScripts: "dangerously", pretendToBeVisual: true, url: "http://localhost/",
  });
  const { window } = dom;
  window.matchMedia = (query) => ({
    matches: false, media: query, addListener() {}, removeListener() {},
    addEventListener() {}, removeEventListener() {},
  });
  window.fetch = async (url) => {
    assert.equal(url, "/api/orgs/acme/workspaces/health");
    return { ok: true, status: 200, json: async () => report };
  };
  const s = window.document.createElement("script");
  s.textContent = source;
  window.document.head.appendChild(s);
  return window;
}

const settle = () => new Promise((r) => setTimeout(r, 0));
const q = (w, sel) => w.document.querySelector(sel);

const REPORT = {
  org: "acme", asked_in: "the platform host", things: [], satisfied: [],
  capabilities: [
    { contract: "browser", installed: true, name: "browser", summary: "A shared, visible browser" },
    { contract: "mailbox", installed: false, name: "mailbox", summary: "Org mailbox" },
  ],
  workspaces: [
    { id: "dev", name: "Developer", ready: true, unresolved: 0,
      capabilities: [
        { contract: "browser", state: "enabled", implementation: "autonomy/browser" },
        { contract: "mailbox", state: "broken", reason: "no organization installation" },
      ] },
    { id: "ops", name: "Ops", ready: true, unresolved: 0,
      capabilities: [{ contract: "browser", state: "off" }, { contract: "mailbox", state: "off" }] },
  ],
};

async function main() {
  // ── one row per workspace, one column per capability ─────────
  {
    const w = boot(REPORT);
    w.AutonomyOrgSettings.open("acme");
    await settle(); await settle();
    const grid = q(w, '[data-testid="orgset-capabilities"]');
    assert.ok(grid, "no capability grid");
    const heads = [...grid.querySelectorAll("thead th")].map((th) => th.textContent);
    assert.deepEqual(heads, ["Workspace", "browser", "mailbox"]);
    assert.match(grid.querySelectorAll("thead th")[2].title, /not installed/);

    const on = q(w, '[data-testid="orgset-cap-dev-browser"]');
    assert.ok(on.classList.contains("orgset-cap-enabled"));
    assert.match(on.textContent, /On/);
    assert.match(on.title, /autonomy\/browser/);

    const broken = q(w, '[data-testid="orgset-cap-dev-mailbox"]');
    assert.ok(broken.classList.contains("orgset-cap-broken"));
    assert.equal(broken.title, "no organization installation");

    const off = q(w, '[data-testid="orgset-cap-ops-browser"]');
    assert.ok(off.classList.contains("orgset-cap-off"));
    assert.equal(off.textContent, "○");          // a dim mark, no text
    assert.equal(off.title, "Off");

    // Read-only: nothing in the grid can be clicked to change a grant.
    assert.equal(grid.querySelectorAll("button, input").length, 0);
  }

  // ── no capabilities: no grid ──────────────────────────────────
  {
    const w = boot({ ...REPORT, capabilities: [],
      workspaces: REPORT.workspaces.map((x) => ({ ...x, capabilities: [] })) });
    w.AutonomyOrgSettings.open("acme");
    await settle(); await settle();
    assert.equal(q(w, '[data-testid="orgset-capabilities"]'), null);
    assert.ok(q(w, '[data-testid="orgset-workspace-dev"]'), "workspace chips still render");
  }
  console.log("PASS org_workspace_capabilities");
}

main().catch((err) => { console.error(err); process.exit(1); });
