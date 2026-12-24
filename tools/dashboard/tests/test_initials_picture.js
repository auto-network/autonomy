// The person's picture as initials on a colour (initials-picture.js).
const { it } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const P = require(path.join(__dirname, '..', 'static', 'js', 'initials-picture.js'));

it('an A until there is a name; then the first and last word\'s first letters', () => {
  assert.equal(P.initials(''), 'A');
  assert.equal(P.initials('  '), 'A');
  assert.equal(P.initials('Maya'), 'M');
  assert.equal(P.initials('maya chen'), 'MC');
  assert.equal(P.initials('Maya van der Berg'), 'MB');
  assert.equal(P.initials('Ólafur Arnalds'), 'ÓA');
});

it('the two typefaces that are built in, as the front page carries them', () => {
  assert.deepEqual(P.TYPES.map(t => t[0]), ['Classic', 'Plain']);
  assert.match(P.TYPES[0][1], /^"FP News"/);
  assert.match(P.TYPES[1][1], /^"FP Text"/);
});

// A pen whose letters are w x h of ink per pixel of font size, sitting a
// little off the line, so centring by ink (not by the line) shows.
function pen(wPer, aPer, dPer, leftPer) {
  return { font: '', measureText() {
    const fs = parseFloat(this.font.split(' ')[1]);
    return { actualBoundingBoxLeft: leftPer * fs, actualBoundingBoxRight: (wPer - leftPer) * fs,
             actualBoundingBoxAscent: aPer * fs, actualBoundingBoxDescent: dPer * fs };
  } };
}

it('the letters\' ink stands in the middle of the circle', () => {
  const s = Object.assign(P.defaults('Maya Chen'), { size: 0.42 });
  const ctx = pen(1.2, 0.7, 0.05, 0.02), at = P.measure(ctx, s, 0, 120);
  const fs = parseFloat(at.font.split(' ')[1]);
  const m = ctx.measureText();
  const left = at.x - m.actualBoundingBoxLeft, right = at.x + m.actualBoundingBoxRight;
  const top = at.y - m.actualBoundingBoxAscent, bottom = at.y + m.actualBoundingBoxDescent;
  assert.ok(Math.abs((left + right) / 2 - 60) < 1e-9 && Math.abs((top + bottom) / 2 - 60) < 1e-9, String(fs));
});

it('never past 43% of the circle from its middle, however large', () => {
  const s = Object.assign(P.defaults('WW MM'), { size: 0.62 });
  const ctx = pen(2.4, 0.75, 0.02, 0), at = P.measure(ctx, s, 1, 120), m = ctx.measureText();
  const w = m.actualBoundingBoxLeft + m.actualBoundingBoxRight, h = m.actualBoundingBoxAscent + m.actualBoundingBoxDescent;
  assert.ok(Math.sqrt(w * w + h * h) / 2 <= 120 * 0.43 + 1e-9);
});

it('a name in another script, one word, or an emoji is never an empty circle', () => {
  assert.equal(P.initials('Ана'), 'А');
  assert.equal(P.initials('李雷'), '李');
  assert.equal(P.initials('Ана Иванова'), 'АИ');
  assert.equal(P.initials('👩‍💻 Maya'), '👩‍💻M');      // the emoji stays whole
  assert.equal(P.initials('é́lan'), 'É́');
});

it('initials typed in the profile win over the name\'s', () => {
  assert.equal(P.shown({ name: 'Maya Chen', initials: '' }), 'MC');
  assert.equal(P.shown({ name: 'Maya Chen', initials: ' mx ' }), 'MX');
  assert.equal(P.shown({ name: '', initials: '' }), 'A');
});

it('a photo upright and one across keep their middle square', () => {
  assert.deepEqual(P.middleSquare(4000, 3000), { sx: 500, sy: 0, side: 3000 });
  assert.deepEqual(P.middleSquare(3000, 4000), { sx: 0, sy: 500, side: 3000 });
  assert.deepEqual(P.middleSquare(800, 800), { sx: 0, sy: 0, side: 800 });
});
