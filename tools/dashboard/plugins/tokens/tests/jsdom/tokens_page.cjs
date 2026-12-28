// The Spend screen (jsdom + vendored Alpine), fed screen_state.json as
// GET /api/tokens/screen answers it: what stands there, what a tap does, what
// goes out to stop work or change a limit, and what is said when a figure, a
// machine or the whole answer is missing.
"use strict";
process.env.TZ = "America/Chicago";
const fs = require("fs"), path = require("path"), { JSDOM } = require("jsdom");
const ROOT = path.resolve(__dirname, "..", ".."), REPO = path.resolve(ROOT, "..", "..", "..", "..");
const read = (...p) => fs.readFileSync(path.join(...p), "utf8");
const STATE = JSON.parse(read(__dirname, "screen_state.json")), PLAN = JSON.parse(read(__dirname, "plan_state.json"));
let failures = 0, n = 0;
const check = (name, ok) => { n += 1; if (!ok) { failures += 1; console.error("FAIL: " + name); } };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const WORK = { things: [["Lending rules", 4, 3, 2], ["Seed list", 1, 0, 3], ["", null, null, 4], ["Tool drills", 2, 1, 5], ["Garden plan", 1, 1, 6], ["Rota", 1, 0, 7], ["Open day", 1, 0, 8]]
  .map(([label, n, found, ago], i) => ({ org: "tools", kind: i === 5 ? "session" : "note", id: i === 5 ? "auto-5@" + "bb22".repeat(16) : "n" + i, label, n, found, last: 1798034400 - ago * 60 })), more: 0, unsaid: 12, missing: [] };

async function open(answer, address = "https://dash/tokens") {
  const dom = new JSDOM(`<body>${read(ROOT, "page.html")}</body>`, { runScripts: "outside-only", url: address, pretendToBeVisual: true });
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
  const good = (url) => ({ body: String(url).startsWith("/api/tokens/plan?") ? PLAN : String(url).startsWith("/api/tokens/work?") ? WORK : STATE });
  let p = await open(good);
  // -- the page
  const q = new URL(p.sent[0].url, "https://dash");
  const days = q.searchParams.get("days").split(",").map(Number);
  check("it asks for its own eight midnights", q.pathname === "/api/tokens/screen" && days.length === 8 && days.every((d) => new Date(d * 1000).getHours() === 0));
  const march = p.w.eval("tokensPage()").midnights(new Date(2027, 2, 16, 12));
  check("the day the clock changes in has 23 hours", (march[5] - march[4]) / 3600 === 23 && march.length === 8);
  check("today: sessions and background, and the most of it in a day", /^Today Estimated 7\.2% of your weekly limits 1 day 7 days 30 days 8% Thu .* Wed Your sessions 6\.6% Background at most 5\.4% a day 0\.6%$/.test(p.text('[data-part="use"]')));
  { const W = p.w.eval("TOKENS_WORDS"), shown = [...p.w.document.querySelectorAll('[data-part="results"]')].map((e) => e.style.display === "none" ? "" : e.textContent);
    check("a librarian's line says how often it was right; other local work has none", shown.join() === ",3 found \u00b7 2 confirmed \u00b7 1 wrong");
    check("and nothing when there is nothing to say", W.results(undefined) === "" && W.results({ found: 0, right: 0, wrong: 0 }) === "" && W.results({ found: 1, right: 0, wrong: 0 }) === "1 found"); }
  check("once, that it is an estimate", (p.text(".tk").match(/Estimated/g) || []).length === 1);
  check("what is used of each", /Work resets in 5 days 33% used \| Personal resets in 30 hours 79% used \| Codex No reading$/.test(p.text('[data-part="left"] .r')));
  check("background work, the heaviest first", /^Checks for private information 0\.4% 48 of 300 runs \| /.test(p.text('[data-part="background"] .r')) && /Question reviews <\$0\.01 38 of 400 runs$/.test(p.text('[data-part="background"] .r')));
  check("one organization of two stopped it", p.text('[data-part="background"] .r').includes("Building tasks 0.1% 1 of 40 runs Stopped in Tools"));
  check("five sessions and the others", p.text('[data-part="sessions"] .r').endsWith("Volunteer rota 0.7% | Others 1.6%"));
  await p.tap('[data-part="sessions"] .r', "Others");
  check("all of them, and those without a name on their own", p.text('[data-part="sessions"] .r').endsWith("far too long for one line of a phone 0.3% | Others 0.2%"));
  check("nothing is missing today", !p.text('[data-part="use"] .key').includes("Not measured"));
  await p.tap('[data-part="use"] .plot button:nth-of-type(6)');
  check("calls that can't be weighed are said, for their day", p.text('[data-part="use"] .key').endsWith("Not measured 12 of 905 calls"));
  await p.tap('[data-part="use"] .plot button:nth-of-type(4)');
  check("another day", p.text('[data-part="use"] h2') === "Sunday" && p.text('[data-part="background"] .r').startsWith("Project status 2.1% 150 of 150 runs Limit reached"));
  await p.tap('[data-part="use"] .plot button:nth-of-type(7)');
  // -- closer and further
  const use = (sel) => p.text('[data-part="use"] ' + sel), bars = () => p.w.document.querySelectorAll('[data-part="use"] .plot button');
  await p.tap('[data-part="zoom"] button', "1 day");
  check("a day has its hours, and the day's sums above them", bars().length === 24 && use("h2") === "Today" && use(".all").startsWith("7.2%") && /12 AM 12 PM 12 AM/.test(use("")));
  bars()[9].click(); await wait(40);
  check("one hour", use("h2") === "9 AM to 10 AM" && use(".key") === "Your sessions 1.1% Background 0.1%" && use(".all").startsWith("1.2%") && use(".top") === "2%" && p.text('[data-part="sessions"] .f').startsWith("Sessions Today 6.6%"));
  bars()[9].click(); await wait(40);
  check("a second tap is the whole day again", use("h2") === "Today");
  await p.tap('[data-part="zoom"] button', "30 days");
  check("thirty days, the last one chosen", bars().length === 30 && use("h2") === "Yesterday" && /Nov 23 Yesterday/.test(use("")));
  bars()[0].click(); await wait(40);
  check("an earlier one", use("h2") === "Mon, Nov 23" && bars()[0].getAttribute("aria-pressed") === "true");
  await p.tap('[data-part="zoom"] button', "7 days");
  check("and back to the day that was chosen", use("h2") === "Today" && bars().length === 7);
  // -- one kind of work
  await p.tap('[data-part="background"] .r', "Building tasks");
  check("it says what stopping means, for each organization", p.text(".sheet .btn") === "Start again | Stop" && p.text(".sheet h2") === "Worked on | Tools | Seedlings" && p.text(".sheet").includes("Tasks wait in line while this is stopped."));
  check("and since when one is stopped", /^Tools: Stopped, \w+ \d+:\d\d [AP]M$/.test(p.text('[data-part="stopped"]')));
  p.sent.length = 0;
  await p.tap(".sheet .btn", "Start again");
  check("start again goes to its own organization", p.sent[0].method === "POST" && p.sent[0].url === "/api/use/bead.build/resume?org=tools" && p.sent[1].url.startsWith("/api/tokens/screen"));
  p.sent.length = 0;
  for (const _ of [1, 2, 3]) await p.tap(".sheet .pm button[aria-label=Raise]");
  check("a tap is seen at once and not sent yet", p.text(".sheet .pm b").startsWith("20 | 20") && p.sent.length === 0);
  await wait(700);
  check("three taps are one save", p.sent.filter((s) => s.method === "PUT").length === 1 && p.sent[0].url === "/api/use/bead.build/limit?org=tools" && p.sent[0].body.per_hour === 20 && p.sent[0].body.per_day === 20);
  p.answer = (url, o) => o.method ? { status: 500 } : good(url);
  await p.tap(".sheet .btn", "Stop");
  check("what wasn't saved is said, and the old state stands there", p.text(".sheet .say") === "That wasn\u2019t saved. Try again." && p.text(".sheet .btn") === "Start again | Stop");
  p.answer = good; await p.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await wait(30);
  check("the next refresh doesn't take that away", p.text(".sheet .say") === "That wasn\u2019t saved. Try again.");
  await p.tap(".sheet .back");
  check("the way back does", p.text(".tk > .say") === "");
  // -- what it was busy with
  await p.tap('[data-part="background"] .r', "Question reviews");
  const work = (sel = "") => p.text('[data-part="work"] ' + sel), asked = p.sent.filter((s) => s.url.startsWith("/api/tokens/work?")).pop().url;
  check("asked for that day alone", asked === "/api/tokens/work?use=summary.question-review&since=" + STATE.days[6].at + "&until=" + (STATE.days[6].at + 86400));
  check("the latest first, how often, when, and what came of it", work(".r").startsWith("Lending rules 4 times \u00b7 last at ") && /3 suggestions \| Seed list once .* no suggestions \| Without a title last at \d+:\d\d [AP]M \| /.test(work(".r")) && work(".r").endsWith("| 1 more"));
  check("what isn't known is said", work().endsWith("Not recorded for 12 runs"));
  await p.tap('[data-part="work"] button');
  check("the rest, each with the way to it", [...p.w.document.querySelectorAll('[data-part="work"] a')].map((e) => e.getAttribute("href")).slice(4).join() === "/graph/n4,/session/session/auto-5@" + "bb22".repeat(16) + ",/graph/n6" && !work("button"));
  await p.tap(".sheet .back");
  p.answer = (url) => String(url).startsWith("/api/tokens/work?") ? { body: { things: [], more: 0, unsaid: 0, missing: [] } } : good(url);
  await p.tap('[data-part="background"] .r', "Question reviews");
  check("nothing that day: no empty list", work() === "" && p.text(".sheet .btn") === "Stop");
  await p.tap(".sheet .back");
  p.answer = (url) => String(url).startsWith("/api/tokens/work?") ? { status: 503 } : good(url);
  await p.tap('[data-part="background"] .r', "Question reviews");
  check("it could not be read, and the limits still stand there", work() === "Worked on This can\u2019t be loaded right now." && p.text(".sheet .btn") === "Stop");
  p.answer = good; await p.tap(".sheet .back");
  { const from = await open(good, "https://dash/tokens?work=summary.question-review&at=" + (STATE.days[4].at + 3600)); await wait(80);
    check("a card about stopped work opens it, on the day it stopped", from.text(".sheet h1") === "Question reviews" && from.text(".sheet .sub").includes("18 runs") && from.sent.some((s) => s.url.includes("since=" + STATE.days[4].at)));
    await from.tap(".sheet .back"); await from.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await wait(30);
    check("once: the next refresh leaves it closed", from.text(".sheet h1") === "" && from.errors.length === 0);
    const none = await open(good, "https://dash/tokens?work=nothing.known");
    check("work that isn't there: the page as it is", none.text(".sheet h1") === "" && none.text(".tk").startsWith("Today") && none.errors.length === 0); }
  // -- the other views
  await p.tap('[data-part="sessions"] .r', "Seed catalogue");
  check("a session: its days, what it paid, its plan, the way to it", /Seedlings.*Today 0\.3% Paid by the call \$1\.12 Plan Work Open the session$/.test(p.text(".sheet")) && p.w.document.querySelector(".sheet a.btn").getAttribute("href") === "/session/session/auto-7@" + "aa11".repeat(16));
  await p.tap(".sheet .back");
  // -- what is paid in dollars: by its figures alone
  const money = () => p.text('[data-part="accounts"] .r'), root = () => p.w.eval("Alpine.$data(document.querySelector('.tk'))");
  check("a limit, a credit we work out, and cost alone", money() === "OpenRouter $2.91 left $7.09 used of $10 resets in 8 days | Anthropic Work about $63 left $37.20 used of $100 resets in 8 days | Anthropic Studio $12.40 this month $0.85 today");
  check("a bar where there is something to draw it against", [...p.w.document.querySelectorAll('[data-part="accounts"] .m')].map((e) => e.style.display === "none" ? "" : e.firstElementChild.style.width.slice(0, 4)).join() === "70.9,37.2,");
  check("each with its mark", p.w.document.querySelectorAll('[data-part="accounts"] .who svg').length === 3);
  await p.tap('[data-part="accounts"] .r', "Work");
  check("all its figures", /^\u2039 Tokens Anthropic Work Today \$3\.10 This month \$37\.20 Credit \$100 a month Balance about \$62\.80 Resets in 8 days As of 9:00 AM$/.test(p.text(".sheet")));
  const only = (more, of = 0) => { const s = JSON.parse(JSON.stringify(STATE)); s.accounts = [{ ...s.accounts[of], ...more }]; p.answer = (url) => String(url).startsWith("/api/tokens/plan?") ? { body: PLAN } : { body: s }; return root().load().then(() => wait(40)); };
  await p.tap(".sheet .back"); await only({ trouble: { since: 1797883200, why: "refused" }, as_of: 1797883200 }, 1);
  check("a key that is refused: the last figures, and from when they are", money() === "Anthropic Work about $63 left $37.20 used of $100 resets in 8 days The key isn\u2019t accepted any more. Figures from Monday 2:00 PM");
  await only({ trouble: { since: 1798000000, why: "no-key" }, as_of: null, today: null, month: null, limit: null, left_of_limit: null, balance: null, resets_at: null });
  check("one that was never read", money() === "OpenRouter No reading The key is missing.");
  await only({ balance: { usd: .4, from: "reported" } });
  check("a balance that ends before the limit, with nothing to draw it against", money() === "OpenRouter $0.40 left $7.09 this month");
  await only({ limit: null, left_of_limit: null, balance: { usd: -.02, from: "reported" } });
  check("nothing left", money() === "OpenRouter $0 left $7.09 this month");
  await only({ limit: null, left_of_limit: null, every: null, resets_at: null, month: { usd: 12.4, from: "reported" } });
  check("a balance without a limit: what is left, and what the month cost, without a bar", money() === "OpenRouter $14.20 left $12.40 this month" && p.w.document.querySelector('[data-part="accounts"] .m').style.display === "none");
  await only({ limit: null, left_of_limit: null, month: null });
  check("or the day, where the month isn't told", money() === "OpenRouter $14.20 left $1.40 today");
  await only({ limit: null, left_of_limit: null, balance: { usd: -.02, from: "reported" } });
  await p.tap('[data-part="accounts"] .r', "OpenRouter");
  check("a balance below nothing", /Balance -\$0\.02 /.test(p.text(".sheet")));
  await p.tap(".sheet .back");
  await only({});
  await p.tap('[data-part="accounts"] .r', "OpenRouter");
  check("alone, with who paid by the call, and what nobody recorded", /Limit \$10 a month Balance \$14\.20 .*Today \$1\.12 Seed catalogue.* \$1\.12 Question reviews <\$0\.01 and more Not explained by a recorded call \$0\.28$/.test(p.text(".sheet")));
  p.answer = good; await root().load(); await wait(30);
  await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "Personal");
  const plan = (sel = "") => p.text('[data-part="plan"] ' + sel), pic = () => p.w.document.querySelector('[data-part="plan"] svg');
  check("the plan is asked for by its account", p.sent[p.sent.length - 1].url === "/api/tokens/plan?account=a2");
  check("a plan: how much, how fast, and how long that lasts", /^20% used new week Monday Since reset 1 day 7 days/.test(plan(".card")) && /2\.0% an hour since the reset At this pace it\u2019s used up Friday around \d+ [AP]M/.test(plan(".card")));
  check("what used it since then, each with the way to it", /Since 4:01 AM Lending desk 6% Garden website 4% .*Checks for private information 2% Others 1%/.test(plan('[data-part="who"]')) && p.w.document.querySelector('[data-part="who"] a').getAttribute("href") === "/session/session/auto-1@" + "aa11".repeat(16) && !p.w.document.querySelectorAll('[data-part="who"] a')[4].hasAttribute("href"));
  check("the line breaks at the reset, the reset has its time", pic().querySelectorAll("path.l").length === 2 && /Reset 4:01 AM/.test(pic().textContent) && /Used in each hour/.test(pic().textContent));
  await p.tap('[data-part="plan"] .seg button', "7 days");
  check("seven days: the new week as well", pic().querySelectorAll("path.l").length === 3 && /Used in each 6 hours/.test(pic().textContent) && /Most used: \w+ \d+ [AP]M to \d+ [AP]M About \d+% of the week in that time/.test(plan(".card")));
  await p.tap('[data-part="plan"] .seg button', "1 day");
  const box = p.w.document.querySelector('[data-part="plan"] .pic');
  pic().getBoundingClientRect = () => ({ left: 0, width: 386 });
  box.dispatchEvent(new p.w.MouseEvent("pointermove", { clientX: 380, bubbles: true })); await wait(40);
  check("one hour of it", /1 PM to 2 PM: \d% Then at 20% of the week/.test(plan(".card")) && pic().querySelectorAll("rect.off").length === pic().querySelectorAll("rect").length - 1);
  check("nothing is drawn that isn't a number", !/NaN|undefined|null/.test(pic().outerHTML));
  p.answer = (url) => String(url).startsWith("/api/tokens/plan?") ? { body: { ...PLAN, missing: ["Home"], used: null, line: [], slots: PLAN.slots.map((x) => [x[0], null]), who: PLAN.who.map((w) => ({ ...w, used: null })), others: null, reset: false } } : good(url);
  await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "Codex");
  check("no reading: nothing made up", /^No answer from Home No reading/.test(plan().replace(/^(.*?) \| .*/, "$1")) && !/NaN|an hour since/.test(plan()) && /Lending desk \u2013/.test(plan('[data-part="who"]')));
  p.answer = (url) => String(url).startsWith("/api/tokens/plan?") ? { status: 503 } : good(url);
  await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "Work");
  check("it could not be read", plan().startsWith("This can\u2019t be loaded right now."));
  p.answer = (url) => String(url).startsWith("/api/tokens/plan?") ? { body: { ...PLAN, missing: ["Home"] } } : { body: { ...STATE, machines: [{ label: "Desk", missing: [] }, { label: "Home", missing: ["days"] }] } };
  await p.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await p.tap(".sheet .back"); await p.tap('[data-part="left"] .r', "Work");
  check("a computer that doesn't answer is said once", p.text(".sheet .say") === "No answer from Home");
  p.answer = good; await p.w.eval("Alpine.$data(document.querySelector('.tk')).load()"); await wait(30);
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
  Object.assign(bare, { week_known: false, others: { n: 0, used: null }, history: null, left: [], accounts: [], local: [], machines: [{ label: "Desk", missing: [] }, { label: "Home", missing: ["days"] }] });
  bare.background.most_in_a_day = null;
  p = await open(() => ({ body: bare }));
  check("no week can be told: a dash, never zero", /^– of your weekly limits$/.test(p.text('[data-part="use"] .all')) && /^Your sessions – Background –/.test(p.text('[data-part="use"] .key')) && !p.text(".tk").includes("0%") && !p.text(".tk").includes("NaN") && !p.text(".tk").includes("Estimated"));
  const card = p.w.eval("tokensPage()"), d = (sessions, more) => Object.assign({ sessions, background: 0, unknown: 0, calls: 10, uncounted: 0 }, more);
  const scale = (...days) => { card.days = days; return card.scale(); };
  check("the bars stand against a round number", [scale(d(.9)), scale(d(7.2)), scale(d(39.8, { background: 1.5 })), scale(d(null))].join() === "1,8,50,1");
  check("a day most of which can't be measured is marked", card.mostlyMissing(d(.3, { uncounted: 6 })) && !card.mostlyMissing(d(.3, { uncounted: 5 })) && !card.mostlyMissing(d(0, { calls: 0 })));
  check("no hole where the bars would be, and the days can still be chosen", p.w.document.querySelector('[data-part="use"] .plot').classList.contains("flat") && p.w.document.querySelectorAll('[data-part="use"] .plot button').length === 7);
  check("a machine that didn't answer is named", p.text(".tk > .say") === "No answer from Home");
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
