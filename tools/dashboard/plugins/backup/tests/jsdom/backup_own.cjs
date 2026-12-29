// A computer's own backups on the Backup page, from "nothing yet" to a copy
// that failed, driven the way a person taps through it (jsdom + Alpine).
"use strict";
const fs = require("fs"), path = require("path"), { JSDOM } = require("jsdom");
const ROOT = path.resolve(__dirname, "..", ".."), REPO = path.resolve(ROOT, "..", "..", "..", "..");
const read = (...p) => fs.readFileSync(path.join(...p), "utf8");
let failures = 0;
const check = (name, ok) => { if (!ok) { failures += 1; console.error("FAIL: " + name); } };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const none = { destination: null, running: false, step: null, problem: "", backups: [], tracker: true, restore: "bash install" };
const at = new Date().toISOString();
const T7 = { id: "/media/T7", name: "T7", path: "/media/T7/Autonomy backups", same_disk: false, free: 2e12, keeps: 7 };
let homeKeeps = 3, node = none, refuse = "", asked = [];

const dom = new JSDOM(`<!doctype html><html><body><header><div id="app-topbar-slot"></div></header><main>${read(ROOT, "page.html")}</main></body></html>`,
  { runScripts: "dangerously", url: "https://localhost:8080/backup", pretendToBeVisual: true });
const { window } = dom, d = window.document;
window.fetch = (url, init) => {
  const key = String(url).split("?")[0];
  asked.push([key, init && init.body ? JSON.parse(init.body) : null]);
  let ok = true, body = {};
  if (key === "/api/backup/node") body = node;
  else if (key === "/api/backup/node/places") body = { places: [T7, { id: "home", name: "Home folder", path: "/home/ann/Autonomy backups", same_disk: true, free: 4e10, keeps: homeKeeps }] };
  else if (key === "/api/backup/node/place") { ok = !refuse; body = ok ? node : { error: refuse }; }
  else if (key === "/api/backup/node/run") body = node;
  return wait(20).then(() => ({ ok, status: ok ? 200 : 409, json: () => Promise.resolve(body) }));
};
window.eval(read(ROOT, "page.js"));
window.eval(read(REPO, "tools", "dashboard", "static", "vendor", "alpine-3.15.12.min.js"));

const seen = (el) => { for (let e = el; e && e !== d.body; e = e.parentElement) if (e.style.display === "none" || e.hidden) return false; return true; };
const own = () => d.querySelector('[data-testid="backup-own"]');
const heading = () => [...own().querySelectorAll("h1")].filter(seen).map((x) => x.textContent).join("|");
const button = (words) => [...own().querySelectorAll("button")].find((b) => seen(b) && b.textContent.includes(words));
const says = (words) => [...own().querySelectorAll("p,small,span,summary,li,dd")].some((x) => seen(x) && x.textContent.includes(words));
const tap = async (words) => { const b = button(words); check("there is a button: " + words, b && !b.disabled); if (b) b.click(); await wait(150); };

(async () => {
  await wait(200);
  check("a fresh computer says so", heading() === "Nothing is backed up yet");
  check("the other kind's page stays hidden", d.querySelector("[data-backup-arranged]").hidden);

  await tap("Set up backups");
  check("the other disk is chosen beforehand", own().querySelector(`input[value="${T7.id}"]`).checked);
  check("only the same disk carries the warning", [...own().querySelectorAll(".place small")].filter((x) => seen(x) && x.textContent.includes("A disk failure deletes both")).length === 1);
  check("seven are kept where there is room", says("One is made every day. The last 7 are kept."));
  own().querySelector('input[value="home"]').click();
  await wait(40);
  check("and it says when there is room for fewer", says("One is made every day. There is room to keep the last 3 here."));
  await tap("Cancel");
  homeKeeps = 0;
  await tap("Set up backups");
  check("a place without room can't be chosen, and says why", own().querySelector('input[value="home"]').disabled && says("There isn’t enough room here for your backups."));
  homeKeeps = 3;
  check("it says that copies aren't locked", says("Backups aren’t encrypted"));

  refuse = "not-writable";
  await tap("Start backups");
  check("a folder that can't be used is said and stays on the page", heading() === "Where should backups go?" && own().querySelector(".bad").textContent.length > 10);

  own().querySelector('input[value="own"]').click();
  const folder = own().querySelector('input[type="text"]');
  folder.value = "/var/lib/docker/x"; folder.dispatchEvent(new window.Event("input"));
  await wait(40);
  refuse = "inside";
  await tap("Start backups");
  check("a folder in Autonomy's own data is refused in words", own().querySelector(".bad").textContent.includes("where Autonomy’s own data is"));
  own().querySelector(`input[value="${T7.id}"]`).click();
  await wait(40);

  refuse = "";
  node = { ...none, destination: T7, running: true, step: "copy" };
  await tap("Start backups");
  check("it sent the choice", JSON.stringify(asked.filter((x) => x[0].endsWith("/place")).pop()[1]) === JSON.stringify({ id: T7.id, folder: "" }));
  check("the first copy is being made", heading() === "Making your first backup" && says("You can leave this page."));

  node = { ...none, destination: T7, backups: [{ at, ok: true, bytes: 383e6, unread: 23, names: ["agent-runs/a/<b>x</b>"] }] };
  await wait(2100);
  check("it is done by itself", heading() === "Your work is backed up" && says("383 MB"));
  check("unread files are named behind a tap", says("23 files couldn’t be read") && says("and 22 more"));
  check("a file's name is only text", own().querySelector(".unread li").textContent === "agent-runs/a/<b>x</b>" && !own().querySelector(".unread li b"));
  check("how to restore", own().querySelector("pre").textContent === "bash install");

  node = { ...node, problem: "the chosen place isn’t connected", backups: [{ at, ok: false, bytes: 0, unread: 0, names: [] }, ...node.backups] };
  await tap("Back up now");
  check("a failure names its reason and the last good one", heading() === "Your last backup failed"
    && says("The chosen place isn’t connected.") && says("Your last good backup is from today"));
  check("and can be tried again", !!button("Try again"));
  // Nobody touches the page any more: the next one begins and fails by itself.
  const states = () => asked.filter((x) => x[0] === "/api/backup/node").length;
  let hidden = false;
  Object.defineProperty(d, "hidden", { get: () => hidden, configurable: true });
  const back = () => d.dispatchEvent(new window.Event("visibilitychange"));
  node = { ...node, problem: "", backups: [{ at, ok: true, bytes: 384e6, unread: 0, names: [] }] };
  window.BACKUP_LOOK_MS = 100;
  back();
  await wait(150);
  check("coming back shows what is true now", heading() === "Your work is backed up" && says("384 MB"));
  node = { ...node, problem: "the chosen place isn’t connected", backups: [{ at, ok: false, bytes: 0, unread: 0, names: [] }, ...node.backups] };
  await wait(400);
  check("a page left open says that one failed by itself", heading() === "Your last backup failed");
  hidden = true;
  await wait(200);
  let before = states();
  await wait(400);
  check("nothing is asked while nobody sees it", states() === before);
  hidden = false;
  back();
  await wait(100);
  check("and at once when somebody comes back", states() > before);
  await tap("Choose another place");
  own().querySelector('input[value="home"]').click();
  before = states();
  back();
  await wait(400);
  check("somebody who is choosing isn't disturbed", states() === before && heading() === "Where should backups go?"
    && own().querySelector('input[value="home"]').checked);
  await tap("Cancel");
  await wait(400);
  check("afterwards it looks again", states() > before);
  if (!failures) console.log("PASS backup_own");
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error("HARNESS ERROR: " + (e && e.stack || e)); process.exit(1); });
