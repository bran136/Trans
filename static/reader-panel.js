// The desktop divider and bottom sheet remember separate sizes for each panel.
function setupPanelDivider(handle, key, property, media) {
  const panel = $(handle.getAttribute('aria-controls'));
  const narrow = matchMedia(media);
  const dock = () => panel.classList.toggle('bottom-panel', narrow.matches);
  dock();
  narrow.addEventListener('change', dock);
  const axis = () => narrow.matches ? 'height' : 'width';
  const size = () => narrow.matches ? panel.offsetHeight : panel.offsetWidth;
  const coordinate = event => narrow.matches ? event.clientY : event.clientX;
  let drag = null;
  for (const dimension of ['width', 'height']) {
    const saved = Number(localStorage.getItem(key + dimension));
    if (saved > 0) panel.style.setProperty(property + dimension, saved + 'px');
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
    readerPages.preservePosition(() => panel.style.setProperty(property + axis(), value + 'px'));
  }
  function remember() {
    localStorage.setItem(key + axis(), String(size()));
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
    localStorage.removeItem(key + axis());
    readerPages.preservePosition(() => panel.style.removeProperty(property + axis()));
  });
}

// Some mobile keyboards cover a fixed reading frame without resizing it.
// Lift just the chat, leaving the page and the draft's reading position intact.
function setupChatKeyboard(panel) {
  const viewport = window.visualViewport, input = $('chatQuestion');
  if (!viewport) return;
  let frame = 0;
  const editing = () => panel.contains(document.activeElement) && document.activeElement.matches('textarea, input');
  function update() {
    frame = 0;
    let covered = 0;
    if (!panel.hidden && editing() && Math.abs(viewport.scale - 1) < .01) {
      const bottom = viewport.offsetTop + viewport.height;
      if (document.activeElement === input) {
        covered = $('readingView').getBoundingClientRect().bottom - bottom;
      } else {
        // Title fields can sit anywhere in the list. Lift just enough to
        // reveal the row, measuring from its position before the last lift.
        const shift = parseFloat(panel.style.bottom) || 0;
        covered = document.activeElement.getBoundingClientRect().bottom + shift + 8 - bottom;
      }
    }
    panel.classList.toggle('above-keyboard', covered > 0);
    panel.style.bottom = covered > 0 ? Math.ceil(covered) + 'px' : '';
  }
  function schedule() {
    if (!frame && (editing() || panel.classList.contains('above-keyboard'))) {
      frame = requestAnimationFrame(update);
    }
  }
  viewport.addEventListener('resize', schedule);
  viewport.addEventListener('scroll', schedule);
  panel.addEventListener('focusin', schedule);
  panel.addEventListener('focusout', schedule);
}

// Only the slot and its controls are shared. Each panel owns its data, draft
// protection and async requests, including when the other panel is visible.
const readerPanel = (() => {
  const chat = $('bookChatPanel'), toggle = $('bookChatBtn');
  setupPanelDivider($('noteResize'), 'readerNote-', '--note-', '(max-width: 960px)');
  // Short landscape screens have room beside the book, but not below it.
  setupPanelDivider($('chatResize'), 'readerChat-', '--chat-', '(max-width: 567px), (max-width: 960px) and (min-height: 521px)');
  setupChatKeyboard(chat);

  function show(panel) {
    if (!panel.hidden) return;
    readerPages.preservePosition(() => {
      if (panel === chat) readerNotes.close();
      else close();
      panel.hidden = false;
    });
  }
  function open(passage) {
    if (!readerState.currentBookId || readerState.currentBookId !== readerState.displayedBookId) return;
    show(chat);
    toggle.setAttribute('aria-expanded', 'true');
    readerChat.open(passage);
  }
  function close() {
    if (chat.hidden) return;
    readerChat.close();
    readerPages.preservePosition(() => { chat.hidden = true; });
    toggle.setAttribute('aria-expanded', 'false');
  }
  function leave() {
    chat.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
    readerChat.leave();
  }
  function position() {
    const followingAudio = readerState.reading || readerState.progressFollowsAudio;
    const sentence = followingAudio && readerState.sentenceElements.length
      ? readerState.currentSentence : readerPages.questionSentence();
    return { chapter: readerState.currentChapter, sentence };
  }

  // Navigation is always an explicit user action. Neither opening chat nor
  // reading a reply should change playback or write a different reading point.
  async function jump(source, revision) {
    const session = readerState.progressSession;
    if (revision !== readerState.currentBook?.content_revision) throw Error('正文已更新，无法定位旧版引用');
    if (readerState.reading || readerState.paused) {
      const confirmed = await requestActionConfirmation({ title: '定位引用',
        message: '跳转至引用的原文会停止当前听书。是否继续？', confirmLabel: '停止并跳转' });
      if (!confirmed || chat.hidden || readerState.progressSession !== session) return false;
      stopListening(false, false);
    }
    const loaded = await loadChapter(source.chapter, source.sentence, revision);
    if (!loaded || session !== readerState.progressSession) return false;
    // Opening a chapter at zero normally shows its leading illustration.
    // A citation to sentence zero must land on the first text instead.
    if (source.sentence === 0) scrollActiveSentence('instant');
    return true;
  }
  toggle.addEventListener('click', () => chat.hidden ? open() : close());
  $('closeBookChat').addEventListener('click', () => {
    close();
    toggle.focus({ preventScroll: true });
  });
  // Both manual navigation and continuous playback refresh this label. No
  // need to observe hundreds of paragraphs or hook into playback callbacks.
  new MutationObserver(() => {
    if (!chat.hidden) readerChat.updatePosition();
  }).observe($('chapterSelectLabel'), { childList: true });

  return { show, open, leave, position, jump };
})();
