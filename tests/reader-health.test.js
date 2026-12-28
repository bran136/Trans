const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/reader-health.js'), 'utf8');
const issue = { token: 'fix', checks: [{ label: '索引', message: '缺失', problem: true, fix: '重建' }] };
const ok = { checks: [{ label: '索引', message: '正常' }] };

// Leave each request pending until the test responds, even if the client aborts it.
function statistics(reports = {}, loading = false) {
  const books = ['a', 'b', 'c'].map(id => ({ id, title: id, content_revision: '1' }));
  const elements = {}, requests = [];
  const node = () => ({
    children: [], dataset: {}, hidden: false, classList: { toggle(name, val) { this[name] = val; } },
    prepend(item) { this.children.unshift(item); },
    append(...items) {
      for (const item of items) item.parentElement = this;
      this.children.push(...items);
    },
    replaceChildren() { this.children = []; },
    addEventListener(name, fn) { this['on' + name] = fn; },
    setAttribute(name, value) { this[name] = value; },
    click() { if (!this.disabled) return this.onclick(); },
    close() { this.open = false; this.onclose?.(); },
  });
  const $ = id => elements[id] ||= node();
  const list = $('statisticsList');
  $('refreshStatisticsBtn').onclick = render;
  list.querySelectorAll = () => list.children.map(article => article.children[0]);
  const button = id => list.querySelectorAll().find(el => el.dataset.health === id);
  list.querySelector = selector => button(selector.split('"')[1]);
  const health = vm.runInNewContext(source + '\nreaderHealth', {
    $, document: { createElement: node }, CSS: { escape: String }, navigator: { onLine: true },
    BOOK_DATE_FORMATTER: { format: () => '2026/12/28 10:19' },
    readerStatistics: { filterStatistics() {
      for (const el of list.querySelectorAll()) {
        el.parentElement.hidden = $('healthFilter')['aria-pressed'] === 'true' && !el.classList['needs-review'];
      }
    } },
    window: { TransUI: { feedback(el, text) { el.textContent = text; } } },
    openReaderDialog(el) { el.open = true; }, recentlyOpenedBooks: () => books,
    requestActionConfirmation: async () => true,
    AbortController, setTimeout() {}, clearTimeout() {},
    api: (url, options) => new Promise((resolve, reject) => {
      requests.push({ url, ...options, async reply(data = ok) {
        if (data instanceof Error) reject(data);
        else {
          const id = url.split('/')[3];
          const report = { detail: url.includes('?detail=1'), checked_at: requests.length, ...data };
          if (!options.signal.aborted) reports[id] = report;
          resolve(report);
        }
        await new Promise(done => setImmediate(done));
      } });
    }),
  });
  function render() {
    $('statisticsDialog').open = true;
    list.replaceChildren();
    for (const book of books) {
      const article = node();
      health.attach(article, book);
      list.append(article);
    }
    health.sync(books, health.ready() || loading ? undefined : reports);
  }
  render();
  return { $, books, requests, button, render, health, scan: $('healthScan'), filter: $('healthFilter') };
}

test('waits for server reports, skips existing checks and forgets a restored book even with the same revision', async () => {
  const saved = { a: { ...ok, detail: true, checked_at: 1 }, b: { ...ok, detail: false, checked_at: 2 } };
  const { $, books, button, requests, health, render, scan } = statistics(saved, true);
  render();
  button('a').click();
  scan.click();
  assert.equal(requests.length, 0);
  health.sync(books, saved);
  assert.match(button('a').textContent, /上次详查正常/);
  assert.match(button('b').textContent, /上次快检正常/);
  button('a').click();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/books/c/health');
  await requests[0].reply();
  $('healthClose').click();
  health.close();
  delete saved.a;
  render();
  health.sync(books, saved);
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, '/api/books/a/health');
  await requests[1].reply({ ...ok, cached: true, detail: true });
  assert.match(button('a').textContent, /上次详查正常/);
});

test('refreshing audio statistics never restarts quick checks or interrupts a manual check', async () => {
  const { $, button, requests, render } = statistics();
  await requests[0].reply();
  button('a').click();
  await requests[1].reply();
  $('healthClose').click();
  $('refreshStatisticsBtn').click();
  assert.equal(requests[2].signal.aborted, false);
  await requests[2].reply();
  await requests[3].reply();
  $('refreshStatisticsBtn').click();
  render();
  assert.match(button('a').textContent, /详细检查正常/);
  assert.deepEqual(requests.map(r => r.url), [
    '/api/books/a/health', '/api/books/b/health', '/api/books/a/health?detail=1', '/api/books/c/health',
  ]);
});

test('a detailed scan replaces quick checks, prioritizes an opened book and reuses its report', async () => {
  const { $, scan, button, requests } = statistics();
  assert.equal(requests[0].url, '/api/books/a/health');
  scan.click();
  assert.ok(requests[0].signal.aborted);
  button('c').click();
  assert.equal(requests.length, 2);
  await requests[1].reply();
  await requests[0].reply(issue);
  assert.equal(requests.length, 3);
  assert.match(button('a').textContent, /详细检查正常/);
  await requests[2].reply(issue);
  assert.equal($('healthRepair').hidden, false);
  $('healthClose').click();
  await requests[3].reply();
  button('c').click();
  assert.equal($('healthDetails').children.length, 2);
  assert.deepEqual(requests.slice(1).map(r => r.url),
    ['a', 'c', 'b'].map(id => '/api/books/' + id + '/health?detail=1'));
  assert.ok(requests.every(r => !r.method || r.method === 'GET'));
});

test('resume skips completed books and ignores late responses after stop and close', async () => {
  const { $, scan, button, requests, health, render } = statistics();
  scan.click();
  await requests[1].reply();
  scan.click();
  assert.ok(requests[2].signal.aborted);
  assert.match(scan.textContent, /继续/);
  scan.click();
  assert.equal(requests[3].url, '/api/books/b/health?detail=1');
  await requests[3].reply();
  await requests[2].reply(issue);
  assert.match(button('b').textContent, /详细检查正常/);
  assert.match(button('c').textContent, /检查中/);
  $('statisticsDialog').close();
  health.close();
  assert.ok(requests[4].signal.aborted);
  render();
  await requests[4].reply(issue);
  assert.equal(requests.length, 6);
  assert.equal(requests[5].url, '/api/books/c/health');
  assert.match(button('a').textContent, /上次详查正常/);
  assert.equal($('healthFilter').disabled, true);
});

test('reopening reuses dated quick and detailed results and only checks changed books', async () => {
  const { $, books, requests, health, render, button } = statistics();
  for (let i = 0; i < books.length; i++) await requests[i].reply();
  button('b').click();
  await requests[3].reply(issue);
  $('healthClose').click();
  $('statisticsDialog').close();
  health.close();
  render();
  assert.equal(requests.length, 4);
  assert.match(button('a').textContent, /上次快检正常/);
  assert.equal(button('a').children[0].textContent, '10:19');
  assert.equal(button('a').children[0].title, '快检于 2026/12/28 10:19');
  assert.match(button('b').textContent, /需关注/);
  button('b').click();
  assert.equal(requests.length, 4);
  assert.equal($('healthDetails').children[0].children[1].textContent, '2026/12/28 10:19');
  $('healthRefresh').click();
  assert.equal(requests[4].url, '/api/books/b/health?detail=1');
  await requests[4].reply();
  $('healthClose').click();
  books[2].content_revision = 'restored';
  render();
  assert.equal(requests[5].url, '/api/books/c/health');
  await requests[5].reply();
  assert.equal(requests.length, 6);
  assert.match(button('b').textContent, /上次详查正常/);
});

test('stopping a repeated full check preserves prior reports while resume covers the rest', async () => {
  const { $, books, requests, health, scan, render, button } = statistics();
  scan.click();
  for (let i = 1; i <= books.length; i++) await requests[i].reply();
  scan.click();
  await requests[4].reply();
  $('statisticsDialog').close();
  health.close();
  render();
  assert.match(scan.textContent, /继续详查/);
  assert.match(button('c').textContent, /上次详查正常/);
  scan.click();
  assert.equal(requests[6].url, '/api/books/b/health?detail=1');
  await requests[6].reply();
  await requests[7].reply();
  assert.match(scan.textContent, /重新详查/);
});

test('failed books stay visible across redraws and retry alone without repairing other books', async () => {
  const { $, scan, filter, button, requests, render } = statistics();
  scan.click();
  await requests[1].reply(Object.assign(new Error('读取失败'), { status: 409 }));
  await requests[2].reply(issue);
  filter.click();
  $('refreshStatisticsBtn').click();
  render();
  await requests[3].reply({ checks: [{ label: '缓存', message: '抽查', limited: true }] });
  const hidden = () => ['a', 'b', 'c'].map(id => button(id).parentElement.hidden);
  assert.deepEqual(hidden(), [false, false, true]);
  assert.match(button('c').textContent, /抽查/);
  assert.match(scan.textContent, /重试/);
  scan.click();
  assert.match(button('a').textContent, /检查中/);
  assert.equal(requests[4].url, '/api/books/a/health?detail=1');
  await requests[4].reply();
  assert.equal(requests.length, 5);
  assert.deepEqual(hidden(), [true, false, true]);
  filter.click();
  assert.deepEqual(hidden(), [false, false, false]);
});

test('session expiry stops the queue and releases a waiting detail view', async () => {
  const { $, scan, button, requests } = statistics();
  scan.click();
  button('b').click();
  await requests[1].reply(Object.assign(new Error('登录已过期'), { status: 401 }));
  assert.equal(requests.length, 2);
  assert.equal($('healthRefresh').disabled, false);
  assert.match($('healthMessage').textContent, /登录/);
  $('healthRefresh').click();
  assert.equal(requests[2].url, '/api/books/b/health?detail=1');
  await requests[2].reply();
  assert.equal($('healthDetails').children.length, 2);
});

test('unsaved reports are visible and retry does not rescan the rest of the shelf', async () => {
  const { scan, requests, button } = statistics();
  scan.click();
  await requests[1].reply();
  await requests[2].reply({ ...ok, persisted: false });
  await requests[3].reply();
  assert.match(button('b').textContent, /未保存/);
  assert.match(scan.textContent, /重试/);
  scan.click();
  assert.equal(requests[4].url, '/api/books/b/health?detail=1');
  await requests[4].reply();
  assert.equal(requests.length, 5);
  assert.match(scan.textContent, /重新详查/);
});

test('stopping a scan does not cancel or duplicate an individually confirmed repair', async () => {
  const { $, scan, button, requests } = statistics();
  scan.click();
  await requests[1].reply(issue);
  button('a').click();
  await $('healthRepair').click();
  assert.equal(requests[3].method, 'POST');
  assert.deepEqual(JSON.parse(requests[3].body), { token: 'fix' });
  $('healthClose').click();
  scan.click();
  assert.ok(requests[2].signal.aborted);
  assert.ok(!requests[3].signal.aborted);
  button('a').click();
  await requests[3].reply({ ...ok, repaired: ['已重建'] });
  assert.equal(requests.length, 4);
  assert.match(button('a').textContent, /详细检查正常/);
  assert.match($('healthMessage').textContent, /复查正常/);
});

test('reopening waits for an outstanding repair and inspects the book again', async () => {
  const { $, scan, button, requests, health, render } = statistics();
  scan.click();
  await requests[1].reply(issue);
  button('a').click();
  await $('healthRepair').click();
  $('healthClose').click();
  $('statisticsDialog').close();
  health.close();
  render();
  button('a').click();
  assert.equal(requests.length, 4);
  assert.ok($('healthRepair').hidden);
  await requests[3].reply({ ...issue, repaired: ['已重建'] });
  assert.ok($('healthRepair').hidden);
  assert.equal(requests[4].url, '/api/books/a/health?detail=1');
  await requests[4].reply();
  assert.match(button('a').textContent, /详细检查正常/);
  assert.equal(requests.filter(r => r.method === 'POST').length, 1);
});

test('resuming a paused scan keeps an ongoing individual check and skips it in the queue', async () => {
  const { $, scan, button, requests } = statistics();
  scan.click();
  await requests[1].reply();
  scan.click();
  button('c').click();
  $('healthClose').click();
  assert.match(scan.textContent, /继续/);
  scan.click();
  assert.equal(requests[3].signal.aborted, false);
  assert.match(button('c').textContent, /检查中/);
  await requests[3].reply();
  assert.equal(requests[4].url, '/api/books/b/health?detail=1');
  await requests[4].reply();
  assert.equal(requests.length, 5);
  assert.match(scan.textContent, /重新详查/);
});

test('a TXT edit without a new chapter revision invalidates cached checks, progress alone does not', async () => {
  const { books, scan, button, requests, render } = statistics();
  scan.click();
  await requests[1].reply();
  books[0].updated_at = 5;
  render();
  assert.match(button('a').textContent, /详细检查正常/);
  books[0].txt_pending_parse = true;
  render();
  assert.ok(requests[2].signal.aborted);
  assert.equal(requests[3].url, '/api/books/a/health');
  await requests[3].reply(issue);
  assert.match(button('a').textContent, /需关注/);
});
