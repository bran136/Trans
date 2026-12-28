/* Exercise real page functions with isolated DOM/request doubles, without a server. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createFeedback } = require('../static/ui-feedback');
const { createQueue } = require('../static/translation-state');
const settle = () => new Promise(resolve => setImmediate(resolve));
function code(file, start, end) {
  const source = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
  const from = source.indexOf(start), to = source.indexOf(end, from);
  assert(from >= 0 && to > from);
  return source.slice(from, to);
}
function dom() {
  const nodes = new Map();
  return id => {
    if (!nodes.has(id)) {
      const classes = new Set();
      nodes.set(id, { dataset: {}, textContent: '', hidden: true, disabled: false, className: '',
        close() {}, setAttribute() {}, removeAttribute() {},
        classList: { add: k => classes.add(k), remove: k => classes.delete(k), contains: k => classes.has(k) } });
    }
    return nodes.get(id);
  };
}
function clock() {
  const timers = new Map(); let serial = 0;
  return { timers, setTimeout(fn) { timers.set(++serial, fn); return serial; }, clearTimeout(id) { timers.delete(id); },
    setInterval() {}, clearInterval() {} };
}

test('reader scripts in template order bind the real controls once before startup', () => {
  const html = fs.readFileSync(path.join(__dirname, '../templates/reader.html'), 'utf8');
  const bound = [];
  const context = vm.createContext({
    window: { addEventListener() {}, TransUI: { setupScrollFades() {} } },
    document: {
      addEventListener() {}, querySelector() { return null; }, querySelectorAll() { return []; },
      getElementById(id) {
        if (!html.includes('id="' + id + '"')) return null;
        return { addEventListener(event, handler) {
          assert.equal(typeof handler, 'function', id);
          bound.push(id + ':' + event);
        } };
      },
    },
  });
  // Use a single global scope, just like classic scripts in the browser.
  for (const [, file] of html.matchAll(/asset_url\('(reader[\w-]*\.js)'\)/g)) {
    const entry = file === 'reader.js';
    const source = entry ? code(file, 'const readerState', 'const readerPages =')
      : fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
    vm.runInContext(source, context, { filename: file });
    if (entry) break;
  }
  for (const id of ['manageBtn', 'chapterSelectBtn', 'sleepChapterBtn', 'statisticsBtn',
    'saveTtsConfigBtn', 'closeTocEditBtn', 'settingsBtn', 'cacheServerOfflineBtn']) {
    assert.equal(bound.filter(key => key === id + ':click').length, 1, id);
  }
});

test('shelf refresh retains the cover but uses current progress and respects restored editions', () => {
  const $ = dom(), book = { id: 'abc', title: '原书', cover_url: '/cover', content_revision: 'v1',
    chapter_count: 4, progress: { chapter: 2, sentence: 8 } };
  const cover = { getAttribute: () => '/cover', dataset: { revision: 'v1' },
    replaceWith(image) { card.image = image; } };
  const card = { dataset: { bookId: book.id }, classList: { toggle() {} }, image: cover,
    querySelector(selector) { return selector === '.shelf-cover' ? this.image : $(selector); } };
  const list = { children: [card], set innerHTML(_) { assert.fail('shelf was cleared'); } };
  const context = vm.createContext({ $, readerState: { books: [book] }, recentlyOpenedBooks: () => [book],
    Image: class { dataset = {}; }, openBook: (...args) => args });
  $('shelfSearch').value = '';
  vm.runInContext(code('reader-library.js', 'function updateCover(', 'function edit(')
    + 'const readerLibrary = { updateCover, filter: books => books, caption: () => "" };'
    + code('reader-shelf.js', 'function formatProgress(', 'function bookProgressPercent(')
    + code('reader-shelf.js', 'function filterLibraryBooks(', 'function renderManageBooks('), context);
  context.renderBookList(list);
  assert.equal(card.image, cover);
  assert.deepEqual(card.onclick(), ['abc', 2, 8]);
  book.content_revision = 'v2';
  context.renderBookList(list);
  assert.notEqual(card.image, cover);
  assert.equal(card.image.src, '/cover');
});

test('statistics combines search, categories and issue status without rebuilding the list', () => {
  const $ = dom(), books = [
    { id: 'a', title: '夜航', author: 'Alice', library: { tags: ['游记', '散文'] } },
    { id: 'b', title: '夜色', author: 'Bob', library: { tags: ['散文'] } },
    { id: 'c', title: '日记', author: 'Alice' },
  ];
  const search = $('statisticsSearch'), tag = $('statisticsTag'), list = $('statisticsList');
  const issues = new Set(['b']);
  $('healthFilter').getAttribute = () => String(issuesOnly);
  let issuesOnly = false;
  tag.value = search.value = '';
  tag.options = [];
  tag.replaceChildren = (...options) => { tag.options = options; };
  list.children = books.map(book => ({
    hidden: false, querySelector: () => ({ dataset: { health: book.id },
      classList: { contains: () => issues.has(book.id) } }),
  }));
  const visible = () => list.children.map(card => !card.hidden);
  const context = vm.createContext({ $, readerState: { books }, Option: class {
    constructor(label, value) { this.value = value; }
  } });
  vm.runInContext(code('reader-library.js', 'function syncTags(', 'function filter(')
    + code('reader-shelf.js', 'function filterLibraryBooks(', 'function renderBookList(')
    + code('reader-statistics.js', 'function filterStatistics(', 'function renderStatistics('), context);
  context.syncTags(tag);
  assert.equal(tag.options.length, 3);
  const count = $('statisticsSummary');
  context.filterStatistics();
  assert.equal(count.textContent, '3 本');
  search.value = '  ALICE  ';
  context.filterStatistics();
  assert.deepEqual(visible(), [true, false, true]);
  assert.equal(count.textContent, '2 本');
  tag.value = '散文';
  context.syncTags(tag);
  context.filterStatistics();
  assert.deepEqual(visible(), [true, false, false]);
  assert.equal(count.textContent, '1 本');
  issuesOnly = true;
  context.filterStatistics();
  assert.equal($('healthEmpty').hidden, false);
  assert.equal(count.textContent, '0 本');
  issues.add('a');
  context.filterStatistics();
  assert.equal($('healthEmpty').hidden, true);
  assert.deepEqual(visible(), [true, false, false]);
  assert.equal(count.textContent, '1 本');
  search.value = '夜';
  context.filterStatistics();
  assert.deepEqual(visible(), [true, true, false]);
  assert.equal(count.textContent, '2 本');
  books.forEach(book => delete book.library);
  context.syncTags(tag);
  assert.equal(tag.value, '');
});

test('empty local downloads need no server counts, but unindexed audio stays unverified', async () => {
  let keys = [];
  const db = { transaction() {
    const transaction = { objectStore: () => ({
      getAllKeys() { const request = {}; queueMicrotask(() => { request.result = keys; request.onsuccess(); }); return request; },
      openCursor() { const request = {}; queueMicrotask(() => { request.result = null; request.onsuccess(); }); return request; },
    }) };
    queueMicrotask(() => queueMicrotask(() => transaction.oncomplete()));
    return transaction;
  } };
  const context = vm.createContext({ readerState: { books: [{ id: 'new-book' }] },
    openTtsOfflineDb: async () => db, statisticsBookAudio: () => null,
    TTS_OFFLINE_PACK_STORE: 'packs', TTS_OFFLINE_PACK_META_STORE: 'metadata' });
  vm.runInContext(code('reader-statistics.js', 'async function localAudioStatistics(', 'async function refreshAudioStatistics('), context);
  let result = (await context.localAudioStatistics({})).get('new-book');
  assert.equal(result.unknown, false); assert.equal(result.coverage_percent, 0);
  keys = ['new-book:pack'];
  result = (await context.localAudioStatistics({})).get('new-book');
  assert.equal(result.unknown, true); assert.equal(result.size_known, false);
});

test('PDF initial network failure retries and clears its own error after recovery', async () => {
  const $ = dom(), time = clock();
  $('searchJobs').value = ''; $('statusFilter').value = '';
  let available = false, checks = 0;
  const feedback = createFeedback(time);
  const context = vm.createContext({ $, ...time, URLSearchParams, document: { hidden: false },
    window: { TransUI: feedback }, config: null, page: 1, timer: 0, generation: 0, retentionDays: 0,
    currentJobs: new Map(), node: () => ({ innerHTML: '', childNodes: [], append() {} }),
    api: async url => {
      if (!available) throw Error('网络连接失败');
      return url === '/api/pdf/config' ? { config: { ready: true } } : { jobs: [], active_jobs: [], total: 0 };
    }, checkConnection: () => { checks++; },
    message(text, error, target = 'pageMessage', type, source = '') {
      $(target).dataset.source = source; feedback.feedback($(target), text, error ? 'error' : type);
    },
  });
  for (const id of ['activeJobs', 'historyJobs']) $(id).innerHTML = '';
  context.applyConfig = config => { context.config = config; };
  vm.runInContext(code('pdf-translation.js', '  async function loadJobs(', '  function selectTaskTab('), context);
  await context.loadJobs();
  assert.equal($('jobsMessage').dataset.feedback, 'error'); assert.equal(time.timers.size, 1);
  assert.equal(context.config, null);
  available = true; await context.loadJobs();
  assert.equal(context.config.ready, true); assert.equal(checks, 1);
  assert.equal($('jobsMessage').textContent, ''); assert.equal(time.timers.size, 1);
});

test('import completion stays visible without scheduling expiry across polling', async () => {
  const $ = dom(), time = clock(), notices = [];
  let now = 100000;
  const state = { importJobs: [{ id: 'book', status: 'parsing' }], localImportJobs: [], dismissedImportJobs: new Set() };
  $('manageDialog').open = true;
  const context = vm.createContext({ $, readerState: state, window: time, Date: { now: () => now },
    api: async () => ({ jobs: [{ id: 'book', status: 'done', updated_at: 99 }] }),
    renderImportJobs() {}, loadBooks: async () => {}, activeImportCount: () => 0,
    setUploadMessage: (...args) => notices.push(args),
  });
  vm.runInContext(code('reader-shelf.js', 'async function loadImportJobs()', 'function startImportPolling()'), context);
  await context.loadImportJobs();
  assert.deepEqual(notices, [['导入完成', 'success', 0]]);
  now = 3600000; await context.loadImportJobs();
  assert.equal(state.importJobs[0].status, 'done'); assert.equal(notices.length, 1);
  $('uploadForm').classList.toggle = () => {};
  $('uploadMessage').textContent = '导入完成'; $('uploadMessage').dataset.feedback = 'success';
  context.escapeHtml = String;
  vm.runInContext(code('reader-shelf.js', 'function statusText(job)', 'async function loadImportJobs()'), context);
  context.renderImportJobs();
  assert.equal($('importJobs').hidden, false);
  assert.match($('importJobs').innerHTML, /导入完成/);
  assert.equal(time.timers.size, 0);
  $('manageDialog').open = false;
  context.renderImportJobs();
  assert.equal($('importJobs').hidden, true);
  $('manageDialog').open = true;
  await context.loadImportJobs();
  context.renderImportJobs();
  assert.equal($('importJobs').hidden, true);
  assert.equal(notices.length, 1);
  state.importJobs.push({ id: 'active', status: 'parsing' });
  context.renderImportJobs();
  assert.equal($('importJobs').hidden, false);
});

test('progress conflicts remain visible and a late old-book response cannot affect another book', async () => {
  const $ = dom(), time = clock();
  const session = { bookId: 'a', writer: 'writer-a', version: 0, sequence: 0, acknowledged: 0 };
  const state = { currentBookId: 'a', currentChapter: 0, progressSentence: 0, progressSession: session,
    currentBook: {}, progressRequests: new Map(), lastProgressKey: '' };
  let calls = 0;
  const context = vm.createContext({ $, readerState: state, AbortController, setStatus() {},
    window: { ...time, TransUI: createFeedback(time) },
    api: async () => { calls++; throw Object.assign(Error('其他页面已更新进度，请重新打开本书后继续同步'), { code: 'progress_conflict' }); } });
  vm.runInContext(code('reader-chapter.js', 'function renderProgressNotice()', 'async function moveChapter('), context);
  const snapshot = { bookId: 'a', chapter: 0, sentence: 0, percent: 0, contentRevision: 'r', progressSession: session };
  await context.saveProgress(snapshot);
  assert.equal(session.blocked, true);
  assert.equal($('readerProgressMessage').hidden, false);
  assert.match($('readerProgressMessage').textContent, /最新进度/);
  assert.equal($('readerProgressNotice').hidden, false);
  let jump;
  context.openBook = async (...args) => { jump = args; };
  await context.resumeLatestProgress();
  assert.deepEqual(jump, ['a', 0, 0, false, true]);
  assert.equal($('resumeLatestProgressBtn').disabled, false);
  await context.saveProgress(snapshot); assert.equal(calls, 1);
  state.progressSession = { ...session, blocked: false, message: '' };
  context.renderProgressNotice(); assert.equal($('readerProgressMessage').hidden, true);
  let reject;
  context.api = () => new Promise((_, no) => { reject = no; });
  const saving = context.saveProgress({ ...snapshot, progressSession: state.progressSession });
  state.currentBookId = 'b'; state.progressSession = { bookId: 'b' };
  reject(Object.assign(Error('过期响应'), { code: 'progress_conflict' }));
  await saving;
  assert.equal($('readerProgressMessage').hidden, true);
  assert.equal(state.progressSession.blocked, undefined);
});

test('explicit progress recovery uses the server position instead of a stale shelf position', async () => {
  const $ = dom(), time = clock();
  const state = { navigationRequest: 0, progressRequests: new Map(), books: [{ id: 'a', progress: { chapter: 1, sentence: 2 } }] };
  let position;
  const context = vm.createContext({ $, readerState: state, window: time,
    readerNotes: { close() {} }, flushPendingProgress() {}, stopListening() {}, setStatus() {}, renderProgressNotice() {},
    prepareReadingOffsets() {}, renderBooks() {}, renderChapterSelect() {}, showReadingView() {},
    api: async () => ({ book: { id: 'a', progress_version: 12, progress: { chapter: 4, sentence: 7 } }, chapters: [] }),
    loadChapter: async (...args) => { position = args; },
  });
  vm.runInContext(code('reader-chapter.js', 'async function openBook(', 'function syncReaderNavigation('), context);
  await context.openBook('a', 0, 0, false, true);
  assert.deepEqual(position, [4, 7]);
  assert.equal(state.progressSession.version, 12);
  assert.equal(state.progressSession.blocked, false);
});

test('same text after saving credentials cannot reuse the old in-flight request', async () => {
  const $ = dom(), time = clock(), calls = [], rendered = [], releases = [];
  $('sourceText').value = 'Hello'; $('sourceLang').value = 'en';
  $('targetLang').value = 'zh'; $('targetLang').selectedOptions = [{ textContent: '中文' }];
  const queue = createQueue(async (job, current) => {
    calls.push(job.key); await new Promise(resolve => releases.push(resolve));
    if (current()) rendered.push(job.key);
  }, assert.fail, time);
  const state = { config: { deepseek: { api_key_configured: true } }, configRevision: 0, automatic: true };
  const context = vm.createContext({ $, state, translationQueue: queue,
    selectedEngines: () => ['deepseek'], sourceForRequest: () => 'en',
    applyVisualSentenceHighlight() {}, syncTargetForSource() {}, setStatus() {} });
  vm.runInContext(code('app.js', 'function scheduleTranslate(', 'async function runTranslation('), context);
  const fire = () => { const pending = [...time.timers.values()]; time.timers.clear(); pending.forEach(fn => fn()); };
  context.scheduleTranslate(0); fire();
  queue.cancel(); state.configRevision++;
  context.scheduleTranslate(0); fire();
  releases.shift()(); await settle();
  assert.equal(calls.length, 2); assert.notEqual(calls[0], calls[1]);
  releases.shift()(); await settle();
  assert.deepEqual(rendered, [calls[1]]);
});

test('reusing an active translation after viewing history does not mix historical results', async () => {
  let resolveTranslation, saved, shells = 0;
  const state = { currentResults: [], resultContext: null };
  const context = vm.createContext({ state,
    translateWithEngine: () => new Promise(resolve => { resolveTranslation = resolve; }),
    engineName: id => id, renderEngineShells: () => { shells++; }, setStatus() {},
    updateDetectedSource() {}, updateResultCard() {}, updateTranslationStatus: () => 1,
    saveHistory: async entry => { saved = entry; },
  });
  vm.runInContext(code('app.js', 'async function runTranslation(', 'async function saveConfig()'), context);
  const task = context.runTranslation({ text: 'New source', source: 'en', target: 'zh',
    targetName: '中文', engines: ['google'], config: '{}', context: 'new', partial: false }, () => true);
  state.currentResults = [{ engine: 'deepseek', text: 'Old historical translation', ok: true }];
  state.resultContext = null;
  resolveTranslation({ text: '新的译文' }); await task;
  assert.deepEqual(Array.from(saved.results, result => result.engine), ['google']);
  assert.equal(state.resultContext, 'new'); assert.equal(shells, 2);
  // Clearing history while a model request is in flight must not put its result back.
  saved = null;
  state.historyRevision = 0;
  const next = context.runTranslation({ text:'Another source', source:'en', target:'zh',
    targetName:'中文', engines:['google'], config:'{}', context:'another', partial:false },()=>true);
  state.historyRevision++;
  resolveTranslation({text:'另一条译文'}); await next;
  assert.equal(saved,null);
});

test('clearing local history ignores stale loads and preserves visible records on failure', async () => {
  const $ = dom(); let resolveLoad, fail = false, rendered = 0;
  const state = {history:[{id:'old'}], historyPending:[], historyDirty:false, historyRevision:0, historyClearing:false};
  const context = vm.createContext({ $, state, localStorage:{removeItem:key=>assert.equal(key,'trans-history')},
    window:{TransUI:createFeedback(clock())}, renderHistory:()=>{rendered++;},
    historyStore:{load:()=>new Promise(resolve=>{resolveLoad=resolve;}), clear:async()=>{if(fail)throw Error('disk');}} });
  vm.runInContext(code('app.js','async function loadHistory()', 'function renderHistory()'),context);
  const loading = context.loadHistory();
  await context.clearHistory(); resolveLoad([{id:'old'}]); await loading;
  assert.equal(state.history.length,0); assert.equal(rendered,1); assert.equal(state.historyClearing,false);
  state.history=[{id:'new'}]; fail=true;
  await context.clearHistory(); assert.equal(state.history[0].id,'new');
  assert.equal($('historyMessage').dataset.feedback,'error'); assert.equal(state.historyClearing,false);
});

test('an outstanding monitor refresh cannot replace the restart progress message', async () => {
  const $ = dom(), time = clock(); let resolveStatus;
  const context = vm.createContext({ $, Date, monitorRequestId: 0, monitorAppliedRequestId: 0, monitorTimer: null,
    window: { ...time, TransUI: createFeedback(time) }, renderServiceStatus() {},
    api: async url => {
      if (url === '/api/status') return new Promise(resolve => { resolveStatus = resolve; });
      if (url === '/api/restart') return { pid: 1, started: 1 };
      if (url === '/api/ready') return { pid: 2, started: 2 };
      throw Error('Unexpected request');
    } });
  vm.runInContext(code('home.js', 'function setMonitorMessage(', 'function renderServiceStatus(')
    + code('home.js', 'async function loadServiceStatus(', 'function openRestartConfirmation(')
    + code('home.js', 'function setRestartBusy(', 'let homeScrollPosition'), context);
  const refreshing = context.loadServiceStatus(true, true);
  await context.restartService();
  resolveStatus({}); await refreshing;
  assert.match($('monitorMessage').textContent, /正在重启/);
  assert.equal($('refreshStatusBtn').disabled, true);
  const poll = [...time.timers.values()][0]; time.timers.clear(); await poll();
  assert.equal($('monitorMessage').textContent, '服务已恢复');
  assert.equal($('refreshStatusBtn').disabled, false);
});

test('clearing source text also clears results in manual translation mode', () => {
  const $ = dom(); $('sourceText').value = '  ';
  let cancelled = false, cleared = false;
  const state = { config: {}, automatic: false, currentResults: [{ text: '旧译文' }], resultContext: 'old' };
  const context = vm.createContext({ $, state, selectedEngines: () => ['deepseek'],
    translationQueue: { cancel() { cancelled = true; }, schedule: assert.fail },
    applyVisualSentenceHighlight() {}, setStatus() {}, renderEngineShells() { cleared = true; } });
  vm.runInContext(code('app.js', 'function scheduleTranslate(', 'async function runTranslation('), context);
  context.scheduleTranslate();
  assert.equal(cancelled, true); assert.equal(cleared, true);
  assert.equal(state.currentResults.length, 0); assert.equal(state.resultContext, null);
});

test('bookmark writes cannot overlap and refresh again if a newer read saw an old list', async () => {
  const $ = dom(), buttons = [{ disabled: false }, { disabled: false }];
  let completeWrite, calls = [];
  const context = vm.createContext({ $, bookmarkBusy: false, generation: 0, bookId: 'a', mode: 'bookmarks',
    bookmarks: [], readerState: { currentBookId: 'a' }, dialog: { open: true }, status: {}, renderBookmarks() {},
    results: { replaceChildren() {}, querySelectorAll: () => buttons },
    api: async (_, options) => {
      calls.push(options.method || 'GET');
      if (options.method) return new Promise(resolve => { completeWrite = resolve; });
      return { bookmarks: [] };
    } });
  vm.runInContext(code('reader-tools.js', '  async function loadBookmarks(', '  function renderBookmarks('), context);
  const writing = context.loadBookmarks({ method: 'DELETE' });
  assert.equal(buttons.every(button => button.disabled), true);
  await context.loadBookmarks({ method: 'POST' });
  assert.deepEqual(calls, ['DELETE']);
  await context.loadBookmarks();
  completeWrite({ bookmarks: [] }); await writing; await settle();
  assert.deepEqual(calls, ['DELETE', 'GET', 'GET']);
  assert.equal(buttons.every(button => !button.disabled), true);
});

test('bookmarks follow the selected sentence independently of viewport progress', () => {
  const state = { currentBook: { content_revision: 'r1' },
    currentChapter: 0, currentSentence: 38, progressSentence: 42 };
  const context = vm.createContext({ readerState: state });
  vm.runInContext(code('reader-tools.js', '  function currentBookmarkPosition()', "  $('addBookmarkBtn').addEventListener"), context);
  assert.equal(context.currentBookmarkPosition().sentence, 38);
  state.progressSentence = 46; // Scrolling changes reading progress, not the selected sentence.
  assert.equal(context.currentBookmarkPosition().sentence, 38);
  state.currentSentence = 45; // Selecting another sentence changes the bookmark target.
  assert.equal(context.currentBookmarkPosition().sentence, 45);
  assert.equal(state.progressSentence, 46);
  state.reading = true; state.currentSentence = 47;
  assert.equal(context.currentBookmarkPosition().sentence, 47);
  state.currentChapter = 1; state.currentSentence = 0;
  assert.equal(context.currentBookmarkPosition().chapter, 1);
  assert.equal(context.currentBookmarkPosition().sentence, 0);
});


test('backup completion preserves unavailable choices after list replacement', () => {
  const available = { disabled: false, dataset: {} }, unavailable = { disabled: true, dataset: {} };
  let controls = [available, unavailable];
  const context = vm.createContext({ busy: false, document: { querySelectorAll: () => controls } });
  vm.runInContext(code('reader-backup.js', '  function setBusy(', '  function tab('), context);
  context.setBusy(true);
  assert.equal(available.disabled, true);
  const replacement = { disabled: true, dataset: {} };
  controls.push(replacement);
  context.setBusy(false);
  assert.equal(available.disabled, false);
  assert.equal(unavailable.disabled, true);
  assert.equal(replacement.disabled, true);
});

test('backup refresh and entry do not reopen a remembered preview or switch tabs', async () => {
  const $ = dom(); let reloads = 0, previews = 0, refresh, entry;
  const context = vm.createContext({ $, root: '/api/reader/backups',
    api: async () => ({ status: 'preview', books: [] }), status() {},
    reload: async () => { reloads++; }, renderPreview: () => { previews++; },
    tab: () => assert.fail('Refresh must preserve the current tab'),
    sessionStorage: { getItem: () => assert.fail('Entry must not load a previous backup') },
    operation: run => { entry = run(); return entry; },
  });
  vm.runInContext(code('reader-backup.js', '  async function waitJob(', '  async function operation('), context);
  await context.waitJob('old-task'); assert.equal(previews, 0);
  await context.waitJob('chosen-backup', true); assert.equal(previews, 1);
  reloads = 0;
  $('refreshBackup').addEventListener = (_, listener) => { refresh = listener; };
  vm.runInContext(code('reader-backup.js', "  $('refreshBackup').addEventListener", "  $('backupFile').addEventListener"), context);
  await refresh(); assert.equal(reloads, 1); assert.equal(previews, 1);
  vm.runInContext(code('reader-backup.js', "  operation(async () => {\n    status('正在读取备份…'", '  window.TransUI.setupScrollFades'), context);
  await entry; assert.equal(reloads, 2); assert.equal(previews, 1);
});

test('backup select all includes tools and notifies credential encryption controls', () => {
  const $ = dom(); let click, changes = 0;
  const books = [{checked:false}], tools = [{checked:false}, {checked:true}];
  for (const [id, inputs] of [['backupBooks',books], ['backupTools',tools]]) {
    $(id).querySelectorAll = selector => selector.includes('input') ? inputs : [{dispatchEvent:() => { changes++; }}];
  }
  $('selectAll').addEventListener = (_, listener) => { click = listener; };
  const context = vm.createContext({ $, busy:false, Event:class {} });
  vm.runInContext(code('reader-backup.js', "  $('selectAll').addEventListener", "  $('compareBackup').addEventListener"), context);
  click(); assert.equal([...books,...tools].every(input=>input.checked), true); assert.equal(changes, 2);
  click(); assert.equal([...books,...tools].some(input=>input.checked), false); assert.equal(changes, 4);
  context.busy = true; click(); assert.equal(changes, 4);
});

test('backup viewport follows browser bars and refresh without reflowing pinch zoom or desktop', () => {
  const events = {}, viewportEvents = {}, values = new Map();
  const mobile = {matches:true, addEventListener:(_, fn) => { events.media=fn; }};
  const viewport = {height:720.8, scale:1, addEventListener:(name, fn) => { viewportEvents[name]=fn; }};
  let callback, frames=0;
  const win = {innerHeight:800, visualViewport:viewport, matchMedia:()=>mobile,
    addEventListener:(name, fn)=>{ events[name]=fn; },
    requestAnimationFrame:fn=>{ callback=fn; return ++frames; }};
  const style = {setProperty:(k,v)=>values.set(k,v), getPropertyValue:k=>values.get(k), removeProperty:k=>values.delete(k)};
  const context = vm.createContext({window:win, document:{body:{style}}});
  vm.runInContext(code('reader-backup.js', '  function setupBackupViewport(', '  function tab('), context);
  context.setupBackupViewport();
  const height = () => values.get('--backup-viewport-height');
  assert.equal(height(),'720px');
  // A reload can expose the address bar while innerHeight still reports the larger viewport.
  viewport.height=640; events.pageshow(); viewportEvents.resize();
  assert.equal(frames,1); callback(); assert.equal(height(),'640px');
  viewport.scale=2; viewport.height=320; viewportEvents.resize(); callback(); assert.equal(height(),'640px');
  viewport.scale=1; viewport.height=800; win.innerHeight=760;
  events.resize(); callback(); assert.equal(height(),'760px');
  mobile.matches=false; events.media(); callback(); assert.equal(height(),undefined);
  mobile.matches=true; win.visualViewport=null; win.innerHeight=600;
  events.media(); callback(); assert.equal(height(),'600px');
});

test('credential backup refuses missing or mismatched passwords before sending a request', async () => {
  const $ = dom(); let listener, action, calls = [], tabs = [];
  $('createBackup').addEventListener = (_, run) => { listener = run; };
  const context = vm.createContext({ $, root: '/backups', status() {}, selections: () => [],
    toolSelections: () => [{id:'tts', items:['credentials']}], operation: run => { action = run(); },
    post: async (_, data) => { calls.push(data); return {id:'new'}; },
    waitJob: async () => ({status:'ready'}), tab: name => tabs.push(name) });
  vm.runInContext(code('reader-backup.js', "  $('createBackup').addEventListener", "  $('selectAll').addEventListener"), context);
  $('backupPassword').value = ''; listener(); await assert.rejects(action, /至少/);
  $('backupPassword').value = 'password-for-test'; $('backupPasswordAgain').value = 'different';
  listener(); await assert.rejects(action, /不一致/); assert.equal(calls.length, 0);
  $('backupPasswordAgain').value = 'password-for-test'; listener(); await action;
  assert.equal(calls.length, 1); assert.equal(calls[0].password, 'password-for-test');
  assert.equal($('backupPassword').value, ''); assert.equal($('backupPasswordAgain').value, '');
  assert.deepEqual(tabs, ['files']);
});

test('encrypted restore prompts only for the selected backup and cancellation sends no password', async () => {
  let calls = [], prompts = 0, answer = 'test-backup-password';
  const context = vm.createContext({ root: '/backups', unlockedId:'', unlockedPassword:'',
    post: async (url, data) => {
      calls.push({url,data});
      if (!data.password) { const e = Error('password required'); e.passwordRequired = true; throw e; }
      return {status:'working'};
    }, passwordPrompt: async () => { prompts++; return answer; } });
  vm.runInContext(code('reader-backup.js', '  async function backupPost(', '  function bookHeader('), context);
  await context.backupPost('a', {action:'preview'});
  await context.backupPost('a', {action:'compare'});
  assert.equal(prompts, 1); assert.equal(calls.length, 3);
  answer = null;
  assert.equal(await context.backupPost('b', {action:'preview'}), null);
  assert.equal(prompts, 2); assert.equal(calls.length, 4);
  assert.equal(calls.at(-1).data.password, '');
});

test('restoring one card preserves other books, tool choices and scroll position', () => {
  const $ = dom(), root = $('restoreBooks');
  const old = [
    {dataset:{selectionKey:'book-a'}, items:['source'], querySelector:()=>null},
    {dataset:{selectionKey:'book-b'}, items:['source','reading'], querySelector:()=>({value:'merge'})},
    {dataset:{selectionKey:'tool-tts'}, items:['credentials'], querySelector:()=>null},
  ];
  root.querySelectorAll = () => old; root.scrollTop = 88; root.children=[];
  root.replaceChildren = () => { root.children=[]; root.scrollTop=0; };
  root.append = child => root.children.push(child);
  const element = (_, text, className) => ({text,className,dataset:{},children:[],
    append(...children) { this.children.push(...children); }, prepend(child) { this.children.unshift(child); }, addEventListener() {} });
  let toolSelection;
  const context = vm.createContext({ $, preview:{id:'same'},
    choices: row => row.items || [], node:element, bookHeader:()=>element(), button:()=>element(),
    checkbox:(key, title, checked) => ({key,title,checked}),
    renderToolPreview:(_, saved) => { toolSelection=saved; }, restoreBook() {} });
  vm.runInContext(code('reader-backup.js','  const labels =', '  const toolNames =')
    + code('reader-backup.js','  function renderPreview(', '  function renderToolPreview('),context);
  const book = id => ({id, has_note:id==='b', title:id, chapters:1, items:['source','reading'], current:{chapter_count:1},compatible:true});
  context.renderPreview({id:'same', tools:[{id:'tts'}], books:[book('a'),book('b')]},'book-a');
  const options = row => row.children.find(child=>child.className==='backup-options').children;
  assert.equal(options(root.children[0]).some(option=>option.checked),false);
  assert.deepEqual(options(root.children[1]).filter(option=>option.checked).map(option=>option.key),['source','reading']);
  const readingLabel = row => options(row).find(option => option.key === 'reading').title;
  assert.doesNotMatch(readingLabel(root.children[0]), /随手记/);
  assert.match(readingLabel(root.children[1]), /随手记/);
  assert.deepEqual(toolSelection.items,['credentials']);
  assert.equal(root.scrollTop,88);
});

test('EPUB speech keeps original indices and skips only explicit silent text', () => {
  const sentences = [{index:0, text:'甲①', tts_text:'甲'}, {index:1, text:'① 解释', tts_text:''}, {index:2, text:'正文'}];
  const context = vm.createContext({readerState:{sentences}});
  vm.runInContext(code('reader-local-audio.js','function normalizedOfflineTtsText(', 'function offlinePackRecordId(')
    + code('reader-local-audio.js','function chapterSentenceTextMap(', 'async function localOfflinePackForChapter(')
    + code('reader-playback.js','function sentenceText(', 'function normalizedPackManifest('), context);
  const text = context.chapterSentenceTextMap({paragraphs:[{sentences}]});
  assert.deepEqual([...text.keys()], [0, 1, 2]);
  assert.deepEqual([...text.values()], ['甲', '', '正文']);
  assert.equal(context.nextReadableSentenceIndex(1), 2);
});

test('MiMo balance timer respects remaining server TTL', () => {
  let delay;
  const context = vm.createContext({readerState:{}, window:{clearTimeout(){}, setTimeout(fn, ms){ delay = ms; }},
    Date:{now:()=>10000}, loadMimoBalance(){}});
  vm.runInContext(code('reader-voices.js','function scheduleMimoBalanceRefresh(', 'async function loadMimoBalance('), context);
  context.scheduleMimoBalanceRefresh(35);
  assert.equal(delay, 35000);
  assert.equal(context.readerState.mimoBalanceRefreshAt, 45000);
});

test('paged reading preserves the sentence when a spread narrows and keeps audio progress separate', async () => {
  const get = dom();
  const $ = id => {
    const node = get(id);
    if (!node.style) {
      node.style = { setProperty() {} };
      node.children = [];
      node.listeners = {};
      node.addEventListener = (name, fn) => { node.listeners[name] = fn; };
      node.classList.toggle = (name, on) => on ? node.classList.add(name) : node.classList.remove(name);
    }
    return node;
  };
  const view = $('readingView'), viewport = $('bookContent'), flow = $('bookFlow');
  view.closest = () => null;
  const span = column => ({ getClientRects: () => [{ left: column * 500 }] });
  const readerState = { currentBookId: 'a', displayedBookId: 'a', chapters: [{}], currentChapter: 0,
    sentenceElements: [0, 1, 2, 3, 4].map(span) };
  view.hidden = false;
  viewport.clientWidth = 1000;
  Object.assign(flow, { clientHeight: 600, lastElementChild: span(4), getBoundingClientRect: () => ({ left: 0 }) });
  class Observer { observe() {} }
  const context = vm.createContext({ $, readerState, localStorage: { getItem: () => 'pages' },
    requestAnimationFrame: callback => { queueMicrotask(callback); return 1; },
    document: { addEventListener() {} }, ResizeObserver: Observer, MutationObserver: Observer,
    markUserScrollIntent() {}, matchMedia: () => ({ matches: true }), saveProgressSoon() {}, highlightSentence() {} });
  const source = fs.readFileSync(path.join(__dirname, '../static/reader-pages.js'), 'utf8');
  const pages = vm.runInContext(source + '\nsetupReaderPages()', context);
  assert.equal($('pageNumber').textContent, '1–2 / 5 页');
  assert.equal(pages.questionSentence(), 0);
  // A highlighted sentence remains the target even if it continues on page 3.
  const second = readerState.sentenceElements[1];
  readerState.sentenceElements[1] = { getClientRects: () => [{ left: 950 }, { left: 1000 }] };
  readerState.currentSentence = 1;
  assert.equal(pages.questionSentence(), 1);
  readerState.currentSentence = 4;
  assert.equal(pages.questionSentence(), 0);
  readerState.sentenceElements[1] = second;
  // Long press before WebKit starts reporting a selection, then a drag
  // where selection starts after pointer capture. Neither should turn a page.
  let captured = false;
  const selection = { isCollapsed: true, anchorNode: flow };
  viewport.contains = node => node === flow;
  context.getSelection = () => selection;
  viewport.setPointerCapture = () => { captured = true; };
  viewport.hasPointerCapture = () => captured;
  viewport.releasePointerCapture = () => { captured = false; };
  const touch = (type, x, timeStamp) => viewport.listeners[type]({
    type, clientX: x, clientY: 30, timeStamp, isPrimary: true, pointerType: 'touch',
    pointerId: 1, target: { closest: () => true },
  });
  touch('pointerdown', 300, 0);
  touch('pointermove', 100, 500);
  touch('pointerup', 100, 550);
  assert.equal(captured, false);
  touch('pointerdown', 300, 600);
  touch('pointermove', 100, 700);
  assert.equal(captured, true);
  selection.isCollapsed = false;
  touch('pointerup', 100, 750);
  assert.equal(captured, false);
  assert.equal(flow.style.transform, 'translateX(0px)');
  assert.equal($('pageNumber').textContent, '1–2 / 5 页');
  // Selecting text in a separate panel must not block a swipe in the book.
  selection.anchorNode = $('bookNotePanel');
  touch('pointerdown', 300, 800);
  touch('pointermove', 100, 900);
  assert.equal(captured, true);
  touch('pointercancel', 100, 950);
  selection.isCollapsed = true;
  $('nextPage').listeners.click();
  assert.equal(readerState.progressSentence, 2);
  assert.equal($('pageNumber').textContent, '3–4 / 5 页');
  viewport.clientWidth = 500;
  pages.open(readerState.progressSentence);
  assert.equal($('pageNumber').textContent, '3 / 5 页');
  readerState.reading = true;
  $('nextPage').listeners.click();
  assert.equal(readerState.progressSentence, 2);
  pages.follow(readerState.sentenceElements[4], 'instant');
  assert.equal($('pageNumber').textContent, '5 / 5 页');
  assert.equal($('nextPage').disabled, true);
  readerState.reading = false;
  readerState.sentenceElements = [span(0), span(2)];
  flow.children = [span(0), span(1), span(2)];
  flow.lastElementChild = flow.children[2];
  pages.open(0);
  $('nextPage').listeners.click();
  flow.listeners.load();
  await settle();
  assert.equal($('pageNumber').textContent, '2 / 3 页');
  assert.equal(pages.atEnd(), false);
  assert.equal(pages.questionSentence(), -1); // This page contains just the figure.
  readerState.sentenceElements[0] = { getClientRects: () => [{ left: 0 }, { left: 500 }] };
  assert.equal(pages.questionSentence(), 0); // Continuation from page 1.
  readerState.sentenceElements = [span(2)];
  assert.equal(pages.questionSentence(), -1);
  flow.lastElementChild = span(0);
  pages.open(0);
  assert.equal(pages.atEnd(), true);
});

test('switching modes and resizing text keep the first visible sentence at its scroll offset', () => {
  const $ = dom(), viewport = $('bookContent'), view = $('readingView');
  view.hidden = false;
  view.classList.toggle = (name, on) => on ? view.classList.add(name) : view.classList.remove(name);
  viewport.getBoundingClientRect = () => ({ top: 30, bottom: 500 });
  $('listenToolbar').getBoundingClientRect = () => ({ bottom: 0 });
  let position = 2980;
  const row = { dataset: { index: '0' }, getBoundingClientRect: () => ({
    top: 30 + position - viewport.scrollTop, bottom: 70 + position - viewport.scrollTop,
  }) };
  const modes = ['pages', 'scroll'].map(mode => ({
    dataset: { mode }, addEventListener(name, fn) { this.click = fn; },
    getAttribute() { return this.pressed; }, setAttribute(name, value) { this.pressed = value; },
  }));
  $('readingMode').children = modes;
  for (const id of ['bookFlow', 'bookContent', 'prevPage', 'nextPage']) $(id).addEventListener = () => {};
  class Observer { observe() {} }
  const context = vm.createContext({ $, readerState: { sentenceElements: [row] }, window: { innerHeight: 660 },
    localStorage: { getItem() {}, setItem() {} }, document: { addEventListener() {} },
    ResizeObserver: Observer, MutationObserver: Observer });
  const source = fs.readFileSync(path.join(__dirname, '../static/reader-pages.js'), 'utf8');
  const pages = vm.runInContext(source + '\nsetupReaderPages()', context);
  viewport.scrollTop = 2510;
  assert.equal(pages.questionSentence(), -1);
  viewport.scrollTop++;
  assert.equal(pages.questionSentence(), 0);
  viewport.scrollTop = 2980;
  const state = context.readerState;
  state.sentenceElements = [row, { getBoundingClientRect: () => ({ top: 90, bottom: 120 }) },
    { getBoundingClientRect: () => ({ top: 130, bottom: 145 }) }];
  state.currentSentence = 1;
  assert.equal(pages.questionSentence(), 1); // A click beats the bottom or top of the viewport.
  state.currentSentence = 0;
  viewport.scrollTop = 3020;
  assert.equal(pages.questionSentence(), 1); // The old highlight has scrolled out.
  state.sentenceElements = [row];
  assert.equal(pages.questionSentence(), -1);
  viewport.scrollTop = 3000;
  modes[0].click();
  assert.equal(viewport.scrollTop, 0);
  modes[1].click();
  assert.equal(viewport.scrollTop, 3000);
  pages.preservePosition(() => { position += 500; });
  assert.equal(viewport.scrollTop, 3500);
});

test('book questions follow audio without stopping it until a confirmed source jump', async () => {
  const $ = dom(), actions = [];
  $('bookChatBtn').addEventListener = $('closeBookChat').addEventListener = () => {};
  const state = { currentBookId: 'a', displayedBookId: 'a', currentBook: { content_revision: 'v1' },
    currentChapter: 3, currentSentence: 2, sentenceElements: [{}, {}, {}], progressSession: {}, reading: true };
  let confirm;
  const context = vm.createContext({ $, readerState: state,
    setupPanelDivider() {}, setupChatKeyboard() {}, MutationObserver: class { observe() {} },
    readerNotes: { close() {} }, readerChat: { open() {} },
    readerPages: { preservePosition: fn => fn(), questionSentence: () => 1 },
    scrollActiveSentence(behavior) { actions.push(behavior); },
    requestActionConfirmation: () => new Promise(resolve => { confirm = resolve; }),
    stopListening() { actions.push('stop'); },
    loadChapter(...args) { actions.push(args); return true; } });
  const source = fs.readFileSync(path.join(__dirname, '../static/reader-panel.js'), 'utf8');
  const panel = vm.runInContext(source.slice(source.indexOf('const readerPanel =')) + '\nreaderPanel', context);
  panel.open();
  assert.deepEqual({ ...panel.position() }, { chapter: 3, sentence: 2 });
  const target = { chapter: 1, sentence: 7 };
  await assert.rejects(panel.jump(target, 'v0'), /正文已更新/);
  const cancelled = panel.jump(target, 'v1');
  confirm(false);
  assert.equal(await cancelled, false);
  const stale = panel.jump(target, 'v1');
  state.progressSession = {};
  confirm(true);
  assert.equal(await stale, false);
  assert.deepEqual(actions, []);
  const accepted = panel.jump(target, 'v1');
  confirm(true);
  assert.equal(await accepted, true);
  assert.deepEqual(actions, ['stop', [1, 7, 'v1']]);
  state.reading = false;
  assert.deepEqual({ ...panel.position() }, { chapter: 3, sentence: 1 });
  assert.equal(await panel.jump({ chapter: 2, sentence: 0 }, 'v1'), true);
  assert.deepEqual(actions.slice(2), [[2, 0, 'v1'], 'instant']);
  context.loadChapter = () => false;
  assert.equal(await panel.jump({ chapter: 2, sentence: 0 }, 'v1'), false);
  assert.equal(actions.length, 4);
});

test('a delayed source jump cannot replace the chapter of a newer listening session', async () => {
  const readerState = { currentBookId: 'a', currentChapter: 3, navigationRequest: 0, ttsToken: 1 };
  let finish;
  const context = vm.createContext({ readerState, api: () => new Promise(resolve => { finish = resolve; }) });
  vm.runInContext(code('reader-chapter.js', 'async function loadChapter(', 'function renderEpubSentence('), context);
  const jump = context.loadChapter(1, 7, 'v1');
  readerState.ttsToken++;
  readerState.reading = true;
  finish({ book: { content_revision: 'v1' }, chapter: { index: 1 } });
  assert.equal(await jump, false);
  assert.equal(readerState.currentChapter, 3);
});

async function openedNotes() {
  const get = dom(), timers = clock(), requests = [];
  const $ = id => {
    const node = get(id);
    if (!node.listeners) {
      node.listeners = {};
      node.addEventListener = (name, fn) => { node.listeners[name] = fn; };
      node.classList.toggle = node.blur = () => {};
      node.querySelector = () => node;
    }
    return node;
  };
  const window = $('window');
  const stored = new Map();
  $('document').body = { dataset: { draftScope: 'login' } };
  const context = vm.createContext({ $, ...timers, AbortController, window, document: $('document'),
    localStorage: { getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value),
      removeItem: key => stored.delete(key) },
    readerState: { currentBookId: 'book', displayedBookId: 'book' },
    readerPanel: { show(panel) { panel.hidden = false; } },
    readerPages: { preservePosition: change => change() }, MutationObserver: class { observe() {} },
    api: async (path, options) => {
      if (!options.body) return { text: 'original', revision: 'v1' };
      requests.push(JSON.parse(options.body));
      if (requests.length === 2) throw Object.assign(new Error('书籍正在更新'), { status: 409 });
      return new Promise((_, reject) => options.signal.addEventListener('abort', () => reject(new Error())));
    },
  });
  const source = fs.readFileSync(path.join(__dirname, '../static/reader-tools.js'), 'utf8');
  const notes = vm.runInContext(source.slice(source.indexOf('const readerNotes =')) + '\nreaderNotes', context);
  $('bookNoteBtn').listeners.click();
  await settle();
  const field = $('bookNoteText');
  function input(text) { field.value = text; field.listeners.input(); }
  function fire() {
    assert.equal(timers.timers.size, 1);
    const [id, fn] = [...timers.timers][0];
    timers.clearTimeout(id);
    fn();
  }
  return { $, context, timers, requests, notes, window, field, stored, input, fire };
}

test('book notes debounce edits, detect lost acknowledgements and release deleted drafts', async () => {
  const { $, context, timers, requests, notes, window, field, stored, input, fire } = await openedNotes();
  field.listeners.compositionstart();
  input('草');
  assert.equal(timers.timers.size, 0);
  field.listeners.compositionend();
  input('草稿');
  assert.deepEqual(JSON.parse(stored.get('readerDraft:login:book')), { text: '草稿', revision: 'v1' });
  assert.equal(requests.length, 0);
  fire();
  assert.equal(requests[0].text, '草稿');
  input('original');
  $('closeBookNote').listeners.click();
  fire(); // The acknowledgement never arrived. The server may already have saved 草稿.
  await settle();
  $('bookNoteBtn').listeners.click();
  assert.equal($('bookNoteStatus').textContent, '未保存');
  assert.equal(field.value, 'original');
  assert.equal($('bookNoteError').hidden, false);
  // A lock conflict on retry cannot tell us whether the original write committed.
  await $('resolveBookNote').listeners.click();
  await settle();
  assert.equal(requests.length, 2);
  assert.equal($('bookNoteStatus').textContent, '未保存');
  let warned = false;
  window.listeners.beforeunload({ preventDefault() { warned = true; } });
  assert.equal(warned, true);
  input('继续编辑');
  assert.equal(timers.timers.size, 1);
  notes.discard('book');
  assert.equal(stored.size, 0);
  assert.equal(timers.timers.size, 0);
  assert.equal($('bookNotePanel').hidden, true);
  window.listeners.beforeunload({ preventDefault: () => assert.fail('deleted draft retained') });
  stored.set('readerDraft:login:book', JSON.stringify({ text: '断网时编辑', revision: 'older' }));
  $('bookNoteBtn').listeners.click();
  await settle();
  assert.equal(field.value, '断网时编辑');
  assert.equal($('remoteNote').value, 'original');
  assert.equal($('noteConflict').hidden, false);
  assert.equal(timers.timers.size, 0);
  assert.equal(requests.length, 2);
  notes.discard('book');
  // Another tab is still typing while this tab is about to auto-save the recovered copy.
  stored.set('readerDraft:login:book', JSON.stringify({ text: '旧草稿', revision: 'v1' }));
  $('bookNoteBtn').listeners.click();
  await settle();
  stored.set('readerDraft:login:book', JSON.stringify({ text: '其他页面继续写', revision: 'v1' }));
  fire();
  await settle();
  assert.equal(requests.length, 2);
  assert.equal(JSON.parse(stored.get('readerDraft:login:book')).text, '其他页面继续写');
  $('closeBookNote').listeners.click();
  stored.set('readerDraft:login:book', JSON.stringify({ text: '重新连接', revision: 'v1' }));
  context.api = async (path, options) => options.body ? { text: '重新连接', revision: 'v2' } : { text: 'original', revision: 'v1' };
  $('bookNoteBtn').listeners.click();
  await settle();
  assert.equal(field.value, '重新连接');
  fire();
  await settle();
  assert.equal(stored.size, 0);
  assert.equal($('bookNoteStatus').textContent, '已保存');
});

test('undo during a rejected note save suppresses only obsolete book lock warnings', async () => {
  for (const status of [409, 423, 401, 500]) {
    const { $, context, input, fire } = await openedNotes();
    let rejectWrite;
    context.api = () => new Promise((resolve, reject) => { rejectWrite = reject; });
    input('暂时的修改');
    fire();
    input('original');
    rejectWrite(Object.assign(Error('保存失败'), { status }));
    await settle();
    assert.equal($('bookNoteError').hidden, status === 409 || status === 423);
    assert.equal($('bookNoteStatus').textContent, status === 500 ? '未保存' : '已保存');
  }
});

async function logoutWithNotes() {
  const view = await openedNotes();
  const { $, context, timers, window } = view;
  Object.assign(window, timers, { location: {}, TransUI: createFeedback(timers) });
  Object.assign(context, {
    stopListening() {}, flushPendingProgress() {}, releaseReaderWakeLock() {}, readerChat: { signOut() {} },
    localStorage: Object.create({
      getItem(key) { return this[key] ?? null; }, setItem(key, value) { this[key] = value; },
      removeItem(key) { delete this[key]; },
    }),
  });
  context.document.querySelector = () => $('shell');
  context.readerState.statisticsRequests = new Set();
  vm.runInContext(code('reader.js', '$("logoutBtn").addEventListener', 'const readerPages ='), context);
  return { ...view, logout: $('logoutBtn').listeners.click };
}

test('reader logout waits for the in-flight note and its last pending edit', async () => {
  const { $, context, input, fire, logout, window } = await logoutWithNotes();
  const calls = [];
  let finish;
  context.api = (path, options) => {
    if (path === '/logout') { calls.push(path); return; }
    calls.push(JSON.parse(options.body));
    return new Promise(resolve => { finish = resolve; });
  };
  input('编辑中');
  fire();
  input('**最后一版**');
  const exiting = logout();
  await logout(); // A double click must not start a second sign-out.
  assert.deepEqual(calls, [{ text: '编辑中', revision: 'v1' }]);
  finish({ revision: 'v2' });
  await settle();
  assert.deepEqual(calls[1], { text: '**最后一版**', revision: 'v2' });
  assert.equal(calls.length, 2);
  finish({ revision: 'v3' });
  await exiting;
  assert.equal(calls[2], '/logout');
  assert.equal(window.location.href, '/login');
  assert.equal($('shell').inert, false);
});

test('reader logout checks sibling drafts and requires consent before discarding a conflict', async () => {
  const { $, context, input, logout, window } = await logoutWithNotes();
  const storage = context.localStorage, sibling = 'readerDraft:login:other';
  storage.setItem(sibling, '其他标签页');
  storage.setItem('readerDraft:previous:other', '其他登录');
  let revoked = false, approve = false;
  const warnings = [];
  context.requestActionConfirmation = async options => { warnings.push(options.message); return approve; };
  context.api = async path => {
    if (path === '/logout') { revoked = true; return; }
    throw Object.assign(Error('冲突'), { status: 409, data: { note: { text: '远端', revision: 'v2' } } });
  };
  await logout();
  assert.match(warnings[0], /其他页面/);
  assert.equal(storage.getItem(sibling), '其他标签页');
  input('刚写的内容');
  await logout();
  assert.match(warnings[1], /冲突/);
  assert.equal(revoked, false);
  assert.equal($('remoteNote').value, '远端');
  assert.equal($('shell').inert, false);
  assert.equal(JSON.parse(storage.getItem('readerDraft:login:book')).text, '刚写的内容');
  approve = true;
  await logout();
  assert.equal(revoked, true);
  assert.deepEqual(Object.keys(storage), ['readerDraft:previous:other']);
  window.listeners.beforeunload({ preventDefault: () => assert.fail('confirmed discard prompted again') });
});

test('inline notes preserve Markdown offsets and only link explicit web addresses', () => {
  const context = vm.createContext({ URL });
  vm.runInContext(code('reader-note.js', 'function* noteInlineTokens(', 'function createNoteEditor('), context);
  const text = '**想法** [参考](https://example.org/a_(b)) https://example.org/书。'
    + ' `https://code.test` <img onerror=bad> ![图](https://image.test/a.png)'
    + ' [危险](javascript:alert(1)) [文件](file:///tmp/a) [本地](/reader)';
  const tokens = [...context.noteInlineTokens(text)];
  assert.deepEqual(tokens.map(token => token.kind), ['strong', 'link', 'link', 'code']);
  assert.deepEqual(tokens.map(token => text.slice(token.start, token.end)),
    ['想法', '参考', 'https://example.org/书', 'https://code.test']);
  assert.equal(tokens[1].href, 'https://example.org/a_(b)');
  assert.deepEqual([...context.noteInlineTokens('2 * 3 * 4 和 a == b == c')], []);
  const formula = '==E=mc²== (https://example.org/a_(b))。';
  const [highlight, link] = context.noteInlineTokens(formula);
  assert.equal(highlight.kind, 'highlight');
  assert.equal(formula.slice(highlight.start, highlight.end), 'E=mc²');
  assert.equal(link.href, 'https://example.org/a_(b)');
  assert.equal(text.slice(tokens[1].from, tokens[1].to), '[参考](https://example.org/a_(b))');
});

test('note list markers cannot consume inline formatting and tasks continue unchecked', () => {
  const context = vm.createContext({ URL });
  vm.runInContext(code('reader-note.js', 'function noteBlock(', 'function createNoteEditor('), context);
  const { noteBlock, noteInlineTokens, continueNoteList } = context;
  for (const marker of ['*', '-', '+', '12.']) {
    const text = marker + ' **粗体** *斜体* ==重点== ~~删除~~ `==代码==`';
    const block = noteBlock(text);
    assert.equal(block.label, marker === '12.' ? '12.' : '•');
    const tokens = [...noteInlineTokens(text, block.length)];
    assert.deepEqual(tokens.map(t => t.kind), ['strong', 'em', 'highlight', 'del', 'code']);
    assert.deepEqual(tokens.map(t => text.slice(t.start, t.end)), ['粗体', '斜体', '重点', '删除', '==代码==']);
  }
  for (const line of ['---', '***', '___']) assert.equal(noteBlock(line).type, 'rule');
  for (const line of ['-普通文字', '1.23', '正文---', '---正文']) assert.equal(noteBlock(line), null);
  assert.equal(noteBlock('- [X] 读完').checked, true);
  assert.equal(noteBlock('* [ ] 待读').checked, false);
  function enter(text) {
    const end = text.length;
    const state = { doc: { lineAt: () => ({ text, from: 0, to: end }) },
      selection: { main: { head: end, empty: true }, ranges: [{}] } };
    let result;
    continueNoteList({ state, dispatch({ changes: { from, to, insert } }) {
      result = text.slice(0, from) + insert + text.slice(to);
    } });
    return result;
  }
  assert.equal(enter('* 文字'), '* 文字\n* ');
  assert.equal(enter('9. 文字'), '9. 文字\n10. ');
  assert.equal(enter('- [x] 已读'), '- [x] 已读\n- [ ] ');
  for (const line of ['- ', '* ', '10. ', '- [ ] ']) assert.equal(enter(line), '');
  assert.equal(enter('普通段落'), undefined);
});

test('editing either reading panel leaves the paused listening position intact', () => {
  const readerState = { progressFollowsAudio: true, reading: false, lastUserScrollAt: 0 };
  const mark = vm.runInNewContext(
    code('reader.js', 'function markUserScrollIntent', 'function shouldKeepReaderAwake') + 'markUserScrollIntent',
    { readerState, document: { querySelector: () => null } });
  mark({ target: { closest: selector => selector === '.reader-panel' } });
  assert.equal(readerState.progressFollowsAudio, true);
  assert.equal(readerState.lastUserScrollAt, 0);
  mark();
  assert.equal(readerState.progressFollowsAudio, false);
});

test('soft keyboard exposes the title field without moving the book or lifting the row twice', () => {
  const $ = dom(), panel = $('bookChatPanel'), events = {}, viewport = { height: 280, offsetTop: 0, scale: 1 };
  const title = { matches: () => true, getBoundingClientRect: () => ({ bottom: 370 - (parseFloat(panel.style.bottom) || 0) }) };
  const document = { activeElement: title };
  const frames = [];
  panel.style = {};
  panel.hidden = false;
  panel.contains = element => element === title;
  panel.addEventListener = viewport.addEventListener = (event, fn) => { events[event] = fn; };
  panel.classList.toggle = (name, set) => panel.classList[set ? 'add' : 'remove'](name);
  vm.runInNewContext(code('reader-panel.js', 'function setupChatKeyboard', 'const readerPanel =') + 'setupChatKeyboard(panel)',
    { $, panel, document, window: { visualViewport: viewport }, requestAnimationFrame: fn => frames.push(fn) });
  for (const name of ['focusin', 'resize']) {
    events[name]();
    frames.shift()();
    assert.equal(panel.style.bottom, '98px');
  }
  document.activeElement = null;
  events.focusout();
  frames.shift()();
  assert.equal(panel.style.bottom, '');
});
