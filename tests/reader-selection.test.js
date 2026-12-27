const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/reader-selection.js'), 'utf8');
function selection(texts, position, intl = Intl) {
  const offsets = [0];
  for (const text of texts) offsets.push(offsets.at(-1) + text.length);
  const create = vm.runInNewContext(source + '\nadjustablePassage', { Intl: intl });
  return create(texts.map(text => ({ text })), offsets, { chapter: 2, ...position });
}

test('highlight adjustments cross sentences and preserve exclusive end offsets', () => {
  const range = selection(['第一句。', '第二句', '！'], { sentence: 1, start: 0, last: 1, end: 3 });
  range.move('start', -1);
  range.move('end', 1);
  assert.deepEqual({ ...range.value() }, { chapter: 2, sentence: 0, start: 3, last: 2, end: 1, quote: '。第二句！' });
  range.move('end', -1);
  assert.equal(range.value().last, 1);
  assert.equal(range.value().end, 3);
  range.move('start', 1);
  assert.equal(range.value().sentence, 1);
  assert.equal(range.value().start, 0);
});

test('steps cannot reverse the range, split a character or leave the chapter', () => {
  const range = selection(['甲', '👩‍💻e\u0301', '乙'], { sentence: 1, start: 0, last: 1, end: 5 });
  range.move('start', 1);
  range.move('end', -1);
  assert.equal(range.value().quote, '👩‍💻');
  assert.equal(range.context().single, true);
  range.move('end', 1);
  assert.equal(range.value().quote, '👩‍💻e\u0301');
  for (let i = 0; i < 2; i++) {
    range.move('start', -1);
    range.move('end', 1);
  }
  assert.equal(range.value().quote, '甲👩‍💻e\u0301乙');
  assert.equal(range.context().first && range.context().last, true);
});

test('without Intl.Segmenter, surrogate pairs still use a single adjustment', () => {
  const range = selection(['甲𠮷乙'], { sentence: 0, start: 0, last: 0, end: 1 }, {});
  range.move('end', 1);
  assert.equal(range.value().end, 3);
  range.move('end', -1);
  assert.equal(range.value().quote, '甲');
});
