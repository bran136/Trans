// Client-side stream framing and shared safe Markdown parsing, without a model.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
function before(file, marker) {
  const source = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
  const end = source.indexOf(marker);
  assert.ok(end > 0);
  return source.slice(0, end);
}
const context = vm.createContext({ TextDecoder, URL });
vm.runInContext(before('reader-note.js', 'function createNoteEditor(')
  + before('reader-chat.js', 'const readerChat ='), context);

test('chat stream preserves split UTF-8 and requires a terminal save acknowledgement', async () => {
  const bytes = new TextEncoder().encode(
    '{"type":"status","text":"查询"}\n{"type":"delta","text":"原文📚"}\r\n{"type":"done","chat":{"id":"a"}}');
  const stream = new ReadableStream({ start(controller) {
    for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
    controller.close();
  } });
  const events = [];
  const saved = await context.readChatStream(new Response(stream), event => events.push(event.text));
  assert.deepEqual(events, ['查询', '原文📚']);
  assert.equal(saved.chat.id, 'a');
  const incomplete = new Response('{"type":"delta","text":"尚未保存"}\n');
  await assert.rejects(context.readChatStream(incomplete, () => {}), error => error.reload === true);
  const halted = await context.readChatStream(new Response('{"type":"stopped"}\n'));
  assert.equal(halted.type, 'stopped');
});

test('stale chat can be detected before streaming and after a partial response', async () => {
  const responses = [
    new Response('{"error":"会话已更新"}', { status: 409 }),
    new Response('{"type":"delta","text":"部分回答"}\n{"type":"error","error":"会话已更新","status":409}\n'),
  ];
  for (const response of responses) {
    await assert.rejects(context.readChatStream(response, () => {}),
      error => error.status === 409 && error.message === '会话已更新');
  }
});

// Keep the actual stream reader, click handlers and draft store. A hidden log,
// as in a browser, has zero height even when messages continue to arrive.
function chatPanel(stored = new Map()) {
  const elements = {}, chats = [], requests = [], times = [];
  let stream, height = 160, top = 0;
  const node = () => ({
    hidden: false, isConnected: true, style: {}, dataset: {}, value: '', classList: { toggle() {} },
    addEventListener(name, fn) { this[name] = fn; }, setAttribute() {}, contains() { return false; },
    append() {}, prepend() {}, replaceChildren() {}, cloneNode: node, querySelector: node,
    replaceWith() { this.isConnected = false; }, remove() { this.isConnected = false; },
  });
  const $ = id => elements[id] ||= node();
  $('chatHistory').hidden = true;
  $('chatRow').content = { firstElementChild: node() };
  Object.defineProperties($('chatLog'), {
    scrollHeight: { get: () => $('bookChatPanel').hidden ? 0 : height },
    clientHeight: { get: () => $('bookChatPanel').hidden ? 0 : 160 },
    scrollTop: { get: () => top, set: value => { top = Math.min(height - 160, value); } },
  });
  const sandbox = vm.createContext({
    $, AbortController, TextDecoder, crypto: require('node:crypto').webcrypto, CSRF_TOKEN: 'csrf',
    setTimeout() {}, clearTimeout() {}, requestAnimationFrame: queueMicrotask, cancelAnimationFrame() {},
    readerState: { currentBookId: 'a', displayedBookId: 'a', currentBook: { content_revision: 'v1' },
      currentChapter: 0, chapters: [{ title: '第一章' }], sentences: [{ text: '正文' }] },
    readerPanel: { position: () => ({ chapter: 0, sentence: 0 }) }, formatCacheTime() {},
    document: { body: node(), createElement(tag) {
      const el = node();
      if (tag === 'time') times.push(el);
      return el;
    }, createDocumentFragment: node,
      createTextNode: () => ({ appendData(text) { height += text.length; } }) },
    window: { TransUI: { setupScrollFades() {}, feedback(el, text, type) {
      el.textContent = text; el.dataset.feedback = type;
    } } },
    sessionStorage: { getItem: key => stored.get(key), setItem: (k, v) => stored.set(k, v),
      removeItem: key => stored.delete(key) },
    api: async path => path.endsWith('/chats') ? { chats: structuredClone(chats), provider: 'deepseek',
      content_revision: 'v1' } : { chat: structuredClone(chats[0]) },
    fetch: async path => {
      requests.push(path);
      return new Response(new ReadableStream({ start(controller) { stream = controller; } }));
    },
  });
  const panel = vm.runInContext(before('reader-shelf.js', 'function uploadWithProgress(')
    + before('reader-note.js', 'function createNoteEditor(')
    + fs.readFileSync(path.join(__dirname, '../static/reader-chat.js'), 'utf8') + '\nreaderChat', sandbox);
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const chat = { id: 'one', title: '问答', revision: '1', turns: [{ question: '问题', answer: '回答' }] };
  function question() {
    $('chatQuestion').value = '问题';
    $('chatQuestion').input();
    $('chatSend').click();
  }
  function emit(event) {
    if (event) stream.enqueue(new TextEncoder().encode(JSON.stringify(event) + '\n'));
    else stream.close();
    return settle();
  }
  return { $, panel, chats, chat, requests, question, emit, settle, times };
}

test('chat times use a plain legacy fallback and distinguish questions and answers across midnight', async () => {
  const { panel, chats, chat, question, emit, times } = chatPanel();
  const first = new Date(2025, 11, 31, 23, 58, 17);
  const asked = new Date(2025, 11, 31, 23, 59, 57);
  const next = new Date(2026, 0, 1, 0, 0, 29);
  chat.turns[0].created_at = first.getTime() / 1000;
  chats.push({ ...chat, updated_at: next.getTime() / 1000 });
  await panel.open();
  assert.deepEqual(times.map(t => t.dateTime), [first.toISOString(), first.toISOString()]);
  assert.equal(times[0].textContent, times[1].textContent);
  assert.doesNotMatch(times[0].textContent, /约/);
  times.length = 0;
  question();
  assert.equal(times.length, 1);
  assert.doesNotMatch(times[0].textContent, /约/);
  times.length = 0;
  await emit({ type: 'done', chat: { ...chat, turns: [...chat.turns,
    { question: '追问', answer: '部分回答', stopped: true,
      asked_at: asked.getTime() / 1000, created_at: next.getTime() / 1000 }] } });
  assert.deepEqual(times.map(t => t.dateTime), [asked.toISOString(), next.toISOString()]);
  assert.match(times[0].textContent, /^2025\D12\D31\D+23:59$/);
  assert.match(times[1].textContent, /^2026\D01\D01\D+00:00$/);
});

test('reopening a restored book finds its first chat without attaching a draft to it', async () => {
  for (const draft of ['', '我的草稿']) {
    const { $, panel, chat, chats } = chatPanel();
    await panel.open();
    $('chatQuestion').value = draft;
    $('chatQuestion').input();
    panel.leave();
    chats.push(chat);
    await panel.open();
    assert.equal($('chatTitle').textContent, draft ? '新对话' : chat.title);
    assert.equal($('chatQuestion').value, draft);
    $('chatNew').click();
    panel.leave();
    await panel.open();
    assert.equal($('chatTitle').textContent, '新对话');
  }
});

test('reopening during a reply follows the bottom unless the reader scrolled up', async () => {
  const { $, panel, chat, chats, question, emit, settle } = chatPanel();
  await panel.open();
  question();
  const delta = { type: 'delta', text: '字'.repeat(200) };
  await emit(delta);
  for (const expected of [400, 70]) {
    if (expected === 70) $('chatLog').scrollTop = 70;
    panel.close();
    $('bookChatPanel').hidden = true;
    await emit(delta);
    $('bookChatPanel').hidden = false;
    await panel.open();
    assert.equal($('chatLog').scrollTop, expected);
  }
  await emit({ type: 'done', chat });
  assert.equal($('chatLog').scrollTop, 70);
  chats.push({ ...chat, revision: '2', title: '另一台设备更改标题' });
  $('chatPicker').click();
  await settle();
  assert.equal($('chatHistory').hidden, false);
  $('chatPicker').click();
  assert.equal($('chatTitle').textContent, chats[0].title);
});

test('a lost first save acknowledgement exposes new history without discarding or resending the draft', async () => {
  const { $, panel, chat, chats, requests, question, emit } = chatPanel();
  await panel.open({ chapter: 0, sentence: 0, quote: '正文' });
  question();
  chats.push(chat);
  await emit();
  assert.equal($('chatRefresh').hidden, false);
  assert.equal($('chatSend').disabled, true);
  await $('chatRefresh').click();
  assert.equal($('chatHistory').hidden, false);
  assert.match($('chatStatus').textContent, /核对/);
  $('chatNew').click();
  assert.equal($('chatQuestion').value, '问题');
  assert.equal($('chatQuote').textContent, '正文');
  assert.equal(requests.length, 1);
});

test('unconfirmed questions survive a trip to the shelf and a reload during generation', async () => {
  for (const reload of [false, true]) {
    const stored = new Map();
    const page = chatPanel(stored);
    await page.panel.open({ chapter: 0, sentence: 0, quote: '选文' });
    page.question();
    if (!reload) {
      await page.emit(); // Save succeeded, but the final event never arrived.
      page.panel.leave();
    }
    const { $, panel, chats, chat, requests } = reload ? chatPanel(stored) : page;
    chats.push(chat);
    await panel.open();
    assert.equal($('chatHistory').hidden, false);
    assert.match($('chatStatus').textContent, /核对/);
    assert.equal(requests.length, reload ? 0 : 1);
    $('chatNew').click();
    assert.equal($('chatQuestion').value, '问题');
    assert.equal($('chatQuote').textContent, '选文');
    panel.leave();
    await panel.open();
    assert.equal($('chatHistory').hidden, true);
    assert.equal($('chatStatus').textContent, '');
  }
});

test('a stopped or explicitly rejected question stays retryable without an uncertain-save warning', async () => {
  for (const event of [{ type: 'stopped' }, { type: 'error', status: 502, error: '回答失败' }]) {
    const { $, panel, chats, chat, question, emit } = chatPanel();
    await panel.open();
    question();
    await emit(event);
    panel.leave();
    chats.push(chat);
    await panel.open();
    assert.equal($('chatHistory').hidden, true);
    assert.equal($('chatStatus').textContent, '');
    assert.equal($('chatQuestion').value, '问题');
    assert.equal($('chatSend').disabled, false);
  }
});

test('a revoked login preserves the question and pauses further submissions', async () => {
  const { $, panel, requests, question, emit } = chatPanel();
  await panel.open();
  question();
  await emit({ type: 'error', error: 'unauthorized', status: 401 });
  assert.match($('chatStatus').textContent, /重新登录/);
  assert.equal($('chatQuestion').value, '问题');
  assert.equal($('chatSend').disabled, true);
  $('chatSend').click();
  assert.equal(requests.length, 1);
});

test('model formatting cannot create HTML, image fetches or script URLs', () => {
  const nodes = [];
  function createElement(tag) {
    const node = { tag, append() {} };
    nodes.push(node);
    return node;
  }
  context.document = { createDocumentFragment: createElement, createElement };
  context.chatMarkdown('# 阅读\n**摘要** <img src=x>\n![图](https://example.org/p.jpg)\n'
    + '[点击](javascript:alert(1)) [来源](https://example.org/source)');
  const links = nodes.filter(node => node.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].href, 'https://example.org/source');
  assert.equal(links[0].rel, 'noopener noreferrer');
  assert.equal(nodes.some(node => node.tag === 'img'), false);
  assert.ok(nodes.some(node => node.tag === 'strong' && node.textContent === '摘要'));
});

test('web citations expose only safe destinations and distinguish missing sources from failed search', () => {
  context.document = { createElement(tag) {
    return { tag, children: [], append(...items) { this.children.push(...items); } };
  } };
  const citations = [
    { url: 'https://example.org/book', title: '<img src=x>' },
    { url: 'https://example.org/book', title: 'duplicate' },
    { url: 'http://other.example', title: '' },
    { url: 'https://example.org@other.example', title: 'misleading' },
    { url: 'javascript:alert(1)' }, { url: '//example.org/' }, { url: 'https://' },
  ];
  const details = context.chatWebSources({ status: 'completed', citations });
  assert.equal(details.tag, 'details');
  const [summary, first, second] = details.children;
  assert.equal(details.children.length, 3);
  assert.equal(summary.textContent, '网页出处 · 2');
  assert.equal(first.href, 'https://example.org/book');
  assert.equal(first.target, '_blank');
  assert.equal(first.rel, 'noopener noreferrer');
  assert.equal(first.children[0].tag, 'bdi');
  assert.equal(first.children[0].textContent, '<img src=x>');
  assert.equal(first.children[1].textContent, 'example.org');
  assert.equal(second.children[0].textContent, 'other.example');
  assert.equal(context.chatWebSources({ status: 'completed', citations: [] }).textContent, '已联网搜索，未引用网页');
  assert.equal(context.chatWebSources({ status: 'failed', citations: [] }).textContent, '联网搜索失败');
});
