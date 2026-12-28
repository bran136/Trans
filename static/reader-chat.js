// A transport EOF is not a save acknowledgement. Keep the draft until the
// server sends the committed conversation, including a stopped partial answer.
async function readChatStream(response, receive) {
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw Object.assign(Error(data.error || '请求失败，请重新加载'), {
      status: response.status, reload: response.status >= 500,
    });
  }
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let tail = '';
  while (true) {
    const { value, done } = await reader.read();
    const lines = (tail + decoder.decode(value, { stream: !done })).split('\n');
    tail = done ? '' : lines.pop();
    for (const line of lines) {
      if (!line.trim()) continue;
      const event = JSON.parse(line);
      if (event.type === 'error') throw Object.assign(Error(event.error || '回答失败，请重试'), { status: event.status });
      if (event.type === 'done' || event.type === 'stopped') return event;
      receive(event);
    }
    if (done) throw Object.assign(Error('连接中断，请重新加载并确认回答是否已保存'), { reload: true });
  }
}

// Reuse the note editor's plain-text tokenizer. No HTML or remote images from
// model output are inserted. Links are restricted by noteInlineTokens.
function chatMarkdown(answer) {
  const fragment = document.createDocumentFragment();
  const tags = { code: 'code', strong: 'strong', em: 'em', del: 'del', highlight: 'mark', link: 'a' };
  let pre = null;
  for (const line of answer.split(/\r?\n/)) {
    if (/^\x60{3}/.test(line)) {
      pre = pre ? null : document.createElement('pre');
      if (pre) fragment.append(pre);
      continue;
    }
    if (pre) { pre.append(line + '\n'); continue; }
    if (!line.trim()) continue;
    const block = noteBlock(line);
    if (block?.type === 'rule') { fragment.append(document.createElement('hr')); continue; }
    const tag = { h1: 'h1', h2: 'h2', h3: 'h3', quote: 'blockquote' }[block?.type] || 'div';
    const row = document.createElement(tag);
    if (block?.type === 'list') row.append((block.label || (block.checked ? '☑' : '☐')) + ' ');
    let offset = block?.length || 0;
    for (const token of noteInlineTokens(line, offset)) {
      const span = document.createElement(tags[token.kind]);
      span.textContent = line.slice(token.start, token.end);
      if (token.kind === 'link') {
        span.href = token.href;
        span.target = '_blank';
        span.rel = 'noopener noreferrer';
      }
      row.append(line.slice(offset, token.from), span);
      offset = token.to;
    }
    row.append(line.slice(offset));
    fragment.append(row);
  }
  return fragment;
}

// Web citations can also arrive from an imported backup. Never load previews
// or icons, and display the destination independently of the supplied title.
function chatWebSources(web) {
  const links = new Map();
  for (const { url, title } of web.citations) {
    if (!/^https?:\/\//i.test(url)) continue;
    let page;
    try { page = new URL(url); } catch { continue; }
    if (page.username || page.password || links.has(page.href)) continue;
    const link = document.createElement('a');
    link.href = page.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const label = title?.trim();
    if (label && label !== url) {
      const name = document.createElement('bdi');
      name.textContent = label;
      link.append(name);
    }
    const host = document.createElement('small');
    host.textContent = page.host;
    link.append(host);
    links.set(page.href, link);
  }
  if (!links.size) {
    const status = document.createElement('small');
    status.className = 'chat-web-status';
    status.textContent = web.status === 'failed' ? '联网搜索失败' : '已联网搜索，未引用网页';
    return status;
  }
  const details = document.createElement('details');
  details.className = 'chat-web-sources';
  const summary = document.createElement('summary');
  summary.textContent = '网页出处 · ' + links.size;
  details.append(summary, ...links.values());
  return details;
}

const readerChat = (() => {
  const panel = $('bookChatPanel'), log = $('chatLog'), history = $('chatHistory');
  const input = $('chatQuestion'), position = $('chatPosition'), send = $('chatSend');
  const prefix = 'readerChat:' + document.body.dataset.draftScope + ':';
  const active = s => s && s === current && s.bookId === readerState.currentBookId
    && s.bookId === readerState.displayedBookId && s.session === readerState.progressSession;
  const feedback = (text = '', type = 'info') => window.TransUI.feedback($('chatStatus'), text, type);
  let current = null;

  // Drafts belong to this tab, book and thread. When sessionStorage is blocked,
  // switching threads or leaving the reading view still keeps them in memory.
  const fallback = new Map();
  function saved(key, value) {
    if (value === undefined) {
      if (fallback.has(key)) return fallback.get(key);
      try { return sessionStorage.getItem(key); } catch { return null; }
    }
    try {
      if (value === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, value);
      fallback.delete(key);
    } catch {
      if (value === null) fallback.delete(key);
      else fallback.set(key, value);
    }
  }
  function clearSaved(start) {
    for (const key of fallback.keys()) if (key.startsWith(start)) fallback.delete(key);
    try {
      for (const key of Object.keys(sessionStorage)) if (key.startsWith(start)) sessionStorage.removeItem(key);
    } catch { /* Storage is optional. */ }
  }
  function saveDraft(s, checkSaved = s.checkSaved) {
    if (!s.chat) return;
    const draft = input.value || s.passage ? { text: input.value, anchor: s.anchor,
      passage: s.passage, revision: s.revision, checkSaved } : null;
    saved(s.key + s.chat.id, draft && JSON.stringify(draft));
  }
  function readDraft(s) {
    try {
      const draft = JSON.parse(saved(s.key + s.chat.id) || 'null');
      if (draft?.revision === s.revision && typeof draft.text === 'string') return draft;
    } catch { /* Ignore incomplete local data. */ }
    return {};
  }

  function element(tag, name, text) {
    const el = document.createElement(tag);
    if (name) el.className = name;
    if (text) el.textContent = text;
    return el;
  }
  function button(text, action) {
    const el = element('button', '', text);
    el.type = 'button';
    el.addEventListener('click', action);
    return el;
  }
  function atBottom(s) {
    // Hidden logs report zero dimensions regardless of where the reader was.
    if (panel.hidden || log.hidden) return s.follow;
    return log.scrollHeight - log.clientHeight - log.scrollTop < 40;
  }
  function end(s) {
    if (panel.hidden || log.hidden) s.follow = true;
    else { log.scrollTop = log.scrollHeight; s.follow = false; }
  }
  function sizeInput() {
    input.style.height = 'auto';
    input.style.height = input.scrollHeight + 'px';
  }
  function restoreView(s) {
    if (panel.hidden || log.hidden) return;
    sizeInput();
    if (s.follow) end(s);
  }
  // Capture a local preview alongside the numeric index. Only chapter and
  // sentence go into a direct question, even when playback moves on.
  function questionAnchor(passage) {
    if (passage) return { chapter: passage.chapter, sentence: passage.sentence };
    const { chapter, sentence } = readerPanel.position();
    const text = readerState.sentences[sentence]?.text || '';
    const chars = Array.from(text.trim());
    return { chapter, sentence, preview: chars.slice(0, 32).join('') + (chars.length > 32 ? '…' : '') };
  }
  function updatePosition() {
    const s = current;
    if (!active(s) || panel.hidden || !s.chat) return;
    const chapter = s.anchor?.chapter ?? readerState.currentChapter;
    const label = readerState.chapters[chapter]?.title || '第 ' + (chapter + 1) + ' 章';
    const detail = !s.anchor ? '' : s.passage ? '选中原文'
      : s.anchor.sentence < 0 ? '无可见正文' : s.anchor.preview || '';
    const caption = detail ? label + ' · ' + detail : label;
    if (position.textContent !== caption) position.textContent = caption;
    position.title = caption;
  }
  function controls(s) {
    const streaming = !!s.stream;
    const blocked = !s.chat || s.reload;
    $('chatRefresh').hidden = !s.reload;
    $('chatRefresh').disabled = !!s.busy;
    $('chatPicker').disabled = $('chatNew').disabled = !!s.busy || !s.chat;
    history.inert = !!s.busy;
    $('chatTitle').textContent = !history.hidden ? '本书对话' : s.chat?.title || '新对话';
    $('chatProvider').textContent = s.provider ? 'DeepSeek' : s.chat ? 'DeepSeek 不可用' : '';
    input.disabled = !!s.busy || !s.chat || !s.provider;
    $('chatRemoveQuote').disabled = !!s.busy || !s.chat;
    $('chatPassage').hidden = !s.passage || streaming;
    $('chatQuote').textContent = $('chatQuote').title = s.passage?.quote || '';
    send.classList.toggle('is-streaming', streaming);
    send.title = streaming ? '停止回答' : '发送问题';
    send.setAttribute('aria-label', send.title);
    send.disabled = streaming ? !!s.stream.stopping : blocked || input.disabled || !input.value.trim();
    updatePosition();
  }
  function showHistory(show) {
    $('chatPicker').setAttribute('aria-expanded', String(show));
    history.hidden = !show;
    log.hidden = $('chatDock').hidden = show;
    if (!show && current) restoreView(current);
  }

  function appendTime(parent, seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return;
    const date = new Date(seconds * 1000);
    const time = element('time', '', BOOK_DATE_FORMATTER.format(date));
    time.dateTime = date.toISOString();
    parent.append(time);
  }
  function appendQuestion(article, turn) {
    const question = element('div', 'chat-question');
    if (turn.quote) question.append(element('blockquote', '', turn.quote));
    question.append(turn.question);
    article.append(question);
    appendTime(article, turn.asked_at ?? turn.created_at);
  }
  function renderTurn(s, turn) {
    const article = element('article');
    const answer = element('div', 'chat-answer');
    answer.append(chatMarkdown(turn.answer));
    appendQuestion(article, turn);
    article.append(answer);
    if (turn.sources?.length) {
      const sources = element('details');
      sources.append(element('summary', '', '本书出处 · ' + turn.sources.length));
      for (const [i, source] of turn.sources.entries()) {
        const stale = turn.content_revision !== s.revision;
        const title = readerReferenceTitle(source, turn.content_revision);
        const jump = button(stale ? source.title + ' · 正文已更新' : '定位到 ' + title, async () => {
          if (!active(s) || s.busy || stale) return;
          jump.disabled = true;
          try { await readerPanel.jump(source, turn.content_revision); }
          catch (error) { if (active(s)) feedback(error.message, 'error'); }
          finally { jump.disabled = false; }
        });
        jump.disabled = stale;
        sources.append(element('blockquote', '', '[' + (i + 1) + '] ' + source.text), jump);
      }
      article.append(sources);
    }
    if (turn.web) article.append(chatWebSources(turn.web));
    const actions = element('div', 'chat-actions');
    const provider = turn.provider === 'mimo' ? 'MiMo' : 'DeepSeek';
    if (turn.stopped) actions.append(element('span', 'chat-stopped-provider', provider + ' ·'), '已停止');
    else actions.append(provider);
    appendTime(actions, turn.created_at);
    const copy = button('复制', async () => {
      try { await navigator.clipboard.writeText(turn.answer); copy.textContent = '已复制'; }
      catch { copy.textContent = '请手动复制'; }
      setTimeout(() => { copy.textContent = '复制'; }, 2000);
    });
    actions.append(copy);
    article.append(actions);
    return article;
  }

  function renderLog(s) {
    const turns = s.chat.turns;
    log.replaceChildren();
    if (!turns.length) {
      log.append(element('div', 'chat-empty', s.provider
        ? '可以直接提问，也可以选中原文后提问。\nDeepSeek 会收到问题、选文和近期对话，可按需查阅本书或联网搜索。'
        : '未配置 DeepSeek 密钥，AI 对话不可用。\n仍可查看和管理已有对话。'));
      return;
    }
    // Bound the initial DOM for long conversations. Prepending older turns
    // keeps the same text under the reader's eyes.
    let first = turns.length;
    const more = button('查看更早消息', () => {
      const oldHeight = log.scrollHeight;
      prepend();
      log.scrollTop += log.scrollHeight - oldHeight;
    });
    function prepend() {
      const from = Math.max(0, first - 12);
      const batch = turns.slice(from, first).map(turn => renderTurn(s, turn));
      more.remove();
      if (from) batch.unshift(more);
      log.prepend(...batch);
      first = from;
    }
    prepend();
    end(s);
  }

  function select(s, chat = { id: '', title: '', revision: '', turns: [] }, managing = false) {
    s.chat = chat;
    // An empty library isn't an explicit choice of “new chat”. When the
    // book is reopened after a restore, surface its history unless a new
    // question was already drafted or the reader deliberately chose ＋.
    saved(s.key + 'last', chat.id || (s.chats.length ? '' : null));
    const draft = readDraft(s);
    s.checkSaved = !!draft.checkSaved;
    input.value = draft.text || '';
    s.passage = draft.passage || null;
    s.anchor = s.passage ? questionAnchor(s.passage) : draft.anchor || null;
    showHistory(managing);
    renderLog(s);
  }

  function attach(s, passage) {
    showHistory(false);
    if (Array.from(passage.quote).length > 2000) {
      feedback('选文过长，请重新选择 2000 字以内的原文', 'error');
      return;
    }
    s.passage = passage;
    s.anchor = questionAnchor(passage);
    saveDraft(s);
    controls(s);
  }

  function connectionIssue(error) {
    return error.name === 'AbortError' ? '连接超时' : error instanceof TypeError
      ? '网络连接失败' : error instanceof SyntaxError ? '回答数据不完整' : '';
  }

  // Only one request may mutate this panel. The instance identity also
  // distinguishes leaving and reopening the same book during a request.
  async function run(s, label, action) {
    if (!active(s) || s.busy) return;
    s.busy = true;
    controls(s);
    feedback(label, 'pending');
    try {
      await action();
      if (active(s) && $('chatStatus').dataset.feedback === 'pending') feedback();
    } catch (error) {
      if (!active(s)) return;
      if (error.status === 401 || error.status === 403) {
        s.reload = true;
        feedback('登录状态已变化，请先复制未发送的问题，再刷新页面重新登录', 'error');
        return;
      }
      const issue = connectionIssue(error);
      s.reload = !s.chat || error.reload || error.status === 409 || error.status === 404 || !!issue;
      feedback(issue ? issue + (s.checkSaved ? '，请重新加载核对回答是否已保存' : '') : error.message, 'error');
    } finally {
      if (active(s)) {
        s.busy = false;
        if (s.chat && s.nextPassage) {
          attach(s, s.nextPassage);
          s.nextPassage = null;
        }
        controls(s);
      }
    }
  }

  async function request(s, suffix, options) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try { return await api(s.url + suffix, { ...options, signal: controller.signal }); }
    finally { clearTimeout(timeout); }
  }
  function refresh(s) {
    return run(s, '正在读取对话…', async () => {
      const data = await request(s, '');
      if (!active(s)) return;
      if (data.content_revision !== s.revision) {
        throw Object.assign(Error('正文已更新，请重新打开本书'), { reload: true });
      }
      const last = s.chat?.id ?? saved(s.key + 'last') ?? (saved(s.key) ? '' : data.chats[0]?.id);
      const item = data.chats.find(row => row.id === last);
      const updated = item && item.revision !== s.chat?.revision;
      const result = updated ? await request(s, '/' + item.id) : null;
      if (!active(s)) return;
      const provider = data.provider === 'deepseek' ? data.provider : '';
      const changed = s.provider !== provider;
      s.provider = provider;
      const previous = s.chats || [];
      s.chats = data.chats;
      s.reload = false;
      const orphan = last && !item && saved(s.key + last);
      if (orphan && !saved(s.key)) {
        saved(s.key, orphan);
        saved(s.key + last, null);
        feedback('原对话已删除，未发送的问题已移至新对话');
      }
      if (!s.chat || updated || (s.chat.id && !item)) select(s, result?.chat, !history.hidden);
      else if (changed && !s.chat.id) renderLog(s);
      if (s.checkSaved) {
        // A lost first acknowledgement leaves no known chat ID. Show possible
        // matches, including after a page reload, without assigning the draft.
        if (!s.chat.id && s.chats.some(row => !previous.some(old => old.id === row.id))) showHistory(true);
        s.checkSaved = false;
        saveDraft(s);
        feedback('问题草稿已保留，重发前请先核对最近的回答');
      } else if (!s.provider && s.chat.id) feedback('未配置 DeepSeek 密钥，仍可查看和管理历史对话');
      if (!history.hidden) renderHistory(s);
    });
  }

  function rememberChat(s, chat) {
    const { turns, ...item } = chat;
    s.chats = [{ ...item, count: turns.length }, ...s.chats.filter(other => item.id !== other.id)];
  }

  function editTitle(s, row, item) {
    if (!active(s) || s.busy) return;
    const field = element('input');
    field.type = 'text';
    field.maxLength = 80;
    field.value = item.title;
    field.setAttribute('aria-label', '对话标题');
    const cancel = () => renderHistory(s);
    const save = () => {
      const title = field.value.trim();
      if (!title) { feedback('标题不能为空', 'error'); return; }
      if (title === item.title) { cancel(); return; }
      run(s, '正在保存标题…', async () => {
        const { chat } = await request(s, '/' + item.id,
          { method: 'PATCH', body: JSON.stringify({ title, revision: item.revision }) });
        if (!active(s)) return;
        rememberChat(s, chat);
        if (s.chat.id === item.id) s.chat = chat;
        renderHistory(s);
        feedback('标题已保存', 'success');
      });
    };
    field.addEventListener('keydown', event => {
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === 'Enter') { event.preventDefault(); save(); }
      if (event.key === 'Escape') { event.stopPropagation(); cancel(); }
    });
    row.replaceChildren(field, button('取消', cancel), button('保存', save));
    field.focus({ preventScroll: true });
    field.select();
  }

  function remove(s, item) {
    return run(s, '', async () => {
      const confirmed = await requestActionConfirmation({ title: '删除对话', danger: true,
        message: '确定删除“' + item.title + '”及其全部消息？此操作无法撤销。', confirmLabel: '删除' });
      if (!confirmed || !active(s)) return;
      feedback('正在删除对话…', 'pending');
      await request(s, '/' + item.id, { method: 'DELETE', body: JSON.stringify({ revision: item.revision }) });
      if (!active(s)) return;
      s.chats = s.chats.filter(row => row.id !== item.id);
      saved(s.key + item.id, null);
      if (s.chat.id === item.id) {
        select(s);
        showHistory(s.chats.length > 0);
      }
      renderHistory(s);
      feedback('对话已删除', 'success');
    });
  }
  function renderHistory(s) {
    const rows = s.chats.map(item => {
      const row = $('chatRow').content.firstElementChild.cloneNode(true);
      const entry = row.querySelector('.chat-entry');
      entry.setAttribute('aria-current', String(item.id === s.chat.id));
      entry.querySelector('span').textContent = entry.title = item.title;
      entry.querySelector('small').textContent = item.count + ' 轮 · ' + formatCacheTime(item.updated_at);
      entry.addEventListener('click', () => run(s, '正在读取对话…', async () => {
        if (item.id === s.chat.id) { showHistory(false); return; }
        const { chat } = await request(s, '/' + item.id);
        if (active(s)) select(s, chat);
      }));
      row.querySelector('.chat-rename').addEventListener('click', () => editTitle(s, row, item));
      row.querySelector('.chat-delete').addEventListener('click', () => remove(s, item));
      return row;
    });
    const scroll = history.scrollTop;
    history.replaceChildren(...(rows.length ? rows : [element('div', 'chat-empty', '首次提问后，对话将保存在这里。')]));
    history.scrollTop = scroll;
  }

  async function stop(s) {
    const stream = s.stream;
    if (!stream || stream.stopping) return;
    stream.stopping = true;
    controls(s);
    feedback('正在停止…', 'pending');
    try {
      await request(s, '/stop', { method: 'POST', body: JSON.stringify({ request_id: stream.id }) });
    } catch {
      if (!active(s) || stream !== s.stream) return;
      stream.stopping = false;
      controls(s);
      feedback('未能停止，请重试', 'error');
    }
  }

  async function generate(s, payload) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
    const stream = { id, controller: new AbortController() };
    const pending = element('article');
    const answer = element('div', 'chat-answer');
    const text = document.createTextNode('');
    answer.append(text);
    appendQuestion(pending, { question: payload.question, quote: payload.passage?.quote, asked_at: Date.now() / 1000 });
    pending.append(answer);
    if (!s.chat.id) log.replaceChildren();
    log.append(pending);
    s.stream = stream;
    // Navigation can interrupt the request after the server commits the turn.
    saveDraft(s, true);
    const original = input.value;
    input.value = '';
    input.placeholder = '正在回答…';
    sizeInput();
    controls(s);
    feedback('正在准备回答…', 'pending');
    end(s);

    let timer, frame, buffered = '';
    const resetTimeout = () => {
      clearTimeout(timer);
      timer = setTimeout(() => stream.controller.abort(), 150000);
    };
    function flush() {
      frame = 0;
      if (!active(s) || s.stream !== stream) return;
      const follow = atBottom(s);
      text.appendData(buffered);
      buffered = '';
      if (follow) end(s);
    }
    try {
      resetTimeout();
      const response = await fetch(s.url + '/send', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF_TOKEN },
        signal: stream.controller.signal, body: JSON.stringify({ ...payload, request_id: id }),
      });
      const result = await readChatStream(response, event => {
        if (!active(s) || s.stream !== stream) return;
        resetTimeout();
        if (event.type === 'status' && !stream.stopping) feedback(event.text, 'pending');
        if (event.type !== 'delta') return;
        if (!stream.stopping) feedback();
        buffered += event.text;
        if (!frame) frame = requestAnimationFrame(flush);
      });
      if (!active(s)) return;
      if (result.type === 'stopped') {
        feedback('已停止，问题已保留');
        return;
      }
      const follow = atBottom(s);
      const { chat } = result;
      pending.replaceWith(renderTurn(s, chat.turns.at(-1)));
      saved(s.key + s.chat.id, null);
      saved(s.key + 'last', chat.id);
      s.chat = chat;
      rememberChat(s, chat);
      s.passage = s.anchor = null;
      if (follow) end(s);
    } catch (error) {
      if (error.reload || connectionIssue(error)) s.checkSaved = true;
      throw error;
    } finally {
      clearTimeout(timer);
      cancelAnimationFrame(frame);
      if (active(s)) {
        s.stream = null;
        input.placeholder = '问问这本书…';
        if (pending.isConnected) {
          pending.remove();
          input.value = original;
          if (!s.checkSaved) saveDraft(s);
          if (!s.chat.id) renderLog(s);
        }
        sizeInput();
      }
    }
  }

  function submit(s) {
    if (!active(s) || s.busy || s.reload || !s.provider || !input.value.trim()) return;
    s.anchor ||= questionAnchor();
    const { chapter, sentence } = s.anchor;
    const payload = { chat_id: s.chat.id, revision: s.chat.revision, content_revision: s.revision,
      question: input.value.trim(), provider: s.provider, chapter, sentence };
    if (s.passage) payload.passage = s.passage;
    run(s, '', async () => {
      const previous = s.chat.turns.at(-1)?.provider;
      if (previous && previous !== s.provider) {
        const confirmed = await requestActionConfirmation({ title: '对话服务已切换', confirmLabel: '继续发送',
          message: '继续提问会将问题、部分对话历史和相关原文发送给 DeepSeek。' });
        if (!confirmed || !active(s)) return;
      }
      await generate(s, payload);
    });
  }

  $('chatPicker').addEventListener('click', () => {
    const s = current;
    if (!active(s) || s.busy) return;
    showHistory(history.hidden);
    if (!history.hidden) { renderHistory(s); refresh(s); }
    else controls(s);
  });
  $('chatNew').addEventListener('click', () => {
    const s = current;
    if (!active(s) || s.busy) return;
    if (!s.reload) feedback();
    if (s.chat.id) select(s);
    else showHistory(false);
    controls(s);
  });
  $('chatRefresh').addEventListener('click', () => refresh(current));
  $('chatRemoveQuote').addEventListener('click', () => {
    const s = current;
    if (!active(s) || s.busy) return;
    s.passage = null;
    s.anchor = input.value ? questionAnchor() : null;
    saveDraft(s);
    controls(s);
  });
  input.addEventListener('input', () => {
    const s = current;
    if (!active(s) || s.busy) return;
    // Audio may advance while the question is being written. Freeze the
    // reading position at the start of the draft or the selected passage.
    if (!s.passage) s.anchor = input.value ? s.anchor || questionAnchor() : null;
    sizeInput();
    saveDraft(s);
    send.disabled = s.reload || !input.value.trim();
    updatePosition();
  });
  input.addEventListener('keydown', event => {
    if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 || event.shiftKey
        || window.matchMedia('(pointer: coarse)').matches) return;
    event.preventDefault();
    if (!event.repeat) submit(current);
  });
  send.addEventListener('click', () => {
    if (!active(current)) return;
    if (current.stream) stop(current);
    else submit(current);
  });
  window.TransUI.setupScrollFades(panel, '#chatLog, #chatHistory');

  function open(passage) {
    if (!active(current)) {
      leave();
      const bookId = readerState.currentBookId;
      current = { bookId, key: prefix + bookId + ':', session: readerState.progressSession,
        url: '/api/books/' + encodeURIComponent(bookId) + '/chats',
        revision: readerState.currentBook?.content_revision || '' };
    }
    const s = current;
    restoreView(s);
    if (passage && s.stream) {
      feedback('请先停止或等待回答结束，再引用新的选文');
      return;
    }
    if (passage) s.nextPassage = passage;
    if (s.busy) return;
    return refresh(s);
  }
  function close() {
    if (current?.stream) current.follow = atBottom(current);
    if (panel.contains(document.activeElement)) document.activeElement.blur();
  }
  function leave() {
    if (!current) return;
    const s = current;
    current = null;
    if (s.stream) {
      if (!s.stream.stopping) request(s, '/stop', { method: 'POST',
        body: JSON.stringify({ request_id: s.stream.id }) }).catch(() => {});
      s.stream.controller.abort();
    }
    log.replaceChildren();
    history.replaceChildren();
    showHistory(false);
    input.value = '';
    input.placeholder = '问问这本书…';
    $('chatTitle').textContent = '新对话';
    position.textContent = position.title = '';
    $('chatQuote').textContent = $('chatQuote').title = '';
    feedback();
  }
  function discard(bookId) {
    if (current?.bookId === bookId) leave();
    clearSaved(prefix + bookId + ':');
  }
  function signOut() {
    leave();
    clearSaved(prefix);
  }
  return { open, close, leave, signOut, discard, updatePosition };
})();
