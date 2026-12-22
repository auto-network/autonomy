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

// What spend_state.build made of a filled ledger (test_spend_state writes it).
const spend = JSON.parse(fs.readFileSync(path.join(__dirname, "spend_state.json"), "utf8"));
const asked = [], sent = [];
function respond(url, options) {
  if (options && options.method) {
    sent.push([options.method, String(url), options.body ? JSON.parse(options.body) : null]);
    if (String(url).includes("/resume")) spend.stopped = [];
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
  }
  if (String(url) === "/api/tokens/spend") {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(JSON.parse(JSON.stringify(spend))) });
  }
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

    // ── Spend: only labels, and values of the state ──
    comp.show("spend");
    await wait(300);
    const sp = d.querySelector('[data-testid="tokens-spend"]');
    check("spend shows how many run", sp.querySelector(".big").textContent === String(spend.running));
    check("25 hours are drawn", sp.querySelectorAll(".plot button").length === 25);
    check("the address names the view", window.location.search === "?view=spend");
    const words = () => {
      const walk = d.createTreeWalker(sp, window.NodeFilter.SHOW_TEXT), out = [];
      let n;
      while ((n = walk.nextNode())) if (n.textContent.trim() && !n.parentElement.closest("template")) out.push(n.textContent.trim());
      return out;
    };
    const names = [];
    JSON.stringify(spend, (k, v) => { if (typeof v === "string") names.push(v); return v; });
    const LABELS = ["Running", "Incomplete", "Missing", "at once", "Estimate", "Next", "Since", "Runs", "Weekly limits", "OpenRouter", "Limit",
      "None", "Total", "Unexplained", "Balance", "Resume", "Stop", "Not recorded", "Started at", "Last hour", "Last 24 hours",
      "\u2190 Tokens", "run", "runs", "\u00b7", "\u2212", "+", "Loading", "now"]
      .concat(...["payer", "amount", "lined", "by"].map((k) => Object.values(window.SPEND_LABELS[k])));
    const shown = (t) => LABELS.includes(t) || names.includes(t) || spend.accounts.some((a) => [a.harness, a.alias].filter(Boolean).join(" ") === t)
      || /^[\u2014\u00d7<$\d.,:/% ]*( ?[AP]M)?$/.test(t.replace(/\u202f/g, " ")) || /^(in )?\d+[smhd]( left| ago)?$/.test(t);
    const typed = words().filter((t) => !shown(t));
    check("every word is a label or a value: " + JSON.stringify(typed), typed.length === 0);
    const c = spend.stopped[0];
    sp.querySelector('[data-testid="resume"]').click();
    await wait(200);
    check("resume names the use and its organization",
      sent[0][0] === "POST" && sent[0][1] === "/api/use/" + encodeURIComponent(c.use) + "/resume?org=" + c.org);
    check("the page follows the state", !sp.querySelector('[data-testid="stopped"]'));
    sp.querySelector('[data-testid="use-' + c.use + '"]').click();
    await wait(100);
    const typed2 = words().filter((t) => !shown(t));
    check("nor on the detail: " + JSON.stringify(typed2), typed2.length === 0);
    sp.querySelectorAll(".pm button")[1].click();
    sp.querySelectorAll(".pm button")[1].click();
    await wait(900);
    check("a limit is saved once, as it ended", sent.length === 2 && sent[1][0] === "PUT"
      && sent[1][2].per_hour === c.per_hour + 10 && sent[1][2].per_day === c.per_day);
    // two controls within the same moment, then the page is left at once
    const view = window.Alpine.$data(sp);
    const other = view.uses.flatMap((u) => u.controls).find((x) => x.use !== c.use)
      || Object.assign(JSON.parse(JSON.stringify(c)), { use: "another.use" });
    view.limit(c, "per_hour", 5);
    view.limit(other, "per_day", 10);
    await wait(900);
    check("each control's limit is saved", sent.slice(2).map((s) => s[1]).sort().join() ===
      [c.use, other.use].map((u) => "/api/use/" + u + "/limit?org=autonomy").sort().join());
    view.limit(c, "per_hour", 5);
    const before = sent.length;
    comp.show("overview");
    await wait(100);
    check("leaving the view sends what still waits", sent.length === before + 1 && sent[before][2].per_hour === c.per_hour);
    comp.show("spend");
    await wait(300);
    const again = window.Alpine.$data(d.querySelector('[data-testid="tokens-spend"]'));
    again.limit(c, "per_hour", 5);
    window.dispatchEvent(new window.Event("pagehide"));
    check("closing the page does too", sent.length === before + 2);
    await wait(200);                                    // saving reads the state again
    again.machines[0].missing = ["spend"];
    await wait(50);
    check("a missing machine is named where its share is missing",
      /Missing\s*Home/.test(d.querySelector('[data-testid="today"]').textContent)
      && !/Missing/.test(d.querySelector('[data-testid="running"]').textContent));
    comp.show("overview");
    await wait(100);
    check("back to accounts", window.location.search === "" && text().includes("Top sessions"));
  } catch (err) {
    failures += 1;
    console.error("FAIL: exception " + (err && err.stack || err));
  }
  if (failures) { console.error(failures + " failure(s)"); process.exit(1); }
  console.log("PASS tokens_page");
  process.exit(0);
})();
