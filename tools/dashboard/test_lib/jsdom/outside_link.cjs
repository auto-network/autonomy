// In the iPhone home screen app one tap on a link to another website goes to
// Safari's address form; everywhere else, and for our own links, nothing changes.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const { JSDOM } = require("jsdom");

const source = readFileSync(resolve(__dirname, "../../static/js/lib/outside-link.js"), "utf8");
const HERE = "https://dashboard.example/summary";

function load(navigator) {
  const dom = new JSDOM("<!doctype html><body></body>", { url: HERE });
  const opened = [], top = { location: { href: HERE } };
  const win = {
    navigator, top,
    open: (...a) => { opened.push(a); return "tab"; },
    addEventListener: dom.window.addEventListener.bind(dom.window),
  };
  new Function("window", "location", source)(win, dom.window.location);
  const doc = dom.window.document;
  // A tap on a link; true when the browser would still follow it itself.
  function tap(html, prepare) {
    top.location.href = HERE;
    doc.body.innerHTML = html;
    const a = doc.body.firstElementChild;
    if (prepare) prepare(a);
    const event = new dom.window.MouseEvent("click", { bubbles: true, cancelable: true });
    return (a.firstElementChild || a).dispatchEvent(event);
  }
  return { win, top, opened, tap };
}

const UA = (v) => `Mozilla/5.0 (iPhone; CPU iPhone OS ${v} like Mac OS X) AppleWebKit/605.1.15`;
const app = load({ standalone: true, userAgent: UA("18_6") });
const went = () => app.top.location.href;
const SIGN_IN = "https://claude.ai/oauth/authorize?code=true&state=a%2Fb#x";

// A link, also one whose words are tapped, whose handler stops the event, or without a new window.
assert.equal(app.tap(`<a href="${SIGN_IN}" target="_blank">Sign in</a>`), false);
assert.equal(went(), "x-safari-" + SIGN_IN);
app.tap(`<a href="https://example.org/a"><b>words</b></a>`);
assert.equal(went(), "x-safari-https://example.org/a");
app.tap(`<a href="https://example.org/b">b</a>`, (a) => a.addEventListener("click", (e) => e.stopPropagation()));
assert.equal(went(), "x-safari-https://example.org/b");

// The link keeps its address, so that holding it still copies the real one.
let link;
app.tap(`<a href="https://example.org/c">c</a>`, (a) => { link = a; });
assert.equal(link.getAttribute("href"), "https://example.org/c");

// A window that code opens.
assert.equal(app.win.open("https://example.org/w", "_blank", "noopener"), null);
assert.equal(went(), "x-safari-https://example.org/w");
assert.equal(app.opened.length, 0);

// Left alone: our own pages, other schemes, downloads, and a tap the page took for itself.
for (const html of [`<a href="/session/s1@alpha">s</a>`, `<a href="https://dashboard.example/design/1">d</a>`,
  `<a href="#here">h</a>`, `<a href="mailto:a@example.org">m</a>`, `<a href="http://example.org/">p</a>`,
  `<a href="shortcuts://run-shortcut?name=x">k</a>`, `<a href="https://example.org/f" download>f</a>`]) {
  assert.equal(app.tap(html), true, html);
  assert.equal(went(), HERE, html);
}
app.tap(`<a href="https://example.org/t">t</a>`, (a) => a.addEventListener("click", (e) => e.preventDefault()));
assert.equal(went(), HERE);
assert.equal(app.win.open("/design/1", "_blank"), "tab");
assert.equal(app.win.open(), "tab");

// Not the home screen app, or an iOS older than the address form: untouched.
for (const navigator of [{ userAgent: UA("18_6") }, { standalone: false, userAgent: UA("18_6") },
  { standalone: true, userAgent: UA("16_7") }]) {
  const other = load(navigator);
  assert.equal(other.tap(`<a href="${SIGN_IN}">s</a>`), true);
  assert.equal(other.top.location.href, HERE);
  assert.equal(other.win.open(SIGN_IN), "tab");
}
console.log("PASS");
