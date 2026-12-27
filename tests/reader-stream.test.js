/* Real chapter scheduling, with an in-memory media timeline and no TTS calls. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function listening() {
  const requests = [], stops = [], cuts = [];
  const state = {
    currentBook: {}, currentChapter: 0, currentChapterData: {}, ttsAudio: { currentTime: 0 },
    ttsToken: 1, sleepChapter: 0,
  };
  const stream = state.ttsStream = {
    token: 1, started: true, chapterCount: 3, startChapter: 0, startIndex: 0, prepareMs: 0,
    retryAt: 0, end: 0, sentences: [], abort: new AbortController(),
    timeline: {
      async append() { return { offset: stream.end, end: stream.end + 2, duration: 2, position: t => t }; },
      async repair() {}, needsRepair() { return false; }, media: {}, end() { stream.ended = true; },
      cancelChapterLimit() { this.chapterEnd = undefined; },
      async limitChapter(end) { cuts.push(end); this.chapterEnd = end; },
    },
  };
  const context = vm.createContext({
    readerState: state, window: { clearTimeout() {}, setTimeout() {} },
    recordPlaybackEvent() {}, chapterSentenceTextMap() { return new Map([[0, '正文'], [1, '']]); },
    hasReadableText: Boolean, syncChapterSelection() {}, renderChapter() {}, setStatus() {},
    highlightSentence(index) { state.currentSentence = index; },
    updateMediaSessionMetadata() {}, saveProgressSoon() {}, setListenStatus() {},
  });
  const code = fs.readFileSync(path.join(__dirname, '../static/reader-stream.js'), 'utf8');
  const Source = vm.runInContext(code + '\nReaderPackSource', context);
  stream.source = new Source(stream, 0);
  stream.source.chapterData = async () => ({ chapter: {} });
  stream.source.read = async chapter => {
    requests.push(chapter);
    return { chapterIndex: chapter, segments: [{ index: 0, start: 0, end: 1.95 }],
      endSentenceIndex: 0, nextStartSentenceIndexes: [] };
  };
  context.bindListeningEvents(stream, state.ttsAudio);
  context.finishListeningSleep = async (stream, target) => stops.push(target.chapterIndex);
  return { state, requests, cuts, stops, stream, sync: () => context.syncStreamSentence(stream),
    pump() { context.pumpContinuousListening(); return stream.pumping; } };
}

test('chapter timer stops on chapter zero and cancellation resumes the same source', async () => {
  const { state, requests, cuts, stops, pump } = listening();
  await pump();
  assert.deepEqual(requests, [0]);
  assert.deepEqual(cuts, [2]);
  await state.ttsAudio.onended();
  assert.deepEqual(stops, [0]);
  state.sleepChapter = null;
  await pump();
  assert.deepEqual(requests, [0, 1, 2]);
});

test('sentence highlighting respects the cut even when the next chapter is already buffered', async () => {
  const { state, stream, pump, sync } = listening();
  state.sleepChapter = null;
  await pump();
  stream.source.chapterData = async index => ({ chapter: { index }, book: {} });
  state.sleepChapter = 0;
  await pump();
  // The text normally advances 20 ms early. The next chapter is off limits here.
  state.ttsAudio.currentTime = 1.99;
  await sync();
  assert.equal(state.currentChapter, 0);
  state.sleepChapter = null;
  await pump();
  state.ttsAudio.currentTime = 2.01;
  await sync();
  assert.equal(state.currentChapter, 1);
});

test('chapter timer interrupts a wait for a later pack without losing or duplicating it', async () => {
  const { state, requests, cuts, pump, stream } = listening();
  const read = stream.source.read;
  let release, ready;
  const waiting = new Promise(resolve => { ready = resolve; });
  stream.source.read = async chapter => {
    if (chapter === 2) await new Promise(resolve => { release = resolve; ready(); });
    return read(chapter);
  };
  state.sleepChapter = null;
  pump();
  await waiting;
  state.sleepChapter = 0;
  await pump();
  assert.deepEqual(cuts, [2]);
  state.sleepChapter = null;
  release();
  await pump();
  assert.deepEqual(requests, [0, 1, 2]);
  assert.equal(stream.done, true);
  assert.equal(stream.end, 6);
});

test('cancelling a chapter cut restores all already downloaded packs before backgrounding', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../static/reader-audio.js'), 'utf8');
  const Timeline = vm.runInNewContext(source + '\nReaderAudio.Timeline');
  let end = 85;
  const appended = [];
  const timeline = Object.assign(Object.create(Timeline.prototype), {
    audio: { currentTime: 0 },
    fragments: [{ start: 0, end: 55 }, { start: 55, end: 70, data: 70 }, { start: 70, end: 85, data: 85 }],
    media: { readyState: 'open', endOfStream() {} },
    wait: async (_, event, action) => action(),
    buffer: {
      buffered: { length: 1, start: () => 0, end: () => end },
      remove(cut) { end = cut; }, appendBuffer(data) { appended.push(data); end = data; },
    },
  });
  await timeline.limitChapter(55);
  assert.equal(end, 55);
  assert.equal(timeline.needsRepair(), false);
  timeline.cancelChapterLimit();
  assert.equal(timeline.needsRepair(), true);
  await timeline.repair();
  assert.deepEqual(appended, [70, 85]);
  assert.equal(timeline.needsRepair(), false);
});
