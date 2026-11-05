// Tokens page fragment (jsdom + vendored Alpine): the approved design fed by
// /api/tokens/summary. Asserts what the operator asked the screen to answer:
// is tracking live per machine, spend by account with session counts, an
// account's weekly reading and its refusals, and a long session drawn by day.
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

let failures = 0;
function check(name, cond) {
  if (!cond) { failures += 1; console.error("FAIL: " + name); }
}

const NOW = Math.floor(Date.now() / 1000);
const GMAIL = "aaaaaaaa-0000-4000-8000-00000000000a";
const NET = "bbbbbbbb-0000-4000-8000-00000000000b";
const counts = (out) => ({ input_tokens: 10, cache_creation_tokens: 20,
  cache_read_tokens: 1000, output_tokens: out, calls: 3 });
const accounts = {
  [GMAIL]: { account: GMAIL, alias: "gmail", harness: "claude",
             reading: { weekly_used_percent: 97, weekly_resets_at: NOW + 3 * 86400 } },
  [NET]: { account: NET, alias: "auto-network", harness: "claude",
           reading: { weekly_used_percent: 7, weekly_resets_at: NOW + 5 * 86400 } },
};
const session = (name, out, first, last) => Object.assign(counts(out), {
  tmux_name: name, machine: "SJC-2", label: "PROJ-9984", org: "anchore",
  accounts: [GMAIL], model: "claude-opus-5-5", first_at: first, last_at: last });
const machines = [
  { label: "Home", machine_pub: "h", local: true, reachable: true,
    health: { last_call_at: NOW - 60, calls_today: 342 } },
  { label: "SJC-2", machine_pub: "s", local: false, reachable: false, error: "timed out", health: null },
];
const day = 86400, since30 = Math.floor((NOW - 30 * day) / day) * day;
const limit = { at: NOW - 3600, tmux_name: "auto-1005-151028", account: GMAIL,
                model: "claude-opus-5-5", detail: "You're out of usage credits.", machine: "SJC-2" };
const overview = {
  range: "30d", since: since30, until: NOW, bucket: day, accounts, machines,
  totals: Object.assign(counts(500), { sessions: 2 }),
  buckets: [Object.assign({ t: since30 + day, account: GMAIL }, counts(400)),
            Object.assign({ t: since30 + 2 * day, account: NET }, counts(100))],
  by_account: [Object.assign({ key: GMAIL, harness: "claude", sessions: 4 }, counts(400)),
               Object.assign({ key: NET, harness: "claude", sessions: 2 }, counts(100))],
  by_org: [Object.assign({ key: "anchore", sessions: 3 }, counts(500))],
  by_model: [Object.assign({ key: "claude-opus-5-5", sessions: 3 }, counts(500))],
  sessions: [session("auto-1005-151028", 400, NOW - 30 * day, NOW - 60)],
  limits: [limit], account_history: [],
};
const since48 = Math.floor((NOW - 2 * day) / 3600) * 3600;
const account = Object.assign({}, overview, {
  range: "48h", since: since48, bucket: 3600,
  buckets: [Object.assign({ t: since48 + 7200, account: GMAIL }, counts(400))],
  by_account: [overview.by_account[0]],
});
const sessionDaily = Object.assign({}, overview, { range: "90d", bucket: day, since: since30,
  account_history: [{ since: NOW - 30 * day, account: GMAIL }] });
const sessionHourly = Object.assign({}, sessionDaily, { bucket: 3600 });

const asked = [];
function respond(url) {
  const q = String(url).split("?")[1] || "";
  asked.push(q);
  let body = null;
  if (q === "range=30d") body = overview;
  else if (q.startsWith("range=48h&account=")) body = account;
  else if (q.includes("session=") && q.includes("bucket=86400")) body = sessionDaily;
  else if (q.includes("session=")) body = sessionHourly;
  return Promise.resolve({ ok: !!body, status: body ? 200 : 404,
    json: () => Promise.resolve(body || { error: "unexpected " + q }) });
}

const html = `<!doctype html><html><head></head><body>
<header><input id="global-search"><div id="app-topbar-slot"></div></header>
<main id="content">${fragment}</main></body></html>`;
const dom = new JSDOM(html, { runScripts: "dangerously", url: "https://localhost:8080/tokens",
                              pretendToBeVisual: true });
const { window } = dom;
window.fetch = respond;
window.scrollTo = () => {};
window.eval(pageJs);
window.eval(alpine);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  try {
    await wait(300);
    const d = window.document;
    const root = d.querySelector('[data-testid="tokens-fragment-root"]');
    check("fragment mounted", !!root);
    const comp = window.Alpine.$data(root);
    const text = () => d.body.textContent.replace(/\s+/g, " ");

    check("overview asks the fleet summary", asked[0] === "range=30d");
    check("Home is live", /Home\s*live/.test(text()));
    check("an unreachable machine is named", text().includes("SJC-2 (unreachable)"));
    check("accounts by alias", text().includes("gmail") && text().includes("auto-network"));
    const rows = comp.breakdowns()[0].rows;
    check("account rows carry session counts", rows[0].t.sessions === 4 && rows[1].t.sessions === 2);
    check("top session listed", text().includes("auto-1005-151028"));
    check("chart has the 30 days", comp.chart().bars.length >= 30);

    comp.open("account", GMAIL);
    await wait(200);
    check("account asks its 48 hours", asked.includes("range=48h&account=" + GMAIL));
    check("weekly reading shown", text().includes("97%"));
    check("refusal listed", text().includes("You're out of usage credits."));

    comp.back();
    await wait(100);
    comp.open("session", "auto-1005-151028");
    await wait(300);
    check("a month-long session is redrawn by day",
      asked.some((q) => q.includes("session=auto-1005-151028") && q.includes("bucket=86400")));
    check("session chart titled per day", comp.chartTitle().includes("per day"));
    check("session account span shown", comp.sess().account_spans[0].alias === "gmail");
  } catch (err) {
    failures += 1;
    console.error("FAIL: exception " + (err && err.stack || err));
  }
  if (failures) { console.error(failures + " failure(s)"); process.exit(1); }
  console.log("PASS tokens_page");
  process.exit(0);
})();
