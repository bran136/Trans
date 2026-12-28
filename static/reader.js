/* Shared reading session, UI helpers and startup. Feature scripts declare their
   APIs before this entry point connects the controls and starts the reader. */
const readerState = {
  books: [],
  reparseBusy: false,
  currentBookId: "",
  displayedBookId: "",
  navigationRequest: 0,
  currentBook: null,
  chapters: [],
  currentChapter: 0,
  currentChapterData: null,
  currentSentence: 0,
  progressSentence: 0,
  progressFollowsAudio: false,
  lastProgressKey: "",
  progressRequests: new Map(),
  progressSession: null,
  sentences: [],
  readingOffsets: [0],
  sentenceOffsets: [0],
  sentenceElements: [],
  chapterComplete: false,
  voices: [],
  reading: false,
  paused: false,
  ttsPreparing: false,
  playbackRate: 1,
  ttsConfig: null,
  ttsAudio: null,
  ttsStream: null,
  ttsToken: 0,
  ttsPlaybackSegments: [],
  ttsDiagnosticTimer: null,
  mediaMetadataSignature: "",
  saveTimer: null,
  importJobs: [],
  dismissedImportJobs: new Set(),
  localImportJobs: [],
  importPollTimer: null,
  importDisplayTimer: null,
  scrollLockTop: 0,
  lastUserScrollAt: 0,
  deferredAutoScrollTimer: null,
  lastSentenceTapIndex: -1,
  lastSentenceTapAt: 0,
  sleepTimerId: null,
  sleepCountdownId: null,
  sleepBoundaryTimerId: null,
  sleepFadeTimerId: null,
  sleepDeadline: 0,
  sleepChapter: null,
  sleepPausePending: false,
  sleepFadeStarted: false,
  sleepPauseTarget: null,
  wakeLock: null,
  wakeLockRequestPending: false,
  wakeLockWanted: false,
  offlineDownloadWakeLockWanted: false,
  mimoBalance: null,
  mimoBalanceError: "",
  mimoBalanceRefreshAt: 0,
  mimoBalanceRetryAt: 0,
  mimoBalanceTimer: null,
  mimoBalanceRetryTimer: null,
  mimoBalanceCountdownTimer: null,
  mimoBalanceRequestId: 0,
  tocEditBookId: "",
  tocEditBook: null,
  tocEditChapters: [],
  tocEditRequestId: 0,
  tocLineChapter: null,
  tocLineRows: [],
  tocMutationBusy: false,
  actionConfirmResolve: null,
  actionConfirmFocus: null,
  actionConfirmParentDialog: null,
  actionConfirmParentPanel: null,
  offlineBookId: "",
  offlineBook: null,
  offlineReturnTo: null,
  offlineStatus: null,
  offlineLocalStats: new Map(),
  offlineBusy: false,
  offlineActiveJobId: "",
  offlineDownloadController: null,
  offlineCancelRequested: false,
  offlineRetry: null,
  metadataEditBookId: "",
  deleteBookTarget: null,
  deleteBookBusy: false,
  deleteBookFocus: null,
  deleteBookParentPanel: null,
  audioStatistics: null,
  localAudioStatistics: null,
  statisticsController: null,
  statisticsManualRefresh: false,
  statisticsUpdatedAt: 0,
  statisticsRepairLocal: false,
  statisticsError: "",
  localStatisticsError: "",
  statisticsListeningBook: "",
  statisticsRequests: new Set(),
  statisticsEventSequence: 0,
  statisticsClient: Math.random().toString(36).slice(2) + Date.now().toString(36),
};

const $ = (id) => document.getElementById(id);
const CSRF_TOKEN = document.querySelector('meta[name="csrf-token"]')?.content || "";
const TTS_PACK_SCHEMA_VERSION = 2;
const TTS_MAX_PACK_BYTES = 32 * 1024 * 1024;

function isIOSLike() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

function setupReaderViewport() {
  const mobile = window.matchMedia("(max-width: 760px)");
  const landscapePhone = window.matchMedia("(pointer: coarse) and (max-height: 520px) and (max-width: 960px)");
  const navigation = $("readerActions");
  const topbar = navigation.parentElement;
  const toolbar = $("chapterToolbar");
  const reading = $("readingView");
  const content = $("bookContent");
  const footer = $("pageNav");
  const notice = $("readerProgressNotice");
  const chapters = [$("prevChapterBtn"), $("chapterSelectBtn"), $("nextChapterBtn")];
  const menu = $("pageMenu");
  const panels = $("readingPanels");

  function expandMenu(open) {
    document.body.classList.toggle("page-menu-open", open);
    menu.setAttribute("aria-expanded", String(open));
  }
  function syncPageControls() {
    const compact = (mobile.matches || landscapePhone.matches) && !reading.hidden;
    const paged = reading.classList.contains("paged");
    if (compact !== document.body.classList.contains("mobile-reading")) {
      document.body.classList.toggle("mobile-reading", compact);
      expandMenu(false);
      menu.hidden = !compact;
      if (compact) {
        footer.append(panels);
        toolbar.append(navigation);
        reading.prepend(notice);
      } else {
        topbar.append(navigation);
        toolbar.append(panels, notice);
      }
    }
    // Move the original controls so chapter selection and search keep their state.
    const chapterFooter = compact && !paged;
    if (chapterFooter !== footer.contains(chapters[0])) {
      if (chapterFooter) menu.after(...chapters);
      else toolbar.prepend(...chapters);
    }
    footer.hidden = !compact && !paged;
    footer.setAttribute("aria-label", chapterFooter ? "章节导航" : "章节翻页");
  }
  menu.addEventListener("click", () => expandMenu(menu.getAttribute("aria-expanded") !== "true"));
  reading.addEventListener("click", event => {
    if (menu.getAttribute("aria-expanded") !== "true" || !content.contains(event.target)) return;
    // Only a body tap dismisses the menu here. Keep it open behind reader dialogs.
    event.stopPropagation();
    event.preventDefault();
    expandMenu(false);
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !document.body.classList.contains("page-menu-open")
        || document.querySelector("dialog[open]") || readerState.actionConfirmResolve) return;
    expandMenu(false);
    menu.focus({ preventScroll: true });
  });

  new MutationObserver(syncPageControls).observe(reading, { attributes: true, attributeFilter: ["hidden", "class"] });
  mobile.addEventListener("change", syncPageControls);
  landscapePhone.addEventListener("change", syncPageControls);
  syncPageControls();
}

function lockReaderScroll() {
  if (document.body.classList.contains("dialog-scroll-locked")) return;
  readerState.scrollLockTop = window.scrollY || document.documentElement.scrollTop || 0;
  document.body.style.setProperty("--dialog-scroll-top", `-${readerState.scrollLockTop}px`);
  document.body.classList.add("dialog-scroll-locked");
}

function unlockReaderScroll() {
  if (document.querySelector(".reader-dialog[open]")) return;
  if (!document.body.classList.contains("dialog-scroll-locked")) return;
  document.body.classList.remove("dialog-scroll-locked");
  document.body.style.removeProperty("--dialog-scroll-top");
  window.scrollTo(0, readerState.scrollLockTop || 0);
}

function openReaderDialog(dialog) {
  if (!dialog) return;
  lockReaderScroll();
  if (dialog.open) return;
  dialog.showModal();
  const panel = dialog.querySelector(".dialog-panel");
  if (panel) {
    panel.tabIndex = -1;
    try {
      panel.focus({ preventScroll: true });
    } catch {
      panel.focus();
    }
  }
}
function markUserScrollIntent(event) {
  if (event?.target?.closest?.(".reader-panel")) return;
  readerState.lastUserScrollAt = Date.now();
  if (!readerState.reading && !document.querySelector("dialog[open]")) {
    readerState.progressFollowsAudio = false;
  }
}

function shouldKeepReaderAwake() {
  return (readerState.reading && !readerState.paused)
    || readerState.offlineDownloadWakeLockWanted;
}

async function requestReaderWakeLock() {
  if (!("wakeLock" in navigator) || readerState.wakeLock || readerState.wakeLockRequestPending
    || !readerState.wakeLockWanted || document.visibilityState !== "visible") return;
  readerState.wakeLockRequestPending = true;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (!readerState.wakeLockWanted || document.visibilityState !== "visible") {
      lock.release().catch(() => {});
      return;
    }
    readerState.wakeLock = lock;
    lock.addEventListener("release", () => {
      if (readerState.wakeLock === lock) readerState.wakeLock = null;
      if (readerState.wakeLockWanted && document.visibilityState === "visible") {
        window.setTimeout(() => requestReaderWakeLock(), 250);
      }
    });
  } catch {
    readerState.wakeLock = null;
  } finally {
    readerState.wakeLockRequestPending = false;
  }
}

function releaseReaderWakeLock() {
  const lock = readerState.wakeLock;
  readerState.wakeLock = null;
  if (lock) lock.release().catch(() => {});
}

function syncReaderWakeLock() {
  const shouldKeepAwake = shouldKeepReaderAwake();
  readerState.wakeLockWanted = shouldKeepAwake;
  if (shouldKeepAwake) {
    requestReaderWakeLock();
  } else {
    releaseReaderWakeLock();
  }
}

function setOfflineDownloadWakeLockWanted(wanted) {
  readerState.offlineDownloadWakeLockWanted = Boolean(wanted);
  syncReaderWakeLock();
}

function promiseWithTimeout(promise, timeoutMs, message) {
  return new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(() => reject(new Error(message)), timeoutMs);
    Promise.resolve(promise).then(
      (value) => {
        window.clearTimeout(timeoutId);
        resolve(value);
      },
      (error) => {
        window.clearTimeout(timeoutId);
        reject(error);
      },
    );
  });
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: {
      ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(options.method && !["GET", "HEAD"].includes(options.method.toUpperCase()) ? { "X-CSRF-Token": CSRF_TOKEN } : {}),
      ...(options.headers || {}),
    },
    ...options,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const error = new Error(data.error || `请求失败：${response.status}`);
    error.code = data.code || "";
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return response.json();
}

function setStatus(text) {
  $("readerStatus").textContent = text || "本地书架";
}

function closeActionConfirmation(confirmed) {
  const resolve = readerState.actionConfirmResolve;
  if (!resolve) return;
  const overlay = $("actionConfirmDialog");
  const previousFocus = readerState.actionConfirmFocus;
  const parentPanel = readerState.actionConfirmParentPanel;
  readerState.actionConfirmResolve = null;
  readerState.actionConfirmFocus = null;
  readerState.actionConfirmParentDialog = null;
  readerState.actionConfirmParentPanel = null;
  if (parentPanel) parentPanel.inert = false;
  overlay.hidden = true;
  document.body.appendChild(overlay);
  resolve(!!confirmed);
  if (previousFocus?.isConnected) {
    window.setTimeout(() => previousFocus.focus({ preventScroll: true }), 0);
  }
}

function requestActionConfirmation({
  title,
  message,
  confirmLabel,
  danger = false,
}) {
  if (readerState.actionConfirmResolve) return Promise.resolve(false);
  $("actionConfirmTitle").textContent = title;
  $("actionConfirmMessage").textContent = message;
  const confirmButton = $("confirmActionConfirmBtn");
  confirmButton.textContent = confirmLabel;
  confirmButton.classList.toggle("danger", danger);
  return new Promise((resolve) => {
    const overlay = $("actionConfirmDialog");
    const openDialogs = [...document.querySelectorAll(".reader-dialog[open]")];
    const parentDialog = document.activeElement?.closest?.(".reader-dialog[open]")
      || openDialogs[openDialogs.length - 1];
    const parentPanel = parentDialog?.querySelector(":scope > .dialog-panel") || null;
    readerState.actionConfirmResolve = resolve;
    readerState.actionConfirmFocus = document.activeElement;
    readerState.actionConfirmParentDialog = parentDialog || null;
    readerState.actionConfirmParentPanel = parentPanel;
    if (parentPanel) parentPanel.inert = true;
    (parentDialog || document.body).appendChild(overlay);
    overlay.hidden = false;
    window.setTimeout(() => confirmButton.focus({ preventScroll: true }), 0);
  });
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function escapeAttribute(text) {
  return escapeHtml(text).replace(/'/g, "&#39;");
}

function selectOption(label, value, selected = false) {
  const item = document.createElement("option");
  item.value = value;
  item.textContent = label;
  item.selected = selected;
  return item;
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 1024 * 1024 * 1024) return `${(value / 1024 / 1024 / 1024).toFixed(value >= 10 * 1024 * 1024 * 1024 ? 0 : 1)} GB`;
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(value >= 10 * 1024 * 1024 ? 0 : 1)} MB`;
  if (value >= 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${value} B`;
}

function formatCacheTime(timestamp) {
  const value = Number(timestamp) || 0;
  if (!value) return "暂无";
  const diff = Math.max(0, Date.now() / 1000 - value);
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${Math.floor(diff / 86400)} 天前`;
}

// Bind each feature once, before restoring settings or loading the shelf.
bindShelfControls();
bindChapterControls();
bindPlaybackControls();
readerVoices.bindControls();
readerStatistics.bindControls();
readerToc.bindControls();
readerFonts.bindControls();
readerOffline.bindControls();
$("cancelActionConfirmBtn")?.addEventListener("click", () => closeActionConfirmation(false));
$("confirmActionConfirmBtn")?.addEventListener("click", () => closeActionConfirmation(true));

window.addEventListener("resize", () => {
  readerVoices.resizeQuickVoiceSelect();
  readerVoices.resizeTtsStylePrompt();
  readerOffline.updateOfflineProgressDensity();
});
window.addEventListener("wheel", markUserScrollIntent, { passive: true });
window.addEventListener("touchmove", markUserScrollIntent, { passive: true });
window.addEventListener("pointerdown", (event) => {
  if (event.target === document.documentElement || event.target === document.body || $("bookContent").contains(event.target)) {
    markUserScrollIntent();
  }
}, { passive: true });
window.addEventListener("keydown", (event) => {
  if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) {
    markUserScrollIntent(event);
  }
});
document.addEventListener("visibilitychange", () => {
  if (readerState.currentBookId) recordPlaybackEvent(document.visibilityState === "visible" ? "visible" : "hidden");
  else if (document.visibilityState === "visible") flushPlaybackEvents();
  if (document.visibilityState === "visible") {
    saveProgressSoon();
    readerFonts.refreshSelectedReaderFont();
    syncReaderWakeLock();
    readerVoices.refreshMimoBalanceWhenVisible();
  } else {
    flushPendingProgress(true);
    releaseReaderWakeLock();
  }
});
window.addEventListener("pageshow", () => {
  readerFonts.refreshSelectedReaderFont();
  saveProgressSoon();
});
window.addEventListener("popstate", (event) => {
  const state = event.state || {};
  if (state.readerView === "book" && state.bookId) {
    const book = readerState.books.find((item) => item.id === state.bookId);
    if (book) {
      openBook(state.bookId, book.progress?.chapter || 0, book.progress?.sentence || 0, false)
        .catch((error) => {
          setStatus(error.message);
          showShelfView();
        });
      return;
    }
  }
  showShelfView();
});
window.addEventListener("pagehide", () => {
  // Also stop preparation: the stream may not exist yet when the page is left.
  stopListening(false);
  if (readerState.currentBookId) recordPlaybackEvent("pagehide");
  flushPendingProgress(true);
  readerState.wakeLockWanted = false;
  readerState.offlineDownloadWakeLockWanted = false;
  releaseReaderWakeLock();
  window.clearTimeout(readerState.mimoBalanceRetryTimer);
  readerVoices.stopCacheStatsRetry();
});
window.TransUI.setupScrollFades($("shelfView"), ".book-list");
document.querySelectorAll(".reader-dialog").forEach((dialog) => {
  window.TransUI.setupScrollFades(dialog,
    ".dialog-panel, .chapter-select-list, .book-search-results, .manage-book-list, "
    + ".statistics-list, .offline-chapter-list, .toc-edit-list, .toc-line-list"
  );
  dialog.addEventListener("close", unlockReaderScroll);
  dialog.addEventListener("cancel", (event) => {
    if (dialog === readerState.actionConfirmParentDialog && readerState.actionConfirmResolve) {
      event.preventDefault();
      closeActionConfirmation(false);
      return;
    }
    if (dialog === $("manageDialog") && !$("deleteBookConfirmDialog").hidden) {
      event.preventDefault();
      if (!readerState.deleteBookBusy) closeDeleteBookConfirm();
      return;
    }
    window.setTimeout(unlockReaderScroll, 0);
  });
});
$("logoutBtn").addEventListener("click", async () => {
  const button = $("logoutBtn");
  if (button.disabled || readerState.actionConfirmResolve) return;
  const finish = window.TransUI.busyButton(button);
  const shell = document.querySelector(".reader-shell");
  // Keep the editor stable while its last save is pending. Confirmation
  // dialogs are outside the shell and remain available.
  shell.inert = true;
  let retry = false;
  try {
    if (!await readerNotes.prepareSignOut()) return;
    stopListening(false);
    // The statistics endpoint needs this session; send before revoking it.
    await Promise.allSettled([flushPendingProgress(), ...readerState.statisticsRequests]);
    readerState.wakeLockWanted = false;
    readerState.offlineDownloadWakeLockWanted = false;
    releaseReaderWakeLock();
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      await api("/logout", { method: "POST", body: "{}", signal: controller.signal });
    } finally {
      window.clearTimeout(timeout);
    }
    readerNotes.signOut();
    readerChat.signOut();
    window.location.href = "/login";
  } catch {
    retry = await requestActionConfirmation({ title: "无法确认退出状态",
      message: "请检查网络连接后重试。本地草稿仍保留。", confirmLabel: "重试" });
  } finally {
    shell.inert = false;
    finish();
  }
  if (retry) button.click();
});

const readerPages = setupReaderPages();
setupReaderViewport();
readerFonts.restoreReaderSettings();
initializeMediaSession();
window.history.replaceState({ readerView: "shelf" }, "", window.location.href);
if (window.localStorage.getItem("readerFontFamily") === "yshi-written") readerFonts.ensureReaderFontLoaded("yshi-written").then((loaded) => {
  if (loaded && window.localStorage.getItem("readerFontFamily") === "yshi-written") {
    readerFonts.updateReaderFontFamily("yshi-written", false, false);
  }
});
readerFonts.pruneStoredReaderFonts();
// Shelf rendering depends on the reader modules loaded after this script.
document.addEventListener("DOMContentLoaded", () => {
  Promise.all([loadBooks(), loadImportJobs(), readerVoices.loadTtsConfig()]).catch((error) => setStatus(error.message));
}, { once: true });

document.addEventListener("freeze", () => { if (readerState.reading) recordPlaybackEvent("freeze"); });
document.addEventListener("resume", () => { if (readerState.reading) recordPlaybackEvent("resume"); flushPlaybackEvents(); });
if (playbackEvents.length) playbackEventFlushTimer = window.setTimeout(flushPlaybackEvents, 1000);
