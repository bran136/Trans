/* Book search and editor handoff are separate from playback scheduling. */
(() => {
  const desktop = matchMedia('(hover: hover) and (pointer: fine)').matches
    && !/Android|iPhone|iPad|iPod/.test(navigator.userAgent)
    && !(navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  document.body.classList.toggle('txt-desktop-enabled', desktop);
  let mode = 'toc', bookId = '', generation = 0, controller = null, timer = 0;
  let nextCursor = null, revision = '', query = '', seen = new Set();
  let bookmarks = [], bookmarkBusy = false;
  const dialog = $('chapterSelectDialog');
  const input = $('bookSearchInput');
  const status = $('bookSearchStatus');
  const results = $('bookSearchResults');
  function cancelSearch() {
    generation++;
    controller?.abort();
    controller = null;
    clearTimeout(timer);
    $('bookSearchProgress').hidden = true;
  }
  function matchRanges(text, needle) {
    const ranges = [];
    if (!needle) return ranges;
    let at = 0, scan = 0, match;
    const folded = text.toLowerCase(), word = needle.toLowerCase();
    const starts = [], ends = [];
    if (folded.length !== text.length) {
      let source = 0;
      for (const char of text) {
        for (let i = 0; i < char.toLowerCase().length; i++) {
          starts.push(source); ends.push(source + char.length);
        }
        source += char.length;
      }
    }
    while ((match = folded.indexOf(word, scan)) !== -1) {
      const start = starts.length ? starts[match] : match;
      const end = ends.length ? ends[match + word.length - 1] : match + word.length;
      scan = match + word.length;
      if (start < at) continue;
      ranges.push({ start, end });
      at = end;
    }
    return ranges;
  }
  function markText(node, text, needle) {
    node.textContent = text;
    markMatches(node, needle);
  }
  function markMatches(node, needle) {
    // Match the whole sentence, then wrap only the intersecting text in each
    // leaf. Note buttons, images and the original typography stay in place.
    const ranges = matchRanges(node.textContent, needle);
    if (!ranges.length) return;
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    const leaves = [];
    while (walker.nextNode()) leaves.push(walker.currentNode);
    let offset = 0, index = 0;
    for (const leaf of leaves) {
      const text = leaf.data;
      const end = offset + text.length;
      let cursor = 0;
      const fragment = document.createDocumentFragment();
      while (index < ranges.length && ranges[index].start < end) {
        const range = ranges[index];
        const start = Math.max(0, range.start - offset);
        if (start > cursor) fragment.append(text.slice(cursor, start));
        const mark = document.createElement('mark');
        cursor = Math.min(text.length, range.end - offset);
        mark.textContent = text.slice(start, cursor);
        fragment.append(mark);
        if (range.end > end) break;
        index++;
      }
      if (cursor) {
        fragment.append(text.slice(cursor));
        leaf.replaceWith(fragment);
      }
      if (index === ranges.length) break;
      offset = end;
    }
  }
  function filterToc() {
    const needle = input.value.trim().toLocaleLowerCase();
    let count = 0;
    const chapters = new Map(readerState.chapters.map(c => [Number(c.index), c]));
    $('chapterSelectList').querySelectorAll('.chapter-select-option').forEach(button => {
      const chapter = chapters.get(Number(button.dataset.chapterIndex));
      const title = chapter?.title || button.textContent;
      const match = !needle || title.toLocaleLowerCase().includes(needle) || String(Number(button.dataset.chapterIndex) + 1) === needle;
      button.hidden = !match;
      if (match) count++;
      markText(button, title, input.value.trim());
    });
    status.textContent = needle ? (count ? `找到 ${count} 个章节` : '没有匹配的章节') : `${readerState.chapters.length} 个章节`;
  }
  function setMode(value) {
    cancelSearch();
    mode = value;
    $('searchTocTab').setAttribute('aria-pressed', String(mode === 'toc'));
    $('searchBodyTab').setAttribute('aria-pressed', String(mode === 'body'));
    $('bookmarksTab').setAttribute('aria-pressed', String(mode === 'bookmarks'));
    $('highlightsTab').setAttribute('aria-pressed', String(mode === 'highlights'));
    $('bookmarkActions').hidden = mode !== 'bookmarks';
    input.placeholder = mode === 'highlights' ? '搜索本书划线' : mode === 'toc' ? '搜索章节标题或序号' : mode === 'bookmarks' ? '搜索书签内容' : '输入正文关键词，至少 2 个字符';
    $('bookSearchSubmit').hidden = mode !== 'body';
    $('chapterSelectList').hidden = mode !== 'toc';
    results.hidden = mode === 'toc';
    $('bookSearchMore').hidden = true;
    if (mode === 'toc') filterToc();
    else if (mode === 'highlights') readerHighlights.refresh();
    else if (mode === 'bookmarks') loadBookmarks();
    else {
      results.replaceChildren(); nextCursor = null; seen = new Set();
      status.textContent = '输入关键词后搜索本书正文';
    }
  }
  function openSearch(value) {
    if (bookId !== readerState.currentBookId) {
      bookId = readerState.currentBookId;
      input.value = '';
      results.replaceChildren();
    }
    setMode(value);
  }
  $('chapterSelectBtn').addEventListener('click', () => openSearch('toc'));
  $('chapterSelectBtn').addEventListener('click', () => updateProgressFromScroll(false), true);
  $('searchTocTab').addEventListener('click', () => setMode('toc'));
  $('searchBodyTab').addEventListener('click', () => setMode('body'));
  $('highlightsTab').addEventListener('click', () => setMode('highlights'));
  $('bookmarksTab').addEventListener('click', () => setMode('bookmarks'));
  function handleSearchInput() {
    if (mode === 'toc') filterToc();
    else if (mode === 'highlights') readerHighlights.list();
    else if (mode === 'bookmarks') renderBookmarks();
    else { cancelSearch(); results.replaceChildren(); nextCursor = null; $('bookSearchMore').hidden = true; status.textContent = '按回车或点击搜索'; }
  }
  input.addEventListener('input', event => { if (!event.isComposing) handleSearchInput(); });
  input.addEventListener('compositionend', handleSearchInput);
  dialog.addEventListener('close', cancelSearch);

  async function loadBookmarks(options = {}) {
    const mutating = Boolean(options.method);
    if (mutating && bookmarkBusy) return;
    if (mutating) {
      bookmarkBusy = true;
      $('addBookmarkBtn').disabled = true;
      results.querySelectorAll('.bookmark-row .danger').forEach(button => { button.disabled = true; });
    }
    const own = ++generation, targetBook = bookId;
    if (!options.method) { bookmarks = []; results.replaceChildren(); }
    $('exportBookmarksBtn').disabled = true;
    status.textContent = '正在读取书签…';
    try {
      const data = await api(`/api/books/${targetBook}/bookmarks`, options);
      if (own !== generation || targetBook !== readerState.currentBookId || !dialog.open) return;
      bookmarks = data.bookmarks;
      renderBookmarks();
      if (options.method === 'POST' && data.duplicate) status.textContent = '当前位置已有书签，未重复添加';
    } catch (error) { if (own === generation) status.textContent = error.message; }
    finally {
      if (mutating) {
        bookmarkBusy = false;
        $('addBookmarkBtn').disabled = false;
        results.querySelectorAll('.bookmark-row .danger').forEach(button => { button.disabled = false; });
        // A newer tab/read request may have observed the list before this write finished.
        if (own !== generation && targetBook === readerState.currentBookId && mode === 'bookmarks' && dialog.open) loadBookmarks();
      }
    }
  }
  function renderBookmarks() {
    results.replaceChildren();
    $('exportBookmarksBtn').disabled = !bookmarks.length;
    const needle = input.value.trim().toLocaleLowerCase();
    const visible = bookmarks.filter(item => `${item.title}\n${item.quote}`.toLocaleLowerCase().includes(needle));
    status.textContent = bookmarks.length ? `${visible.length} 个书签` : '还没有书签，可保存正文中当前高亮的句子';
    visible.forEach(item => {
      const row = document.createElement('div'); row.className = 'bookmark-row';
      const jump = document.createElement('button'); jump.type = 'button'; jump.className = 'book-search-result';
      jump.disabled = item.stale;
      const title = document.createElement('strong'); title.textContent = item.title;
      const quote = document.createElement('span'); markText(quote, item.quote, input.value.trim());
      const info = document.createElement('small'); info.textContent = item.stale
        ? '正文已更新，请重新添加；原文片段仍保留' : `第 ${item.sentence + 1} 句 · ${new Date(item.created_at * 1000).toLocaleString()}`;
      jump.append(title, quote, info);
      const targetBook = bookId;
      jump.addEventListener('click', async () => {
        if (targetBook !== readerState.currentBookId) return;
        jump.disabled = true;
        stopListening(false, false);
        try {
          if (await loadChapter(item.chapter, item.sentence, item.content_revision)) dialog.close();
        } catch (error) {
          if (targetBook === readerState.currentBookId && mode === 'bookmarks' && dialog.open) status.textContent = error.message;
        } finally { jump.disabled = item.stale; }
      });
      const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'danger'; remove.textContent = '删除';
      remove.disabled = bookmarkBusy;
      remove.addEventListener('click', async () => {
        if (targetBook !== readerState.currentBookId) return;
        remove.disabled = true;
        await loadBookmarks({ method: 'DELETE', body: JSON.stringify({ id: item.id }) });
        remove.disabled = false;
      });
      row.append(jump, remove); results.append(row);
    });
  }
  function currentBookmarkPosition() {
    return {
      chapter: readerState.currentChapter,
      sentence: readerState.currentSentence,
      content_revision: readerState.currentBook?.content_revision || '',
    };
  }
  $('addBookmarkBtn').addEventListener('click', async () => {
    const button = $('addBookmarkBtn'); button.disabled = true;
    try {
      await loadBookmarks({ method: 'POST', body: JSON.stringify(currentBookmarkPosition()) });
    } finally { button.disabled = false; }
  });
  $('exportBookmarksBtn').addEventListener('click', () => {
    const text = bookmarks.map(item => `## ${item.title}\n\n${item.quote}\n`).join('\n');
    const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown;charset=utf-8' }));
    const link = document.createElement('a'); link.href = url; link.download = 'Trans-书签.md'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  });

  async function request(url, options = {}) {
    const response = await fetch(url, { ...options, signal: controller?.signal,
      headers: { 'X-CSRF-Token': CSRF_TOKEN, ...options.headers } });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '搜索失败，请重试');
    return data;
  }
  function addResults(items) {
    items.forEach(item => {
      const key = `${item.chapter}:${item.sentence}`;
      if (seen.has(key)) return;
      seen.add(key);
      const button = document.createElement('button');
      button.type = 'button'; button.className = 'book-search-result';
      const title = document.createElement('strong');
      title.textContent = item.title;
      const excerpt = document.createElement('span');
      markText(excerpt, item.snippet, query);
      button.append(title, excerpt);
      const targetBook = bookId, targetQuery = query;
      button.addEventListener('click', async () => {
        if (readerState.currentBookId !== targetBook) return;
        dialog.close();
        stopListening(false, false);
        try {
          if (!await loadChapter(item.chapter, item.sentence)) return;
          if (readerState.currentBookId !== targetBook) return;
          const active = document.querySelector(`.reader-sentence[data-index="${item.sentence}"]`);
          const paragraph = active?.closest('.reader-paragraph');
          paragraph?.querySelectorAll('.reader-sentence').forEach(span => markMatches(span, targetQuery));
          scrollActiveSentence('instant');
        } catch (error) { setStatus(error.message); }
      });
      results.append(button);
    });
  }
  async function searchPage(cursor = 0, start = false) {
    const own = generation;
    controller = new AbortController();
    $('bookSearchProgress').hidden = false;
    $('bookSearchMore').hidden = true;
    status.textContent = cursor ? '正在加载更多结果…' : '正在搜索…';
    try {
      if (start) await request(`/api/books/${bookId}/search-index`, { method: 'POST' });
      if (own !== generation) return;
      const params = new URLSearchParams({ q: query, cursor, revision });
      const data = await request(`/api/books/${bookId}/search?${params}`);
      if (own !== generation || !dialog.open) return;
      if (data.status !== 'ready') {
        if (data.status === 'error') throw new Error(data.error);
        status.textContent = data.total ? `首次搜索，正在准备 ${data.completed} / ${data.total} 章…` : '首次搜索，正在准备正文…';
        timer = setTimeout(() => searchPage(0, true), 1500);
        return;
      }
      revision = data.revision;
      addResults(data.results);
      nextCursor = data.next_cursor;
      status.textContent = seen.size ? `已找到 ${seen.size} 个片段${nextCursor !== null ? '，可继续加载' : ''}` : '没有找到匹配内容';
      $('bookSearchMore').hidden = nextCursor === null;
      $('bookSearchProgress').hidden = true;
    } catch (error) {
      if (own !== generation || error.name === 'AbortError') return;
      status.textContent = error.message;
      $('bookSearchProgress').hidden = true;
    }
  }
  $('bookSearchForm').addEventListener('submit', event => {
    event.preventDefault();
    if (mode === 'toc') { filterToc(); return; }
    if (mode === 'highlights') { readerHighlights.list(); return; }
    if (mode === 'bookmarks') { renderBookmarks(); return; }
    cancelSearch();
    query = input.value.trim();
    if (query.length < 2 || query.length > 80) { status.textContent = '请输入 2–80 个字符'; return; }
    results.replaceChildren(); seen = new Set(); nextCursor = null; revision = '';
    searchPage(0, true);
  });
  $('bookSearchMore').addEventListener('click', () => { if (nextCursor !== null) searchPage(nextCursor); });

  // The standalone editor notifies this browser's existing reader tabs.
  function latestEdit() { try { return localStorage.getItem('readerTextEdit') || ''; } catch { return ''; } }
  let lastEdit = latestEdit();
  async function refreshEditedBook() {
    const value = latestEdit();
    if (!value || value === lastEdit) return;
    lastEdit = value;
    try {
      const update = JSON.parse(value);
      if (!update.bookId) return;
      cancelSearch();
      if (bookId === update.bookId) {
        if (dialog.open) dialog.close();
        results.replaceChildren(); bookId = ''; nextCursor = null;
      }
      if (readerState.offlineDownloadController?.bookId === update.bookId) readerState.offlineDownloadController.controller.abort();
      if (readerState.currentBookId === update.bookId) {
        stopListening(false);
        clearTimeout(readerState.saveTimer);
        readerState.saveTimer = null;
      }
      if (readerState.currentBookId === update.bookId) {
        const data = await api(`/api/books/${update.bookId}?inspect=1`);
        if (readerState.currentBookId === update.bookId) await openBook(update.bookId, data.book.progress?.chapter || 0, 0, false);
      } else {
        try {
          await deleteLocalOfflineBook(update.bookId);
          if (update.contentRevision) localStorage.setItem(`readerContentRevision:${update.bookId}`, update.contentRevision);
        } catch { /* Retry when the book is next opened. */ }
      }
      await loadBooks();
    } catch (error) { setStatus(error.message); }
  }
  window.addEventListener('storage', event => { if (event.key === 'readerTextEdit') refreshEditedBook(); });
  window.addEventListener('pageshow', refreshEditedBook);
})();

// Keep unsaved drafts attached to their book, even if navigation beats a save.
const readerNotes = (() => {
  const field = $('bookNoteText'), toggle = $('bookNoteBtn');
  let destroyEditor = null;
  const resolveButton = $('resolveBookNote'), drafts = new Map();
  let current = null;
  const dirty = note => note.loaded && (note.uncertain || note.text !== note.saved);

  // A server acknowledgement can arrive after a later edit or another tab's
  // draft. Remove only the exact local snapshot this editor last owned.
  const prefix = 'readerDraft:' + document.body?.dataset?.draftScope + ':';
  let signedOut = false;
  function remember(note) {
    if (!note.loaded || note.deleted || signedOut) return;
    try {
      const key = prefix + note.id;
      if (localStorage.getItem(key) !== (note.snapshot ?? null)) return;
      if (dirty(note) || note.conflict || note.busy) {
        const snapshot = JSON.stringify({ text: note.text, revision: note.revision });
        localStorage.setItem(key, snapshot);
        note.snapshot = snapshot;
      } else {
        localStorage.removeItem(key);
        note.snapshot = null;
      }
    } catch { /* Storage is optional. Server save and unload warnings still work. */ }
  }
  function recover(note) {
    try {
      note.snapshot = localStorage.getItem(prefix + note.id);
      const draft = JSON.parse(note.snapshot);
      if (!draft || typeof draft.text !== 'string' || draft.text.length > 20000 || typeof draft.revision !== 'string') return;
      if (draft.text === note.saved) return remember(note);
      if (draft.revision !== note.revision) {
        note.conflict = { text: note.saved, revision: note.revision };
        note.error = '发现本机草稿，服务器版本已变化，请核对后选择';
      } else {
        note.recovered = true;
        note.timer = setTimeout(() => save(note), 1000);
      }
      note.text = draft.text;
      note.revision = draft.revision;
      drafts.set(note.id, note);
    } catch { /* Unavailable or unreadable local storage. */ }
  }
  function signOut() {
    signedOut = true;
    try {
      for (const key of Object.keys(localStorage)) if (key.startsWith(prefix)) localStorage.removeItem(key);
    } catch { /* Unavailable local storage. */ }
  }

  async function requestNote(note, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      return await api('/api/books/' + note.id + '/note', { ...options, signal: controller.signal });
    } catch (error) {
      if (controller.signal.aborted) throw new Error('请求超时，请重试');
      throw error;
    } finally {
      clearTimeout(timeout);
    }
  }

  function markDraft() {
    const draft = drafts.get(readerState.currentBookId);
    const warning = draft?.error ? '随手记未保存，点击重试' : '';
    toggle.classList.toggle('save-error', !!warning);
    toggle.title = warning || '随手记';
    toggle.setAttribute('aria-label', toggle.title);
  }

  function render(note) {
    markDraft();
    if (current !== note) return;
    field.disabled = !note.loaded;
    if (field.value !== note.text) field.value = note.text;
    $('noteConflict').hidden = !note.conflict;
    $('remoteNote').value = note.conflict?.text || '';
    const error = $('bookNoteError');
    error.hidden = !note.error;
    error.querySelector('span').textContent = note.error || '';
    resolveButton.textContent = note.conflict ? '保留本地版' : '重试';
    const status = note.busy ? (note.loaded ? '保存中…' : '读取中…')
      : !note.loaded ? '读取失败' : dirty(note) || note.conflict ? '未保存' : '已保存';
    if ($('bookNoteStatus').textContent !== status) $('bookNoteStatus').textContent = status;
  }

  async function load(note) {
    note.busy = true;
    note.error = '';
    render(note);
    try {
      const result = await requestNote(note);
      Object.assign(note, { loaded: true, saved: result.text, text: result.text, revision: result.revision });
    } catch (error) {
      note.error = error.message || '读取失败，请重试';
    } finally {
      note.busy = false;
      if (note.loaded && current === note && !note.deleted && !signedOut) recover(note);
      render(note);
      mountEditor(note);
    }
  }

  async function save(note) {
    clearTimeout(note.timer);
    note.timer = null;
    if (signedOut || note.deleted || note.busy || note.conflict || note.composing || !dirty(note)) return;
    if (note.recovered) {
      // A different tab may have edited or saved this draft during the debounce.
      note.recovered = false;
      let changed = false;
      try { changed = localStorage.getItem(prefix + note.id) !== note.snapshot; } catch { /* Storage unavailable. */ }
      if (changed) {
        drafts.delete(note.id);
        if (current === note) {
          unmountEditor();
          note.loaded = false;
          note.error = '草稿已在其他页面更新，请重新读取';
          render(note);
        }
        return;
      }
    }
    const text = note.text;
    note.busy = true;
    note.error = '';
    render(note);
    try {
      const result = await requestNote(note, {
        method: 'PUT', body: JSON.stringify({ text, revision: note.revision }), keepalive: text.length < 10000,
      });
      note.uncertain = false;
      note.saved = text;
      note.revision = result.revision;
    } catch (error) {
      note.conflict = error.data?.note;
      // After a lost response even an edit back to the original text may need saving.
      // A rejected retry (e.g. a busy book) says nothing about an earlier timeout.
      note.uncertain = !note.conflict && (note.uncertain || !error.status || error.status >= 500);
      if (note.conflict?.text === text) {
        note.saved = text;
        note.revision = note.conflict.revision;
        note.conflict = null;
      } else {
        note.error = note.conflict ? '其他设备已修改，请核对两个版本' : error.message || '保存失败，请重试';
      }
    } finally {
      note.busy = false;
    }
    if (note.deleted) return;
    remember(note);
    if (!dirty(note) && !note.conflict) drafts.delete(note.id);
    else if (!note.error && !note.timer && !note.composing) save(note);
    if (note.error) clearTimeout(note.timer);
    render(note);
  }

  // Keep the textarea usable if the optional editor cannot load. Never replace
  // an active input, or carry undo history across books or conflict resolutions.
  async function mountEditor(note) {
    if (!field.dataset.editor || !note.loaded || current !== note || destroyEditor) return;
    try {
      const cm = await import(field.dataset.editor);
      if (current !== note || destroyEditor || document.activeElement === field || note.composing) return;
      destroyEditor = createNoteEditor(cm, field);
    } catch (error) {
      console.warn('随手记已使用纯文本编辑', error);
    }
  }

  function unmountEditor() {
    destroyEditor?.();
    destroyEditor = null;
  }

  function close() {
    if (!current) return;
    const note = current;
    unmountEditor();
    field.blur();
    note.composing = false;
    current = null;
    readerPages.preservePosition(() => { $('bookNotePanel').hidden = true; });
    toggle.setAttribute('aria-expanded', 'false');
    field.value = $('remoteNote').value = '';
    if (!note.error) save(note);
  }

  toggle.addEventListener('click', () => {
    if (current) return close();
    const id = readerState.currentBookId;
    if (!id || id !== readerState.displayedBookId) return;
    current = drafts.get(id) || { id, text: '', saved: '' };
    readerPages.preservePosition(() => { $('bookNotePanel').hidden = false; });
    toggle.setAttribute('aria-expanded', 'true');
    if (current.loaded) {
      render(current);
      mountEditor(current);
    } else load(current);
  });
  $('closeBookNote').addEventListener('click', close);
  new MutationObserver(() => {
    if ($('readingView').hidden || (current && current.id !== readerState.currentBookId)) close();
    markDraft();
  }).observe($('readingView'), { attributes: true, attributeFilter: ['hidden'] });

  function edit() {
    const note = current;
    if (!note?.loaded) return;
    // A fresh edit can retry a failed save. Never resolve a conflict implicitly.
    if (field.value !== note.text) {
      note.recovered = false;
      if (!note.conflict) note.error = '';
    }
    note.text = field.value;
    remember(note);
    clearTimeout(note.timer);
    note.timer = null;
    if (dirty(note) || note.busy || note.conflict) drafts.set(note.id, note);
    else drafts.delete(note.id);
    if (!note.composing && !note.error && (dirty(note) || note.busy)) note.timer = setTimeout(() => save(note), 1000);
    render(note);
  }
  field.addEventListener('input', edit);
  field.addEventListener('blur', () => { if (current) mountEditor(current); });
  field.addEventListener('compositionstart', () => {
    if (current) {
      current.composing = true;
      clearTimeout(current.timer);
    }
  });
  field.addEventListener('compositionend', () => { if (current) { current.composing = false; edit(); } });
  resolveButton.addEventListener('click', async () => {
    const note = current;
    if (!note || note.busy) return;
    if (!note.loaded) return load(note);
    if (note.conflict) {
      if (!await requestActionConfirmation({ title: '保存本地版', message: '用当前编辑框中的内容替换其他设备保存的随手记？',
        confirmLabel: '确认替换', danger: true }) || note !== current) return;
      note.revision = note.conflict.revision;
      note.saved = note.conflict.text;
      note.error = '';
      note.conflict = null;
      remember(note);
      if (!dirty(note)) drafts.delete(note.id);
      render(note);
    }
    save(note);
  });
  $('useRemoteNote').addEventListener('click', async () => {
    const note = current;
    if (!note?.conflict || !await requestActionConfirmation({ title: '采用其他设备的版本',
      message: '这将丢弃本地未保存的更改。', confirmLabel: '采用', danger: true }) || note !== current) return;
    unmountEditor();
    note.text = note.saved = note.conflict.text;
    note.revision = note.conflict.revision;
    note.conflict = null;
    note.error = '';
    drafts.delete(note.id);
    remember(note);
    render(note);
    mountEditor(note);
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && current && !current.error) save(current);
  });
  window.addEventListener('beforeunload', event => {
    if (drafts.size) { event.preventDefault(); event.returnValue = true; }
  });

  function discard(bookId) {
    try { localStorage.removeItem(prefix + bookId); } catch { /* Optional. */ }
    const note = drafts.get(bookId);
    if (note) {
      note.deleted = true;
      clearTimeout(note.timer);
      drafts.delete(bookId);
    }
    if (current?.id === bookId) close();
  }
  return { close, discard, signOut };
})();

// The desktop divider and the bottom sheet remember separate local sizes.
(() => {
  const handle = $('noteResize'), panel = $('bookNotePanel');
  const narrow = matchMedia('(max-width: 960px)');
  const axis = () => narrow.matches ? 'height' : 'width';
  const size = () => narrow.matches ? panel.offsetHeight : panel.offsetWidth;
  const coordinate = event => narrow.matches ? event.clientY : event.clientX;
  let drag = null;
  for (const key of ['width', 'height']) {
    const saved = Number(localStorage.getItem('readerNote-' + key));
    if (saved > 0) panel.style.setProperty('--note-' + key, saved + 'px');
  }
  new ResizeObserver(() => {
    if (panel.hidden) return;
    const vertical = !narrow.matches;
    handle.setAttribute('aria-orientation', vertical ? 'vertical' : 'horizontal');
    handle.setAttribute('aria-valuemin', Math.round(parseFloat(getComputedStyle(panel)[vertical ? 'minWidth' : 'minHeight'])) || 0);
    handle.setAttribute('aria-valuemax', vertical ? innerWidth : innerHeight);
    handle.setAttribute('aria-valuenow', size());
    handle.setAttribute('aria-valuetext', size() + ' 像素');
  }).observe(panel);

  function resize(value) {
    readerPages.preservePosition(() => panel.style.setProperty('--note-' + axis(), value + 'px'));
  }
  function remember() {
    localStorage.setItem('readerNote-' + axis(), String(size()));
  }
  handle.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    drag = { id: event.pointerId, start: coordinate(event), size: size(), axis: axis() };
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener('pointermove', event => {
    if (drag?.id !== event.pointerId || drag.axis !== axis()) return;
    resize(Math.max(0, drag.size + drag.start - coordinate(event)));
  });
  handle.addEventListener('lostpointercapture', event => {
    if (drag?.id !== event.pointerId) return;
    if (drag.axis === axis()) remember();
    drag = null;
  });
  handle.addEventListener('keydown', event => {
    const keys = narrow.matches ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    resize(size() + (event.key === keys[0] ? 24 : -24));
    remember();
  });
  handle.addEventListener('dblclick', () => {
    localStorage.removeItem('readerNote-' + axis());
    readerPages.preservePosition(() => panel.style.removeProperty('--note-' + axis()));
  });
})();
