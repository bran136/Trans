/* Passage offsets refer to original sentence text, never pagination or HTML. */
const readerHighlights = (() => {
  const flow = $('bookFlow'), action = $('underlineSelection'), dialog = $('chapterSelectDialog');
  const status = $('bookSearchStatus'), results = $('bookSearchResults');
  let id, revision, session, items = [], loading, busy = false, pending, feedbackTimer;
  const visible = () => dialog.open && $('highlightsTab').getAttribute('aria-pressed') === 'true';
  const active = () => id && id === readerState.currentBookId && id === readerState.displayedBookId;
  const here = item => item.content_revision === revision && item.chapter === readerState.currentChapter;

  function feedback(text, type) {
    clearTimeout(feedbackTimer);
    const box = $('highlightMessage');
    window.TransUI.feedback(box, text, type);
    feedbackTimer = setTimeout(() => window.TransUI.feedback(box, ''), type === 'error' ? 4500 : 1500);
  }

  function selected() {
    const selection = getSelection();
    if (!selection?.rangeCount || selection.isCollapsed || !active() || $('readingView').hidden) return;
    const range = selection.getRangeAt(0);
    if (!flow.contains(range.commonAncestorContainer)) return;
    const spans = readerState.sentenceElements;
    // Include selections that begin/end between spans or inside EPUB style runs.
    const parts = [];
    const startElement = range.startContainer.nodeType === Node.TEXT_NODE ? range.startContainer.parentElement : range.startContainer;
    const firstIndex = Number(startElement.closest('.reader-sentence')?.dataset.index || 0);
    for (let i = firstIndex; i < spans.length; i++) {
      const span = spans[i];
      if (!range.intersectsNode(span)) {
        if (parts.length) break;
        continue;
      }
      const before = range.cloneRange();
      before.selectNodeContents(span);
      function offset(node, at, fallback) {
        if (!span.contains(node)) return fallback;
        before.setEnd(node, at);
        return before.toString().length;
      }
      const text = span.textContent;
      const start = offset(range.startContainer, range.startOffset, 0);
      const end = offset(range.endContainer, range.endOffset, text.length);
      if (end > start) parts.push({ index: Number(span.dataset.index), start, end, text: text.slice(start, end) });
    }
    const quote = parts.map(p => p.text).join('');
    if (!quote.trim()) return;
    const first = parts[0], last = parts[parts.length - 1];
    return { chapter: readerState.currentChapter, sentence: first.index, start: first.start, last: last.index, end: last.end, quote };
  }

  // Split only intersecting text nodes. Existing inline markup, note buttons,
  // sentence IDs and listeners remain intact, even for overlapping passages.
  function paint() {
    flow.querySelectorAll('u.reader-line').forEach(line => line.replaceWith(...line.childNodes));
    const bySentence = new Map();
    for (const item of items.filter(here)) {
      const spans = readerState.sentenceElements;
      if (!spans[item.last]) continue;
      const parts = spans.slice(item.sentence, item.last + 1).map(span => span.textContent);
      parts[parts.length - 1] = parts[parts.length - 1].slice(0, item.end);
      parts[0] = parts[0].slice(item.start);
      if (parts.join('') !== item.quote) continue;
      for (let i = item.sentence; i <= item.last; i++) {
        if (!bySentence.has(i)) bySentence.set(i, []);
        bySentence.get(i).push([i === item.sentence ? item.start : 0, i === item.last ? item.end : spans[i].textContent.length]);
      }
    }
    for (const [i, ranges] of bySentence) {
      const span = readerState.sentenceElements[i];
      span.normalize();
      const walker = document.createTreeWalker(span, NodeFilter.SHOW_TEXT);
      const leaves = [];
      while (walker.nextNode()) leaves.push(walker.currentNode);
      let base = 0;
      for (const leaf of leaves) {
        const cuts = new Set([0, leaf.length]);
        for (const pair of ranges) for (const pos of pair) if (pos > base && pos < base + leaf.length) cuts.add(pos - base);
        const fragment = document.createDocumentFragment();
        let start = 0;
        for (const end of [...cuts].sort((a, b) => a - b)) {
          if (!end) continue;
          const text = leaf.data.slice(start, end);
          if (ranges.some(([a, b]) => a <= base + start && b > base + start)) {
            const line = document.createElement('u');
            line.className = 'reader-line';
            line.dataset.start = base + start;
            line.textContent = text;
            fragment.append(line);
          } else fragment.append(text);
          start = end;
        }
        base += leaf.length;
        leaf.replaceWith(fragment);
      }
    }
  }

  async function request(method, payload) {
    if (!active() || busy) return;
    const own = id, token = loading = {};
    busy = !!method;
    if (visible()) { status.textContent = method ? '正在保存…' : '正在读取划线…'; results.replaceChildren(); }
    try {
      const data = await api('/api/books/' + own + '/highlights', method ?
        { method, body: JSON.stringify({ ...payload, content_revision: revision }) } : {});
      if (token !== loading || !active()) return;
      if (data.content_revision !== revision) throw Error('正文已更新，请重新打开本书');
      const previous = items;
      items = data.highlights.sort((a, b) => a.chapter - b.chapter || a.sentence - b.sentence || a.start - b.start);
      if (items.length !== previous.length || items.some((item, i) => previous[i]?.id !== item.id)) paint();
      if (visible()) list();
      if (method === 'POST') feedback('已划线', 'success');
    } catch (error) {
      if (token !== loading || !active()) return;
      if (visible()) status.textContent = error.message;
      else if (method) feedback(error.message, 'error');
    } finally {
      if (token === loading) busy = false;
    }
  }
  function chapter() {
    action.hidden = true;
    pending = null;
    if (session !== readerState.progressSession || id !== readerState.currentBookId || revision !== (readerState.currentBook?.content_revision || '')) {
      session = readerState.progressSession;
      id = readerState.currentBookId;
      revision = readerState.currentBook?.content_revision || '';
      items = [];
      busy = false;
      request();
    } else paint();
  }

  async function jump(item) {
    const own = id;
    stopListening(false, false);
    try {
      if (!await loadChapter(item.chapter, item.sentence, item.content_revision) || id !== own || !active()) return;
      const line = readerState.sentenceElements[item.sentence]?.querySelector('u.reader-line[data-start="' + item.start + '"]');
      if (!line) throw Error('原文位置已变化，仍可查看划线摘录');
      dialog.close();
      if (readerPages.enabled()) readerPages.follow(line, 'instant');
      else {
        const view = $('bookContent');
        view.scrollTop += line.getClientRects()[0].top - view.getBoundingClientRect().top - view.clientHeight * .3;
      }
    } catch (error) { if (id === own && visible()) status.textContent = error.message; }
  }
  function list() {
    results.replaceChildren();
    const needle = $('bookSearchInput').value.trim().toLocaleLowerCase();
    const matching = items.filter(item => (item.title + '\n' + item.quote).toLocaleLowerCase().includes(needle));
    status.textContent = items.length ? matching.length + ' 条划线' : '选中正文，点击“划线”即可收藏句子';
    for (const item of matching) {
      const row = document.createElement('div');
      row.className = 'bookmark-row';
      const button = document.createElement('button');
      button.className = 'book-search-result';
      button.disabled = item.content_revision !== revision;
      const title = document.createElement('strong'), text = document.createElement('span');
      title.textContent = item.title + (button.disabled ? ' · 原文已更新，仅保留摘录' : ' · 第 ' + (item.sentence + 1) + ' 句');
      text.textContent = item.quote;
      button.append(title, text);
      button.onclick = () => jump(item);
      const remove = document.createElement('button');
      remove.className = 'danger';
      remove.textContent = '删除';
      remove.onclick = () => request('DELETE', { id: item.id });
      row.append(button, remove);
      results.append(row);
    }
  }
  // Float beside visible text, without occupying the footer or changing page flow.
  function placeAction() {
    const selection = getSelection();
    if (!pending || !active() || !selection?.rangeCount || selection.isCollapsed) {
      action.hidden = true;
      return;
    }
    const view = $('bookContent').getBoundingClientRect();
    const rects = [...selection.getRangeAt(0).getClientRects()].filter(rect =>
      rect.width && rect.bottom > view.top && rect.top < view.bottom &&
      rect.right > view.left && rect.left < view.right);
    action.hidden = !rects.length;
    if (action.hidden) return;
    const first = rects[0], last = rects[rects.length - 1];
    const gap = matchMedia('(pointer: coarse)').matches ? 24 : 10;
    const below = last.bottom + gap + action.offsetHeight < view.bottom;
    const anchor = below ? last : first;
    const top = below ? last.bottom + gap : first.top - action.offsetHeight - gap;
    const left = (anchor.left + anchor.right - action.offsetWidth) / 2;
    action.style.top = Math.max(view.top + 4, Math.min(top, view.bottom - action.offsetHeight - 4)) + 'px';
    action.style.left = Math.max(view.left + 4, Math.min(left, view.right - action.offsetWidth - 4)) + 'px';
  }
  let frame;
  function reposition() {
    if (frame || !pending) return;
    frame = requestAnimationFrame(() => { frame = 0; placeAction(); });
  }
  document.addEventListener('selectionchange', () => {
    pending = selected();
    if (!pending) action.hidden = true;
    else reposition();
  });
  $('bookContent').addEventListener('scroll', reposition, { passive: true });
  flow.addEventListener('transitionend', reposition);
  window.addEventListener('resize', reposition);
  action.addEventListener('pointerdown', event => event.preventDefault());
  action.onclick = () => {
    if (!pending || busy || !active() || pending.chapter !== readerState.currentChapter) return;
    const passage = pending;
    getSelection().removeAllRanges();
    action.hidden = true;
    if (Array.from(passage.quote).length > 2000) return feedback('每条划线最多 2000 字', 'error');
    request('POST', passage);
  };
  return { chapter, list, refresh: () => request() };
})();
