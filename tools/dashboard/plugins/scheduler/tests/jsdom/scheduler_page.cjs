// Scheduler page sweep (jsdom + vendored Alpine), rendered from the
// simulator's output: the page shows exactly what the real routes
// returned after the six user stories played (argv[2] is that JSON).
"use strict";
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");

const ROOT = path.resolve(__dirname, "..", "..");
const REPO = path.resolve(ROOT, "..", "..", "..", "..");
const fragment = fs.readFileSync(path.join(ROOT, "page.html"), "utf8");
const pageJs = fs.readFileSync(path.join(ROOT, "page.js"), "utf8");
const alpine = fs.readFileSync(path.join(
  REPO, "tools", "dashboard", "static", "vendor", "alpine-3.15.12.min.js"), "utf8");
const sim = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

let failures = 0;
function check(name, cond) {
  if (!cond) { failures += 1; console.error("FAIL: " + name); }
}

const html = `<!doctype html><html><head></head><body>
<header><input id="global-search"><div id="app-topbar-slot"></div></header>
<main id="content">${fragment}</main></body></html>`;
const dom = new JSDOM(html, { runScripts: "dangerously", pretendToBeVisual: true,
                              url: "https://localhost:8080/scheduler" });
const { window } = dom;
const posts = [];
window.fetch = (url, opts) => {
  const p = String(url).split("?")[0];
  let body = null;
  if (opts && opts.method === "POST") {
    posts.push({ url: p, full: String(url), body: JSON.parse(opts.body || "{}") });
    body = { ok: true };
  } else if (p === "/api/scheduler/overview") {
    body = sim.overview;
  } else {
    const m = /^\/api\/scheduler\/tasks\/([a-z0-9-]+)$/.exec(p);
    if (m) body = sim.details[m[1]] || null;
  }
  return Promise.resolve({ ok: !!body, status: body ? 200 : 404,
                           json: () => Promise.resolve(body || {}) });
};
// The root unlock and persona signature are the dashboard's own
// (depositWithSignature + openRoot); here the page's call is recorded.
window.schedulerSignedPost = (url, body) => {
  posts.push({ url: String(url).split("?")[0], full: String(url), body });
  return Promise.resolve({ ok: true });
};
window.eval(pageJs);
window.eval(alpine);

const d = window.document;
const q = (id) => d.querySelector(`[data-testid="${id}"]`);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  try {
    await wait(300);
    const root = q("scheduler-root");
    check("mounted", !!root);
    const page = window.Alpine.$data(root);
    check("topbar claimed", d.querySelector("header").classList.contains("app-topbar-active"));
    check("topbar titled", d.querySelector("#app-topbar-slot").textContent.includes("Scheduler"));
    check("explains scheduled vs pipeline", q("sch-intro").textContent.includes("pipeline"));

    // US1: the three tasks and the read-only entries.
    for (const id of ["release-manager-weekly", "experience-review", "git-mirror-refresh"]) {
      check(`task row ${id}`, !!q(`sch-task-${id}`));
    }
    const rm = q("sch-task-release-manager-weekly");
    check("release manager in words",
      rm.textContent.includes("Mondays at 16:00 (UTC)")
      && rm.textContent.includes("job autonomy-developer:release-run"));
    check("release manager shows the pending change",
      rm.querySelector('[data-testid="sch-state"]').textContent.includes("waiting for review"));
    check("release manager last run succeeded", rm.textContent.includes("succeeded"));
    check("unsigned job says why it cannot run",
      q("sch-task-git-mirror-refresh").textContent.includes("not signed"));
    check("pipeline waits for its event",
      q("sch-task-experience-review").textContent.includes("waits for its event"));
    check("crontab line shown read-only",
      !!q("sch-builtin-graph-sessions-ingest")
      && q("sch-builtin-graph-sessions-ingest").textContent.includes("Every 10 minutes")
      && q("sch-builtin-graph-sessions-ingest").textContent.includes("installed"));
    check("librarian shown as a pipeline", !!q("sch-builtin-librarian-review-report"));
    check("documented but not installed says so",
      q("sch-builtin-git-mirror-refresh").textContent.includes("not in this machine's crontab"));

    // Filters.
    q("sch-filter-pipeline").click();
    await wait(50);
    check("pipelines filter hides the scheduled task", !q("sch-task-release-manager-weekly")
      && !!q("sch-task-experience-review"));
    q("sch-filter-elsewhere").click();
    await wait(50);
    check("running-elsewhere hides scheduler tasks", q("sch-tasks").style.display === "none");
    page.setView("all");
    await wait(50);

    // US6: open the release manager: pending banner, history, runs.
    q("sch-task-release-manager-weekly").click();
    await wait(150);
    check("url names the task and its org",
      window.location.hash === "#task=release-manager-weekly&org=autonomy");
    const det = q("sch-detail-release-manager-weekly");
    check("detail open", !!det);
    check("pending banner", q("sch-pending") && q("sch-pending").style.display !== "none");
    const changed = q("sch-changes").textContent;
    check("pending change names what changed",
      changed.includes("trigger") && changed.includes("17:00") && changed.includes("summary"));
    check("history keeps all three enables (Home, SJC, Home)",
      q("sch-history").querySelectorAll("tbody tr").length === 3
      && q("sch-history").textContent.includes("on SJC"));
    const hist = q("sch-history").textContent;
    check("history says the operator enabled it", hist.includes("enabled") && hist.includes("operator"));
    check("definition shown", q("sch-definition").textContent.includes("release-run"));
    const runs = q("sch-runs").textContent;
    check("run row with its slot and result",
      runs.includes("slot 20261123T1600Z") && runs.includes("succeeded"));
    check("host choice lists the fleet", q("sch-host").options.length === 2);

    // Enable this version: sends exactly the definition it showed.
    const btn = q("sch-enable");
    check("enable button offers this version", btn.textContent.includes("Enable this version"));
    btn.click();
    await wait(150);
    const sent = posts.find((p) => p.url.endsWith("/release-manager-weekly/enable"));
    check("enable posted the shown definition's hash",
      sent && sent.body.task_sha256 === sim.details["release-manager-weekly"].task_sha256);
    check("enable posted a host", sent && /^[0-9a-f]{64}$/.test(sent.body.host));
    check("enable named the task's org", sent && sent.full.includes("?org=autonomy"));

    // US5: the pipeline's runs show the account the ranking chose.
    q("sch-task-experience-review").click();
    await wait(150);
    const action = q("sch-action");
    check("the agent action it runs is shown before Enable",
      action && action.textContent.includes("claude-opus-5-5")
      && q("sch-action-prompt").textContent.includes("Review this run"));
    check("hourly limit shown", q("sch-limit").textContent.includes("12"));
    check("account and method shown",
      q("sch-detail-experience-review").textContent.includes("account acct-fresh (headroom)"));

    if (failures === 0) console.log("PASS scheduler_page");
    process.exit(failures === 0 ? 0 : 1);
  } catch (err) {
    console.error("HARNESS ERROR: " + (err && err.stack || err));
    process.exit(1);
  }
})();
