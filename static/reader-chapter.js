/* Book navigation, chapter rendering, selection and progress synchronization. */
function prepareReadingOffsets() {
  const offsets = [0];
  for (const chapter of readerState.chapters) offsets.push(offsets[offsets.length - 1] + Math.max(0, Number(chapter.char_count) || 0));
  readerState.readingOffsets = offsets;
}

function currentReadingPercent() {
  const offsets = readerState.readingOffsets;
  const total = offsets[offsets.length - 1];
  if (!total || offsets.length !== readerState.chapters.length + 1) return 0;
  const chapter = readerState.currentChapter;
  const sentences = readerState.sentenceOffsets;
  const length = sentences[sentences.length - 1];
  const fraction = readerState.chapterComplete ? 1 : length ? (sentences[readerState.progressSentence] || 0) / length : 0;
  const percent = ((offsets[chapter] || 0) + ((offsets[chapter + 1] || 0) - (offsets[chapter] || 0)) * fraction) / total * 100;
  return Math.min(readerState.chapterComplete && chapter === readerState.chapters.length - 1 ? 100 : 99.9, Math.round(percent * 10) / 10);
}

async function openBook(bookId, chapter = 0, sentence = 0, addHistory = true, latestProgress = false) {
  const navigationRequest = ++readerState.navigationRequest;
  const openedFromShelf = !$("shelfView").hidden;
  flushPendingProgress();
  stopListening(false);
  window.clearTimeout(readerState.saveTimer);
  readerState.saveTimer = null;
  if (readerState.currentBookId) readerPanel.leave();
  readerState.displayedBookId = "";
  if (readerState.currentBookId !== bookId) readerNotes.close();
  readerState.currentBookId = bookId;
  setStatus("正在打开书籍…");
  // Returning to a book must not fetch a new writer version before this page's
  // previous save settles. Saves for other books do not delay navigation.
  const pending = [...readerState.progressRequests.entries()]
    .filter(([key]) => key.startsWith(`${bookId}:`)).map(([, promise]) => promise);
  await Promise.allSettled(pending);
  if (navigationRequest !== readerState.navigationRequest) return;
  const data = await api(`/api/books/${bookId}`).catch((error) => {
    if (navigationRequest === readerState.navigationRequest) throw error;
    return null;
  });
  if (readerState.currentBookId !== bookId || navigationRequest !== readerState.navigationRequest) return;
  const previous = readerState.books.find((book) => book.id === bookId);
  if (latestProgress || (previous && (previous.content_revision !== data.book.content_revision
      || previous.progress_version !== data.book.progress_version)
      && chapter === (previous.progress?.chapter || 0) && sentence === (previous.progress?.sentence || 0))) {
    chapter = data.book.progress?.chapter || 0;
    sentence = data.book.progress?.sentence || 0;
  }
  if (data.book.content_revision) {
    const key = `readerContentRevision:${bookId}`;
    const audioRevision = data.book.audio_revision ?? data.book.content_revision;
    try {
      if ((window.localStorage.getItem(key) ?? "") !== audioRevision) {
        if (readerState.offlineDownloadController?.bookId === bookId) readerState.offlineDownloadController.controller.abort();
        await deleteLocalOfflineBook(bookId);
        window.localStorage.setItem(key, audioRevision);
      }
    } catch {
      // Keep the old revision so temporary storage failures are retried.
    }
  }
  if (readerState.currentBookId !== bookId || navigationRequest !== readerState.navigationRequest) return;
  readerState.currentBook = data.book;
  readerState.progressSession = {
    bookId, version: data.book.progress_version || 0, sequence: 0, acknowledged: 0, blocked: false,
    writer: window.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-reader`,
  };
  renderProgressNotice();
  readerState.chapters = data.chapters || [];
  prepareReadingOffsets();
  renderBooks();
  renderChapterSelect();
  showReadingView(addHistory && openedFromShelf);
  await loadChapter(chapter, sentence);
}

function syncReaderNavigation(isReading) {
  $("statisticsBtn").hidden = isReading;
  $("shelfBtn").hidden = !isReading;
}

function showReadingView(addHistory = false) {
  $("shelfView").hidden = true;
  $("readingView").hidden = false;
  syncReaderNavigation(true);
  if (addHistory) {
    window.history.pushState({ readerView: "book", bookId: readerState.currentBookId }, "", window.location.href);
  }
}

function updateCurrentBookProgressLocally() {
  updateProgressFromScroll(false);
  const bookId = readerState.currentBookId;
  if (!bookId || readerState.displayedBookId !== bookId) return null;
  const now = Date.now() / 1000;
  const snapshot = {
    bookId,
    chapter: readerState.currentChapter,
    sentence: readerState.progressSentence,
    percent: currentReadingPercent(),
    contentRevision: readerState.currentBook?.content_revision || "",
    progressSession: readerState.progressSession,
  };
  readerState.books = readerState.books.map((book) => (
    book.id === bookId
      ? {
          ...book,
          progress: { chapter: snapshot.chapter, sentence: snapshot.sentence, percent: snapshot.percent },
          updated_at: now,
          last_opened_at: now,
        }
      : book
  ));
  return snapshot;
}

function showShelfView() {
  readerState.navigationRequest += 1;
  const progressSnapshot = updateCurrentBookProgressLocally();
  stopListening(false);
  window.clearTimeout(readerState.saveTimer);
  readerState.saveTimer = null;
  if (progressSnapshot) saveProgress(progressSnapshot);
  $("readingView").hidden = true;
  $("shelfView").hidden = false;
  readerPanel.leave();
  readerState.currentBookId = "";
  readerState.currentBook = null;
  readerHighlights.dismiss();
  renderBooks();
  syncReaderNavigation(false);
  setStatus("本地书架");
}

function returnToShelf() {
  if (window.history.state?.readerView === "book") {
    window.history.back();
    return;
  }
  showShelfView();
}

// TXT chapter names can change while saved positions stay valid. Keep the
// original caption for excerpts from a different edition.
function readerReferenceTitle(item, revision = item.content_revision) {
  const book = readerState.currentBook;
  if (book?.format !== "txt" || revision !== (book.content_revision || "")) return item.title;
  return readerState.chapters[item.chapter]?.title || item.title;
}

function renderChapterSelect() {
  const list = $("chapterSelectList");
  list.innerHTML = "";
  readerState.chapters.forEach((chapter) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "chapter-select-option";
    button.dataset.chapterIndex = chapter.index;
    button.setAttribute("role", "option");
    button.textContent = `${"　".repeat(Math.max(0, Number(chapter.level || 1) - 1))}${chapter.title}`;
    list.appendChild(button);
  });
  syncChapterSelection();
}

function syncChapterSelection() {
  const currentIndex = Number(readerState.currentChapter);
  const current = readerState.chapters.find((chapter) => Number(chapter.index) === currentIndex);
  $("prevChapterBtn").disabled = currentIndex <= 0;
  $("nextChapterBtn").disabled = currentIndex >= readerState.chapters.length - 1;
  $("chapterSelectLabel").textContent = current?.title || "选择章节";
  $("chapterSelectList").querySelectorAll(".chapter-select-option").forEach((button) => {
    const selected = Number(button.dataset.chapterIndex) === currentIndex;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
  });
}

function openChapterSelect() {
  syncChapterSelection();
  openReaderDialog($("chapterSelectDialog"));
  window.requestAnimationFrame(() => {
    $("chapterSelectList").querySelector(".chapter-select-option.active")
      ?.scrollIntoView({ block: "center" });
  });
}

function selectChapter(chapterIndex) {
  $("chapterSelectDialog").close();
  const normalizedChapterIndex = Number(chapterIndex);
  if (normalizedChapterIndex === Number(readerState.currentChapter)) {
    readerState.navigationRequest += 1;
    return;
  }
  const shouldResume = readerState.reading && !readerState.paused;
  stopListening(false, false);
  loadChapter(normalizedChapterIndex, 0)
    .then((loaded) => {
      if (loaded && shouldResume) return startListeningFrom(0);
      return null;
    })
    .catch((error) => setListenStatus(error.message));
}

async function loadChapter(chapterIndex, sentenceIndex = 0, expectedRevision = null) {
  if (!readerState.currentBookId) return false;
  const navigationRequest = ++readerState.navigationRequest;
  const bookId = readerState.currentBookId;
  // A source jump may have been confirmed before the reader started new audio.
  const playback = readerState.ttsToken;
  const isCurrent = () => readerState.currentBookId === bookId && navigationRequest === readerState.navigationRequest
    && (expectedRevision === null || playback === readerState.ttsToken);
  const normalizedChapterIndex = Number(chapterIndex);
  const data = await api(`/api/books/${bookId}/chapters/${normalizedChapterIndex}`).catch((error) => {
    if (isCurrent()) throw error;
    return null;
  });
  if (!isCurrent()) return false;
  if (expectedRevision !== null && data.book.content_revision !== expectedRevision) {
    throw new Error("正文已更新，位置需要重新确认");
  }
  if (readerState.sleepChapter != null && readerState.sleepChapter !== data.chapter.index) clearSleepTimer();
  readerState.currentBook = data.book;
  readerState.currentChapter = data.chapter.index;
  readerState.currentSentence = sentenceIndex;
  syncChapterSelection();
  renderChapter(data.chapter);
  highlightSentence(sentenceIndex, false);
  readerState.progressSentence = readerState.currentSentence;
  if (readerPages.enabled()) {
    readerPages.open(readerState.currentSentence);
  } else if (data.chapter.epub && !readerState.currentSentence && data.chapter.paragraphs[0]?.type === "image") {
    $("bookContent").scrollTop = 0;
  } else {
    scrollActiveSentence("instant");
  }
  if (data.book.progress?.percent === 100 && data.book.progress.chapter === readerState.currentChapter
      && data.book.progress.sentence === readerState.currentSentence) readerState.chapterComplete = true;
  saveProgressSoon();
  setStatus(readerState.progressSession?.blocked
    ? readerState.progressSession.message || "其他页面已更新进度，请重新打开本书后继续同步" : readerState.currentBook.title);
  if (readerState.reading) updateMediaSessionMetadata();
  return true;
}

function renderEpubSentence(span, sentence, notes) {
  for (const run of sentence.runs) {
    if (run.image) {
      const image = document.createElement("img");
      image.className = "epub-inline-image";
      image.alt = "插图";
      image.loading = "lazy";
      image.src = run.image;
      span.appendChild(image);
      continue;
    }
    const note = notes[run.note];
    const piece = document.createElement(note ? "button" : "span");
    piece.textContent = run.text;
    for (const style of run.styles) {
      if (/^color-[0-9a-f]{6}$/.test(style)) {
        if (!note) {
          piece.style.setProperty("--epub-color", "#" + style.slice(6));
          piece.classList.add("epub-color");
        }
      } else {
        piece.classList.add(`epub-${style}`);
      }
    }
    if (note) {
      piece.type = "button";
      piece.classList.add("epub-reference");
      piece.setAttribute("aria-label", `查看注释 ${run.text}`);
      piece.setAttribute("aria-haspopup", "dialog");
      piece.addEventListener("click", (event) => {
        event.stopPropagation();
        $("epubNoteText").textContent = note;
        openReaderDialog($("epubNoteDialog"));
        $("epubNoteText").scrollTop = 0;
      });
    }
    span.appendChild(piece);
  }
}

function renderChapter(chapter) {
  if ($("epubNoteDialog")?.open) $("epubNoteDialog").close();
  readerState.currentChapterData = chapter;
  readerState.displayedBookId = readerState.currentBookId;
  readerState.lastSentenceTapIndex = -1;
  const content = $("bookFlow");
  $("bookContent").classList.remove("empty");
  content.innerHTML = "";
  readerState.sentences = [];
  readerState.chapterComplete = false;
  readerState.progressSentence = 0;
  readerState.progressFollowsAudio = false;
  if (Number.isFinite(chapter.char_count) && readerState.chapters[chapter.index] && readerState.chapters[chapter.index].char_count !== chapter.char_count) {
    readerState.chapters[chapter.index].char_count = chapter.char_count;
    prepareReadingOffsets();
  }
  let hasRenderableContent = false;
  const title = document.createElement("h2");
  title.className = "chapter-title";
  title.textContent = chapter.title;
  const firstText = chapter.paragraphs.find((row) => row.sentences);
  if (!chapter.epub || !firstText?.layout?.includes("heading")) content.appendChild(title);
  chapter.paragraphs.forEach((paragraph) => {
    if (paragraph.type === "image") {
      const figure = document.createElement("figure");
      figure.className = "reader-figure";
      const image = document.createElement("img");
      image.src = paragraph.src;
      image.alt = paragraph.alt || "插图";
      image.loading = "lazy";
      figure.appendChild(image);
      content.appendChild(figure);
      hasRenderableContent = true;
      return;
    }
    const continued = chapter.epub && paragraph.continued && content.lastElementChild?.matches(".reader-paragraph");
    const p = continued ? content.lastElementChild : document.createElement("p");
    if (!continued) {
      p.className = "reader-paragraph";
      if (chapter.epub) {
        paragraph.layout?.forEach((style) => p.classList.add(`epub-${style}`));
        if (paragraph.layout?.includes("heading")) {
          p.setAttribute("role", "heading");
          p.setAttribute("aria-level", "2");
        }
      }
    }
    paragraph.sentences.forEach((sentence) => {
      const span = document.createElement("span");
      span.className = "reader-sentence";
      span.dataset.index = sentence.index;
      if (chapter.epub && sentence.runs) renderEpubSentence(span, sentence, chapter.notes);
      else span.textContent = sentence.text;
      span.addEventListener("click", (event) => {
        event.currentTarget.blur?.();
        handleSentenceTap(event, sentence.index);
      });
      p.appendChild(span);
      if (!chapter.epub || /[a-zA-Z0-9.!?]$/.test(sentence.text)) p.appendChild(document.createTextNode(" "));
      readerState.sentences.push(sentence);
      hasRenderableContent = true;
    });
    if (!continued) content.appendChild(p);
  });
  if (!hasRenderableContent) {
    $("bookContent").classList.add("empty");
    content.textContent = "本章没有可阅读文本";
  }
  readerState.sentenceElements = [...content.querySelectorAll(".reader-sentence")];
  readerHighlights.chapter();
  readerPictures.prepare(content);
  readerState.sentenceOffsets = [0];
  for (const sentence of readerState.sentences) {
    readerState.sentenceOffsets.push(readerState.sentenceOffsets[readerState.sentenceOffsets.length - 1] + sentence.text.length);
  }
}

function handleSentenceTap(event, index) {
  const normalizedIndex = Number(index);
  const now = Date.now();
  const sameSentence = readerState.lastSentenceTapIndex === normalizedIndex;
  const isDoubleTap = sameSentence && now - readerState.lastSentenceTapAt <= 460;
  // Desktop browsers select a word on the second click. Keep the original
  // double-click shortcut, but never start playback from an ordinary drag.
  const selection = readerPages.textSelection();
  if (selection) {
    if (!isDoubleTap || event.detail !== 2) return;
    selection.removeAllRanges();
  }
  readerState.lastSentenceTapIndex = normalizedIndex;
  readerState.lastSentenceTapAt = now;
  if (!isDoubleTap && readerHighlights.offerRemoval(event)) return;
  if (isDoubleTap) {
    event.preventDefault();
    focusSentence(normalizedIndex, true);
    return;
  }
  if (readerState.reading) {
    window.clearTimeout(readerState.deferredAutoScrollTimer);
    readerState.lastUserScrollAt = now;
    return;
  }
  focusSentence(normalizedIndex, false);
}

function focusSentence(index, read = false) {
  if (!readerState.reading) readerState.progressFollowsAudio = false;
  highlightSentence(index, !read);
  if (readerPages.enabled() && !readerState.reading) readerState.progressSentence = readerState.currentSentence;
  saveProgressSoon();
  if (read) startListeningFrom(index).catch((error) => setListenStatus(error.message));
}

function activeSentenceElement() {
  return document.querySelector(`.reader-sentence[data-index="${readerState.currentSentence}"]`);
}

function scrollActiveSentence(behavior = "smooth") {
  const active = activeSentenceElement();
  if (readerPages.enabled()) return readerPages.follow(active, behavior);
  if (active) active.scrollIntoView({ block: "center", behavior });
}

function scheduleAutoCenterSentence() {
  window.clearTimeout(readerState.deferredAutoScrollTimer);
  const elapsed = Date.now() - Number(readerState.lastUserScrollAt || 0);
  const delay = Math.max(0, 5000 - elapsed);
  readerState.deferredAutoScrollTimer = window.setTimeout(() => {
    if (readerState.reading && Date.now() - Number(readerState.lastUserScrollAt || 0) >= 5000) {
      scrollActiveSentence("smooth");
    }
  }, delay + 30);
}

function highlightSentence(index, scroll = false) {
  readerState.currentSentence = Math.max(0, Math.min(Number(index) || 0, Math.max(readerState.sentences.length - 1, 0)));
  if (readerState.reading) {
    readerState.progressSentence = readerState.currentSentence;
    readerState.progressFollowsAudio = true;
    readerState.chapterComplete = false;
  }
  document.querySelectorAll(".reader-sentence.active").forEach((item) => item.classList.remove("active"));
  const active = activeSentenceElement();
  if (active) {
    active.classList.add("active");
    if (scroll) {
      if (readerState.reading && Date.now() - Number(readerState.lastUserScrollAt || 0) < 5000) {
        scheduleAutoCenterSentence();
      } else {
        scrollActiveSentence("smooth");
      }
    }
  }
}

function updateProgressFromScroll(save = true) {
  if (readerState.reading || readerState.progressFollowsAudio || !readerState.currentBookId
      || readerState.displayedBookId !== readerState.currentBookId || $("readingView").hidden
      || document.querySelector("dialog[open]") || !readerState.sentenceElements.length) return;
  if (readerPages.enabled()) {
    readerState.chapterComplete = readerPages.atEnd();
    return;
  }
  const content = $("bookContent");
  const bounds = content.getBoundingClientRect();
  const contained = getComputedStyle(content).overflowY !== "visible";
  const top = contained ? Math.max(0, bounds.top, $("listenToolbar").getBoundingClientRect().bottom) : Math.max(0, document.querySelector(".reader-topbar").getBoundingClientRect().bottom,
    $("readingView").querySelector(".reader-toolbar").getBoundingClientRect().bottom,
    $("listenToolbar").getBoundingClientRect().bottom);
  const bottom = Math.min(bounds.bottom, window.innerHeight);
  if (bottom <= top) return;
  const atEnd = contained ? content.scrollHeight - content.scrollTop - content.clientHeight <= 3 : bounds.bottom <= bottom + 3;
  const elements = readerState.sentenceElements;
  let low = -1, high = elements.length - 1;
  // A sentence must fit completely below the toolbars and above the viewport bottom.
  while (low < high) {
    const middle = (low + high + 1) >> 1;
    if (elements[middle].getBoundingClientRect().bottom <= bottom) low = middle;
    else high = middle - 1;
  }
  if (low < 0) return;
  const visible = elements[low].getBoundingClientRect();
  if (visible.top < top || visible.bottom <= visible.top) return;
  const index = low;
  const complete = atEnd && index === elements.length - 1;
  if (readerState.progressSentence === index && readerState.chapterComplete === complete) return;
  readerState.progressSentence = index;
  readerState.chapterComplete = complete;
  if (save) saveProgressSoon();
}

function saveProgressSoon() {
  // One lightweight viewport check every five seconds while a book is open.
  // Unchanged positions never issue another server write; TTS retains its own position.
  if (readerState.saveTimer !== null || !readerState.currentBookId || $("readingView").hidden) return;
  readerState.saveTimer = window.setTimeout(() => {
    readerState.saveTimer = null;
    if (!readerState.currentBookId || $("readingView").hidden) return;
    if (document.visibilityState !== "visible" && !readerState.reading) return;
    updateProgressFromScroll(false);
    saveProgress();
    saveProgressSoon();
  }, 5000);
}

function flushPendingProgress(keepalive = false) {
  window.clearTimeout(readerState.saveTimer);
  readerState.saveTimer = null;
  const snapshot = updateCurrentBookProgressLocally();
  if (snapshot) return saveProgress(snapshot, keepalive);
}

function renderProgressNotice() {
  const session = readerState.progressSession;
  const blocked = session?.blocked && session.bookId === readerState.currentBookId;
  const text = blocked ? session.message || "其他页面已更新进度" : "";
  $("readerProgressNotice").hidden = !blocked;
  window.TransUI.feedback($("readerProgressMessage"), text || "", "error");
}

async function resumeLatestProgress() {
  const session = readerState.progressSession;
  if (!session?.blocked || session.bookId !== readerState.currentBookId || $("resumeLatestProgressBtn").disabled) return;
  const finish = window.TransUI.busyButton($("resumeLatestProgressBtn"));
  try {
    await openBook(session.bookId, 0, 0, false, true);
  } catch (error) {
    if (readerState.currentBookId === session.bookId) {
      readerState.progressSession.blocked = true;
      readerState.progressSession.message = error.message;
      renderProgressNotice();
    }
  } finally { finish(); }
}

async function saveProgress(snapshot = null, keepalive = false) {
  const bookId = snapshot?.bookId || readerState.currentBookId;
  const chapter = snapshot?.chapter ?? readerState.currentChapter;
  const sentence = snapshot?.sentence ?? readerState.progressSentence;
  if (!bookId || (!snapshot && readerState.displayedBookId !== bookId)) return;
  const progressSession = snapshot?.progressSession || readerState.progressSession;
  if (!progressSession || progressSession.bookId !== bookId || progressSession.blocked) return;
  const position = {
    chapter,
    sentence,
    percent: snapshot?.percent ?? currentReadingPercent(),
    content_revision: snapshot?.contentRevision ?? readerState.currentBook?.content_revision ?? "",
  };
  const progressKey = `${bookId}:${progressSession.writer}:${JSON.stringify(position)}`;
  if (readerState.lastProgressKey === progressKey || (!keepalive && readerState.progressRequests.has(progressKey))) return;
  const sequence = ++progressSession.sequence;
  const payload = JSON.stringify({ ...position, progress_version: progressSession.version,
    progress_writer: progressSession.writer, progress_sequence: sequence });
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 10000);
  const saving = api(`/api/books/${bookId}/progress`, {
    method: "PUT", keepalive, body: payload, signal: controller.signal,
  });
  readerState.progressRequests.set(progressKey, saving);
  try {
    const data = await saving;
    if (sequence < progressSession.acknowledged) return;
    progressSession.acknowledged = sequence;
    progressSession.version = Math.max(progressSession.version, data.book?.progress_version || 0);
    if (progressSession !== readerState.progressSession) return;
    readerState.lastProgressKey = progressKey;
    if (data.book) {
      readerState.books = readerState.books.map((book) => (book.id === data.book.id ? data.book : book));
      if (readerState.currentBookId === data.book.id && readerState.currentBook) {
        readerState.currentBook = { ...readerState.currentBook, ...data.book };
      }
      if (!$("shelfView").hidden) renderBooks();
    }
  } catch (error) {
    if (["progress_conflict", "content_changed"].includes(error.code)) {
      progressSession.blocked = true;
      progressSession.message = error.code === "content_changed" ? "书籍内容已更新，请跳转到最新进度" : "其他页面已更新进度，请跳转到最新进度";
    }
    if (progressSession === readerState.progressSession) {
      renderProgressNotice();
      setStatus(error.message);
    }
  } finally {
    window.clearTimeout(timeout);
    if (readerState.progressRequests.get(progressKey) === saving) readerState.progressRequests.delete(progressKey);
  }
}

async function moveChapter(delta, lastPage = false) {
  const next = readerState.currentChapter + delta;
  if (next < 0 || next >= readerState.chapters.length) {
    return;
  }
  const shouldResume = readerState.reading && !readerState.paused;
  stopListening(false, false);
  if (!await loadChapter(next, 0)) return;
  if (lastPage && readerPages.enabled()) readerPages.last();
  if (shouldResume) await startListeningFrom(readerState.currentSentence);
}

function bindChapterControls() {
  $("chapterSelectBtn").addEventListener("click", openChapterSelect);
  $("closeChapterSelectBtn").addEventListener("click", () => $("chapterSelectDialog").close());
  $("chapterSelectList").addEventListener("click", (event) => {
    const button = event.target.closest(".chapter-select-option");
    if (button) selectChapter(button.dataset.chapterIndex);
  });
  $("prevChapterBtn").addEventListener("click", () => moveChapter(-1));
  $("nextChapterBtn").addEventListener("click", () => moveChapter(1));

  $("shelfBtn").addEventListener("click", returnToShelf);

  $("resumeLatestProgressBtn").addEventListener("click", resumeLatestProgress);
}
