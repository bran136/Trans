/* Load saved reports with the shelf before queuing missing checks.
 * Closing statistics cancels the queue, never a confirmed repair. */
const readerHealth = (() => {
  const stats = $('statisticsDialog'), list = $('statisticsList'), dialog = $('healthDialog');
  const details = $('healthDetails'), scan = $('healthScan'), filter = $('healthFilter');
  const results = new Map(), repairs = new Map();
  let books = [], queue = [], active, session, versions, generation = 0;
  let detailed = false, scanning = false, filtered = false;
  const message = (text, type) => window.TransUI.feedback($('healthMessage'), text, type);
  const version = b => JSON.stringify([b.content_revision, b.audio_revision, b.library?.version,
    !!b.txt_pending_parse, b.title, b.author, b.format, b.chapter_count, b.cover_url, b.created_at]);

  function status(id, result) {
    if (repairs.has(id)) return '修复中…';
    if (active?.book.id === id) return '检查中…';
    if (!result) return '未检查';
    if (result.error) return '检查失败';
    if (result.persisted === false) return '结果未保存，请重试';
    if (result.issues.length) return result.issues.length + ' 项需关注';
    if (result.limited) return '抽查未见异常';
    if (result.generation !== generation || result.pending) return result.detail ? '上次详查正常' : '上次快检正常';
    return result.detail ? '详细检查正常' : '快速检查正常';
  }
  function label(button) {
    const id = button.dataset.health, result = versions && results.get(id);
    button.disabled = !versions;
    button.textContent = versions ? '数据完整性 · ' + status(id, result) + '  ›' : '数据完整性';
    button.classList.toggle('needs-review', !!result?.problem);
    if (result?.time && active?.book.id !== id && !repairs.has(id)) {
      const time = document.createElement('time');
      const today = BOOK_DATE_FORMATTER.format(Date.now()).slice(0, 10);
      time.textContent = result.time.startsWith(today) ? result.time.slice(11) : result.time.slice(5, 10);
      time.title = (result.detail ? '详查于 ' : '快检于 ') + result.time;
      button.prepend(time);
    }
    for (const issue of result?.issues || []) {
      const text = document.createElement('span');
      text.textContent = issue.label + ' · ' + issue.message;
      button.append(text);
    }
  }
  function repaint(id) {
    const button = list.querySelector('[data-health="' + CSS.escape(id) + '"]');
    if (button) label(button);
  }
  function summary() {
    let done = 0, problems = 0, failures = 0;
    for (const result of results.values()) {
      if (result.detail && !result.pending) done++;
      if (result.problem) problems++;
      if (result.error || result.persisted === false) failures++;
    }
    if (books.length && done === books.length) detailed = true;
    scan.disabled = !books.length || (!scanning && repairs.size > 0);
    scan.textContent = scanning ? '停止详查' : !detailed ? '全部详查' :
      done < books.length ? '继续详查' : failures ? '重试失败' : '重新详查';
    filter.textContent = '只看异常 ' + problems;
    filter.disabled = !problems && !filtered;
    filter.setAttribute('aria-pressed', String(filtered));
    list.classList.toggle('only-issues', filtered);
    readerStatistics.filterStatistics();
  }
  function attach(article, book) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'book-health';
    button.dataset.health = book.id;
    article.append(button);
    label(button);
    button.onclick = () => {
      session = { book };
      $('healthBook').textContent = book.title;
      openReaderDialog(dialog);
      const cached = results.get(book.id);
      if (cached?.detail && !cached.error && !(scanning && cached.pending)
          && active?.book.id !== book.id && !repairs.has(book.id)) show(cached);
      else inspect();
    };
  }

  function stop() {
    scanning = false;
    queue = [];
    if (!active) return;
    const job = active;
    active = null;
    job.controller.abort();
    repaint(job.book.id);
  }
  function close() {
    stop();
    generation++;
    versions = session = null;
    detailed = filtered = false;
    books = [];
    scan.disabled = filter.disabled = true;
    filter.setAttribute('aria-pressed', 'false');
    list.classList.toggle('only-issues', false);
  }
  function report(data, id, detail, checkedNow) {
    const issues = data.checks.filter(row => row.problem);
    return { ...data, issues, problem: !!issues.length || data.persisted === false, limited: data.checks.some(row => row.limited),
      detail: data.detail ?? detail, version: versions.get(id), generation: checkedNow ? generation : null,
      time: BOOK_DATE_FORMATTER.format(data.checked_at ? data.checked_at * 1000 : Date.now()) };
  }
  function sync(library, saved) {
    if (!stats.open || (!versions && !saved)) return;
    const keys = new Map(library.map(book => [book.id, version(book)]));
    if (versions?.size === keys.size && library.every(b => versions.get(b.id) === keys.get(b.id))) return;
    if (dialog.open) {
      details.replaceChildren();
      $('healthRepair').hidden = $('healthRefresh').disabled = true;
      message('书架已变化，请返回统计页重新检查', 'error');
    }
    close();
    versions = keys;
    books = library;
    if (saved) {
      // A restore may keep the same book ID and revision. The server decides
      // which reports are still valid, even on a same-page reopen.
      const pending = new Map();
      for (const [id, result] of results) if (result.pending) pending.set(id, result.checked_at);
      results.clear();
      for (const [id, data] of Object.entries(saved)) {
        if (!keys.has(id) || repairs.has(id)) continue;
        const result = report(data, id);
        result.pending = pending.has(id) && pending.get(id) === data.checked_at;
        results.set(id, result);
      }
    } else {
      for (const [id, result] of results) {
        if (result.error || result.version !== keys.get(id) || repairs.has(id)) results.delete(id);
      }
    }
    queue = books.filter(book => !results.has(book.id)).map(book => ({ book, detail: false }));
    detailed = !queue.length && books.length > 0 && books.every(book => results.get(book.id).detail);
    for (const button of list.querySelectorAll('.book-health')) label(button);
    next();
  }

  function next() {
    if (!active && !queue.length) scanning = false;
    if (active || repairs.size || !stats.open || !queue.length) return summary();
    active = queue.shift();
    run(active);
  }
  async function run(job) {
    const { book, detail, token } = job;
    job.generation = generation;
    const current = () => stats.open && job.generation === generation && (token || active === job);
    job.controller = new AbortController();
    repaint(book.id);
    summary();
    const timeout = setTimeout(() => job.controller.abort(), detail ? 120000 : 30000);
    let result;
    try {
      const options = token ? { method: 'POST', body: JSON.stringify({ token }) } : {};
      const data = await api('/api/books/' + book.id + '/health' + (detail ? '?detail=1' : ''),
        { ...options, signal: job.controller.signal });
      if (!current()) return;
      result = report(data, book.id, detail, !data.cached);
    } catch (error) {
      if (!current()) return;
      const timeoutMessage = token ? '暂时无法确认修复结果，请重新检查' : '检查超时，请重试';
      result = { detail, problem: true, error: error.name === 'AbortError' ? timeoutMessage : error.message };
      if ([401, 403, 429].includes(error.status) || navigator.onLine === false) {
        if (dialog.open && session?.busy && queue.some(item => item.book.id === session.book.id)) show(result);
        queue = [];
      }
    } finally {
      clearTimeout(timeout);
      if (token) {
        repairs.delete(book.id);
        if (!current() && stats.open) next();
      }
    }
    if (!current()) return;
    if (!token) active = null;
    results.set(book.id, result);
    repaint(book.id);
    if (detail && dialog.open && session?.book.id === book.id) show(result, !!token);
    next();
  }

  scan.onclick = () => {
    if (scanning) {
      stop();
      return summary();
    }
    // A single check started while paused can finish as part of the scan.
    if (!active?.detail) stop();
    detailed = scanning = true;
    queue = books.filter(book => {
      const result = results.get(book.id);
      return !result?.detail || result.error || result.persisted === false || result.pending;
    }).map(book => ({ book, detail: true }));
    if (!queue.length) {
      // Keep previous reports visible until their replacements arrive, even if stopped.
      for (const result of results.values()) result.pending = true;
      queue = books.map(book => ({ book, detail: true }));
    }
    if (active) queue = queue.filter(job => job.book.id !== active.book.id);
    next();
  };
  filter.onclick = () => {
    filtered = !filtered;
    list.scrollTop = 0;
    summary();
  };
  function inspect(token) {
    if (!session || session.busy) return;
    session.busy = true;
    $('healthRefresh').disabled = true;
    $('healthRepair').hidden = true;
    details.replaceChildren();
    const { book } = session;
    message(token || repairs.has(book.id) ? '正在修复…' : '正在检查…', 'pending');
    if (repairs.get(book.id)?.generation === generation || (active?.book.id === book.id && active.detail)) return;
    queue = queue.filter(job => job.book.id !== book.id);
    const job = { book, detail: true, token };
    // A confirmed write starts immediately and is independent of stopping the scan.
    if (token) {
      results.delete(book.id);
      repairs.set(book.id, job);
      return run(job);
    }
    queue.unshift(job);
    next();
  }
  function show(data, repaired = false) {
    session.busy = false;
    session.plan = null;
    $('healthRefresh').disabled = false;
    $('healthRepair').hidden = true;
    details.replaceChildren();
    if (data.error) return message(data.error, 'error');
    const when = { label: '详查时间', message: data.time };
    for (const check of [when, ...data.checks]) {
      const row = document.createElement('div');
      row.classList.toggle('needs-review', check.problem);
      const name = document.createElement('strong'), value = document.createElement('span');
      name.textContent = check.label;
      value.textContent = check.message + (check.fix ? '。可' + check.fix : '');
      row.append(name, value);
      details.append(row);
    }
    const actions = data.checks.map(c => c.fix).filter(Boolean);
    if (data.token && actions.length) {
      session.plan = { token: data.token, actions };
      $('healthRepair').hidden = false;
    }
    if (data.persisted === false) return message('本次检查结果未保存，请重新检查', 'error');
    const result = data.problem ? '复查后仍有 ' + data.issues.length + ' 项需关注' :
      data.limited ? '复查范围内未见异常' : '复查正常';
    message(repaired ? data.repaired.join('。') + '。' + result : '', 'success');
  }
  $('healthRepair').onclick = async () => {
    const own = session, plan = own?.plan;
    if (!plan || own.busy) return;
    if (await requestActionConfirmation({ title: '修复书籍数据', confirmLabel: '确认修复',
      message: plan.actions.join('。') + '。原书、个人记录及音频文件保持不变。' })
        && session === own && own.plan === plan) inspect(plan.token);
  };
  $('healthRefresh').onclick = () => inspect();
  $('healthClose').onclick = () => dialog.close();
  dialog.addEventListener('close', () => { if (!dialog.open) session = null; });
  $('statisticsBtn').disabled = false;
  scan.disabled = filter.disabled = true;
  return { attach, sync, close, ready: () => !!versions };
})();
