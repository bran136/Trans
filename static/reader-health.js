/* One quick check at a time, only while statistics are open. Detailed checks
 * and repairs are for the selected book and survive statistics list redraws. */
const readerHealth = (() => {
  const stats = $('statisticsDialog'), dialog = $('healthDialog'), details = $('healthDetails');
  const results = new Map();
  let batch, session, signature;
  const bookSet = books => JSON.stringify(books.map(book => [book.id, book.content_revision, book.library?.version]).sort());
  const message = (text, type) => window.TransUI.feedback($('healthMessage'), text, type);

  function label(button, result) {
    const issues = result?.checks?.filter(row => row.problem).length || 0;
    button.classList.toggle('needs-review', !!issues || !!result?.error);
    const state = result?.error ? '检查失败' : issues ? issues + ' 项需关注' :
      !result ? '检查中…' : !result.detail ? '快速检查正常' :
      result.checks.some(row => row.limited) ? '抽查未见异常' : '详细检查正常';
    button.textContent = '数据完整性 · ' + state + '  ›';
  }
  function update(book, result) {
    results.set(book.id, result);
    const button = $('statisticsList').querySelector('[data-health="' + CSS.escape(book.id) + '"]');
    if (button) label(button, result);
  }
  function attach(article, book) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'book-health';
    button.dataset.health = book.id;
    label(button, results.get(book.id));
    button.onclick = () => {
      session = { book };
      $('healthBook').textContent = book.title;
      details.replaceChildren();
      openReaderDialog(dialog);
      inspect();
    };
    article.append(button);
  }
  function sync(books) {
    if (stats.open && batch && !batch.signal.aborted && signature !== bookSet(books)) refresh();
  }
  async function refresh() {
    const books = recentlyOpenedBooks();
    signature = bookSet(books);
    batch?.abort();
    const own = batch = new AbortController();
    results.clear();
    for (const button of $('statisticsList').querySelectorAll('.book-health')) label(button);
    for (const book of books) {
      if (!stats.open || own.signal.aborted) break;
      try {
        const result = await api('/api/books/' + book.id + '/health', { signal: own.signal });
        if (!own.signal.aborted && !results.has(book.id)) update(book, result);
      } catch {
        if (!own.signal.aborted && !results.has(book.id)) update(book, { error: true });
      }
    }
  }
  async function inspect(repair = false) {
    const own = session;
    if (!own || own.busy) return;
    const { book } = own;
    own.busy = true;
    $('healthRefresh').disabled = true;
    $('healthRepair').hidden = true;
    message(repair ? '正在修复…' : '正在检查…', 'pending');
    try {
      const data = await api('/api/books/' + book.id + '/health?detail=1', repair ?
        { method: 'POST', body: JSON.stringify({ token: own.plan.token }) } : {});
      if (session !== own || !dialog.open) return;
      if (!recentlyOpenedBooks().some(b => b.id === book.id && b.content_revision === book.content_revision)) {
        details.replaceChildren();
        message('书籍已变化，请返回统计页重新检查', 'error');
        return;
      }
      update(book, { ...data, detail: true });
      details.replaceChildren();
      for (const check of data.checks) {
        const row = document.createElement('div');
        row.classList.toggle('needs-review', check.problem);
        const name = document.createElement('strong'), value = document.createElement('span');
        name.textContent = check.label;
        value.textContent = check.message + (check.fix ? '。可' + check.fix : '');
        row.append(name, value);
        details.append(row);
      }
      own.plan = { token: data.token, actions: data.checks.map(c => c.fix).filter(Boolean) };
      $('healthRepair').hidden = !data.token || !own.plan.actions.length;
      const issues = data.checks.filter(c => c.problem).length;
      const result = issues ? '复查后仍有 ' + issues + ' 项需关注' :
        data.checks.some(row => row.limited) ? '复查范围内未见异常' : '复查正常';
      message(repair ? data.repaired.join('。') + '。' + result : '', 'success');
    } catch (error) {
      if (session === own && dialog.open) {
        own.plan = null;
        details.replaceChildren();
        update(book, { error: true });
        message(error.message, 'error');
      }
    } finally {
      own.busy = false;
      if (session === own) $('healthRefresh').disabled = false;
    }
  }
  $('healthRepair').onclick = async () => {
    const own = session;
    if (!own?.plan || own.busy) return;
    if (await requestActionConfirmation({ title: '修复书籍数据', confirmLabel: '确认修复',
      message: own.plan.actions.join('。') + '。原书、个人记录及音频文件保持不变。' }) && session === own) inspect(true);
  };
  $('healthRefresh').onclick = () => inspect();
  $('healthClose').onclick = () => dialog.close();
  dialog.addEventListener('close', () => { if (!dialog.open) session = null; });
  new MutationObserver(() => {
    if (stats.open) refresh();
    else batch?.abort();
  }).observe(stats, { attributes: true, attributeFilter: ['open'] });
  $('refreshStatisticsBtn').addEventListener('click', refresh);
  return { attach, sync };
})();
