// The Spend screen (jsdom + vendored Alpine), fed screen_state.json as
// GET /api/tokens/screen answers it: what stands there, what a tap does, what
// goes out to stop work or change a limit, and what is said when a figure, a
// machine or the whole answer is missing.
"use strict";
process.env.TZ = "America/Chicago";
const fs = require("fs"), path = require("path"), { JSDOM } = require("jsdom");
const ROOT = path.resolve(__dirname, "..", ".."), REPO = path.resolve(ROOT, "..", "..", "..", "..");
const read = (...p) => fs.readFileSync(path.join(...p), "utf8");
const STATE = JSON.parse(read(__dirname, "screen_state.json"));
let failures = 0, n = 0;
const check = (name, ok) => { n += 1; if (!ok) { failures += 1; console.error("FAIL: " + name); } };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function open(answer) {
  const dom = new JSDOM(`<body>${read(ROOT, "page.html")}</body>`, { runScripts: "outside-only", url: "https://dash/tokens", pretendToBeVisual: true });
  const w = dom.window, sent = [], errors = [];
  w.addEventListener("error", (e) => errors.push(String(e.message)));
  w.console.warn = w.console.error = (...a) => errors.push(a.join(" "));
  const p = { w, sent, errors, answer };
  w.fetch = (url, opt = {}) => {
    sent.push({ url, method: opt.method || "GET", body: opt.body ? JSON.parse(opt.body) : null });
    const a = p.answer(url, opt);
    return Promise.resolve({ ok: a.status === undefined || a.status < 400, status: a.status || 200, json: () => Promise.resolve(JSON.parse(JSON.stringify(a.body || {}))) });
  };
  w.eval(read(REPO, "tools", "dashboard", "static", "js", "lib", "session-address.js"));
  w.eval(read(ROOT, "page.js"));
  w.eval(read(REPO, "tools", "dashboard", "static", "vendor", "alpine-3.15.12.min.js"));
  await wait(60);
  const visible = (e) => { for (let x = e; x && x.style; x = x.parentElement) if (x.style.display === "none") return false; return true; };
  p.text = (sel) => [...w.document.querySelectorAll(sel)].filter(visible).map((e) => [...(function* leaf(x) { for (const c of x.childNodes) if (c.nodeType === 3) yield c.data; else if (c.nodeName !== "TEMPLATE" && c.nodeName !== "STYLE" && visible(c)) yield* leaf(c); })(e)].join(" ").replace(/\s+/g, " ").trim()).join(" | ");
  p.tap = async (sel, words) => { const e = [...w.document.querySelectorAll(sel)].find((x) => visible(x) && (!words || x.textContent.includes(words))); if (!e) { check("there is " + sel + " " + words, false); return; } e.click(); await wait(40); };
  return p;
}

(async () => {
  const good = () => ({ body: STATE });
  let p = await open(good);
  // -- the page
  const q = new URL(p.sent[0].url, "https://dash");
  const days = q.searchParams.get("days").split(",").map(Number);
  check("it asks for its own eight midnights", q.pathname === "/api/tokens/screen" && days.length === 8 && days.every((d) => new Date(d * 1000).getHours() === 0));
  const march = p.w.eval("tokensPage()").midnights(new Date(2027, 2, 16, 12));
  check("the day the clock changes in has 23 hours", (march[5] - march[4]) / 3600 === 23 && march.length === 8);
  check("today: sessions and background, and the most of it in a day", /Today of your weekly limits 6\.6% Your sessions 0\.6% Background at most 5\.4% a day/.test(p.text('[data-part="use"]')));
  check("once, that it is an estimate", (p.text(".tk").match(/Estimated from what each plan reports/g) || []).length === 1);
  check("what is used of each", /Work resets in 5 days 33% used \| Personal resets in 30 hours 79% used \| Codex No reading \| OpenRouter resets in 8 days \$7\.09 used/.test(p.text('[data-part="left"] .r')));
  check("background work, the heaviest first", /^Checks for private information 0\.4% 48 of 300 runs \| /.test(p.text('[data-part="background"] .r')) && /Question reviews <\$0\.01 38 of 400 runs$/.test(p.text('[data-part="background"] .r')));
  check("one organization of two stopped it", p.text('[data-part="background"] .r').includes("Building tasks 0.1% 1 of 40 runs Stopped in Tools"));
  check("five sessions and the others", p.text('[data-part="sessions"] .r').endsWith("Volunteer rota 0.7% | Others 1.6%"));
  await p.tap('[data-part="sessions"] .r', "Others");
  check("all of them, and those without a name on their own", p.text('[data-part="sessions"] .r').endsWith("far too long for one line of a phone 0.3% | Others 0.2%"));
  check("nothing is missing today", !p.text(".tk").includes("are missing here"));
  await p.tap('[data-part="use"] .plot button:nth-of-type(6)');
  check("calls that can't be weighed are said, for their day", p.text('[data-part="use"] .chip') === "12 of 905 calls are missing here: their plan or their model can\u2019t be measured yet.");
  await p.tap('[data-part="use"] .plot button:nth-of-type(4)');
  check("another day", p.text('[data-part="use"] h2') === "Sunday" && p.text('[data-part="background"] .r').startsWith("Project status 2.1% 150 of 150 runs Limit reached"));
  await p.tap('[data-part="use"] .plot button:nth-of-type(7)');
  // -- one kind of work
  await p.tap('[data-part="background"] .r', "Building tasks");
  check("it says what stopping means, for each organization", p.text(".sheet .btn") === "Start again | Stop" && p.text(".sheet h2") === "Tools | Seedlings" && p.text(".sheet").includes("Tasks wait in line while this is stopped."));
  p.sent.length = 0;
  await p.tap(".sheet .btn", "Start again");
  check("start again goes to its own organization", p.sent[0].method === "POST" && p.sent[0].url === "/api/use/bead.build/resume?org=tools" && p.sent[1].url.startsWith("/api/tokens/screen"));
  p.sent.length = 0;
  for (const _ of [1, 2, 3]) await p.tap(".sheet .pm button[aria-label=Raise]");
  check("a tap is seen at once and not sent yet", p.text(".sheet .pm b").startsWith("20 | 20") && p.sent.length === 0);
  await wait(700);
  check("three taps are one save", p.sent.filter((s) => s.method === "PUT").length === 1 && p.sent[0].url === "/api/use/bead.build/limit?org=tools" && p.sent[0].body.per_hour === 20 && p.sent[0].body.per_day === 20);
  p.answer = (url, o) => o.method ? { status: 500 } : good();
  await p.tap(".sheet .btn", "Stop");
  check("what wasn't saved is said, and the old state stands there", p.text(".sheet .say") === "That wasn\u2019t saved. Try again." && p.text(".sheet .btn") === "Start again | Stop");
  p.answer = good; await p.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await wait(30);
  check("the next refresh doesn't take that away", p.text(".sheet .say") === "That wasn\u2019t saved. Try again.");
  await p.tap(".sheet .back");
  check("the way back does", p.text(".tk > .say") === "");
  // -- the other views
  await p.tap('[data-part="sessions"] .r', "Seed catalogue");
  check("a session: its days, what it paid, its plan, the way to it", /Seedlings.*Today 0\.3% Paid by the call \$1\.12 Plan Work Open the session$/.test(p.text(".sheet")) && p.w.document.querySelector(".sheet a.btn").getAttribute("href") === "/session/session/auto-7@" + "aa11".repeat(16));
  await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "OpenRouter");
  check("who paid by the call, and what nobody recorded", /\$7\.09 used of \$10\.00 a month Today \$1\.12 Seed catalogue.* \$1\.12 Question reviews <\$0\.01 and more Not explained by a recorded call \$0\.28$/.test(p.text(".sheet")));
  await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "Personal");
  check("a plan: where, and by which sessions", /79% used · resets in 30 hours Used on Home Phone app 1\.2% Volunteer rota 0\.7%$/.test(p.text(".sheet")));
  await p.tap(".sheet .back"); await p.tap('[data-part="working"]');
  check("working now, with the hours to come", /8 Your sessions 1 Background 2 AM now 2 AM Expected$/.test(p.text(".sheet")) && p.w.document.querySelectorAll(".sheet .guess").length === 12);
  await p.tap(".sheet .back"); await p.tap('[data-part="history"]');
  check("history: thirty days, and what wasn't recorded has its own name", /Nov 23 Yesterday Your sessions Background Not recorded which/.test(p.text(".sheet")) && p.w.document.querySelectorAll(".sheet .c").length === 30);
  await p.tap(".sheet .seg button", "Model");
  check("models by their names", p.text(".sheet .r") === "Opus 5.6 80% | Haiku 5.5 20%");
  await p.tap(".sheet .seg button", "12 months"); await p.tap(".sheet .seg button", "Plan");
  check("twelve months, by plan", p.w.document.querySelectorAll(".sheet .c").length === 12 && p.text(".sheet .r").endsWith("No plan recorded 5.0%") && p.text(".sheet").includes("Jan This month"));
  check("no error so far", p.errors.length === 0 || (console.error(p.errors.slice(0, 3)), false));

  // -- what nobody knows
  const bare = JSON.parse(JSON.stringify(STATE));
  bare.days.forEach((d) => { d.sessions = d.background = d.unknown = null; });
  bare.sessions.forEach((s) => { s.used = null; }); bare.background.agents.forEach((a) => { if (a.used) a.used = null; });
  Object.assign(bare, { week_known: false, others: { n: 0, used: null }, history: null, left: [], local: [], machines: [{ label: "Desk", missing: [] }, { label: "Home", missing: ["days"] }] });
  bare.background.most_in_a_day = null;
  p = await open(() => ({ body: bare }));
  check("no week can be told: a dash, never zero", /– Your sessions – Background$/.test(p.text('[data-part="use"] .three')) && !p.text(".tk").includes("0%") && !p.text(".tk").includes("NaN") && !p.text(".tk").includes("Estimated"));
  check("no hole where the bars would be, and the days can still be chosen", p.w.document.querySelector('[data-part="use"] .plot').classList.contains("flat") && p.w.document.querySelectorAll('[data-part="use"] .plot button').length === 7);
  check("a machine that didn't answer is named", p.text(".tk > .say") === "No answer from Home, so this is not everything.");
  check("no history, no way to it", p.text('[data-part="history"]') === "" && p.text('[data-part="sessions"]').endsWith("Nothing"));
  check("no error without figures", p.errors.length === 0 || (console.error(p.errors.slice(0, 3)), false));
  p = await open(() => ({ status: 503 }));
  check("nothing could be loaded", p.text(".tk") === "This can\u2019t be loaded right now." && p.errors.length === 0);
  p.answer = good; await p.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await wait(30);
  check("and then it could", p.text(".tk").startsWith("Today") && p.text(".tk > .say") === "");
  if (failures) process.exit(1);
  console.log(`PASS tokens_page (${n} checks)`);
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
