// Every rendered code block has a Copy button that copies all of it.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const { JSDOM } = require("jsdom");

const dom = new JSDOM("<!doctype html><html><head></head><body></body></html>", {
  runScripts: "dangerously",
  url: "https://dashboard.example/graph/test",
});
const { window } = dom;
let directive = null;
window.Alpine = { directive: (name, cb) => { if (name === "markdown") directive = cb; } };
window.hljs = { highlightElement: () => {} };
window.isSecureContext = true;
let copied = null;
let refuse = false;
Object.defineProperty(window.navigator, "clipboard", {
  value: { writeText: async (t) => { if (refuse) throw new Error("refused"); copied = t; } },
});

for (const path of ["vendor/marked-15.0.12.min.js", "vendor/purify-3.4.12.min.js",
  "js/lib/code-copy.js", "js/markdown.js"]) {
  const script = window.document.createElement("script");
  script.textContent = readFileSync(resolve(__dirname, "../../static", path), "utf8");
  window.document.head.appendChild(script);
}
window.document.dispatchEvent(new window.Event("alpine:init"));

const line = 'Set-Service w32time -StartupType Automatic; echo "<a> & b" ' + "x".repeat(200);
const markdown = "Paste:\n\n```\n" + line + "\n```\n\nand\n\n```sh\none\n  two\n```\n\nor `inline`.";
const host = window.document.body.appendChild(window.document.createElement("div"));
let outerClicks = 0;
host.addEventListener("click", () => { outerClicks += 1; });
directive(host, { expression: "m", modifiers: [] },
  { effect: (cb) => cb(), evaluate: () => markdown });

const settle = () => new Promise((done) => setTimeout(done, 0));
(async () => {
  const boxes = [...host.querySelectorAll(".md-code")];
  const buttons = [...host.querySelectorAll("button.md-code-copy")];
  assert.equal(boxes.length, 2);
  assert.equal(buttons.length, 2);

  // A tap opens a block that runs off the side, and closes it again.
  const pre = boxes[0].querySelector("pre");
  const open = () => boxes[0].classList.contains("is-open");
  pre.click();
  assert.equal(open(), false, "a block that fits has nothing to open");
  Object.defineProperty(pre, "scrollWidth", { value: 900 });
  Object.defineProperty(pre, "clientWidth", { value: 300 });
  pre.click();
  assert.equal(open(), true);
  pre.click();
  assert.equal(open(), false);
  outerClicks = 0;

  buttons[0].click();
  await settle();
  assert.equal(copied, line, "the whole line, without a closing newline");
  assert.equal(buttons[0].getAttribute("aria-label"), "Copied");
  assert.equal(outerClicks, 0);

  buttons[1].click();
  await settle();
  assert.equal(copied, "one\n  two");

  // A refused clipboard falls back to a selection, and a failure is said.
  refuse = true;
  window.document.execCommand = () => false;
  buttons[1].click();
  await settle();
  assert.equal(buttons[1].getAttribute("aria-label"), "Could not copy");
  window.document.execCommand = () => {
    copied = window.document.querySelector("textarea").value;
    return true;
  };
  buttons[0].click();
  await settle();
  assert.equal(copied, line);
  assert.equal(buttons[0].getAttribute("aria-label"), "Copied");
  assert.equal(window.document.querySelector("textarea"), null);

  console.log("markdown code copy -> PASS");
  process.exit(0);
})().catch((error) => { console.error(error); process.exit(1); });
