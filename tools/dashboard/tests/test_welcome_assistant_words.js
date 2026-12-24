// Choose your assistant names them as the approved walkthrough does.
const { it } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const page = require(path.join(__dirname, '..', 'static', 'js', 'pages', 'welcome.js')).welcomeApp();

it('the names and lines are the walkthrough\'s', () => {
  assert.deepEqual(page.assistantNames, { claude: 'Claude', codex: 'Codex', grok: 'Grok' });
  assert.equal(page.assistantBlurb('claude'), 'Claude Code, by Anthropic');
  assert.equal(page.assistantBlurb('codex'), 'By OpenAI');
  assert.equal(page.assistantBlurb('grok'), 'Grok Build, by xAI');
});
