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
const TTS_OFFLINE_DB_NAME = "trans-reader-offline-v1";
const TTS_OFFLINE_DB_VERSION = 8;
const TTS_OFFLINE_PACK_STORE = "packs";
const TTS_OFFLINE_PACK_META_STORE = "pack-meta";
const TTS_OFFLINE_DOWNLOAD_WORKERS = 6;
const TTS_OFFLINE_MAX_CHAPTERS = 300;
const TTS_PACK_SCHEMA_VERSION = 2;
const TTS_MAX_PACK_BYTES = 32 * 1024 * 1024;
let ttsOfflineDbPromise = null;
let ttsCacheStatsRetryTimer = null;
let mediaVolumeAdjustmentSupported = null;
const TTS_SLEEP_FADE_SECONDS = 7;
const TTS_AUDIO_READY_TIMEOUT_MS = 3 * 60 * 1000;
const BOOK_DATE_FORMATTER = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const FONT_OPTIONS = [
  { id: "lxgw-wenkai", name: "霞鹜文楷", family: '"ReaderLXGWWenKai", "LXGW WenKai", "霞鹜文楷", KaiTi, "楷体", serif', reliableOnIOS: true },
  { id: "source-serif", name: "思源宋体", family: '"ReaderSourceHanSerif", "Source Han Serif CN", "思源宋体", SimSun, "宋体", serif', reliableOnIOS: true },
  { id: "source-sans", name: "思源黑体", family: '"ReaderSourceHanSans", "Source Han Sans CN", "思源黑体", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
  { id: "jason", name: "清松手写体", family: '"ReaderJasonHandwriting", "清松手写体", "JasonHandwriting", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
  { id: "yshi-written", name: "写意体", family: '"ReaderYShiWritten", "YShi-Written", "写意体", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
  { id: "peak-plus", name: "随峰体Plus", family: '"ReaderThePeakFontPlus", "The Peak Font Plus", "随峰体Plus", "隨峰體Plus", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
  { id: "system", name: "系统字体", family: '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "微软雅黑", Arial, sans-serif', reliableOnIOS: true },
  { id: "kai", name: "楷体", family: '"ReaderKai", serif', reliableOnIOS: true },
];
const FONT_FAMILIES = Object.fromEntries(FONT_OPTIONS.map((font) => [font.id, font.family]));
const FONT_WEB_FAMILIES = {
  jason: "ReaderJasonHandwriting",
  "source-serif": "ReaderSourceHanSerif",
  "source-sans": "ReaderSourceHanSans",
  "lxgw-wenkai": "ReaderLXGWWenKai",
  "yshi-written": "ReaderYShiWritten",
  "peak-plus": "ReaderThePeakFontPlus",
};
const FONT_DOWNLOAD_SIZES = {
  jason: "4.1 MiB",
  "source-serif": "8.0 MiB",
  "source-sans": "5.9 MiB",
  "lxgw-wenkai": "7.6 MiB",
  "yshi-written": "1.7 MiB",
  "peak-plus": "8.0 MiB",
};
const FONT_ASSET_URLS = {
  jason: "/static/fonts/JasonHandwriting1.woff2?v=a937a66f",
  "source-serif": "/static/fonts/SourceHanSerifCN-Regular.woff2?v=46fe8158",
  "source-sans": "/static/fonts/SourceHanSansCN-Regular.woff2?v=e766621f",
  "lxgw-wenkai": "/static/fonts/LXGWWenKai-Regular.woff2?v=8c92d1b4",
  "yshi-written": "/static/fonts/YShiWritten-Regular.woff2?v=943d3985",
  "peak-plus": "/static/fonts/ThePeakFontPlus-Regular.woff2?v=5f91f0d2",
};
const FONT_CACHE_NAME = "reader-font-assets-v1";
const fontLoadPromises = new Map();
const fontActivationPromises = new Map();
const loadedReaderFontIds = window.readerLoadedFontIds instanceof Set
  ? window.readerLoadedFontIds
  : new Set();
window.readerLoadedFontIds = loadedReaderFontIds;
let fontApplyGeneration = 0;

function isIOSLike() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
}

function canAdjustMediaVolume() {
  if (mediaVolumeAdjustmentSupported !== null) return mediaVolumeAdjustmentSupported;
  try {
    const probe = document.createElement("audio");
    probe.volume = 0.5;
    mediaVolumeAdjustmentSupported = Math.abs(probe.volume - 0.5) < 0.01;
  } catch {
    mediaVolumeAdjustmentSupported = false;
  }
  return mediaVolumeAdjustmentSupported;
}

function availableFontOptions() {
  return FONT_OPTIONS.filter((font) =>
    (font.id !== "kai" || localKaiLoaded) && (!isIOSLike() || font.reliableOnIOS));
}

function normalizeFontId(fontId) {
  const options = availableFontOptions();
  return options.some((font) => font.id === fontId) ? fontId : "system";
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
  const note = $("bookNoteBtn");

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
        footer.append(note);
        toolbar.append(navigation);
        reading.prepend(notice);
      } else {
        topbar.append(navigation);
        toolbar.append(note, notice);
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
function markUserScrollIntent() {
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

function mediaSessionAvailable() {
  return "mediaSession" in navigator && "MediaMetadata" in window;
}

function currentChapterTitle() {
  const chapter = readerState.chapters.find((item) => Number(item.index) === Number(readerState.currentChapter));
  return chapter?.title || "在线读书";
}

function updateMediaSessionMetadata() {
  if (!mediaSessionAvailable() || !readerState.currentBook) return;
  const artworkUrl = document.body.dataset.mediaArtworkUrl;
  const title = readerState.currentBook.title || "在线读书";
  const artist = currentChapterTitle();
  const signature = [readerState.currentBookId, title, readerState.currentChapter, artist, artworkUrl || ""].join("|");
  if (signature === readerState.mediaMetadataSignature) return;
  const metadata = {
    title,
    artist,
    album: "Trans工具 · 在线读书",
  };
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      ...metadata,
      artwork: artworkUrl ? [{ src: artworkUrl, sizes: "512x512", type: "image/png" }] : [],
    });
    readerState.mediaMetadataSignature = signature;
  } catch {
    try {
      navigator.mediaSession.metadata = new MediaMetadata(metadata);
      readerState.mediaMetadataSignature = signature;
    } catch {
      // Incomplete Media Session support must not interrupt playback.
    }
  }
}

function setMediaSessionPlaybackState(state) {
  if (!("mediaSession" in navigator)) return;
  try {
    navigator.mediaSession.playbackState = state;
  } catch {
    // Older browsers may expose Media Session without playbackState support.
  }
}

function initializeMediaSession() {
  if (!("mediaSession" in navigator)) return;
  const setHandler = (action, handler) => {
    try {
      navigator.mediaSession.setActionHandler(action, handler);
    } catch {
      // Ignore actions not supported by this browser.
    }
  };
  setHandler("play", () => {
    if (!readerState.reading) {
      startListeningFrom(readerState.currentSentence).catch((error) => setListenStatus(error.message));
      return;
    }
    if (readerState.paused) {
      toggleListeningPause().catch((error) => setListenStatus(error.message));
    }
  });
  setHandler("pause", () => {
    if (readerState.reading && !readerState.paused) {
      toggleListeningPause().catch((error) => setListenStatus(error.message));
    }
  });
  setHandler("stop", () => stopListening());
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

function openTtsOfflineDb() {
  if (!("indexedDB" in window)) return Promise.reject(new Error("当前浏览器不支持本机离线缓存"));
  if (ttsOfflineDbPromise) return ttsOfflineDbPromise;
  let openPromise;
  openPromise = new Promise((resolve, reject) => {
    const request = window.indexedDB.open(TTS_OFFLINE_DB_NAME, TTS_OFFLINE_DB_VERSION);
    let settled = false;
    const timeoutId = window.setTimeout(() => {
      fail(new Error("读取本机离线缓存超时，请关闭其他读书页面后重试"));
    }, 8000);
    const fail = (error) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timeoutId);
      if (ttsOfflineDbPromise === openPromise) ttsOfflineDbPromise = null;
      reject(error);
    };
    request.onupgradeneeded = (event) => {
      const database = request.result;
      if (database.objectStoreNames.contains("audio")) {
        database.deleteObjectStore("audio");
      }
      if (Number(event.oldVersion) < 6 && database.objectStoreNames.contains(TTS_OFFLINE_PACK_STORE)) {
        database.deleteObjectStore(TTS_OFFLINE_PACK_STORE);
      }
      const packStore = database.objectStoreNames.contains(TTS_OFFLINE_PACK_STORE)
        ? request.transaction.objectStore(TTS_OFFLINE_PACK_STORE)
        : database.createObjectStore(TTS_OFFLINE_PACK_STORE, { keyPath: "id" });
      if (!packStore.indexNames.contains("book")) {
        packStore.createIndex("book", "bookId", { unique: false });
      }
      if (!packStore.indexNames.contains("bookProfile")) {
        packStore.createIndex("bookProfile", ["bookId", "profileKey"], { unique: false });
      }
      if (!packStore.indexNames.contains("bookProfileChapter")) {
        packStore.createIndex("bookProfileChapter", ["bookId", "profileKey", "chapterIndex"], { unique: false });
      }
      const metaStore = database.objectStoreNames.contains(TTS_OFFLINE_PACK_META_STORE)
        ? request.transaction.objectStore(TTS_OFFLINE_PACK_META_STORE)
        : database.createObjectStore(TTS_OFFLINE_PACK_META_STORE, { keyPath: "id" });
      if (!metaStore.indexNames.contains("book")) {
        metaStore.createIndex("book", "bookId", { unique: false });
      }
      if (!metaStore.indexNames.contains("bookProfile")) {
        metaStore.createIndex("bookProfile", ["bookId", "profileKey"], { unique: false });
      }
      if (metaStore.indexNames.contains("bookProfileChapter")) {
        metaStore.deleteIndex("bookProfileChapter");
      }
    };
    request.onsuccess = () => {
      const database = request.result;
      if (settled) {
        database.close();
        return;
      }
      settled = true;
      window.clearTimeout(timeoutId);
      database.onversionchange = () => {
        database.close();
        if (ttsOfflineDbPromise === openPromise) ttsOfflineDbPromise = null;
      };
      resolve(database);
    };
    request.onerror = () => fail(request.error || new Error("无法打开本机离线缓存"));
    request.onblocked = () => fail(new Error("离线缓存数据库正在被其他页面占用，请关闭其他读书页面后重试"));
  });
  ttsOfflineDbPromise = openPromise;
  return openPromise;
}

function normalizedOfflineTtsText(value) {
  const maxChars = Math.max(80, Math.min(Number(readerState.ttsConfig?.chunk_chars) || 260, 800));
  return String(value || "").replace(/\s+/g, " ").trim().slice(0, maxChars);
}

function offlinePackRecordId(bookId, profileKey, chapterIndex, packKey) {
  return `${bookId}:${profileKey}:${Number(chapterIndex)}:${packKey}`;
}

function localOfflinePackMetadata(record) {
  return {
    id: record.id,
    bookId: record.bookId,
    profileKey: record.profileKey,
    chapterIndex: Number(record.chapterIndex),
    chapterHash: record.chapterHash,
    chapterSentenceCount: Number(record.chapterSentenceCount),
    schemaVersion: Number(record.schemaVersion),
    packKey: record.packKey,
    startSentenceIndex: Number(record.startSentenceIndex),
    endSentenceIndex: Number(record.endSentenceIndex),
    sentenceCount: Number(record.sentenceCount),
    segments: Array.isArray(record.segments) ? record.segments : [],
    duration: Number(record.duration),
    format: record.format,
    nextStartSentenceIndexes: Array.isArray(record.nextStartSentenceIndexes)
      ? record.nextStartSentenceIndexes
      : [],
    remainingPackCount: Number(record.remainingPackCount),
    size: record.blob instanceof Blob ? Number(record.blob.size) : 0,
    savedAt: Number(record.savedAt) || 0,
  };
}

async function rebuildLocalOfflinePackMetadata(database, bookId = "", profileKey = "") {
  const range = bookId ? IDBKeyRange.only([bookId, profileKey]) : null;
  const records = store => bookId ? store.index("bookProfile") : store;
  await new Promise((resolve, reject) => {
    const transaction = database.transaction(
      [TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE],
      "readwrite",
    );
    const metadataStore = transaction.objectStore(TTS_OFFLINE_PACK_META_STORE);
    const copyPacks = () => {
      const packRequest = records(transaction.objectStore(TTS_OFFLINE_PACK_STORE)).openCursor(range);
      packRequest.onsuccess = () => {
        const cursor = packRequest.result;
        if (!cursor) return;
        metadataStore.put(localOfflinePackMetadata(cursor.value));
        cursor.continue();
      };
      packRequest.onerror = () => reject(packRequest.error || new Error("重建本机缓存索引失败"));
    };
    const metadataRequest = records(metadataStore).openCursor(range);
    metadataRequest.onsuccess = () => {
      const cursor = metadataRequest.result;
      if (!cursor) {
        copyPacks();
        return;
      }
      cursor.delete();
      cursor.continue();
    };
    metadataRequest.onerror = () => reject(metadataRequest.error || new Error("重建本机缓存索引失败"));
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error || new Error("重建本机缓存索引失败"));
    transaction.onabort = () => reject(transaction.error || new Error("重建本机缓存索引失败"));
  });
}

function validPackSegments(segments) {
  if (!Array.isArray(segments) || !segments.length) return false;
  let previousEnd = 0;
  let previousIndex = -1;
  return segments.every((segment) => {
    const index = Number(segment.index);
    const start = Number(segment.start);
    const end = Number(segment.end);
    const first = previousIndex < 0;
    const valid = Number.isInteger(index)
      && index > previousIndex
      && Number.isFinite(start)
      && Number.isFinite(end)
      && (!first || Math.abs(start) <= 0.05)
      && start >= previousEnd - 0.01
      && end > start;
    previousIndex = index;
    previousEnd = end;
    return valid;
  });
}

function samePackSegments(left, right) {
  return validPackSegments(left)
    && validPackSegments(right)
    && left.length === right.length
    && left.every((segment, index) => (
      Number(segment.index) === Number(right[index].index)
      && Math.abs(Number(segment.start) - Number(right[index].start)) <= 0.002
      && Math.abs(Number(segment.end) - Number(right[index].end)) <= 0.002
      && normalizedOfflineTtsText(segment.text) === normalizedOfflineTtsText(right[index].text)
    ));
}

function chapterSentenceTextMap(chapter) {
  const result = new Map();
  (chapter?.paragraphs || []).forEach((paragraph) => {
    if (paragraph?.type === "image") return;
    (paragraph?.sentences || []).forEach((sentence) => {
      result.set(Number(sentence.index), normalizedOfflineTtsText(sentence.tts_text ?? sentence.text));
    });
  });
  return result;
}

async function localOfflinePackForChapter(bookId, profileKey, chapterIndex, index, textByIndex) {
  if (!bookId || !profileKey) return null;
  try {
    const database = await openTtsOfflineDb();
    return await new Promise((resolve, reject) => {
      const request = database.transaction(TTS_OFFLINE_PACK_STORE, "readonly")
        .objectStore(TTS_OFFLINE_PACK_STORE).index("bookProfileChapter")
        .openCursor(IDBKeyRange.only([bookId, profileKey, Number(chapterIndex)]));
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) {
          resolve(null);
          return;
        }
        const record = cursor.value;
        const recordSegments = Array.isArray(record.segments) ? record.segments : [];
        const lastSegment = recordSegments[recordSegments.length - 1];
        const valid = Number(record.chapterIndex) === Number(chapterIndex)
          && Number(record.schemaVersion) === TTS_PACK_SCHEMA_VERSION
          && record.format === "m4a"
          && record.blob instanceof Blob
          && record.blob.size > 0
          && record.blob.size <= TTS_MAX_PACK_BYTES
          && Number(record.duration) >= 5
          && Number(record.sentenceCount) === recordSegments.length
          && Number.isInteger(Number(record.chapterSentenceCount))
          && Number(record.chapterSentenceCount) >= recordSegments.length
          && Math.abs(Number(lastSegment?.end) - Number(record.duration)) <= 0.15
          && validPackSegments(recordSegments)
          && recordSegments.some((segment) => Number(segment.index) === Number(index))
          && recordSegments.every((segment) => (
            textByIndex.get(Number(segment.index)) === normalizedOfflineTtsText(segment.text)
          ));
        if (valid) {
          resolve(record);
          return;
        }
        cursor.continue();
      };
      request.onerror = () => reject(request.error);
    });
  } catch {
    return null;
  }
}

async function hasLocalOfflinePack(manifest, entry) {
  try {
    const database = await openTtsOfflineDb();
    const id = offlinePackRecordId(
      manifest.book_id,
      manifest.profile_key,
      manifest.chapter_index,
      entry.pack_key,
    );
    const record = await new Promise((resolve, reject) => {
      const request = database.transaction(TTS_OFFLINE_PACK_STORE, "readonly")
        .objectStore(TTS_OFFLINE_PACK_STORE).get(id);
      request.onsuccess = () => resolve(request.result || null);
      request.onerror = () => reject(request.error);
    });
    normalizedPackManifest(record || {}, record?.blob, null, {
      bookId: manifest.book_id,
      chapterIndex: manifest.chapter_index,
      profileKey: manifest.profile_key,
      chapterHash: manifest.chapter_hash,
    });
    return !!record
      && record.chapterHash === manifest.chapter_hash
      && Number(record.chapterSentenceCount) === Number(manifest.sentence_count)
      && Number(record.schemaVersion) === Number(entry.schema_version || TTS_PACK_SCHEMA_VERSION)
      && record.packKey === entry.pack_key
      && Number(record.startSentenceIndex) === Number(entry.start_sentence_index)
      && Number(record.endSentenceIndex) === Number(entry.end_sentence_index)
      && Number(record.sentenceCount) === Number(entry.sentence_count)
      && Math.abs(Number(record.duration) - Number(entry.duration)) <= 0.1
      && record.format === entry.format
      && Number(record.size) === Number(record.blob?.size)
      && samePackSegments(record.segments, entry.segments)
      && record.blob instanceof Blob
      && record.blob.size > 0
      && record.blob.size <= TTS_MAX_PACK_BYTES;
  } catch {
    return false;
  }
}

async function saveLocalOfflinePack(manifest, entry, blob, signal) {
  if (!(blob instanceof Blob) || !blob.size || blob.size > TTS_MAX_PACK_BYTES) {
    throw new Error("下载的播放包大小无效");
  }
  const normalized = normalizedPackManifest(entry, blob, null, {
    bookId: manifest.book_id,
    chapterIndex: manifest.chapter_index,
    profileKey: manifest.profile_key,
    chapterHash: manifest.chapter_hash,
  });
  const chapterSentenceCount = Number(manifest.sentence_count);
  if (!Number.isInteger(chapterSentenceCount) || chapterSentenceCount < normalized.sentenceCount) {
    throw new Error("离线章节句数无效");
  }
  const database = await openTtsOfflineDb();
  if (signal?.aborted) throw new DOMException("本机下载已取消", "AbortError");
  const record = {
    id: offlinePackRecordId(manifest.book_id, manifest.profile_key, manifest.chapter_index, normalized.packKey),
    bookId: manifest.book_id,
    profileKey: manifest.profile_key,
    chapterIndex: Number(manifest.chapter_index),
    chapterHash: manifest.chapter_hash,
    chapterSentenceCount,
    schemaVersion: normalized.schemaVersion,
    packKey: normalized.packKey,
    startSentenceIndex: normalized.startSentenceIndex,
    endSentenceIndex: normalized.endSentenceIndex,
    sentenceCount: normalized.sentenceCount,
    segments: normalized.segments,
    duration: normalized.duration,
    format: normalized.format,
    nextStartSentenceIndexes: normalized.nextStartSentenceIndexes,
    remainingPackCount: normalized.remainingPackCount,
    size: blob.size,
    savedAt: Date.now(),
    blob,
  };
  await new Promise((resolve, reject) => {
    const transaction = database.transaction(
      [TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE],
      "readwrite",
    );
    transaction.objectStore(TTS_OFFLINE_PACK_STORE).put(record);
    transaction.objectStore(TTS_OFFLINE_PACK_META_STORE).put(localOfflinePackMetadata(record));
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error || new Error("写入本机播放包失败"));
    transaction.onabort = () => reject(transaction.error || new Error("本机缓存空间不足"));
  });
}

async function localOfflineStats(bookId, profileKey, chapters = [], timing = null, repair = true) {
  const stats = new Map();
  if (!bookId || !profileKey) return stats;
  const chapterHashes = new Map(chapters
    .filter((chapter) => /^[0-9a-f]{64}$/.test(String(chapter.chapter_hash || "")))
    .map((chapter) => [Number(chapter.index), chapter.chapter_hash]));
  const chapterSentenceCounts = new Map(chapters
    .filter((chapter) => chapter.total_sentences !== null && Number.isInteger(Number(chapter.total_sentences)))
    .map((chapter) => [Number(chapter.index), Number(chapter.total_sentences)]));
  try {
    const databaseStarted = performance.now();
    const database = await openTtsOfflineDb();
    if (timing) timing.dbOpenMs = performance.now() - databaseStarted;
    const readStarted = performance.now();
    let packKeys = [];
    let metadataKeys = [];
    let packKeysFinished = readStarted;
    let metadataKeysFinished = readStarted;
    let metadataFinished = readStarted;
    // Keep the exact key comparison: it repairs legacy or interrupted metadata
    // without loading the audio blobs, while the metadata scan runs in parallel.
    await new Promise((resolve, reject) => {
      const transaction = database.transaction(
        [TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE],
        "readonly",
      );
      const range = IDBKeyRange.only([bookId, profileKey]);
      const packKeysRequest = transaction.objectStore(TTS_OFFLINE_PACK_STORE)
        .index("bookProfile").getAllKeys(range);
      const metadataStore = transaction.objectStore(TTS_OFFLINE_PACK_META_STORE);
      const metadataKeysRequest = metadataStore.index("bookProfile").getAllKeys(range);
      const request = metadataStore.index("bookProfile").openCursor(range);
      packKeysRequest.onsuccess = () => {
        packKeys = packKeysRequest.result;
        packKeysFinished = performance.now();
      };
      metadataKeysRequest.onsuccess = () => {
        metadataKeys = metadataKeysRequest.result;
        metadataKeysFinished = performance.now();
      };
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) {
          metadataFinished = performance.now();
          return;
        }
        const record = cursor.value;
        const chapterIndex = Number(record.chapterIndex);
        const recordSegments = Array.isArray(record.segments) ? record.segments : [];
        const lastSegment = recordSegments[recordSegments.length - 1];
        const expectedChapterHash = chapterHashes.get(chapterIndex);
        const expectedChapterSentenceCount = chapterSentenceCounts.get(chapterIndex);
        if ((!expectedChapterHash || expectedChapterHash === record.chapterHash)
          && (expectedChapterSentenceCount === undefined || expectedChapterSentenceCount === Number(record.chapterSentenceCount))
          && Number(record.schemaVersion) === TTS_PACK_SCHEMA_VERSION
          && record.format === "m4a"
          && Number(record.duration) >= 5
          && Number(record.sentenceCount) === recordSegments.length
          && Number.isInteger(Number(record.chapterSentenceCount))
          && Number(record.chapterSentenceCount) >= recordSegments.length
          && Math.abs(Number(lastSegment?.end) - Number(record.duration)) <= 0.15
          && Number(record.size) > 0
          && Number(record.size) <= TTS_MAX_PACK_BYTES
          && validPackSegments(recordSegments)) {
          const current = stats.get(chapterIndex) || {
            entries: 0,
            packs: 0,
            sizeBytes: 0,
            totalSentences: 0,
            indexes: new Set(),
          };
          recordSegments.forEach((segment) => current.indexes.add(Number(segment.index)));
          current.entries = current.indexes.size;
          current.packs += 1;
          current.sizeBytes += Number(record.size) || 0;
          current.totalSentences = Math.max(current.totalSentences, Number(record.chapterSentenceCount));
          stats.set(chapterIndex, current);
        }
        cursor.continue();
      };
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error || new Error("读取本机缓存失败"));
      transaction.onabort = () => reject(transaction.error || new Error("读取本机缓存失败"));
    });
    if (timing) {
      timing.indexMs = (timing.indexMs || 0)
        + Math.max(packKeysFinished, metadataKeysFinished) - readStarted;
      timing.metadataMs = (timing.metadataMs || 0) + metadataFinished - readStarted;
    }
    const metadataMatches = packKeys.length === metadataKeys.length
      && packKeys.every((key, index) => key === metadataKeys[index]);
    if (!metadataMatches) {
      if (!repair) throw new Error("本机缓存索引校准失败，请重试");
      showOfflineCacheProgress("正在校准本机缓存索引", "", bookId);
      const rebuildStarted = performance.now();
      await rebuildLocalOfflinePackMetadata(database, bookId, profileKey);
      if (timing) timing.indexMs += performance.now() - rebuildStarted;
      return localOfflineStats(bookId, profileKey, chapters, timing, false);
    }
  } catch (error) {
    throw error;
  }
  return stats;
}

async function deleteLocalOfflinePackRecords(database, bookId, profileKey = "", chapterIndexes = null) {
  const selected = chapterIndexes ? new Set(chapterIndexes.map(Number)) : null;
  let entries = 0;
  let sizeBytes = 0;
  await new Promise((resolve, reject) => {
    const transaction = database.transaction(
      [TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE],
      "readwrite",
    );
    const store = transaction.objectStore(TTS_OFFLINE_PACK_STORE);
    const metadataStore = transaction.objectStore(TTS_OFFLINE_PACK_META_STORE);
    const indexName = profileKey ? "bookProfile" : "book";
    const key = profileKey ? [bookId, profileKey] : bookId;
    const range = IDBKeyRange.only(key);
    const packRequest = store.index(indexName).openCursor(range);
    packRequest.onsuccess = () => {
      const cursor = packRequest.result;
      if (!cursor) return;
      if (!selected || selected.has(Number(cursor.value.chapterIndex))) {
        entries += 1;
        sizeBytes += Number(cursor.value.size) || Number(cursor.value.blob?.size) || 0;
        cursor.delete();
      }
      cursor.continue();
    };
    packRequest.onerror = () => reject(packRequest.error || new Error("读取本机缓存失败"));
    const metadataRequest = metadataStore.index(indexName).openCursor(range);
    metadataRequest.onsuccess = () => {
      const cursor = metadataRequest.result;
      if (!cursor) return;
      if (!selected || selected.has(Number(cursor.value.chapterIndex))) cursor.delete();
      cursor.continue();
    };
    metadataRequest.onerror = () => reject(metadataRequest.error || new Error("读取本机缓存索引失败"));
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error || new Error("删除本机缓存失败"));
    transaction.onabort = () => reject(transaction.error || new Error("删除本机缓存失败"));
  });
  return { entries, sizeBytes };
}

async function deleteLocalOfflineChapters(bookId, profileKey, chapterIndexes) {
  if (!bookId || !profileKey || !chapterIndexes.length) return { entries: 0, packs: 0, sizeBytes: 0 };
  const database = await openTtsOfflineDb();
  const packs = await deleteLocalOfflinePackRecords(database, bookId, profileKey, chapterIndexes);
  return { entries: packs.entries, packs: packs.entries, sizeBytes: packs.sizeBytes };
}

async function deleteLocalOfflineBook(bookId) {
  if (!bookId) return { entries: 0, packs: 0 };
  const database = await openTtsOfflineDb();
  return new Promise((resolve, reject) => {
    const transaction = database.transaction(
      [TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE],
      "readwrite",
    );
    const packStore = transaction.objectStore(TTS_OFFLINE_PACK_STORE);
    const metadataStore = transaction.objectStore(TTS_OFFLINE_PACK_META_STORE);
    const range = IDBKeyRange.only(bookId);
    const packRequest = packStore.index("book").getAllKeys(range);
    const metadataRequest = metadataStore.index("book").getAllKeys(range);
    let packKeys = null;
    let metadataKeys = null;
    let deleting = false;
    const deleteKeys = () => {
      if (deleting || !packKeys || !metadataKeys) return;
      deleting = true;
      const keys = new Set([...packKeys, ...metadataKeys]);
      keys.forEach((key) => {
        packStore.delete(key);
        metadataStore.delete(key);
      });
    };
    packRequest.onsuccess = () => {
      packKeys = packRequest.result;
      deleteKeys();
    };
    metadataRequest.onsuccess = () => {
      metadataKeys = metadataRequest.result;
      deleteKeys();
    };
    transaction.oncomplete = () => resolve({
      entries: packKeys?.length || 0,
      packs: packKeys?.length || 0,
    });
    transaction.onerror = () => reject(transaction.error || new Error("删除本机缓存失败"));
    transaction.onabort = () => reject(transaction.error || new Error("删除本机缓存失败"));
  });
}

async function discardLocalOfflineBook(bookId) {
  try {
    return await deleteLocalOfflineBook(bookId);
  } catch {
    return { entries: 0, sizeBytes: 0 };
  }
}

async function browserStorageSummary() {
  if (!navigator.storage?.estimate) {
    return window.isSecureContext ? "本机容量不可查询" : "HTTP 下无法查询本机容量";
  }
  try {
    const [estimate, persisted] = await Promise.all([
      promiseWithTimeout(navigator.storage.estimate(), 3000, "读取本机存储容量超时"),
      window.isSecureContext && navigator.storage.persisted
        ? promiseWithTimeout(navigator.storage.persisted(), 3000, "读取持久化状态超时")
        : Promise.resolve(false),
    ]);
    const persistence = !window.isSecureContext
      ? " · HTTP 下不能持久化"
      : persisted ? " · 已持久化" : " · 可能被回收";
    return "本机存储 " + formatBytes(estimate.usage || 0) + " / " + formatBytes(estimate.quota || 0)
      + persistence;
  } catch {
    return "本机容量不可查询";
  }
}

async function requestPersistentBrowserStorage() {
  if (!window.isSecureContext || !navigator.storage?.persist) return false;
  try {
    return await promiseWithTimeout(navigator.storage.persist(), 5000, "申请持久化存储超时");
  } catch {
    return false;
  }
}

function uploadWithProgress(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", path);
    xhr.setRequestHeader("X-CSRF-Token", CSRF_TOKEN);
    xhr.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      onProgress(Math.round((event.loaded / event.total) * 100));
    });
    xhr.addEventListener("load", () => {
      const data = JSON.parse(xhr.responseText || "{}");
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        reject(new Error(data.error || `请求失败：${xhr.status}`));
      }
    });
    xhr.addEventListener("error", () => reject(new Error("上传失败，请检查网络")));
    xhr.addEventListener("abort", () => reject(new Error("上传已取消")));
    xhr.send(form);
  });
}

function setStatus(text) {
  $("readerStatus").textContent = text || "本地书架";
}

function setUploadMessage(text, type = "", successDuration = 4000) {
  if (type === "success" && successDuration === 0 && !$("manageDialog").open) return;
  const message = $("uploadMessage");
  if (!message) return;
  message.className = `upload-message ${type}`.trim();
  window.TransUI.feedback(message, text, type || "info", true, null, successDuration);
}

function showUploadProgress(percent) {
  const wrap = $("uploadProgress");
  const bar = $("uploadProgressBar");
  wrap.hidden = false;
  wrap.classList.remove("parsing");
  bar.style.width = `${Math.max(0, Math.min(percent, 100))}%`;
}

function showUploadParsing() {
  const wrap = $("uploadProgress");
  const bar = $("uploadProgressBar");
  wrap.hidden = false;
  wrap.classList.add("parsing");
  bar.style.width = "";
}

function hideUploadProgress() {
  const wrap = $("uploadProgress");
  const bar = $("uploadProgressBar");
  wrap.hidden = true;
  wrap.classList.remove("parsing");
  bar.style.width = "0%";
}

function activeImportCount() {
  const serverActiveJobs = readerState.importJobs.filter((job) => ["uploading", "receiving", "parsing"].includes(job.status));
  const serverIds = new Set(serverActiveJobs.map((job) => job.id));
  const localActive = readerState.localImportJobs.filter((job) => (
    ["uploading", "receiving", "parsing"].includes(job.status) && (!job.server_id || !serverIds.has(job.server_id))
  )).length;
  const serverActive = serverActiveJobs.length;
  return serverActive + localActive;
}

function statusText(job) {
  if (job.status === "done") return "导入完成";
  if (job.status === "error") return job.error || "导入失败";
  if (job.status === "uploading") return "正在上传";
  if (job.status === "receiving") return "等待服务器接收";
  return job.message || "正在解析";
}

function renderImportJobs() {
  const list = $("importJobs");
  const now = Date.now() / 1000;
  const shouldShowJob = (job) => {
    const age = now - Number(job.updated_at || 0);
    if (["uploading", "receiving", "parsing"].includes(job.status)) return true;
    if (job.status === "done") {
      if (!$("manageDialog").open) readerState.dismissedImportJobs.add(job.id);
      return !readerState.dismissedImportJobs.has(job.id);
    }
    if (job.status === "error") return age < 120;
    return age < 20;
  };
  const serverJobs = readerState.importJobs.filter(shouldShowJob);
  const localJobs = readerState.localImportJobs.filter(shouldShowJob);
  const serverIds = new Set(serverJobs.map((job) => job.id));
  const jobs = [
    ...localJobs.filter((job) => !job.server_id || !serverIds.has(job.server_id)),
    ...serverJobs,
  ];
  list.hidden = jobs.length === 0;
  list.innerHTML = jobs.map((job) => (
    `<div class="import-job ${escapeHtml(job.status)}">
      <strong>${escapeHtml(job.name)}</strong>
      <span>${escapeHtml(statusText(job))}</span>
      <div class="import-job-progress"><i style="width: ${Math.max(0, Math.min(Number(job.progress || 0), 100))}%"></i></div>
    </div>`
  )).join("");
  const limited = activeImportCount() >= 2;
  $("uploadForm").classList.toggle("limit-reached", limited);
  $("bookFile").disabled = limited;
  window.clearTimeout(readerState.importDisplayTimer);
  const expiries = jobs
    .filter((job) => !["uploading", "receiving", "parsing", "done"].includes(job.status))
    .map((job) => {
      const ttl = job.status === "error" ? 120 : 20;
      return Math.max(1, ttl - (Date.now() / 1000 - Number(job.updated_at || 0)));
    });
  if (expiries.length) {
    readerState.importDisplayTimer = window.setTimeout(renderImportJobs, Math.min(...expiries) * 1000);
  }
  const feedback = $("uploadMessage");
  if (!readerState.reparseBusy && !(feedback.textContent && ["error", "success", "pending"].includes(feedback.dataset.feedback))) {
    if (limited) {
      setUploadMessage("已有 2 本书正在导入，请等待至少一本完成");
    } else if (!$("bookFile").files[0]) {
      setUploadMessage("选择文件后导入到本地书架");
    }
  }
}

async function loadImportJobs() {
  const data = await api("/api/book-imports");
  const previousDone = new Set(readerState.importJobs.filter((job) => job.status === "done").map((job) => job.id));
  const previousErrors = new Set(readerState.importJobs.filter((job) => job.status === "error").map((job) => job.id));
  readerState.importJobs = data.jobs || [];
  const failed = readerState.importJobs.find((job) => job.status === "error" && !previousErrors.has(job.id));
  if (failed) setUploadMessage(`${failed.name}：${failed.error || "导入失败"}`, "error");
  const serverIds = new Set(readerState.importJobs.map((job) => job.id));
  readerState.localImportJobs = readerState.localImportJobs.filter((job) => !job.server_id || !serverIds.has(job.server_id));
  renderImportJobs();
  const hasNewDone = readerState.importJobs.some((job) => job.status === "done" && !previousDone.has(job.id));
  if (hasNewDone) await loadBooks();
  const hasActive = activeImportCount() > 0;
  const visibleCompletion = readerState.importJobs.some(job => job.status === "done"
    && !previousDone.has(job.id) && !readerState.dismissedImportJobs.has(job.id));
  if (!hasActive && !failed && visibleCompletion && $("manageDialog").open) {
    setUploadMessage("导入完成", "success", 0);
  }
  window.clearTimeout(readerState.importPollTimer);
  if (hasActive) {
    readerState.importPollTimer = window.setTimeout(() => loadImportJobs().catch((error) => setStatus(error.message)), 1500);
  }
}

function startImportPolling() {
  window.clearTimeout(readerState.importPollTimer);
  readerState.importPollTimer = window.setTimeout(() => loadImportJobs().catch((error) => setStatus(error.message)), 500);
}

function formatProgress(book) {
  const progress = book.progress || {};
  if (!book.chapter_count) return "未开始";
  return `第 ${Number(progress.chapter || 0) + 1} / ${book.chapter_count} 章`;
}

function bookFormatPrefix(book) {
  return book.format ? `${String(book.format).toUpperCase()} · ` : "";
}

function formatBookAuthor(book) {
  return book.author || "作者未知";
}

function bookProgressPercent(book) {
  if (Number.isFinite(book.progress?.percent)) return Math.max(0, Math.min(100, book.progress.percent));
  const chapterCount = Math.max(0, Number(book.chapter_count) || 0);
  if (!chapterCount) return 0;
  const chapterIndex = Math.max(0, Math.min(chapterCount - 1, Number(book.progress?.chapter) || 0));
  return Math.round((chapterIndex / chapterCount) * 100);
}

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

function formatBookLastOpened(book) {
  const timestamp = Number(book.last_opened_at || book.updated_at || book.created_at || 0);
  if (!timestamp) return "暂无记录";
  const date = new Date(timestamp > 1e12 ? timestamp : timestamp * 1000);
  if (Number.isNaN(date.getTime())) return "暂无记录";
  return BOOK_DATE_FORMATTER.format(date);
}

function recentlyOpenedBooks() {
  return [...readerState.books].sort((a, b) => (
    Number(b.last_opened_at || b.updated_at || b.created_at || 0) - Number(a.last_opened_at || a.updated_at || a.created_at || 0)
  ));
}

async function loadBooks() {
  const data = await api("/api/books");
  readerState.books = data.books || [];
  renderBooks();
  const url = new URL(location.href);
  const editBook = url.searchParams.get("editBook");
  if (editBook) {
    url.searchParams.delete("editBook");
    history.replaceState(history.state, "", url);
    const book = readerState.books.find(item => item.id === editBook);
    if (book) {
      openReaderDialog($("manageDialog"));
      openBookMetadataEditor(book);
    }
  }
}

function renderBooks() {
  $("bookCount").textContent = `${readerState.books.length} 本`;
  renderBookList($("bookList"));
  renderManageBooks();
  renderStatistics();
}

function filterLibraryBooks(books, inputId) {
  const query = $(inputId).value.trim().toLocaleLowerCase();
  return query ? books.filter(book => `${book.title || ""} ${book.author || ""}`.toLocaleLowerCase().includes(query)) : books;
}
$("shelfSearch").addEventListener("input", () => renderBookList($("bookList")));
$("manageSearch").addEventListener("input", renderManageBooks);
for (const [id, render] of [
  ["shelfSearchForm", () => renderBookList($("bookList"))],
  ["manageSearchForm", renderManageBooks],
]) {
  $(id).addEventListener("submit", event => {
    event.preventDefault();
    render();
  });
}

function renderBookList(list) {
  list.innerHTML = "";
  if (!readerState.books.length) {
    list.innerHTML = '<div class="book-item"><strong>暂无书籍</strong><span>导入 TXT、EPUB 或 PDF</span></div>';
    return;
  }
  const shelfBooks = readerLibrary.filter(filterLibraryBooks(recentlyOpenedBooks(), "shelfSearch"));
  $("bookCount").textContent = shelfBooks.length !== readerState.books.length ? `${shelfBooks.length} / ${readerState.books.length} 本` : `${readerState.books.length} 本`;
  if (!shelfBooks.length) list.innerHTML = '<div class="manage-empty">没有匹配的书籍</div>';
  shelfBooks.forEach((book) => {
    const button = document.createElement("button");
    button.className = `book-item ${book.id === readerState.currentBookId ? "active" : ""}`;
    button.type = "button";
    button.innerHTML = `
      <strong>${escapeHtml(book.title)}</strong>
      <span>${escapeHtml(formatBookAuthor(book))} · ${formatProgress(book)}</span>
    `;
    readerLibrary.decorate(button, book);
    button.addEventListener("click", async () => {
      await openBook(book.id, book.progress?.chapter || 0, book.progress?.sentence || 0);
    });
    list.appendChild(button);
  });
}

function statisticsBookAudio(book) {
  const data = readerState.audioStatistics?.books?.[book.id];
  return data && data.content_revision === (book.content_revision || "") ? data : null;
}

function audioCoverageLabel(value) {
  return Number.isFinite(value) ? `${value}%` : "待统计";
}

function audioChapterLabel(group) {
  if (!group) return "";
  if (!Number.isFinite(group.complete_chapters)) return `涉及 ${group.chapters} 章`;
  const partial = Math.max(0, group.chapters - group.complete_chapters);
  return `完整 ${group.complete_chapters} 章${partial ? ` · 部分 ${partial} 章` : ""}`;
}

function statisticsAudioRow(label, group, fallback, temporary = false) {
  const detail = group
    ? `${temporary ? `涉及 ${group.chapters} 章` : audioChapterLabel(group)} · 覆盖 ${audioCoverageLabel(group.coverage_percent)}`
    : fallback;
  return `<span class="statistics-audio-row"><span class="statistics-audio-label"><span>${label}</span><strong>${group && group.size_known !== false ? escapeHtml(formatBytes(group.size_bytes)) : "—"}</strong></span><span class="statistics-audio-detail">${escapeHtml(group?.unknown ? `${group.size_known === false ? "索引待校准" : "覆盖率待核验"}，点击管理章节` : detail)}</span></span>`;
}

async function localAudioStatistics(server) {
  const database = await openTtsOfflineDb();
  const books = new Map(readerState.books.map(book => [book.id, {
    size_bytes: 0, chapters: 0, complete_chapters: 0, coverage_percent: null,
    content_revision: book.content_revision || "", size_known: true,
    source: statisticsBookAudio(book), coverage: new Map(),
    unknown: !statisticsBookAudio(book) || statisticsBookAudio(book).coverage_verified === false,
  }]));
  const metadataIds = new Set();
  let packIds = [];
  await new Promise((resolve, reject) => {
    const transaction = database.transaction([TTS_OFFLINE_PACK_STORE, TTS_OFFLINE_PACK_META_STORE], "readonly");
    const keys = transaction.objectStore(TTS_OFFLINE_PACK_STORE).getAllKeys();
    keys.onsuccess = () => { packIds = keys.result; };
    const request = transaction.objectStore(TTS_OFFLINE_PACK_META_STORE).openCursor();
    request.onsuccess = () => {
      const cursor = request.result;
      if (!cursor) return;
      const record = cursor.value;
      metadataIds.add(record.id);
      const book = books.get(record.bookId);
      const segments = record.segments;
      if (book && !(Number(record.size) > 0 && Number(record.size) <= TTS_MAX_PACK_BYTES)) {
        book.unknown = true;
        book.size_known = false;
      }
      if (book && Number(record.size) > 0 && Number(record.size) <= TTS_MAX_PACK_BYTES) {
        book.size_bytes += Number(record.size);
        const source = book.source;
        const index = String(record.chapterIndex);
        const expectedHash = source?.chapter_hashes?.[index];
        const verified = source && (expectedHash ? expectedHash === record.chapterHash
          : source.source_modified_at > 0 && Number(record.savedAt) >= source.source_modified_at * 1000);
        if (record.profileKey === server.profile_key) {
          const valid = verified && Number.isInteger(Number(record.chapterIndex))
            && Number(record.chapterIndex) >= 0 && Number(record.chapterIndex) < source.chapter_count
            && Number(record.schemaVersion) === TTS_PACK_SCHEMA_VERSION && record.format === "m4a"
            && Number(record.duration) >= 5 && validPackSegments(segments)
            && Number(record.sentenceCount) === segments.length
            && Number.isInteger(Number(record.chapterSentenceCount))
            && Number(record.chapterSentenceCount) >= segments.length
            && (source.chapter_sentences?.[index] === undefined
              || source.chapter_sentences[index] === Number(record.chapterSentenceCount))
            && Math.abs(Number(segments[segments.length - 1].end) - Number(record.duration)) <= .15;
          if (valid) {
            let chapter = book.coverage.get(index);
            if (!chapter) {
              chapter = { hash: record.chapterHash, indexes: new Set(), total: Number(record.chapterSentenceCount) };
              book.coverage.set(index, chapter);
            }
            if (chapter.hash !== record.chapterHash || chapter.total !== Number(record.chapterSentenceCount)) {
              book.unknown = true;
            }
            segments.forEach(segment => chapter.indexes.add(Number(segment.index)));
          } else {
            book.unknown = true;
          }
        }
      }
      cursor.continue();
    };
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error || new Error("读取本机缓存索引失败"));
    transaction.onabort = transaction.onerror;
  });
  // Compare keys only, never read audio blobs or rebuild indexes from this dialog.
  const actualIds = new Set(packIds);
  if (packIds.length !== metadataIds.size || packIds.some(id => !metadataIds.has(id))) {
    for (const id of new Set([...packIds, ...metadataIds])) {
      if (actualIds.has(id) !== metadataIds.has(id)) {
        const book = books.get(String(id).split(":")[0]);
        if (book) { book.unknown = true; book.size_known = false; }
      }
    }
  }
  for (const book of books.values()) {
    // An empty local index is conclusive even before the server has sentence counts.
    if (book.size_known && book.size_bytes === 0) {
      book.unknown = false;
      book.coverage_percent = 0;
    }
    let covered = 0;
    const counts = book.source?.chapter_sentences;
    for (const [index, chapter] of book.coverage) {
      const total = counts?.[index] ?? chapter.total;
      if (!Number.isInteger(total) || total < chapter.indexes.size) book.unknown = true;
      covered += chapter.indexes.size;
      book.chapters += chapter.indexes.size > 0;
      book.complete_chapters += total > 0 && chapter.indexes.size === total;
    }
    const total = book.source?.total_sentences;
    if (!book.unknown && Number.isFinite(total) && total > 0 && covered <= total) {
      book.coverage_percent = covered === total ? 100 : Math.min(99.9, Math.round(covered / total * 1000) / 10);
    }
    if (book.unknown) book.complete_chapters = null;
    delete book.coverage;
    delete book.source;
  }
  return books;
}

async function refreshAudioStatistics(recheck = false) {
  readerState.statisticsController?.abort();
  const controller = new AbortController();
  readerState.statisticsController = controller;
  readerState.statisticsManualRefresh = recheck;
  if (recheck) readerState.statisticsRepairLocal = true;
  const button = $("refreshStatisticsBtn");
  button.disabled = true;
  const finish = window.TransUI.busyButton(button);
  readerState.statisticsError = "";
  readerState.localStatisticsError = "";
  renderStatistics();
  let localSnapshot = null;
  const loadLocal = async (repair = false) => {
    localSnapshot = readerState.audioStatistics?.updated_at;
    try {
      if (repair) {
        // Explicit calibration rebuilds metadata from existing local records.
        // Blob bytes are neither decoded nor uploaded; normal reads use indexes.
        await rebuildLocalOfflinePackMetadata(await openTtsOfflineDb());
        if (controller.signal.aborted) return;
        readerState.statisticsRepairLocal = false;
      }
      const local = await localAudioStatistics(readerState.audioStatistics || {});
      if (!controller.signal.aborted) {
        readerState.localAudioStatistics = local;
        readerState.localStatisticsError = "";
      }
    } catch (_) {
      if (!controller.signal.aborted) readerState.localStatisticsError = "本机缓存读取失败";
    }
  };
  try {
    if (recheck) {
      const timeout = setTimeout(() => controller.abort(), 10000);
      try {
        await api("/api/reader/audio-statistics/refresh", {
          method: "POST", body: "{}", signal: controller.signal,
        });
      } finally {
        clearTimeout(timeout);
      }
    }
    // Poll the shared snapshot only while rebuilding; closing the dialog aborts the wait.
    while (!controller.signal.aborted) {
      const timeout = setTimeout(() => controller.abort(), 10000);
      const previousBooks = new Map(readerState.books.map(book => [book.id, book]));
      let data, library;
      try {
        const previous = readerState.audioStatistics;
        const query = previous?.ready ? `?${new URLSearchParams({
          since: previous.updated_at, profile: previous.profile_key, chunk: previous.chunk_chars,
        })}` : "";
        [data, library] = await Promise.all([
          api(`/api/reader/audio-statistics${query}`, { signal: controller.signal }),
          api("/api/books", { signal: controller.signal }),
        ]);
      } finally {
        clearTimeout(timeout);
      }
      if (controller.signal.aborted) return;
      readerState.audioStatistics = data.unchanged
        ? { ...readerState.audioStatistics, refreshing: data.refreshing, progress_percent: data.progress_percent, error: data.error } : data;
      readerState.statisticsError = data.error || "";
      mergeStatisticsBooks(library.books || [], previousBooks);
      const repairLocal = readerState.statisticsRepairLocal && !data.refreshing;
      if (repairLocal || localSnapshot === null || localSnapshot !== readerState.audioStatistics?.updated_at) await loadLocal(repairLocal);
      if (controller.signal.aborted) return;
      if (data.ready && !data.error && !readerState.localStatisticsError) readerState.statisticsUpdatedAt = Date.now();
      renderStatistics();
      if (!data.refreshing) break;
      await new Promise(resolve => {
        const finish = () => { clearTimeout(timer); controller.signal.removeEventListener("abort", finish); resolve(); };
        const timer = setTimeout(finish, 5000);
        controller.signal.addEventListener("abort", finish, { once: true });
      });
      if (controller.signal.aborted) return;
    }
  } catch (error) {
    controller.abort();
    if (readerState.statisticsController === controller && $("statisticsDialog").open) {
      readerState.statisticsError = error.name === "AbortError" ? "统计请求超时，请刷新重试" : "统计读取失败，请刷新重试";
    }
  } finally {
    if (readerState.statisticsController === controller) {
      finish();
      button.disabled = false;
      readerState.statisticsController = null;
      if ($("statisticsDialog").open) {
        renderStatistics();
        if (recheck && !controller.signal.aborted && !readerState.statisticsError && !readerState.localStatisticsError) {
          window.TransUI.feedback($("statisticsCacheUpdating"), "统计已刷新", "success");
        }
      }
    }
  }
}

function mergeStatisticsBooks(books, previousBooks) {
  const current = new Map(readerState.books.map(book => [book.id, book]));
  const pending = new Set([...readerState.progressRequests.keys()].map(key => key.split(":", 1)[0]));
  readerState.books = books.map(book => {
    const local = current.get(book.id);
    // A shelf return may still be saving progress while this GET is in flight.
    if (local && local.content_revision === book.content_revision
        && (pending.has(book.id) || local !== previousBooks.get(book.id))) {
      return { ...book, progress: local.progress, updated_at: local.updated_at, last_opened_at: local.last_opened_at };
    }
    return book;
  });
}

async function notifyAudioStatistics(bookId, action) {
  if (!bookId) return;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  const request = api(`/api/books/${bookId}/audio-statistics`, {
    method: "POST", keepalive: true, signal: controller.signal,
    body: JSON.stringify({ action, client: readerState.statisticsClient, sequence: ++readerState.statisticsEventSequence }),
  });
  readerState.statisticsRequests.add(request);
  try {
    await request;
    if (action !== "playing" && $("statisticsDialog").open) refreshAudioStatistics();
  } catch (_) {
    // Statistics must never interrupt playback or a completed cache operation.
  } finally {
    clearTimeout(timeout);
    readerState.statisticsRequests.delete(request);
  }
}

function syncListeningStatistics() {
  // All playback transitions use this hook, including media controls and natural
  // completion. Visibility alone is not a stop: locked-screen listening continues.
  const bookId = readerState.reading && !readerState.paused ? readerState.currentBookId : "";
  const previous = readerState.statisticsListeningBook;
  if (previous === bookId) return;
  readerState.statisticsListeningBook = bookId;
  if (previous) notifyAudioStatistics(previous, "stopped");
  if (bookId) notifyAudioStatistics(bookId, "playing");
}

function refreshLocalAudioStatistics() {
  readerState.localAudioStatistics = null;
  if ($("statisticsDialog").open) refreshAudioStatistics();
}

function renderStatistics() {
  const summary = $("statisticsSummary");
  const list = $("statisticsList");
  if (!summary || !list) return;
  const books = recentlyOpenedBooks();
  summary.textContent = `共 ${books.length} 本`;
  const snapshot = readerState.audioStatistics;
  const busy = !!readerState.statisticsController && (!snapshot?.ready || snapshot?.refreshing || readerState.statisticsManualRefresh)
    && !readerState.statisticsError && !readerState.localStatisticsError;
  const error = readerState.statisticsError || readerState.localStatisticsError;
  $("statisticsCacheStatusText").textContent = readerState.statisticsUpdatedAt
    ? `统计更新于 ${new Date(readerState.statisticsUpdatedAt).toLocaleTimeString("zh-CN", { hour12: false })}`
    : !busy && !error ? "缓存统计尚未就绪，请刷新" : "";
  const feedback = $("statisticsCacheUpdating");
  if (error) window.TransUI.feedback(feedback, error, "error");
  else if (busy) window.TransUI.feedback(feedback, snapshot?.refreshing
    ? `后台更新中（${Number.isFinite(snapshot.progress_percent) ? snapshot.progress_percent : 0}%）`
    : "正在读取统计…", "pending");
  else if (feedback.dataset.feedback !== "success") window.TransUI.feedback(feedback, "");
  const scrollTop = list.scrollTop;
  list.innerHTML = "";
  books.forEach((book) => {
    const progressPercent = bookProgressPercent(book);
    const audio = statisticsBookAudio(book);
    const savedLocal = readerState.localAudioStatistics?.get(book.id);
    const local = savedLocal?.content_revision === (book.content_revision || "") ? savedLocal : null;
    const fallback = readerState.statisticsError ? "读取失败" : snapshot?.refreshing ? "统计中…" : "待更新";
    const item = document.createElement("article");
    item.className = "statistics-book";
    item.innerHTML = `
      <div class="statistics-book-head">
        <strong>${escapeHtml(book.title)}</strong>
        <span>阅读 ${!Number.isFinite(book.progress?.percent) && progressPercent ? "约 " : ""}${progressPercent}%</span>
      </div>
      <div class="statistics-progress" role="progressbar" aria-label="${escapeAttribute(`${book.title} 阅读进度`)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progressPercent}">
        <i style="width: ${progressPercent}%"></i>
      </div>
      <div class="statistics-book-meta">
        <span>${escapeHtml(bookFormatPrefix(book) + formatProgress(book))}</span>
        <span>最近打开 ${escapeHtml(formatBookLastOpened(book))}</span>
      </div>
      <button class="statistics-audio" type="button" aria-label="${escapeAttribute(`管理《${book.title}》的音频缓存`)}">
        <span class="statistics-audio-head"><span>音频缓存</span><span>服务器覆盖 ${audioCoverageLabel(audio?.coverage_percent)}</span></span>
        ${statisticsAudioRow("临时缓存", audio?.temporary, fallback, true)}
        ${statisticsAudioRow("服务器固定", audio?.fixed, fallback)}
        ${statisticsAudioRow("本机下载", local, readerState.localStatisticsError || (readerState.statisticsController ? "读取中…" : "待刷新"))}
      </button>
    `;
    item.querySelector(".statistics-audio").addEventListener("click", () => {
      openOfflineCacheManager(book, "statisticsDialog");
    });
    readerHealth.attach(item, book);
    list.appendChild(item);
  });
  readerHealth.sync(books);
  list.scrollTop = scrollTop;
}

function renderManageBooks() {
  const list = $("manageBookList");
  if (!list) return;
  list.innerHTML = "";
  if (!readerState.books.length) {
    list.innerHTML = '<div class="manage-empty">暂无书籍</div>';
    return;
  }
  const managedBooks = filterLibraryBooks(readerState.books, "manageSearch").slice().sort((a, b) => (
    Number(b.created_at || 0) - Number(a.created_at || 0)
  ));
  if (!managedBooks.length) list.innerHTML = '<div class="manage-empty">没有匹配的书籍</div>';
  managedBooks.forEach((book) => {
    const hasToc = book.format === "txt" || book.format === "epub";
    const row = document.createElement("div");
    row.className = "manage-book-row";
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(book.title)}</strong>
        <span>${escapeHtml(bookFormatPrefix(book) + formatBookAuthor(book))} · ${formatProgress(book)}</span>
      </div>
      <div class="manage-book-actions">
        ${book.format === "txt" ? '<button type="button" data-action="clear-toc">清除目录</button>' : '<span class="manage-action-spacer"></span>'}
        ${hasToc ? '<button type="button" data-action="toc-edit">目录</button>' : '<span class="manage-action-spacer"></span>'}
        <button type="button" data-action="edit">编辑</button>
        <button type="button" data-action="reparse" ${readerState.reparseBusy ? "disabled" : ""}>重新解析</button>
        <button type="button" data-action="offline-cache">听书缓存</button>
        <button type="button" data-action="delete">删除</button>
      </div>
    `;
    row.querySelector('[data-action="edit"]').addEventListener("click", () => openBookMetadataEditor(book));
    row.querySelector('[data-action="toc-edit"]')?.addEventListener("click", () => openTocEditor(book));
    row.querySelector('[data-action="reparse"]').addEventListener("click", () => reparseBook(book));
    row.querySelector('[data-action="clear-toc"]')?.addEventListener("click", () => clearBookToc(book));
    row.querySelector('[data-action="offline-cache"]').addEventListener("click", () => openOfflineCacheManager(book));
    row.querySelector('[data-action="delete"]').addEventListener("click", () => openDeleteBookConfirm(book));
    list.appendChild(row);
  });
}

function showTocEditMessage(text, type = "") {
  const node = $("tocEditMessage");
  node.className = `reader-config-message ${type}`.trim();
  window.TransUI.feedback(node, text || "", type || "info");
}

function showTocLineMessage(text, type = "") {
  const node = $("tocLineMessage");
  node.className = `reader-config-message ${type}`.trim();
  window.TransUI.feedback(node, text || "", type || "info");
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

function setTocMutationBusy(busy) {
  readerState.tocMutationBusy = !!busy;
  $("closeTocEditBtn").disabled = !!busy;
  $("closeTocLineBtn").disabled = !!busy;
  $("tocLineSearch").disabled = !!busy;
  document.querySelectorAll("#tocEditList button, #tocLineList button").forEach((button) => {
    button.disabled = !!busy;
  });
}

function applyTocEditorData(data) {
  if (!data?.book) return;
  readerState.tocEditBook = data.book;
  readerState.tocEditChapters = data.chapters || [];
  readerState.books = readerState.books.map((book) => (
    book.id === data.book.id ? data.book : book
  ));
  renderBooks();
  renderTocEditor();
  if (readerState.tocMutationBusy) setTocMutationBusy(true);
}

async function openTocEditor(book) {
  if (!["txt", "epub"].includes(book.format)) return;
  const requestId = ++readerState.tocEditRequestId;
  readerState.tocEditBookId = book.id;
  readerState.tocEditBook = book;
  readerState.tocEditChapters = [];
  $("tocEditTitle").textContent = book.format === "epub" ? "EPUB 目录" : "TXT 目录编辑";
  showTocEditMessage("");
  try {
    const data = await api(`/api/books/${book.id}?inspect=1`);
    if (requestId !== readerState.tocEditRequestId || !$("manageDialog").open) return;
    applyTocEditorData(data);
    showTocEditMessage(
      data.book.format === "epub" ? "EPUB 目录由书籍文件定义，此处仅供查看" : ""
    );
  } catch (error) {
    if (requestId !== readerState.tocEditRequestId || !$("manageDialog").open) return;
    $("tocEditList").innerHTML = `<div class="manage-empty">${escapeHtml(error.message)}</div>`;
  }
  openReaderDialog($("tocEditDialog"));
}

async function refreshTocEditor(bookId = readerState.tocEditBookId) {
  if (!bookId) return;
  const data = await api(`/api/books/${bookId}?inspect=1`);
  applyTocEditorData(data);
  showTocEditMessage(
    data.book.format === "epub" ? "EPUB 目录由书籍文件定义，此处仅供查看" : ""
  );
}

function renderTocEditor() {
  const list = $("tocEditList");
  const chapters = readerState.tocEditChapters || [];
  if (!chapters.length) {
    list.innerHTML = '<div class="manage-empty">没有目录</div>';
    return;
  }
  list.innerHTML = "";
  const editable = readerState.tocEditBook?.format === "txt";
  chapters.forEach((chapter) => {
    const row = document.createElement("div");
    row.className = "toc-edit-row";
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(chapter.title)}</strong>
        <span>第 ${Number(chapter.index) + 1} 章 · ${Number(chapter.char_count || 0)} 字</span>
      </div>
      <div class="toc-edit-actions">
        ${editable ? '<button type="button" data-action="rename">改名</button>' : ""}
        ${editable ? '<button type="button" data-action="split">添加</button>' : ""}
        ${editable ? '<button type="button" data-action="delete">删除</button>' : ""}
      </div>
    `;
    row.querySelector('[data-action="rename"]')?.addEventListener("click", () => renameTxtChapter(chapter));
    row.querySelector('[data-action="split"]')?.addEventListener("click", () => openTocLineChooser(chapter));
    row.querySelector('[data-action="delete"]')?.addEventListener("click", () => deleteTxtChapterTitle(chapter));
    list.appendChild(row);
  });
}

async function renameTxtChapter(chapter) {
  const title = await window.TransUI.prompt("修改章节标题", chapter.title || "");
  if (title === null) return;
  const trimmed = title.trim();
  if (!trimmed) {
    showTocEditMessage("标题不能为空", "error");
    return;
  }
  try {
    showTocEditMessage("正在保存章节标题…", "pending");
    await api(`/api/books/${readerState.tocEditBookId}/chapters/${chapter.index}/title`, {
      method: "PATCH",
      body: JSON.stringify({ title: trimmed }),
    });
    await refreshTocEditor();
    if (readerState.currentBookId === readerState.tocEditBookId) await openBook(readerState.currentBookId, readerState.currentChapter, readerState.currentSentence);
    showTocEditMessage("标题已更新", "success");
  } catch (error) {
    showTocEditMessage(error.message, "error");
  }
}

async function deleteTxtChapterTitle(chapter) {
  if (readerState.tocMutationBusy) return;
  const confirmed = await requestActionConfirmation({
    title: "删除章节标题",
    message: `确定删除“${chapter.title}”吗？正文会合并到相邻章节。`,
    confirmLabel: "确认删除",
    danger: true,
  });
  if (!confirmed) return;
  const bookId = readerState.tocEditBookId;
  setTocMutationBusy(true);
  showTocEditMessage(`正在删除章节标题“${chapter.title}”…`);
  try {
    const data = await api(`/api/books/${bookId}/chapters/${chapter.index}/title`, { method: "DELETE" });
    applyTocEditorData(data);
    showTocEditMessage("标题已删除，正在清理本机离线缓存…");
    await discardLocalOfflineBook(bookId);
    if (readerState.currentBookId === bookId) {
      showTocEditMessage("正在刷新当前阅读内容…");
      await openBook(bookId, Math.max(0, Math.min(readerState.currentChapter, readerState.tocEditChapters.length - 1)), 0);
    }
    showTocEditMessage("标题已删除", "success");
  } catch (error) {
    showTocEditMessage(error.message, "error");
  } finally {
    setTocMutationBusy(false);
  }
}

async function openTocLineChooser(chapter) {
  readerState.tocLineChapter = chapter;
  readerState.tocLineRows = [];
  $("tocLineSearch").value = "";
  showTocLineMessage("");
  $("tocLineList").innerHTML = '<div class="manage-empty">正在加载章节内容</div>';
  openReaderDialog($("tocLineDialog"));
  try {
    const data = await api(`/api/books/${readerState.tocEditBookId}/chapters/${chapter.index}/lines`);
    readerState.tocLineRows = data.lines || [];
    renderTocLineRows();
  } catch (error) {
    $("tocLineList").innerHTML = `<div class="manage-empty">${escapeHtml(error.message)}</div>`;
  }
}

function renderTocLineRows() {
  const list = $("tocLineList");
  const keyword = $("tocLineSearch").value.trim().toLowerCase();
  const rows = (readerState.tocLineRows || []).filter((line) => (
    !keyword || String(line.text || "").toLowerCase().includes(keyword)
  ));
  if (!rows.length) {
    list.innerHTML = '<div class="manage-empty">没有匹配的行</div>';
    return;
  }
  list.innerHTML = "";
  rows.slice(0, 1200).forEach((line) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = `toc-line-row ${line.candidate ? "candidate" : ""}`;
    button.innerHTML = `<span>${Number(line.index) + 1}</span><strong>${escapeHtml(line.text)}</strong>`;
    button.addEventListener("click", () => splitTxtChapterAtLine(line));
    list.appendChild(button);
  });
  if (rows.length > 1200) {
    const note = document.createElement("div");
    note.className = "manage-empty";
    note.textContent = `还有 ${rows.length - 1200} 行未显示，请搜索缩小范围`;
    list.appendChild(note);
  }
}

async function splitTxtChapterAtLine(line) {
  const chapter = readerState.tocLineChapter;
  if (!chapter || readerState.tocMutationBusy) return;
  const confirmed = await requestActionConfirmation({
    title: "添加章节标题",
    message: `确定将“${line.text}”设为章节标题吗？章节结构可能随之调整。`,
    confirmLabel: "确认添加",
  });
  if (!confirmed) return;
  const bookId = readerState.tocEditBookId;
  setTocMutationBusy(true);
  showTocLineMessage(`正在添加章节标题“${line.text}”…`);
  try {
    const data = await api(`/api/books/${bookId}/chapters/${chapter.index}/split`, {
      method: "POST",
      body: JSON.stringify({ line_index: line.index, title: line.text }),
    });
    applyTocEditorData(data);
    $("tocLineDialog").close();
    showTocEditMessage("标题已添加，正在清理本机离线缓存…");
    await discardLocalOfflineBook(bookId);
    if (readerState.currentBookId === bookId) {
      showTocEditMessage("正在刷新当前阅读内容…");
      await openBook(bookId, chapter.index, 0);
    }
    showTocEditMessage("标题已添加", "success");
  } catch (error) {
    if ($("tocLineDialog").open) showTocLineMessage(error.message, "error");
    else showTocEditMessage(error.message, "error");
  } finally {
    setTocMutationBusy(false);
  }
}

function showBookMetadataMessage(text, type = "") {
  const message = $("bookMetadataMessage");
  message.className = `reader-config-message ${type}`.trim();
  window.TransUI.feedback(message, text || "", type || "info");
}

function openBookMetadataEditor(book) {
  readerState.metadataEditBookId = book.id;
  readerLibrary.edit(book);
  $("editTxtLink").hidden = book.format !== "txt";
  $("editTxtLink").href = `/reader/books/${encodeURIComponent(book.id)}/edit`;
  $("bookTitleInput").value = book.title || "";
  $("bookAuthorInput").value = book.author || "";
  showBookMetadataMessage("");
  openReaderDialog($("bookMetadataDialog"));
}

async function saveBookMetadata(event) {
  event.preventDefault();
  const bookId = readerState.metadataEditBookId;
  if (!bookId) return;
  const trimmedTitle = $("bookTitleInput").value.trim();
  if (!trimmedTitle) {
    showBookMetadataMessage("书名不能为空", "error");
    return;
  }
  const trimmedAuthor = $("bookAuthorInput").value.trim();
  const session = readerLibrary.session();
  readerLibrary.saving(true);
  showBookMetadataMessage("正在保存…", "pending");
  try {
    const data = await api(`/api/books/${bookId}`, {
      method: "PATCH",
      body: JSON.stringify(readerLibrary.payload(trimmedTitle, trimmedAuthor)),
    });
    readerState.books = readerState.books.map((item) => (item.id === bookId ? data.book : item));
    if (readerState.currentBookId === bookId && readerState.currentBook) {
      readerState.currentBook.title = data.book.title;
      readerState.currentBook.author = data.book.author;
      setStatus(data.book.title);
    }
    renderBooks();
    if (session !== readerLibrary.session()) return;
    readerLibrary.edit(data.book);
    $("bookTitleInput").value = data.book.title || "";
    $("bookAuthorInput").value = data.book.author || "";
    showBookMetadataMessage("书籍信息已保存", "success");
  } catch (error) {
    if (session === readerLibrary.session()) showBookMetadataMessage(error.message, "error");
  } finally {
    if (session === readerLibrary.session()) readerLibrary.saving(false);
  }
}

function showDeleteBookConfirmMessage(message, type = "") {
  const node = $("deleteBookConfirmMessage");
  node.textContent = message || "";
  node.className = `reader-config-message compact-confirm-message ${type}`.trim();
}

function openDeleteBookConfirm(book) {
  const overlay = $("deleteBookConfirmDialog");
  if (!book?.id || readerState.deleteBookBusy || !overlay.hidden) return;
  const manageDialog = $("manageDialog");
  const parentPanel = manageDialog.querySelector(":scope > .dialog-panel");
  readerState.deleteBookTarget = book;
  readerState.deleteBookFocus = document.activeElement;
  readerState.deleteBookParentPanel = parentPanel;
  const confirmButton = $("confirmDeleteBookBtn");
  const cancelButton = $("cancelDeleteBookBtn");
  confirmButton.hidden = false;
  confirmButton.disabled = false;
  confirmButton.textContent = "确认删除";
  cancelButton.disabled = false;
  cancelButton.textContent = "取消";
  showDeleteBookConfirmMessage(
    `确定删除《${book.title || "未命名书籍"}》吗？书籍、随手记、书签、固定缓存和当前浏览器缓存都会删除，且无法恢复。`,
  );
  parentPanel.inert = true;
  manageDialog.appendChild(overlay);
  overlay.hidden = false;
  window.setTimeout(() => confirmButton.focus({ preventScroll: true }), 0);
}

function closeDeleteBookConfirm() {
  if (readerState.deleteBookBusy) return;
  const overlay = $("deleteBookConfirmDialog");
  const previousFocus = readerState.deleteBookFocus;
  if (readerState.deleteBookParentPanel) readerState.deleteBookParentPanel.inert = false;
  readerState.deleteBookTarget = null;
  readerState.deleteBookFocus = null;
  readerState.deleteBookParentPanel = null;
  overlay.hidden = true;
  document.body.appendChild(overlay);
  if (previousFocus?.isConnected) {
    window.setTimeout(() => previousFocus.focus({ preventScroll: true }), 0);
  }
}

async function confirmDeleteBook() {
  const book = readerState.deleteBookTarget;
  if (!book?.id || readerState.deleteBookBusy) return;
  const confirmButton = $("confirmDeleteBookBtn");
  const cancelButton = $("cancelDeleteBookBtn");
  readerState.deleteBookBusy = true;
  confirmButton.disabled = true;
  confirmButton.textContent = "删除中…";
  cancelButton.disabled = true;
  showDeleteBookConfirmMessage(`正在删除《${book.title || "未命名书籍"}》及服务器缓存…`);
  try {
    await api(`/api/books/${book.id}`, { method: "DELETE" });
    readerNotes.discard(book.id);
    const deletedCurrentBook = readerState.currentBookId === book.id;
    readerState.books = readerState.books.filter((item) => item.id !== book.id);
    renderBooks();
    if (deletedCurrentBook) {
      readerState.navigationRequest += 1;
      stopListening(false);
      window.clearTimeout(readerState.saveTimer);
      readerState.saveTimer = null;
      readerState.currentBookId = "";
      readerState.currentBook = null;
    }
    showDeleteBookConfirmMessage("服务器书籍已删除，正在清理本机缓存…");
    try {
      await deleteLocalOfflineBook(book.id);
    } catch (error) {
      readerState.deleteBookBusy = false;
      confirmButton.hidden = true;
      cancelButton.disabled = false;
      cancelButton.textContent = "关闭";
      showDeleteBookConfirmMessage(
        `书籍已删除，但本机缓存清理失败：${error.message}`,
        "error",
      );
      setUploadMessage("书籍已删除，本机缓存清理失败", "error");
      if (deletedCurrentBook) {
        if (window.history.state?.readerView === "book") window.history.back();
        else showShelfView();
      }
      return;
    }
    readerState.deleteBookBusy = false;
    showDeleteBookConfirmMessage("删除成功", "success");
    closeDeleteBookConfirm();
    setUploadMessage(`已删除：《${book.title || "未命名书籍"}》`, "success");
    if (deletedCurrentBook) {
      if (window.history.state?.readerView === "book") window.history.back();
      else showShelfView();
    }
  } catch (error) {
    readerState.deleteBookBusy = false;
    confirmButton.disabled = false;
    confirmButton.textContent = "重新删除";
    cancelButton.disabled = false;
    showDeleteBookConfirmMessage(error.message, "error");
    setUploadMessage(error.message, "error");
  }
}

function setReparseBusy(busy) {
  readerState.reparseBusy = busy;
  $("reparseProgress").hidden = !busy;
  document.querySelectorAll('[data-action="reparse"]').forEach((button) => {
    button.disabled = busy;
  });
}

async function reparseBook(book) {
  if (readerState.reparseBusy) return;
  const confirmed = await requestActionConfirmation({
    title: "重新解析书籍",
    message: `确定重新解析《${book.title || "未命名书籍"}》吗？旧章节缓存会被清除。`,
    confirmLabel: "确认解析",
    danger: true,
  });
  if (!confirmed || readerState.reparseBusy) return;
  setReparseBusy(true);
  try {
    setUploadMessage("正在重新解析书籍");
    const data = await api(`/api/books/${book.id}/reparse`, { method: "POST", body: "{}" });
    await discardLocalOfflineBook(book.id);
    readerState.books = readerState.books.map((item) => (item.id === book.id ? data.book : item));
    if (readerState.currentBookId === book.id) {
      await openBook(book.id, data.book.progress?.chapter || 0, data.book.progress?.sentence || 0);
    } else {
      renderBooks();
    }
    setUploadMessage("重新解析完成", "success");
  } catch (error) {
    setUploadMessage(error.message, "error");
  } finally {
    setReparseBusy(false);
  }
}

async function clearBookToc(book) {
  const confirmed = await requestActionConfirmation({
    title: "清除 TXT 目录",
    message: `确定清除《${book.title || "未命名书籍"}》的目录信息吗？清除后会作为一整章显示。`,
    confirmLabel: "确认清除",
    danger: true,
  });
  if (!confirmed) return;
  try {
    setUploadMessage("正在清除目录信息");
    const data = await api(`/api/books/${book.id}/clear-toc`, { method: "POST", body: "{}" });
    await discardLocalOfflineBook(book.id);
    readerState.books = readerState.books.map((item) => (item.id === book.id ? data.book : item));
    if (readerState.currentBookId === book.id) {
      await openBook(book.id, 0, 0);
    } else {
      renderBooks();
    }
    setUploadMessage("目录信息已清除", "success");
  } catch (error) {
    setUploadMessage(error.message, "error");
  }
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

async function uploadBook(event) {
  event.preventDefault();
  if (activeImportCount() >= 2) {
    setUploadMessage("已有 2 本书正在导入，请等待至少一本完成", "error");
    return;
  }
  const formEl = event.currentTarget;
  const fileInput = formEl.querySelector('input[type="file"]');
  const file = fileInput.files[0];
  if (!file) {
    setUploadMessage("请先选择一本 TXT、EPUB 或 PDF", "error");
    return;
  }
  const form = new FormData();
  form.append("book", file);
  const drop = formEl.querySelector(".upload-drop");
  const localJobId = `local-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  readerState.localImportJobs.unshift({
    id: localJobId,
    name: file.name,
    status: "uploading",
    message: "正在上传",
    error: "",
    progress: 0,
    updated_at: Date.now() / 1000,
  });
  renderImportJobs();
  drop.classList.add("loading");
  setStatus("正在导入");
  showUploadProgress(0);
  setUploadMessage(`正在上传：${file.name}`);
  try {
    const data = await uploadWithProgress("/api/books", form, (percent) => {
      const waitingForServer = percent >= 100;
      readerState.localImportJobs = readerState.localImportJobs.map((job) => (
        job.id === localJobId
          ? {
              ...job,
              status: waitingForServer ? "receiving" : "uploading",
              message: waitingForServer ? "等待服务器接收" : "正在上传",
              progress: percent,
              updated_at: Date.now() / 1000,
            }
          : job
      ));
      renderImportJobs();
      showUploadProgress(percent);
      setUploadMessage(waitingForServer ? "浏览器上传完成，等待服务器接收" : `正在上传：${percent}%`);
      if (waitingForServer) showUploadParsing();
    });
    showUploadParsing();
    fileInput.value = "";
    $("selectedFileName").textContent = "TXT / EPUB / PDF，最大 50MB";
    if (data.job) {
      readerState.localImportJobs = readerState.localImportJobs.map((job) => (
        job.id === localJobId ? { ...job, status: "parsing", progress: 100, server_id: data.job.id, updated_at: Date.now() / 1000 } : job
      ));
      const job = data.job;
      readerState.importJobs = [job, ...readerState.importJobs.filter((item) => item.id !== job.id)];
      renderImportJobs();
      startImportPolling();
      if (job.status === "done") {
        setStatus("导入完成");
        setUploadMessage("导入完成", "success", 0);
        await loadBooks();
      } else if (job.status === "error") {
        setUploadMessage(job.error || "导入失败", "error");
      } else {
        setStatus("正在解析");
        setUploadMessage(`正在导入：${job.name}`, "pending");
      }
    } else if (data.book) {
      await loadBooks();
      setStatus("导入完成");
      setUploadMessage(`已导入：《${data.book.title}》`, "success", 0);
    }
  } catch (error) {
    readerState.localImportJobs = readerState.localImportJobs.map((job) => (
      job.id === localJobId ? { ...job, status: "error", error: error.message, updated_at: Date.now() / 1000 } : job
    ));
    renderImportJobs();
    setStatus(error.message);
    setUploadMessage(error.message, "error");
  } finally {
    drop.classList.remove("loading");
    window.setTimeout(hideUploadProgress, 900);
  }
}

async function openBook(bookId, chapter = 0, sentence = 0, addHistory = true, latestProgress = false) {
  const navigationRequest = ++readerState.navigationRequest;
  const openedFromShelf = !$("shelfView").hidden;
  flushPendingProgress();
  stopListening(false);
  window.clearTimeout(readerState.saveTimer);
  readerState.saveTimer = null;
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
  readerState.currentBookId = "";
  readerState.currentBook = null;
  $("underlineSelection").hidden = true;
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
  const isCurrent = () => readerState.currentBookId === bookId && navigationRequest === readerState.navigationRequest;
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
  const selection = getSelection();
  if (selection && !selection.isCollapsed) {
    if (!isDoubleTap || event.detail !== 2) return;
    selection.removeAllRanges();
  }
  readerState.lastSentenceTapIndex = normalizedIndex;
  readerState.lastSentenceTapAt = now;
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

const PLAYBACK_DIAGNOSTIC_KEY = "transPlaybackDiagnostics";
const PLAYBACK_DIAGNOSTIC_EVENTS = new Set([
  "start", "playing", "ended", "waiting", "stalled", "pause", "stop", "user_pause", "user_resume",
  "sleep_due", "sleep_stop", "hidden", "visible", "pagehide", "freeze", "resume", "buffer_wait",
  "buffer_ready", "buffer_error", "play_error", "media_error", "heartbeat",
]);
function validPlaybackEvent(entry) {
  if (!entry || typeof entry !== "object" || !PLAYBACK_DIAGNOSTIC_EVENTS.has(entry.event)) return false;
  const book = entry.book === undefined ? "" : entry.book;
  if (typeof book !== "string" || (book && !/^[0-9a-f]{32}$/.test(book))) return false;
  return ["at", "chapter", "sentence", "position", "buffer_seconds", "ready_state", "network_state",
    "rate", "sleep_left", "media_error"].every((key) => {
    const value = entry[key] === undefined ? 0 : entry[key];
    return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1e14;
  });
}
let playbackEvents = [];
let playbackEventFlushTimer = null;
let playbackEventSending = null;
let playbackEventUploadError = "";
let playbackHeartbeatAt = 0;
try {
  const saved = JSON.parse(window.localStorage.getItem(PLAYBACK_DIAGNOSTIC_KEY) || "[]");
  if (Array.isArray(saved)) playbackEvents = saved.filter(validPlaybackEvent).slice(-48);
} catch { /* Diagnostics must never prevent playback. */ }

function persistPlaybackEvents() {
  try { window.localStorage.setItem(PLAYBACK_DIAGNOSTIC_KEY, JSON.stringify(playbackEvents)); } catch { /* Storage is optional. */ }
}

function recordPlaybackEvent(event, error = null) {
  const audio = readerState.ttsAudio;
  const number = (value) => Number.isFinite(Number(value)) ? Math.max(0, Number(value)) : 0;
  playbackEvents.push({
    event, at: Date.now(), book: readerState.currentBookId || "",
    transport: readerState.ttsStream?.transport || "",
    chapter: number(readerState.currentChapter), sentence: number(readerState.currentSentence),
    position: number(audio?.currentTime), ready_state: number(audio?.readyState),
    network_state: number(audio?.networkState), media_error: number(audio?.error?.code),
    buffer_seconds: number(audio?.buffered.length
      ? audio.buffered.end(audio.buffered.length - 1) - audio.currentTime : 0), rate: number(readerState.playbackRate),
    sleep_left: Math.max(0, (readerState.sleepDeadline || 0) - Date.now()) / 1000,
    sleep_pending: !!readerState.sleepPausePending, hidden: document.visibilityState !== "visible",
    paused: !!audio?.paused, reading: !!readerState.reading,
    error: error?.name || "",
  });
  playbackEvents = playbackEvents.slice(-48);
  persistPlaybackEvents();
  const urgent = ["play_error", "media_error", "buffer_error", "stop", "sleep_stop", "hidden", "visible", "pagehide", "freeze"].includes(event);
  if (urgent) flushPlaybackEvents();
  else if (!playbackEventFlushTimer) playbackEventFlushTimer = window.setTimeout(flushPlaybackEvents, 10000);
}

async function flushPlaybackEvents() {
  window.clearTimeout(playbackEventFlushTimer);
  playbackEventFlushTimer = null;
  if (playbackEventSending) {
    // A background request may still be pending when the page becomes visible.
    if (Date.now() - playbackEventSending.started >= 8000) {
      playbackEventSending.retryImmediately = document.visibilityState === "visible";
      playbackEventSending.cancel();
    }
    return;
  }
  if (!playbackEvents.length) return;
  const batch = playbackEvents.slice(0, 12);
  const controller = new AbortController();
  const sending = { started: Date.now(), retryImmediately: false };
  const expired = new Promise((_, reject) => {
    sending.cancel = () => {
      reject(new Error("播放诊断上传超时"));
      controller.abort();
    };
  });
  playbackEventSending = sending;
  const timeout = window.setTimeout(sending.cancel, 8000);
  let failed = false;
  try {
    const upload = async () => {
      const response = await fetch("/api/reader/playback-events", {
        method: "POST", credentials: "same-origin", keepalive: true, signal: controller.signal,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF_TOKEN },
        body: JSON.stringify({ events: batch }),
      });
      if (!response.ok) throw new Error(`播放诊断上传失败：HTTP ${response.status}`);
      const result = await response.json();
      if (result.ok !== true) throw new Error("播放诊断响应无效");
    };
    // Abort alone does not guarantee a suspended fetch settles promptly.
    await Promise.race([upload(), expired]);
    playbackEvents = playbackEvents.filter((entry) => !batch.includes(entry));
    persistPlaybackEvents();
    playbackEventUploadError = "";
  } catch (error) {
    failed = true;
    const message = error.message || "播放诊断上传失败";
    if (message !== playbackEventUploadError) console.warn(message);
    playbackEventUploadError = message;
  } finally {
    window.clearTimeout(timeout);
    playbackEventSending = null;
    if (playbackEvents.length && !playbackEventFlushTimer) {
      const delay = sending.retryImmediately ? 0 : failed ? 30000 : 10000;
      playbackEventFlushTimer = window.setTimeout(flushPlaybackEvents, delay);
    }
  }
}

function startPlaybackDiagnostics() {
  window.clearInterval(readerState.ttsDiagnosticTimer);
  playbackHeartbeatAt = Date.now();
  readerState.ttsDiagnosticTimer = window.setInterval(() => {
    if (!readerState.reading || readerState.paused) return;
    if (Date.now() - playbackHeartbeatAt >= 30000) {
      recordPlaybackEvent("heartbeat");
      playbackHeartbeatAt = Date.now();
    }
    pumpContinuousListening();
  }, 10000);
}

function setListenStatus(text) {
  const status = $("listenStatus");
  if (!status) return;
  const message = text || "点击句子可从该句开始读";
  status.textContent = message;
  status.title = message;
}

function audioErrorMessage(audio) {
  const code = audio?.error?.code;
  const messages = {
    1: "音频播放被中止",
    2: "音频网络加载失败",
    3: "音频解码失败",
    4: "浏览器不支持该音频格式",
  };
  return messages[code] || "音频播放失败";
}

function updateListenButtons() {
  syncListeningStatistics();
  const pauseButton = $("listenPauseBtn");
  pauseButton.classList.toggle("active", readerState.paused);
  pauseButton.textContent = readerState.paused ? "继续" : "暂停";
}

function applyAudioPlaybackRate(audio) {
  if (!audio) return;
  const rate = Math.max(0.8, Math.min(Number(readerState.playbackRate) || 1, 2));
  audio.defaultPlaybackRate = rate;
  audio.playbackRate = rate;
}

function updatePlaybackRate() {
  const selectedRate = Number($("playbackRateSelect").value);
  readerState.playbackRate = [0.8, 1, 1.2, 1.5, 2].includes(selectedRate) ? selectedRate : 1;
  $("playbackRateSelect").value = String(readerState.playbackRate);
  window.localStorage.setItem("readerPlaybackRate", String(readerState.playbackRate));
  applyAudioPlaybackRate(readerState.ttsAudio);
  pumpContinuousListening();
  if (readerState.sleepPausePending) scheduleSleepBoundaryPause();
}

function ttsReady(config = readerState.ttsConfig || {}) {
  return !!config.enabled && !!config.api_key_configured;
}

function formatCountdown(ms) {
  const totalSeconds = Math.max(0, Math.ceil(ms / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

function updateSleepTimerButton() {
  const button = $("sleepTimerBtn");
  if (!button) return;
  if (readerState.sleepChapter != null) {
    button.textContent = "本章后停";
    button.classList.add("active");
    return;
  }
  if (readerState.sleepPausePending) {
    button.textContent = "本句后停";
    button.classList.add("active");
    return;
  }
  if (readerState.sleepDeadline) {
    button.textContent = formatCountdown(readerState.sleepDeadline - Date.now());
    button.classList.add("active");
    return;
  }
  button.textContent = "定时";
  button.classList.remove("active");
}

function clearSleepTimer(resetInput = false, chapter = null) {
  readerState.sleepChapter = chapter;
  window.clearTimeout(readerState.sleepTimerId);
  window.clearInterval(readerState.sleepCountdownId);
  window.clearTimeout(readerState.sleepBoundaryTimerId);
  stopSleepFade();
  readerState.sleepTimerId = null;
  readerState.sleepBoundaryTimerId = null;
  readerState.sleepCountdownId = null;
  readerState.sleepDeadline = 0;
  readerState.sleepPausePending = false;
  readerState.sleepFadeStarted = false;
  readerState.sleepPauseTarget = null;
  if (readerState.ttsAudio) readerState.ttsAudio.volume = 1;
  if (resetInput && $("sleepCustomMinutes")) $("sleepCustomMinutes").value = "";
  updateSleepTimerButton();
  pumpContinuousListening();
}

function armSleepPause() {
  recordPlaybackEvent("sleep_due");
  window.clearTimeout(readerState.sleepTimerId);
  window.clearInterval(readerState.sleepCountdownId);
  readerState.sleepTimerId = null;
  readerState.sleepCountdownId = null;
  readerState.sleepDeadline = 0;
  readerState.sleepPausePending = true;
  readerState.sleepFadeStarted = false;
  setSleepPauseTargetForCurrentAudio();
  updateSleepTimerButton();
  setListenStatus("定时已到，本句读完后暂停");
}

function scheduleSleepTimer(minutes) {
  const normalized = Math.max(0, Math.min(Number(minutes || 0), 480));
  clearSleepTimer(false);
  if (!normalized) {
    setListenStatus(ttsReady() ? "定时已取消" : "听书未启用");
    return;
  }
  readerState.sleepDeadline = Date.now() + normalized * 60 * 1000;
  readerState.sleepTimerId = window.setTimeout(armSleepPause, normalized * 60 * 1000);
  readerState.sleepCountdownId = window.setInterval(updateSleepTimerButton, 1000);
  updateSleepTimerButton();
  setListenStatus(`${normalized} 分钟后自动暂停`);
  pumpContinuousListening();
}

function openSleepTimerDialog() {
  $("sleepCustomMinutes").value = "";
  openReaderDialog($("sleepTimerDialog"));
}

function applyCustomSleepTimer() {
  const minutes = Number($("sleepCustomMinutes").value || 0);
  scheduleSleepTimer(minutes);
  $("sleepTimerDialog").close();
}

function stopSleepFade(resetVolume = true) {
  window.clearInterval(readerState.sleepFadeTimerId);
  readerState.sleepFadeTimerId = null;
  readerState.sleepFadeStarted = false;
  if (resetVolume && readerState.ttsAudio) readerState.ttsAudio.volume = 1;
}

function startSleepFadeIfNeeded(audio, stopAt = audio?.duration) {
  if (!canAdjustMediaVolume()
    || !readerState.sleepPausePending
    || readerState.sleepFadeStarted
    || !audio
    || !Number.isFinite(Number(stopAt))) return;
  const endTime = Number(stopAt);
  const fadeDistance = endTime - audio.currentTime;
  const rate = Math.max(0.8, Math.min(Number(audio.playbackRate) || 1, 2));
  if (fadeDistance <= 0 || fadeDistance / rate > TTS_SLEEP_FADE_SECONDS + 0.2
    || audio.volume <= 0.05) return;
  // Start at the current volume, even when only a short sentence remains.
  // Media time keeps buffering and playback-rate changes from causing jumps.
  const startVolume = audio.volume;
  readerState.sleepFadeStarted = true;
  readerState.sleepFadeTimerId = window.setInterval(() => {
    if (!readerState.sleepPausePending || audio.paused || audio.ended || readerState.ttsAudio !== audio) {
      stopSleepFade(false);
      return;
    }
    const fraction = Math.max(0, Math.min(1, (endTime - audio.currentTime) / fadeDistance));
    audio.volume = Math.min(audio.volume, Math.max(0.05, startVolume * fraction));
    if (audio.volume <= 0.05) stopSleepFade(false);
  }, 50);
}

function finishSleepPause(index) {
  recordPlaybackEvent("sleep_stop");
  const finishedChapter = readerState.currentChapter;
  const currentBookId = readerState.currentBookId;
  const nextIndex = nextReadableSentenceIndex(Number(index) + 1);
  if (readerState.sleepChapter != null && finishedChapter + 1 === readerState.chapters.length) readerState.chapterComplete = true;
  if (nextIndex >= 0) highlightSentence(nextIndex, false);
  saveProgressSoon();
  stopListening(false);
  readerState.paused = true;
  updateListenButtons();
  setMediaSessionPlaybackState("paused");
  setListenStatus("定时已暂停");
  if (nextIndex < 0 && finishedChapter + 1 < readerState.chapters.length) {
    window.setTimeout(async () => {
      if (readerState.reading
        || readerState.currentBookId !== currentBookId
        || readerState.currentChapter !== finishedChapter) return;
      try {
        if (!await loadChapter(finishedChapter + 1, 0)) return;
        const firstIndex = nextReadableSentenceIndex(0);
        if (firstIndex >= 0) highlightSentence(firstIndex, false);
        readerState.progressSentence = readerState.currentSentence;
        readerState.progressFollowsAudio = true;
        setListenStatus("定时已暂停｜下次从下一章开始");
      } catch (error) {
        setListenStatus(error.message || "下一章准备失败，下次播放时重试");
      }
    }, 0);
  }
}

function sentenceText(index) {
  const sentence = readerState.sentences.find((item) => Number(item.index) === Number(index));
  return sentence?.tts_text ?? sentence?.text ?? "";
}

function hasReadableText(text) {
  return /[A-Za-z0-9\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]/.test(text || "");
}

function nextReadableSentenceIndex(startIndex) {
  const normalizedStart = Number(startIndex);
  if (!Number.isFinite(normalizedStart) || normalizedStart < 0) return -1;
  for (let index = Math.max(0, normalizedStart); index < readerState.sentences.length; index += 1) {
    if (hasReadableText(sentenceText(index))) return index;
  }
  return -1;
}

function normalizedPackManifest(raw, blob, textByIndex, expected = {}) {
  const packKey = String(raw.pack_key || raw.packKey || "");
  const chapterIndex = Number(raw.chapter_index ?? raw.chapterIndex);
  const segments = (raw.segments || []).map((segment) => ({
    chapterIndex,
    index: Number(segment.index),
    start: Number(segment.start),
    end: Number(segment.end),
    text: normalizedOfflineTtsText(segment.text),
  }));
  const schemaVersion = Number(raw.schema_version ?? raw.schemaVersion ?? 0);
  const kind = String(raw.kind || "chapter");
  const duration = Number(raw.duration);
  const sentenceCount = Number(raw.sentence_count ?? raw.sentenceCount);
  const startSentenceIndex = Number(raw.start_sentence_index ?? raw.startSentenceIndex);
  const endSentenceIndex = Number(raw.end_sentence_index ?? raw.endSentenceIndex);
  const format = String(raw.format || "").toLowerCase();
  const chapterHash = String(raw.chapter_hash ?? raw.chapterHash ?? "");
  const nextStartSentenceIndexes = [...new Set(
    (raw.next_start_sentence_indexes || raw.nextStartSentenceIndexes || []).map(Number),
  )];
  const hasRemainingPackCount = raw.remaining_pack_count !== undefined
    || raw.remainingPackCount !== undefined;
  const remainingPackCount = hasRemainingPackCount
    ? Number(raw.remaining_pack_count ?? raw.remainingPackCount)
    : null;
  const blobSize = Number(blob?.size) || 0;
  const firstSegment = segments[0];
  const lastSegment = segments[segments.length - 1];
  if (schemaVersion !== TTS_PACK_SCHEMA_VERSION
    || kind !== "chapter"
    || !/^[0-9a-f]{64}$/.test(packKey)
    || !Number.isInteger(chapterIndex)
    || chapterIndex < 0
    || !/^[0-9a-f]{64}$/.test(chapterHash)
    || format !== "m4a"
    || blobSize <= 0
    || blobSize > TTS_MAX_PACK_BYTES
    || !Number.isFinite(duration)
    || duration < 5
    || !validPackSegments(segments)
    || sentenceCount !== segments.length
    || startSentenceIndex !== Number(firstSegment?.index)
    || endSentenceIndex !== Number(lastSegment?.index)
    || Math.abs(Number(lastSegment?.end) - duration) > 0.15
    || nextStartSentenceIndexes.some((index) => (
      !Number.isInteger(index)
      || index <= endSentenceIndex
      || (textByIndex && !textByIndex.has(index))
    ))
    || (remainingPackCount !== null && (
      !Number.isInteger(remainingPackCount)
      || remainingPackCount < nextStartSentenceIndexes.length
    ))) {
    throw new Error("播放包时间轴无效");
  }
  if (textByIndex && !segments.every((segment) => textByIndex.get(segment.index) === segment.text)) {
    throw new Error("播放包与当前章节内容不一致，请重新生成");
  }
  const manifestBookId = String(raw.book_id ?? raw.bookId ?? "");
  const manifestProfileKey = String(raw.profile_key ?? raw.profileKey ?? "");
  if ((expected.bookId && manifestBookId !== String(expected.bookId))
    || (Number.isFinite(Number(expected.chapterIndex)) && chapterIndex !== Number(expected.chapterIndex))
    || (expected.profileKey && manifestProfileKey !== String(expected.profileKey))
    || (expected.chapterHash && chapterHash !== String(expected.chapterHash))) {
    throw new Error("播放包身份不一致，请重新生成");
  }
  return {
    packKey,
    kind,
    schemaVersion,
    bookId: manifestBookId,
    profileKey: manifestProfileKey,
    chapterIndex,
    chapterHash,
    startSentenceIndex,
    endSentenceIndex,
    sentenceCount,
    duration,
    size: blobSize,
    format,
    segments,
    nextStartSentenceIndexes,
    remainingPackCount,
  };
}

async function fetchPackBlob(url, signal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  if (signal?.aborted) abort();
  const timeout = window.setTimeout(abort, TTS_AUDIO_READY_TIMEOUT_MS);
  try {
    const response = await fetch(url, { credentials: "same-origin", signal: controller.signal });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      const error = new Error(data.error || `播放包下载失败：${response.status}`);
      error.status = response.status;
      throw error;
    }
    const blob = await response.blob();
    if (!blob.size || blob.size > TTS_MAX_PACK_BYTES) {
      throw new Error("播放包音频大小无效");
    }
    return blob;
  } finally {
    window.clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

function scheduleSleepBoundaryPause() {
  window.clearTimeout(readerState.sleepBoundaryTimerId);
  readerState.sleepBoundaryTimerId = null;
  const audio = readerState.ttsAudio;
  const target = readerState.sleepPauseTarget;
  if (!readerState.sleepPausePending || !audio || audio.paused || !target || !Number.isFinite(Number(target.time))) return;
  const rate = Math.max(0.8, Math.min(Number(audio.playbackRate) || 1, 2));
  const delay = Math.max(0, (Number(target.time) - audio.currentTime) / rate * 1000);
  readerState.sleepBoundaryTimerId = window.setTimeout(() => {
    if (!readerState.sleepPausePending || readerState.ttsAudio !== audio || readerState.sleepPauseTarget !== target || audio.paused) return;
    if (audio.currentTime < Number(target.time) - 0.03) {
      scheduleSleepBoundaryPause();
      return;
    }
    if (readerState.ttsStream) finishListeningSleep(readerState.ttsStream, target);
  }, delay);
}

function setSleepPauseTargetForCurrentAudio() {
  const audio = readerState.ttsAudio;
  if (!audio) {
    readerState.sleepPauseTarget = null;
    return;
  }
  const segment = playbackSegmentAtTime(readerState.ttsPlaybackSegments, audio.currentTime);
  readerState.sleepPauseTarget = segment
    ? { chapterIndex: segment.chapterIndex, index: segment.index, time: segment.end }
    : { chapterIndex: readerState.currentChapter, index: readerState.currentSentence, time: audio.duration };
  scheduleSleepBoundaryPause();
}

function stopListening(resetStatus = true, clearTimer = true) {
  closeContinuousListening();
  if (readerState.reading || readerState.paused) recordPlaybackEvent("stop");
  window.clearInterval(readerState.ttsDiagnosticTimer);
  readerState.ttsToken += 1;
  readerState.reading = false;
  readerState.paused = false;
  readerState.ttsPreparing = false;
  stopSleepFade();
  if (clearTimer) clearSleepTimer(true);
  if (readerState.ttsAudio) {
    readerState.ttsAudio.pause();
    window.clearTimeout(readerState.sleepBoundaryTimerId);
    readerState.sleepBoundaryTimerId = null;
    readerState.ttsAudio.autoplay = false;
    readerState.ttsAudio.onloadedmetadata = null;
    readerState.ttsAudio.onpause = null;
    readerState.ttsAudio.onwaiting = null;
    readerState.ttsAudio.onstalled = null;
    readerState.ttsAudio.onplaying = null;
    readerState.ttsAudio.onended = null;
    readerState.ttsAudio.onerror = null;
    readerState.ttsAudio.ontimeupdate = null;
    readerState.ttsAudio.removeAttribute("src");
    readerState.ttsAudio.load();
  }
  readerState.ttsPlaybackSegments = [];
  updateListenButtons();
  syncReaderWakeLock();
  setMediaSessionPlaybackState("none");
  if (resetStatus) setListenStatus("已停止");
}

async function startListeningFrom(index = readerState.currentSentence) {
  // During a book switch the old text may still be visible while the new
  // request is pending or has failed. Never play it under the new book ID.
  if (!readerState.currentBookId || readerState.displayedBookId !== readerState.currentBookId
      || !readerState.sentences.length) return;
  const config = readerState.ttsConfig || {};
  if (!config.enabled || !config.api_key_configured) {
    setListenStatus("请先在设置里启用并配置 API Key");
    openReaderDialog($("settingsDialog"));
    return;
  }
  stopListening(false, false);
  readerState.ttsToken += 1;
  readerState.reading = true;
  readerState.paused = false;
  readerState.ttsPreparing = true;
  const token = readerState.ttsToken;
  recordPlaybackEvent("start");
  startPlaybackDiagnostics();
  updateListenButtons();
  syncReaderWakeLock();
  try {
    const first = nextReadableSentenceIndex(index);
    if (first < 0) {
      if (readerState.sleepChapter != null) {
        stopListening(false);
        setListenStatus("本章已无可朗读文本");
        return;
      }
      if (readerState.currentChapter + 1 < readerState.chapters.length) {
        const loaded = await loadChapter(readerState.currentChapter + 1, 0);
        if (loaded && token === readerState.ttsToken && readerState.reading) await startListeningFrom(0);
      } else {
        stopListening(false);
        setListenStatus("没有后续可朗读文本");
      }
      return;
    }
    await startContinuousListening(first, token);
  } finally {
    if (token === readerState.ttsToken) {
      readerState.ttsPreparing = false;
      updateListenButtons();
    }
  }
}

async function toggleListeningPause() {
  recordPlaybackEvent(readerState.paused || !readerState.reading ? "user_resume" : "user_pause");
  if (readerState.ttsPreparing) {
    stopListening(false, false);
    readerState.paused = true;
    updateListenButtons();
    setMediaSessionPlaybackState("paused");
    setListenStatus("已暂停");
    return;
  }
  if (!readerState.reading) {
    await startListeningFrom(readerState.currentSentence);
    return;
  }
  if (!readerState.ttsAudio) return;
  if (readerState.paused) {
    readerState.paused = false;
    applyAudioPlaybackRate(readerState.ttsAudio);
    try {
      await readerState.ttsAudio.play();
    } catch (error) {
      readerState.paused = true;
      updateListenButtons();
      setMediaSessionPlaybackState("paused");
      setListenStatus(error.name === "NotAllowedError" ? "请再次点击继续播放" : error.message);
      return;
    }
    if (readerState.sleepPausePending) scheduleSleepBoundaryPause();
    setMediaSessionPlaybackState("playing");
    setListenStatus("继续朗读");
  } else {
    readerState.paused = true;
    readerState.ttsAudio.pause();
    stopSleepFade();
    window.clearTimeout(readerState.sleepBoundaryTimerId);
    readerState.sleepBoundaryTimerId = null;
    readerState.ttsAudio.autoplay = false;
    setMediaSessionPlaybackState("paused");
    setListenStatus("已暂停");
  }
  updateListenButtons();
  syncReaderWakeLock();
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

async function openReaderFontCache() {
  if (!("caches" in window)) return null;
  try {
    return await window.caches.open(FONT_CACHE_NAME);
  } catch {
    return null;
  }
}

function readerFontRequest(url) {
  return new Request(new URL(url, window.location.href).href, {
    credentials: "same-origin",
  });
}

async function locallyCachedFontResponse(fontId) {
  const url = FONT_ASSET_URLS[fontId];
  if (!url) return null;
  const cache = await openReaderFontCache();
  if (!cache) return null;
  const stored = await cache.match(readerFontRequest(url), { ignoreVary: true }).catch(() => null);
  return stored?.ok ? stored : null;
}

async function downloadAndStoreReaderFont(fontId, forceRetry = false) {
  const url = FONT_ASSET_URLS[fontId];
  if (!url) return false;
  try {
    const response = await fetch(url, {
      cache: forceRetry ? "reload" : "default",
      credentials: "same-origin",
      mode: "same-origin",
    });
    if (!response.ok) return false;
    const cache = await openReaderFontCache();
    if (cache) await cache.put(readerFontRequest(url), response.clone()).catch(() => {});
    return loadReaderFontFromResponse(fontId, response);
  } catch {
    return false;
  }
}

async function loadReaderFontFromResponse(fontId, response) {
  const webFamily = FONT_WEB_FAMILIES[fontId];
  if (!webFamily || typeof FontFace !== "function" || !document.fonts?.add || !response) return false;
  try {
    const face = new FontFace(webFamily, await response.arrayBuffer(), {
      style: "normal",
      weight: "400",
    });
    await face.load();
    document.fonts.add(face);
    const loaded = face.status === "loaded";
    if (loaded) loadedReaderFontIds.add(fontId);
    return loaded;
  } catch {
    return false;
  }
}

function isReaderFontLoaded(fontId) {
  return loadedReaderFontIds.has(fontId);
}

async function pruneStoredReaderFonts() {
  const cache = await openReaderFontCache();
  if (!cache) return;
  const currentUrls = new Set(Object.values(FONT_ASSET_URLS).map((url) => new URL(url, window.location.href).href));
  const requests = await cache.keys().catch(() => []);
  await Promise.all(requests
    .filter((request) => !currentUrls.has(request.url))
    .map((request) => cache.delete(request)));
}

let localKaiLoaded = false;
let localKaiPromise;

async function activateLocalKaiFont() {
  if (!localKaiPromise) {
    localKaiPromise = (async () => {
      if (typeof FontFace !== "function" || !document.fonts?.add) return false;
      const names = ["Kaiti SC", "Kaiti SC Regular", "STKaiti", "KaiTi", "楷体", "Kaiti TC", "Kaiti TC Regular"];
      const face = new FontFace("ReaderKai",
        names.map((name) => `local("${name}")`).join(", "), { style: "normal", weight: "400" });
      await face.load();
      document.fonts.add(face);
      localKaiLoaded = true;
      return true;
    })().catch(() => false);
  }
  return localKaiPromise;
}

function setFontLoadState(fontId, state) {
  const status = document.querySelector(`.font-load-status[data-font="${fontId}"]`);
  const loadButton = document.querySelector(`.font-load-button[data-font="${fontId}"]`);
  if (!status) return;
  const labels = {
    idle: "未加载",
    loading: "加载中",
    ready: "已加载",
    failed: "加载失败",
  };
  const size = FONT_DOWNLOAD_SIZES[fontId];
  status.dataset.state = state;
  status.textContent = `${labels[state] || labels.idle}${size ? ` · ${size}` : ""}`;
  if (loadButton) {
    loadButton.disabled = state === "loading" || state === "ready";
    loadButton.textContent = state === "failed" ? "重试" : state === "ready" ? "完成" : state === "loading" ? "加载中" : "加载";
  }
}

function waitForFontStatusPaint() {
  return new Promise((resolve) => {
    window.requestAnimationFrame(() => window.requestAnimationFrame(resolve));
  });
}

async function ensureReaderFontLoaded(fontId, forceRetry = false) {
  const webFamily = FONT_WEB_FAMILIES[fontId];
  if (!webFamily) return true;
  if (!document.fonts?.add || typeof FontFace !== "function") {
    setFontLoadState(fontId, "ready");
    return true;
  }
  if (isReaderFontLoaded(fontId)) {
    setFontLoadState(fontId, "ready");
    return true;
  }
  const activated = await activateCachedReaderFont(fontId);
  if (activated) {
    setFontLoadState(fontId, "ready");
    return true;
  }
  if (!fontLoadPromises.has(fontId)) {
    setFontLoadState(fontId, "loading");
    const loadPromise = (forceRetry
      ? waitForFontStatusPaint().then(() => downloadAndStoreReaderFont(fontId, true))
      : downloadAndStoreReaderFont(fontId))
      .catch(() => false)
      .finally(() => fontLoadPromises.delete(fontId));
    fontLoadPromises.set(fontId, loadPromise);
  }
  const loaded = await fontLoadPromises.get(fontId);
  setFontLoadState(fontId, loaded ? "ready" : "failed");
  return loaded;
}

async function activateCachedReaderFont(fontId) {
  const webFamily = FONT_WEB_FAMILIES[fontId];
  if (!webFamily) return true;
  if (isReaderFontLoaded(fontId)) {
    setFontLoadState(fontId, "ready");
    return true;
  }
  if (fontLoadPromises.has(fontId)) {
    return fontLoadPromises.get(fontId);
  }
  if (!fontActivationPromises.has(fontId)) {
    const activationPromise = (async () => {
      const cachedResponse = await locallyCachedFontResponse(fontId);
      if (!cachedResponse) return false;
      setFontLoadState(fontId, "loading");
      return loadReaderFontFromResponse(fontId, cachedResponse);
    })()
      .catch(() => false)
      .finally(() => fontActivationPromises.delete(fontId));
    fontActivationPromises.set(fontId, activationPromise);
  }
  const loaded = await fontActivationPromises.get(fontId);
  setFontLoadState(fontId, loaded ? "ready" : "idle");
  return loaded;
}

function activateCachedReaderFonts() {
  availableFontOptions().forEach((font) => {
    if (!FONT_WEB_FAMILIES[font.id]) return;
    activateCachedReaderFont(font.id).then((loaded) => {
      if (!loaded) return;
      const button = document.querySelector(`.font-option[data-font="${font.id}"]`);
      if (button) button.style.fontFamily = font.family;
    });
  });
}

async function updateReaderFontFamily(fontId = "", announce = true, allowDownload = true) {
  const active = document.querySelector(".font-option.active");
  const value = normalizeFontId(fontId || active?.dataset.font || "system");
  const generation = ++fontApplyGeneration;
  const content = $("bookContent");
  const readingStyle = $("readingView").style;
  const applyFamily = family => readerPages.preservePosition(() => {
    if (FONT_WEB_FAMILIES[value] && family !== FONT_FAMILIES.system) {
      readingStyle.removeProperty("--reader-font-family");
      void content.offsetWidth;
    }
    readingStyle.setProperty("--reader-font-family", family);
  });
  window.localStorage.setItem("readerFontFamily", value);
  document.querySelectorAll(".font-option").forEach((button) => {
    button.classList.toggle("active", button.dataset.font === value);
  });
  if (!FONT_WEB_FAMILIES[value]) {
    content.dataset.fontState = "ready";
    applyFamily(FONT_FAMILIES[value] || FONT_FAMILIES.system);
    return;
  }
  content.dataset.fontState = "loading";
  if (announce && readerState.currentBook) {
    const fontName = FONT_OPTIONS.find((font) => font.id === value)?.name || "字体";
    setStatus(`正在加载${fontName}`);
  }
  const loaded = allowDownload
    ? await ensureReaderFontLoaded(value)
    : await activateCachedReaderFont(value);
  if (generation !== fontApplyGeneration) return;
  if (!loaded) {
    content.dataset.fontState = "failed";
    applyFamily(FONT_FAMILIES.system);
    if (announce) setStatus("字体加载失败，已临时使用系统字体");
    return;
  }
  content.dataset.fontState = "ready";
  applyFamily(FONT_FAMILIES[value]);
  if (announce && readerState.currentBook) setStatus(readerState.currentBook.title);
  const selectedButton = document.querySelector(`.font-option[data-font="${value}"]`);
  if (selectedButton) selectedButton.style.fontFamily = FONT_FAMILIES[value];
}

async function refreshSelectedReaderFont() {
  await activateLocalKaiFont();
  const value = normalizeFontId(window.localStorage.getItem("readerFontFamily") || "system");
  updateReaderFontFamily(value, false, false);
}

function renderFontPicker() {
  const picker = $("fontPicker");
  if (!picker) return;
  picker.innerHTML = "";
  availableFontOptions().forEach((font) => {
    const card = document.createElement("div");
    card.className = "font-option-card";
    const button = document.createElement("button");
    button.className = "font-option";
    button.type = "button";
    button.dataset.font = font.id;
    button.textContent = font.name;
    button.addEventListener("click", () => {
      document.querySelectorAll(".font-option").forEach((item) => item.classList.remove("active"));
      button.classList.add("active");
      button.blur();
      updateReaderFontFamily(font.id);
    });
    card.appendChild(button);

    const tools = document.createElement("div");
    tools.className = "font-load-tools";
    const status = document.createElement("span");
    status.className = "font-load-status";
    status.dataset.font = font.id;
    status.setAttribute("aria-live", "polite");
    tools.appendChild(status);
    if (FONT_WEB_FAMILIES[font.id]) {
      const loadButton = document.createElement("button");
      loadButton.className = "font-load-button";
      loadButton.type = "button";
      loadButton.dataset.font = font.id;
      loadButton.setAttribute("aria-label", `预先加载${font.name}`);
      loadButton.addEventListener("click", async () => {
        const retry = status.dataset.state === "failed";
        const loaded = await ensureReaderFontLoaded(font.id, retry);
        if (loaded) {
          button.style.fontFamily = font.family;
          if (button.classList.contains("active")) updateReaderFontFamily(font.id, false);
        }
      });
      tools.appendChild(loadButton);
      const loaded = isReaderFontLoaded(font.id);
      card.appendChild(tools);
      picker.appendChild(card);
      setFontLoadState(font.id, loaded ? "ready" : "idle");
      return;
    }
    status.dataset.state = "ready";
    status.textContent = font.id === "kai" ? "本机楷体" : "无需加载";
    button.style.fontFamily = font.family;
    card.appendChild(tools);
    picker.appendChild(card);
  });
}

async function restoreReaderSettings() {
  setupReadingSliders(readerPages);
  await activateLocalKaiFont();
  renderFontPicker();
  const savedFamily = window.localStorage.getItem("readerFontFamily");
  const fontId = normalizeFontId(FONT_FAMILIES[savedFamily] ? savedFamily : "system");
  if (fontId !== savedFamily) window.localStorage.setItem("readerFontFamily", fontId);
  const activeFont = document.querySelector(`.font-option[data-font="${fontId}"]`);
  if (activeFont) activeFont.classList.add("active");
  const savedPlaybackRate = Number(window.localStorage.getItem("readerPlaybackRate"));
  if ($("playbackRateSelect")) {
    $("playbackRateSelect").value = [0.8, 1, 1.2, 1.5, 2].includes(savedPlaybackRate)
      ? String(savedPlaybackRate)
      : "1";
  }
  updatePlaybackRate();
  updateReaderFontFamily(fontId, false, false);
}

function selectOption(label, value, selected = false) {
  const item = document.createElement("option");
  item.value = value;
  item.textContent = label;
  item.selected = selected;
  return item;
}

function showTtsConfigMessage(text, type = "", source = "") {
  const message = $("ttsConfigMessage");
  message.dataset.source = source;
  message.className = `reader-config-message ${type}`.trim();
  window.TransUI.feedback(message, text || "", type || "info");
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

function formatBalanceTime(timestamp) {
  if (!timestamp) return "未更新";
  const date = new Date(Number(timestamp) * 1000);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  const hours = String(date.getHours()).padStart(2, "0");
  const minutes = String(date.getMinutes()).padStart(2, "0");
  const seconds = String(date.getSeconds()).padStart(2, "0");
  return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`;
}

function formatMimoBalance() {
  const balance = readerState.mimoBalance;
  if (!ttsReady()) return "";
  const hasBalance = !!balance?.total_balance && !!balance?.currency;
  const symbol = hasBalance ? (balance.currency === "CNY" ? "¥" : `${balance.currency} `) : "";
  const value = hasBalance ? `${symbol}${balance.total_balance}` : "";
  if (readerState.mimoBalanceError) {
    const seconds = Math.ceil((readerState.mimoBalanceRetryAt - Date.now()) / 1000);
    const retry = seconds > 0 ? `，${seconds} 秒后重试` : "";
    const previous = hasBalance ? `${value}（上次更新 ${formatBalanceTime(balance.updated_at)}） · ` : "";
    return `MiMo 余额：${previous}${readerState.mimoBalanceError}${retry}`;
  }
  if (!hasBalance) return "MiMo 余额：查询中…";
  return `MiMo 余额：${value} · 更新于 ${formatBalanceTime(balance.updated_at)}`;
}

function renderMimoBalance() {
  const node = $("mimoBalance");
  const panel = $("mimoBalancePanel");
  if (!node) return;
  node.textContent = formatMimoBalance();
  if (panel) panel.hidden = !ttsReady();
}

function stopMimoBalanceCountdown() {
  window.clearInterval(readerState.mimoBalanceCountdownTimer);
  readerState.mimoBalanceCountdownTimer = null;
}

function startMimoBalanceCountdown() {
  stopMimoBalanceCountdown();
  renderMimoBalance();
  readerState.mimoBalanceCountdownTimer = window.setInterval(() => {
    renderMimoBalance();
    if (!readerState.mimoBalanceRetryAt || Date.now() >= readerState.mimoBalanceRetryAt) {
      stopMimoBalanceCountdown();
    }
  }, 1000);
}

function scheduleMimoBalanceRefresh(seconds = 900) {
  window.clearTimeout(readerState.mimoBalanceTimer);
  const delay = Math.max(1, Math.min(seconds, 900)) * 1000;
  readerState.mimoBalanceRefreshAt = Date.now() + delay;
  readerState.mimoBalanceTimer = window.setTimeout(loadMimoBalance, delay);
}

async function loadMimoBalance(options = {}) {
  const force = !!options.force;
  if (!force && $("refreshMimoBalanceBtn").classList.contains("ui-busy")) return false;
  if ((!force && document.hidden) || !ttsReady()) return false;
  const requestId = ++readerState.mimoBalanceRequestId;
  window.clearTimeout(readerState.mimoBalanceTimer);
  readerState.mimoBalanceRefreshAt = Infinity;
  window.clearTimeout(readerState.mimoBalanceRetryTimer);
  readerState.mimoBalanceRetryAt = 0;
  stopMimoBalanceCountdown();
  renderMimoBalance();
  try {
    const data = await api(`/api/reader/mimo-balance${force ? "?force=1" : ""}`);
    if (requestId !== readerState.mimoBalanceRequestId) return false;
    readerState.mimoBalance = data.balance;
    readerState.ttsConfig.balance_status = data.balance;
    readerState.mimoBalanceError = "";
    scheduleMimoBalanceRefresh(data.refresh_after);
    renderMimoBalance();
    const message = $("ttsConfigMessage");
    if (message.dataset.source === "balance" && message.dataset.feedback === "error") showTtsConfigMessage("");
    return true;
  } catch (error) {
    if (requestId !== readerState.mimoBalanceRequestId) return false;
    if (error.data && "balance" in error.data) readerState.mimoBalance = error.data.balance;
    readerState.mimoBalanceError = error.message || "查询失败";
    const paused = ["invalid_key", "unsupported_gateway", "config_changed", "request_failed"].includes(error.code);
    const shouldRetry = !options.retry && (!error.code || error.code === "temporary_failure");
    if (shouldRetry) {
      readerState.mimoBalanceRetryAt = Date.now() + 15 * 1000;
      readerState.mimoBalanceRetryTimer = window.setTimeout(() => loadMimoBalance({ force, retry: true }), 15 * 1000);
      startMimoBalanceCountdown();
    }
    if (paused) {
      readerState.mimoBalanceRefreshAt = Infinity;
      window.clearTimeout(readerState.mimoBalanceTimer);
      readerState.mimoBalanceTimer = null;
    } else {
      scheduleMimoBalanceRefresh();
    }
    renderMimoBalance();
    return false;
  }
}

function startMimoBalanceRefresh() {
  window.clearTimeout(readerState.mimoBalanceTimer);
  window.clearTimeout(readerState.mimoBalanceRetryTimer);
  stopMimoBalanceCountdown();
  readerState.mimoBalanceRequestId++;
  readerState.mimoBalanceRefreshAt = 0;
  readerState.mimoBalanceError = "";
  readerState.mimoBalanceRetryAt = 0;
  if (!ttsReady()) readerState.mimoBalance = null;
  renderMimoBalance();
  loadMimoBalance();
}

function refreshMimoBalanceWhenVisible() {
  if (document.hidden || !ttsReady()) return;
  if (Date.now() >= readerState.mimoBalanceRefreshAt) {
    loadMimoBalance();
  }
}

function selectedOfflineChapterIndexes() {
  return [...document.querySelectorAll("#offlineChapterList input[type=checkbox]:checked")]
    .map((input) => Number(input.value))
    .filter(Number.isFinite);
}

function setOfflineCacheBusy(busy) {
  readerState.offlineBusy = !!busy;
  const selected = selectedOfflineChapterIndexes();
  [
    "cacheAndDownloadOfflineBtn",
    "cacheServerOfflineBtn",
    "deleteLocalOfflineBtn",
    "unpinServerOfflineBtn",
  ].forEach((id) => {
    const button = $(id);
    if (button) button.disabled = busy || !selected.length;
  });
  document.querySelectorAll("#offlineChapterList input[type=checkbox]").forEach((input) => {
    input.disabled = busy;
  });
  ["selectAllOfflineBtn", "selectRangeOfflineBtn", "clearOfflineSelectionBtn"].forEach((id) => {
    const button = $(id);
    if (button) button.disabled = busy;
  });
  const retryButton = $("retryOfflineJobBtn");
  if (retryButton) retryButton.disabled = busy || !readerState.offlineRetry;
}
function updateOfflineProgressDensity() {
  const text = $("offlineCacheProgressText");
  text.classList.remove("compact");
  if (!text.textContent) return;
  window.requestAnimationFrame(() => {
    const lineHeight = Number.parseFloat(window.getComputedStyle(text).lineHeight) || 15;
    if (text.scrollHeight > lineHeight * 2 + 1) text.classList.add("compact");
  });
}

function setOfflineRetry(retry = null) {
  const valid = retry
    && retry.bookId === readerState.offlineBookId
    && Array.isArray(retry.chapterIndexes)
    && retry.chapterIndexes.length;
  readerState.offlineRetry = valid ? {
    bookId: retry.bookId,
    chapterIndexes: [...new Set(retry.chapterIndexes.map(Number).filter(Number.isFinite))],
    downloadToDevice: !!retry.downloadToDevice,
  } : null;
  const button = $("retryOfflineJobBtn");
  if (!button) return;
  button.hidden = !readerState.offlineRetry;
  button.disabled = readerState.offlineBusy || !readerState.offlineRetry;
}

function showOfflineCacheProgress(message, type = "", bookId = "", retry = null) {
  if (bookId && bookId !== readerState.offlineBookId) return;
  const node = $("offlineCacheProgress");
  const text = $("offlineCacheProgressText");
  window.TransUI.feedback(text, message || "", type || "info", false, null, 0);
  text.title = message || "";
  node.classList.toggle("visible", !!message);
  node.classList.toggle("error", type === "error");
  node.setAttribute("aria-hidden", message ? "false" : "true");
  setOfflineRetry(retry);
  updateOfflineProgressDensity();
}

function offlineDownloadSummary(downloaded) {
  const complete = offlineDownloadIsComplete(downloaded);
  const missingServer = Math.max(0, downloaded.expectedSentences - downloaded.completedSentences);
  if (!complete) {
    return "本机下载结束 · 覆盖 " + downloaded.completedSentences + " 句 · 服务器缺失 " + missingServer + " 句";
  }
  if (downloaded.downloaded) {
    return "本机下载完成 · 新增 " + downloaded.downloaded + " 包 · 已有 " + downloaded.existing
      + " 包 · 覆盖 " + downloaded.completedSentences + " 句 · " + formatBytes(downloaded.downloadedBytes);
  }
  return "本机缓存已完整 · " + downloaded.existing + " 包 · 覆盖 " + downloaded.completedSentences + " 句";
}

function offlineDownloadIsComplete(downloaded) {
  return Number(downloaded?.completed || 0) >= Number(downloaded?.expectedPacks || 0)
    && Number(downloaded?.completedSentences || 0) >= Number(downloaded?.expectedSentences || 0);
}

function serverOfflineChaptersAreComplete(chapterIndexes) {
  const chapters = new Map((readerState.offlineStatus?.chapters || []).map((chapter) => (
    [Number(chapter.index), chapter]
  )));
  return chapterIndexes.every((chapterIndex) => {
    const chapter = chapters.get(Number(chapterIndex));
    if (!chapter) return false;
    if (chapter.total_sentences === null || chapter.total_sentences === undefined) return false;
    const totalSentences = Number(chapter.total_sentences);
    const serverSentences = Number(chapter.server_sentences || 0);
    if (!Number.isInteger(totalSentences) || !Number.isFinite(serverSentences)
      || serverSentences < totalSentences) return false;
    if (totalSentences === 0) return true;
    if (chapter.total_packs === null || chapter.total_packs === undefined) return false;
    const totalPacks = Number(chapter.total_packs);
    return Number.isInteger(totalPacks) && Number(chapter.server_packs || 0) >= totalPacks;
  });
}

function setOfflineActiveJob(job = null) {
  const active = job
    && job.book_id === readerState.offlineBookId
    && ["queued", "running"].includes(job.status);
  readerState.offlineActiveJobId = active ? job.id : "";
  const downloading = readerState.offlineDownloadController?.bookId === readerState.offlineBookId;
  const button = $("cancelOfflineJobBtn");
  button.hidden = !active && !downloading;
  button.disabled = readerState.offlineCancelRequested || (active ? !!job.cancel_requested : false);
  updateOfflineProgressDensity();
}

function offlineJobProgressMessage(job) {
  const completed = Number(job?.completed_sentences || 0);
  const failed = Number(job?.failed_sentences || 0);
  const total = Number(job?.total_sentences || 0);
  const processed = completed + failed;
  let message = (job?.message || "正在生成并固定服务器缓存") + " · "
    + processed + " / " + (total || "…") + " 句 · 复用 "
    + Number(job?.cached_sentences || 0) + " · 生成 "
    + Number(job?.generated_sentences || 0);
  if (failed) message += " · 失败 " + failed;
  const totalPacks = Number(job?.total_packs || 0);
  if (totalPacks) {
    message += " · 播放包 " + Number(job?.completed_packs || 0) + " / " + totalPacks;
    if (Number(job?.failed_packs || 0)) message += "（失败 " + Number(job.failed_packs) + "）";
  }
  return message;
}

async function resumeOfflineJob(job, bookId) {
  if (!job?.id || readerState.offlineBusy) return;
  readerState.offlineCancelRequested = false;
  setOfflineCacheBusy(true);
  try {
    const completedJob = await waitForOfflineJob(job, bookId);
    const failed = Number(completedJob.failed_sentences || 0);
    const failedPacks = Number(completedJob.failed_packs || 0);
    const hasFailures = completedJob.status === "done" && (failed > 0 || failedPacks > 0);
    const retry = hasFailures ? {
      bookId,
      chapterIndexes: completedJob.chapter_indexes || [],
      downloadToDevice: false,
    } : null;
    showOfflineCacheProgress(
      completedJob.message || (completedJob.status === "cancelled" ? "任务已取消" : "服务器固定完成"),
      hasFailures ? "error" : "success",
      bookId,
      retry,
    );
    await loadOfflineCacheStatus(bookId);
  } catch (error) {
    showOfflineCacheProgress(error.message, "error", bookId);
  } finally {
    readerState.offlineCancelRequested = false;
    setOfflineCacheBusy(false);
  }
}

function captureOfflineChapterViewport(list) {
  const listTop = list.getBoundingClientRect().top;
  const anchor = [...list.querySelectorAll(".offline-chapter-item")].find((item) => (
    item.getBoundingClientRect().bottom > listTop + 1
  ));
  return {
    scrollTop: list.scrollTop,
    chapterIndex: anchor?.dataset.chapterIndex || "",
    offset: anchor ? anchor.getBoundingClientRect().top - listTop : 0,
  };
}

function restoreOfflineChapterViewport(list, viewport) {
  list.scrollTop = viewport.scrollTop;
  if (!viewport.chapterIndex) return;
  const anchor = [...list.querySelectorAll(".offline-chapter-item")].find((item) => (
    item.dataset.chapterIndex === viewport.chapterIndex
  ));
  if (!anchor) return;
  const currentOffset = anchor.getBoundingClientRect().top - list.getBoundingClientRect().top;
  list.scrollTop += currentOffset - viewport.offset;
}

function renderOfflineCacheStatus(storage = "正在读取本机缓存") {
  const bookId = readerState.offlineBookId;
  const status = readerState.offlineStatus;
  const list = $("offlineChapterList");
  const checked = new Set(selectedOfflineChapterIndexes());
  const viewport = captureOfflineChapterViewport(list);
  list.innerHTML = "";
  if (!status?.chapters?.length) {
    list.innerHTML = '<div class="offline-cache-summary">当前书籍没有可缓存章节。</div>';
    setOfflineCacheBusy(readerState.offlineBusy);
    return;
  }
  const fragment = document.createDocumentFragment();
  status.chapters.forEach((chapter) => {
    const local = readerState.offlineLocalStats.get(Number(chapter.index)) || {
      entries: 0,
      sizeBytes: 0,
      totalSentences: null,
    };
    const label = document.createElement("label");
    label.className = "offline-chapter-item";
    label.dataset.chapterIndex = String(chapter.index);
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = chapter.index;
    input.checked = checked.has(Number(chapter.index));
    input.addEventListener("change", () => setOfflineCacheBusy(readerState.offlineBusy));
    const name = document.createElement("span");
    name.className = "offline-chapter-name";
    name.textContent = (Number(chapter.index) + 1) + ". " + chapter.title;
    const state = document.createElement("span");
    state.className = "offline-chapter-state";
    const serverTotalNumber = Number(chapter.total_sentences);
    const localTotalNumber = Number(local.totalSentences);
    const total = chapter.total_sentences !== null && Number.isFinite(serverTotalNumber)
      ? Math.max(0, serverTotalNumber)
      : local.totalSentences !== null && local.totalSentences !== undefined
        && Number.isInteger(localTotalNumber) && localTotalNumber >= Number(local.entries || 0)
        ? localTotalNumber
        : null;
    const totalLabel = total === null ? "…" : String(total);
    state.textContent = "服务器固定 " + Number(chapter.server_sentences || 0) + "/" + totalLabel + "句 · "
      + formatBytes(chapter.server_size_bytes || 0) + "｜本机 " + Number(local.entries || 0)
      + "/" + totalLabel + "句 · " + formatBytes(local.sizeBytes || 0);
    label.append(input, name, state);
    fragment.appendChild(label);
  });
  list.appendChild(fragment);
  restoreOfflineChapterViewport(list, viewport);
  if (bookId !== readerState.offlineBookId) return;
  const profileLabel = status.profile_label || "默认音色";
  $("offlineCacheSummary").textContent = "《" + (readerState.offlineBook?.title || "当前书籍")
    + "》 · 音色：" + profileLabel + " · " + storage;
  setOfflineCacheBusy(readerState.offlineBusy);
}

async function loadOfflineCacheStatus(bookId = readerState.offlineBookId) {
  if (!bookId) throw new Error("请先选择一本书，再管理离线缓存");
  const totalStarted = performance.now();
  const serverStarted = performance.now();
  const status = await promiseWithTimeout(
    api("/api/books/" + bookId + "/tts-offline"),
    180000,
    "读取服务器离线缓存状态超时",
  );
  const serverMs = performance.now() - serverStarted;
  if (bookId !== readerState.offlineBookId) return null;
  readerState.offlineStatus = status;
  readerState.offlineLocalStats = new Map();
  let storageMs = 0;
  const storagePromise = (async () => {
    const started = performance.now();
    const storage = await browserStorageSummary();
    storageMs = performance.now() - started;
    return storage;
  })();
  renderOfflineCacheStatus();
  const localTiming = {};
  const localStarted = performance.now();
  try {
    readerState.offlineLocalStats = await promiseWithTimeout(
      localOfflineStats(bookId, status.profile_key, status.chapters, localTiming),
      180000,
      "读取本机离线缓存超时",
    );
    status.local_cache_error = "";
  } catch (error) {
    readerState.offlineLocalStats = new Map();
    status.local_cache_error = error.message || "读取本机离线缓存失败";
  }
  const localMs = performance.now() - localStarted;
  if (bookId !== readerState.offlineBookId) return null;
  const storage = await storagePromise;
  renderOfflineCacheStatus(storage);
  const localPacks = [...readerState.offlineLocalStats.values()].reduce(
    (total, chapter) => total + (Number(chapter.packs) || 0),
    0,
  );
  api("/api/books/" + bookId + "/tts-offline/timing", {
    method: "POST",
    body: JSON.stringify({
      server_ms: serverMs,
      local_ms: localMs,
      db_open_ms: localTiming.dbOpenMs || 0,
      index_ms: localTiming.indexMs || 0,
      metadata_ms: localTiming.metadataMs || 0,
      storage_ms: storageMs,
      total_ms: performance.now() - totalStarted,
      local_packs: localPacks,
    }),
  }).catch(() => {});
  return status;
}

async function openOfflineCacheManager(book, returnDialog = "manageDialog") {
  if (!book?.id) return;
  readerState.offlineReturnTo = {
    dialog: returnDialog,
    scrollTop: returnDialog === "statisticsDialog" ? $("statisticsList").scrollTop : 0,
  };
  readerState.offlineBookId = book.id;
  readerState.offlineBook = book;
  readerState.offlineStatus = null;
  $("offlineChapterList").innerHTML = "";
  $("offlineCacheSummary").textContent = "《" + book.title + "》 · 正在读取缓存状态";
  readerState.offlineLocalStats = new Map();
  if ($(returnDialog).open) $(returnDialog).close();
  openReaderDialog($("offlineCacheDialog"));
  setOfflineActiveJob(null);
  showOfflineCacheProgress("正在读取服务器和本机缓存状态");
  try {
    const status = await loadOfflineCacheStatus(book.id);
    if (!status) return;
    if (status.active_job) {
      setOfflineActiveJob(status.active_job);
      showOfflineCacheProgress(offlineJobProgressMessage(status.active_job), "", book.id);
      resumeOfflineJob(status.active_job, book.id);
    } else {
      setOfflineActiveJob(null);
      const idleMessage = status.chapters?.length
        ? "请选择章节后执行缓存操作"
        : "当前书籍没有可缓存章节";
      showOfflineCacheProgress(
        status.local_cache_error ? `服务器状态已加载；${status.local_cache_error}` : idleMessage,
        status.local_cache_error ? "error" : "",
        book.id,
      );
    }
  } catch (error) {
    showOfflineCacheProgress(error.message, "error", book.id);
  }
}

function closeOfflineCacheManager() {
  $("offlineCacheDialog").close();
}

function restoreOfflineCacheParent() {
  setOfflineDownloadWakeLockWanted(false);
  const parent = readerState.offlineReturnTo;
  readerState.offlineReturnTo = null;
  if (!parent) return;
  if (parent.dialog === "statisticsDialog") {
    openReaderDialog($("statisticsDialog"));
    refreshAudioStatistics();
    $("statisticsList").scrollTop = parent.scrollTop;
  } else {
    renderManageBooks();
    openReaderDialog($("manageDialog"));
  }
}

function selectOfflineChapterRange(mode) {
  document.querySelectorAll("#offlineChapterList input[type=checkbox]").forEach((input) => {
    input.checked = mode === "all";
  });
  setOfflineCacheBusy(readerState.offlineBusy);
}

function showOfflineRangeMessage(message = "") {
  const node = $("offlineRangeMessage");
  node.textContent = message;
  node.className = "reader-config-message error";
  node.hidden = !message;
}

function openOfflineChapterRangeDialog() {
  const inputs = [...document.querySelectorAll("#offlineChapterList input[type=checkbox]")];
  if (!inputs.length || readerState.offlineBusy) return;
  const selected = selectedOfflineChapterIndexes().sort((left, right) => left - right);
  const maxChapter = Math.max(...inputs.map((input) => Number(input.value) + 1));
  const defaultStart = selected.length ? selected[0] + 1 : 1;
  const defaultEnd = selected.length
    ? Math.min(selected[selected.length - 1] + 1, defaultStart + TTS_OFFLINE_MAX_CHAPTERS - 1)
    : Math.min(maxChapter, TTS_OFFLINE_MAX_CHAPTERS);
  [$("offlineRangeStart"), $("offlineRangeEnd")].forEach((input) => {
    input.max = String(maxChapter);
  });
  $("offlineRangeStart").value = String(defaultStart);
  $("offlineRangeEnd").value = String(defaultEnd);
  showOfflineRangeMessage();
  openReaderDialog($("offlineRangeDialog"));
  window.setTimeout(() => {
    $("offlineRangeStart").focus();
    $("offlineRangeStart").select();
  }, 0);
}

function applyOfflineChapterNumberRange(event) {
  event.preventDefault();
  if (readerState.offlineBusy) {
    $("offlineRangeDialog").close();
    return;
  }
  const inputs = [...document.querySelectorAll("#offlineChapterList input[type=checkbox]")];
  const start = Number($("offlineRangeStart").value);
  const end = Number($("offlineRangeEnd").value);
  const maxChapter = Number($("offlineRangeEnd").max);
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) {
    showOfflineRangeMessage("请正确填写起始章节和结束章节");
    return;
  }
  if (end > maxChapter) {
    showOfflineRangeMessage(`当前书籍最多到第 ${maxChapter} 章`);
    return;
  }
  if (end - start + 1 > TTS_OFFLINE_MAX_CHAPTERS) {
    showOfflineRangeMessage(`单次最多选择 ${TTS_OFFLINE_MAX_CHAPTERS} 章`);
    return;
  }
  const rangeInputs = inputs.filter((input) => {
    const chapterNumber = Number(input.value) + 1;
    return chapterNumber >= start && chapterNumber <= end;
  });
  if (!rangeInputs.length) {
    showOfflineRangeMessage("该范围内没有章节");
    return;
  }
  const rangeSet = new Set(rangeInputs);
  inputs.forEach((input) => {
    input.checked = rangeSet.has(input);
  });
  $("offlineRangeDialog").close();
  showOfflineCacheProgress(`已选择第 ${start}-${end} 章，共 ${rangeInputs.length} 章`, "", readerState.offlineBookId);
  setOfflineCacheBusy(false);
}

async function cancelOfflineJob() {
  if (readerState.offlineCancelRequested) return;
  const jobId = readerState.offlineActiveJobId;
  const bookId = readerState.offlineBookId;
  const downloadTask = readerState.offlineDownloadController;
  const downloadController = downloadTask?.bookId === bookId ? downloadTask.controller : null;
  if ((!jobId && !downloadController) || !bookId) return;

  const button = $("cancelOfflineJobBtn");
  button.disabled = true;
  readerState.offlineCancelRequested = true;

  if (downloadController) {
    showOfflineCacheProgress("正在取消本机下载", "", bookId);
    downloadController.abort();
    return;
  }

  showOfflineCacheProgress("正在取消，当前处理完成后停止", "", bookId);
  const ownsWait = !readerState.offlineBusy;
  if (ownsWait) setOfflineCacheBusy(true);

  try {
    const data = await api("/api/reader/tts-offline/jobs/" + jobId + "/cancel", {
      method: "POST",
      body: "{}",
    });
    setOfflineActiveJob(data.job);

    if (ownsWait) {
      const completedJob = await waitForOfflineJob(data.job, bookId);
      showOfflineCacheProgress(completedJob.message || "任务已取消", "success", bookId);
      await loadOfflineCacheStatus(bookId);
    }
  } catch (error) {
    readerState.offlineCancelRequested = false;
    button.disabled = false;
    showOfflineCacheProgress(error.message, "error", bookId);
  } finally {
    if (ownsWait) {
      readerState.offlineCancelRequested = false;
      setOfflineCacheBusy(false);
    }
  }
}

async function waitForOfflineJob(job, bookId) {
  let current = job;
  setOfflineActiveJob(current);

  while (["queued", "running"].includes(current.status)) {
    showOfflineCacheProgress(offlineJobProgressMessage(current), "", bookId);
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
    const data = await promiseWithTimeout(
      api("/api/reader/tts-offline/jobs/" + current.id),
      180000,
      "读取服务器固定进度超时",
    );
    current = data.job;
    setOfflineActiveJob(current);
  }

  setOfflineActiveJob(null);

  if (current.status === "error") {
    throw new Error(current.error || current.message || "服务器缓存任务失败");
  }
  return current;
}

async function downloadOfflineChapters(bookId, chapterIndexes) {
  const controller = new AbortController();
  readerState.offlineDownloadController = { controller, bookId };
  setOfflineActiveJob(null);
  try {
    const manifests = new Array(chapterIndexes.length);
    let nextChapter = 0;
    let loadedChapters = 0;
    const loadManifest = async () => {
      while (nextChapter < chapterIndexes.length) {
        const position = nextChapter;
        nextChapter += 1;
        const chapterIndex = chapterIndexes[position];
        manifests[position] = await promiseWithTimeout(
          api(
            "/api/books/" + bookId + "/tts-offline/chapters/" + chapterIndex,
            { signal: controller.signal },
          ),
          180000,
          "读取服务器播放包超时",
        );
        loadedChapters += 1;
        showOfflineCacheProgress(
          "正在读取服务器播放包 · " + loadedChapters + " / " + chapterIndexes.length + " 章",
          "",
          bookId,
        );
      }
    };
    showOfflineCacheProgress(
      "正在读取服务器播放包 · 0 / " + chapterIndexes.length + " 章",
      "",
      bookId,
    );
    await Promise.all(Array.from(
      { length: Math.min(TTS_OFFLINE_DOWNLOAD_WORKERS, chapterIndexes.length) },
      () => loadManifest(),
    ));
    const pending = manifests.flatMap((manifest) => (
      manifest.entries.map((entry) => ({ manifest, entry }))
    ));
    const total = pending.length;
    const expectedPacks = manifests.reduce((count, manifest) => count + Number(manifest.pack_count || 0), 0);
    const expectedSentences = manifests.reduce((count, manifest) => count + Number(manifest.sentence_count || 0), 0);
    const workerCount = Math.min(TTS_OFFLINE_DOWNLOAD_WORKERS, total);
    let nextIndex = 0;
    let completed = 0;
    let completedSentences = 0;
    let downloaded = 0;
    let existing = 0;
    let downloadedBytes = 0;

    const showProgress = () => {
      let message = "正在下载到本机";
      if (workerCount > 1) message += "（" + workerCount + " 路并行）";
      message += " · " + completedSentences + " / " + expectedSentences + " 句"
        + " · " + completed + " / " + expectedPacks + " 包 · " + formatBytes(downloadedBytes);
      if (existing) message += " · 已有 " + existing;
      showOfflineCacheProgress(message, "", bookId);
    };
    const abortIfRequested = () => {
      if (!controller.signal.aborted) return;
      const error = new Error("本机下载已取消");
      error.name = "AbortError";
      throw error;
    };
    const downloadNext = async () => {
      while (nextIndex < pending.length) {
        abortIfRequested();
        const { manifest, entry } = pending[nextIndex];
        nextIndex += 1;
        if (await promiseWithTimeout(
          hasLocalOfflinePack(manifest, entry),
          180000,
          "检查本机播放包超时",
        )) {
          existing += 1;
          completed += 1;
          completedSentences += Number(entry.sentence_count || 0);
          showProgress();
          continue;
        }
        const response = await promiseWithTimeout(
          fetch(entry.url, {
            credentials: "same-origin",
            signal: controller.signal,
          }),
          180000,
          "音频下载超时",
        );
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(data.error || "音频下载失败：" + response.status);
        }
        const blob = await promiseWithTimeout(response.blob(), 180000, "读取下载音频超时");
        if (!blob.size) throw new Error("下载的音频为空");
        await promiseWithTimeout(
          saveLocalOfflinePack(manifest, entry, blob, controller.signal),
          180000,
          "写入本机播放包超时",
        );
        downloaded += 1;
        completed += 1;
        completedSentences += Number(entry.sentence_count || 0);
        downloadedBytes += blob.size;
        showProgress();
      }
    };

    const workers = Array.from({ length: workerCount }, () => downloadNext());
    try {
      await Promise.all(workers);
    } catch (error) {
      controller.abort();
      await Promise.allSettled(workers);
      throw error;
    }
    return {
      completed,
      total,
      expectedPacks,
      expectedSentences,
      completedSentences,
      downloaded,
      existing,
      downloadedBytes,
    };
  } catch (error) {
    controller.abort();
    throw error;
  } finally {
    if (readerState.offlineDownloadController?.controller === controller) {
      readerState.offlineDownloadController = null;
      setOfflineActiveJob(null);
    }
  }
}


async function ensureServerOfflineCache(bookId, chapterIndexes) {
  let lastJob = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    let data;
    let joinedExisting = false;
    try {
      data = await promiseWithTimeout(
        api("/api/books/" + bookId + "/tts-offline", {
          method: "POST",
          body: JSON.stringify({ chapters: chapterIndexes }),
        }),
        180000,
        "检查服务器固定状态超时",
      );
    } catch (error) {
      if (error.status !== 429 || !error.data?.job || error.data.job.book_id !== bookId) throw error;
      data = { job: error.data.job };
      joinedExisting = true;
    }
    if (data.complete) return lastJob;
    const completed = await waitForOfflineJob(data.job, bookId);
    lastJob = completed;
    if (completed.status === "cancelled" || readerState.offlineCancelRequested || !joinedExisting) return completed;
  }
  return lastJob;
}


async function createOfflineCache(downloadToDevice, requestedChapterIndexes = null) {
  const bookId = readerState.offlineBookId;
  const validIndexes = new Set((readerState.offlineStatus?.chapters || []).map((item) => Number(item.index)));
  const chapterIndexes = [...new Set((requestedChapterIndexes || selectedOfflineChapterIndexes())
    .map(Number)
    .filter((index) => Number.isFinite(index) && validIndexes.has(index)))];
  if (!bookId || !chapterIndexes.length || readerState.offlineBusy) return;
  if (chapterIndexes.length > TTS_OFFLINE_MAX_CHAPTERS) {
    showOfflineCacheProgress(
      `单次最多缓存 ${TTS_OFFLINE_MAX_CHAPTERS} 章，请使用“选择范围”分段处理`,
      "error",
      bookId,
    );
    return;
  }
  readerState.offlineCancelRequested = false;
  setOfflineCacheBusy(true);
  if (downloadToDevice) setOfflineDownloadWakeLockWanted(true);
  try {
    let completedJob = null;
    if (downloadToDevice) {
      await requestPersistentBrowserStorage();
    }
    if (!serverOfflineChaptersAreComplete(chapterIndexes)) {
      showOfflineCacheProgress("正在检查服务器固定状态", "", bookId);
      completedJob = await ensureServerOfflineCache(bookId, chapterIndexes);
    }
    if (completedJob?.status === "cancelled" || readerState.offlineCancelRequested) {
      const message = completedJob?.status === "cancelled"
        ? completedJob.message || "任务已取消"
        : downloadToDevice ? "已停止后续本机下载" : completedJob?.message;
      showOfflineCacheProgress(message, "success", bookId);
      await loadOfflineCacheStatus(bookId);
      return;
    }
    const failed = Math.max(0, Number(completedJob?.failed_sentences || 0));
    const failedPacks = Math.max(0, Number(completedJob?.failed_packs || 0));
    const failedText = (failed ? " · " + failed + " 句生成失败" : "")
      + (failedPacks ? " · " + failedPacks + " 个播放包失败" : "")
      + (failed || failedPacks ? "，可稍后重试" : "");
    const retry = failed || failedPacks ? { bookId, chapterIndexes, downloadToDevice } : null;
    if (!downloadToDevice) {
      const message = completedJob
        ? "服务器固定完成 · 复用 " + Number(completedJob.cached_sentences || 0)
          + " 句 · 生成 " + Number(completedJob.generated_sentences || 0) + " 句" + failedText
        : "所选章节已完整固定，无需重复处理";
      showOfflineCacheProgress(message, failed || failedPacks ? "error" : "success", bookId, retry);
      await loadOfflineCacheStatus(bookId);
      return;
    }
    const downloaded = await downloadOfflineChapters(bookId, chapterIndexes);
    const complete = offlineDownloadIsComplete(downloaded);
    showOfflineCacheProgress(
      offlineDownloadSummary(downloaded) + failedText,
      failed || failedPacks || !complete ? "error" : "success",
      bookId,
      failed || failedPacks || !complete ? { bookId, chapterIndexes, downloadToDevice: true } : null,
    );
    await loadOfflineCacheStatus(bookId);
  } catch (error) {
    if (error.name === "AbortError") {
      showOfflineCacheProgress("本机下载已取消，已下载部分已保留", "success", bookId);
      await loadOfflineCacheStatus(bookId);
    } else {
      showOfflineCacheProgress(
        error.message,
        "error",
        bookId,
        { bookId, chapterIndexes, downloadToDevice },
      );
    }
  } finally {
    if (downloadToDevice) setOfflineDownloadWakeLockWanted(false);
    readerState.offlineCancelRequested = false;
    setOfflineCacheBusy(false);
    refreshLocalAudioStatistics();
    notifyAudioStatistics(bookId, "cache_changed");
  }
}

async function retryOfflineCache() {
  const retry = readerState.offlineRetry;
  if (!retry || retry.bookId !== readerState.offlineBookId || readerState.offlineBusy) return;
  document.querySelectorAll("#offlineChapterList input[type=checkbox]").forEach((input) => {
    input.checked = retry.chapterIndexes.includes(Number(input.value));
  });
  await createOfflineCache(retry.downloadToDevice, retry.chapterIndexes);
}


async function deleteSelectedLocalOffline() {
  const bookId = readerState.offlineBookId;
  const chapterIndexes = selectedOfflineChapterIndexes();
  const profileKey = readerState.offlineStatus?.profile_key;
  if (!bookId || !profileKey || !chapterIndexes.length || readerState.offlineBusy) return;
  const confirmed = await requestActionConfirmation({
    title: "删除本机缓存",
    message: `确定删除当前浏览器中选定的 ${chapterIndexes.length} 章音频吗？`,
    confirmLabel: "确认删除",
    danger: true,
  });
  if (!confirmed) return;
  setOfflineCacheBusy(true);
  try {
    showOfflineCacheProgress("正在删除本机缓存…", "pending", bookId);
    const removed = await deleteLocalOfflineChapters(bookId, profileKey, chapterIndexes);
    showOfflineCacheProgress(
      `已删除本机缓存 ${removed.packs} 个播放包 · ${formatBytes(removed.sizeBytes)}`,
      "success",
      bookId,
    );
    await loadOfflineCacheStatus(bookId);
  } catch (error) {
    showOfflineCacheProgress(error.message, "error", bookId);
  } finally {
    setOfflineCacheBusy(false);
    refreshLocalAudioStatistics();
  }
}

async function unpinSelectedServerOffline() {
  const bookId = readerState.offlineBookId;
  const chapterIndexes = selectedOfflineChapterIndexes();
  if (!bookId || !chapterIndexes.length || readerState.offlineBusy) return;
  const confirmed = await requestActionConfirmation({
    title: "取消服务器固定",
    message: `确定取消选定的 ${chapterIndexes.length} 章服务器固定吗？各设备的本机缓存不会删除。`,
    confirmLabel: "确认取消",
    danger: true,
  });
  if (!confirmed) return;
  setOfflineCacheBusy(true);
  try {
    showOfflineCacheProgress("正在取消服务器固定…", "pending", bookId);
    const removed = await api(`/api/books/${bookId}/tts-offline`, {
      method: "DELETE",
      body: JSON.stringify({ chapters: chapterIndexes }),
    });
    showOfflineCacheProgress(
      `已取消服务器固定 ${removed.entries} 条 · 清理播放包 `
        + `${Number(removed.pack_entries || 0)} 个 / ${formatBytes(removed.removed_size_bytes || 0)}`,
      "success",
      bookId,
    );
    await loadOfflineCacheStatus(bookId);
  } catch (error) {
    showOfflineCacheProgress(error.message, "error", bookId);
  } finally {
    setOfflineCacheBusy(false);
  }
}

function renderTtsCacheStats(stats = {}) {
  const node = $("ttsCacheStats");
  if (!node) return;
  if (stats.ready === false) {
    node.textContent = stats.refreshing ? "正在后台统计音频缓存…" : "缓存统计尚未就绪，请重新打开";
    return;
  }
  const entries = Number(stats.cache_entries ?? stats.entries ?? 0);
  const fixed = Number(stats.fixed_entries ?? stats.pinned_entries ?? 0);
  node.textContent = "缓存 " + entries + "句 · " + formatBytes(
    stats.cache_disk_size_bytes ?? stats.disk_size_bytes ?? stats.size_bytes,
  )
    + "/" + formatBytes(stats.limit_bytes)
    + " · 固定 " + fixed + "句/" + formatBytes(
      stats.fixed_disk_size_bytes ?? stats.pinned_disk_size_bytes ?? stats.pinned_size_bytes ?? 0,
    )
    + " · 有效" + (stats.ttl_days || 7) + "天 · 更新" + formatCacheTime(stats.newest_accessed_at);
}

function scheduleTtsCacheStatsRetry(stats, attempt = 0) {
  window.clearTimeout(ttsCacheStatsRetryTimer);
  if (!stats?.refreshing || !$("ttsDialog").open || attempt >= 60) return;
  ttsCacheStatsRetryTimer = window.setTimeout(async () => {
    if (!$("ttsDialog").open) return;
    try {
      const data = await api("/api/reader/tts-config");
      const latest = data.config?.cache_stats || {};
      if (readerState.ttsConfig) readerState.ttsConfig.cache_stats = latest;
      renderTtsCacheStats(latest);
      scheduleTtsCacheStatsRetry(latest, attempt + 1);
    } catch {
      // The regular config reload will retry later.
    }
  }, 5000);
}

async function loadTtsConfig() {
  const data = await api("/api/reader/tts-config");
  readerState.ttsConfig = data.config;
  renderTtsConfig();
  scheduleTtsCacheStatsRetry(data.config?.cache_stats || {});
}

function resizeTtsStylePrompt() {
  const textarea = $("ttsStylePrompt");
  if (!textarea) return;
  if (!window.matchMedia("(max-width: 760px)").matches) {
    textarea.style.height = "";
    textarea.style.overflowY = "";
    return;
  }
  textarea.style.height = "auto";
  const maxHeight = Math.max(38, Math.min(180, Math.round(window.innerHeight * 0.28)));
  const contentHeight = Math.max(38, textarea.scrollHeight);
  textarea.style.height = `${Math.min(contentHeight, maxHeight)}px`;
  textarea.style.overflowY = contentHeight > maxHeight ? "auto" : "hidden";
}

function renderTtsConfig() {
  const config = readerState.ttsConfig || {};
  readerState.mimoBalance = config.balance_status || null;
  $("ttsEnabled").checked = !!config.enabled;
  $("ttsApiKey").value = "";
  $("ttsApiKey").placeholder = config.api_key_configured ? "已配置，留空不修改" : "未配置";
  $("ttsBaseUrl").value = config.base_url || "";
  $("ttsBaseUrl").disabled = !config.allow_custom_base_url;
  $("ttsBaseUrl").title = "服务端接口地址只能在服务器 .env 中修改";
  $("ttsModel").innerHTML = "";
  const modelOptions = config.model_options || [];
  const models = modelOptions.includes(config.model) ? modelOptions : [config.model, ...modelOptions].filter(Boolean);
  const modelLabels = {
    "mimo-v2.5-tts": "mimo-v2.5-tts · 预置音色",
  };
  models.forEach((model) => $("ttsModel").appendChild(selectOption(modelLabels[model] || model, model, model === config.model)));
  renderTtsVoiceOptions(config);
  $("ttsChunkChars").value = config.chunk_chars ?? 260;
  $("ttsStylePrompt").value = config.style_prompt || "";
  window.requestAnimationFrame(resizeTtsStylePrompt);
  $("ttsCacheEnabled").checked = config.cache_enabled !== false;
  renderTtsCacheStats(config.cache_stats || {});
  renderQuickVoiceOptions(config);
  if ($("listenToolbar")) $("listenToolbar").hidden = !ttsReady(config);
  setListenStatus(ttsReady(config) ? "点击句子可从该句开始读" : "听书未启用");
  startMimoBalanceRefresh();
}

function ttsVoicesForModel(config = readerState.ttsConfig || {}, model = "") {
  const selectedModel = model || $("ttsModel")?.value || config.model || "mimo-v2.5-tts";
  const allVoices = config.voice_options || [];
  return allVoices.filter((voice) => voice.id !== "mimo_default" && (voice.models || []).includes(selectedModel));
}

function voiceOptionLabel(voice) {
  return `${voice.name || voice.id} · ${voice.language || ""}${voice.gender ? ` ${voice.gender}` : ""}`.trim();
}

function selectedTtsVoiceId(config) {
  return !config.voice_id || config.voice_id === "mimo_default" ? "冰糖" : config.voice_id;
}

function renderTtsVoiceOptions(config = readerState.ttsConfig || {}) {
  const voices = ttsVoicesForModel(config);
  const selectedVoice = selectedTtsVoiceId(config);
  $("ttsVoiceId").innerHTML = "";
  $("ttsVoiceId").disabled = false;
  voices.forEach((voice) => {
    $("ttsVoiceId").appendChild(selectOption(voiceOptionLabel(voice), voice.id, voice.id === selectedVoice));
  });
  if (selectedVoice && !voices.some((voice) => voice.id === selectedVoice)) {
    $("ttsVoiceId").appendChild(selectOption(selectedVoice, selectedVoice, true));
  }
}

function renderQuickVoiceOptions(config = readerState.ttsConfig || {}) {
  const select = $("quickVoiceSelect");
  if (!select) return;
  select.innerHTML = "";
  const voices = ttsVoicesForModel(config, config.model);
  const selectedVoice = selectedTtsVoiceId(config);
  voices.forEach((voice) => {
    select.appendChild(selectOption(voiceOptionLabel(voice), voice.id, voice.id === selectedVoice));
  });
  if (selectedVoice && !voices.some((voice) => voice.id === selectedVoice)) {
    select.appendChild(selectOption(selectedVoice, selectedVoice, true));
  }
  select.disabled = !ttsReady(config);
  resizeQuickVoiceSelect();
}

function resizeQuickVoiceSelect() {
  const select = $("quickVoiceSelect");
  if (!select) return;
  if (window.matchMedia("(max-width: 760px)").matches) {
    select.style.width = "";
    return;
  }
  const label = select.selectedOptions?.[0]?.textContent || select.value || "";
  const canvas = resizeQuickVoiceSelect.canvas || document.createElement("canvas");
  resizeQuickVoiceSelect.canvas = canvas;
  const context = canvas.getContext("2d");
  const style = window.getComputedStyle(select);
  context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const measured = Math.ceil(context.measureText(label).width);
  const width = Math.min(Math.max(measured + 64, 178), 360);
  select.style.width = `${width}px`;
}

function ttsConfigPayload(overrides = {}) {
  const config = readerState.ttsConfig || {};
  return {
    enabled: $("ttsEnabled") ? $("ttsEnabled").checked : !!config.enabled,
    api_key: $("ttsApiKey") ? $("ttsApiKey").value : "",
    base_url: config.allow_custom_base_url
      ? ($("ttsBaseUrl")?.value || config.base_url)
      : config.base_url,
    model: $("ttsModel")?.value || config.model,
    voice_id: $("ttsVoiceId")?.value || config.voice_id,
    style_prompt: $("ttsStylePrompt")?.value ?? config.style_prompt ?? "",
    chunk_chars: Number($("ttsChunkChars")?.value || config.chunk_chars || 260),
    cache_enabled: $("ttsCacheEnabled") ? $("ttsCacheEnabled").checked : config.cache_enabled !== false,
    ...overrides,
  };
}

async function saveTtsConfig() {
  const button = $("saveTtsConfigBtn");
  if (button.disabled || $("refreshMimoBalanceBtn").disabled) return;
  const previousConfigured = !!readerState.ttsConfig?.api_key_configured;
  const payload = ttsConfigPayload();
  if (payload.enabled && !payload.api_key && !previousConfigured) {
    showTtsConfigMessage("请先配置 API Key", "error");
    return;
  }
  const finish = window.TransUI.busyButton(button);
  $("refreshMimoBalanceBtn").disabled = true;
  try {
    showTtsConfigMessage("正在保存…", "pending");
    const data = await api("/api/reader/tts-config", { method: "PUT", body: JSON.stringify(payload) });
    readerState.ttsConfig = data.config;
    if (readerState.reading) stopListening(false);
    renderTtsConfig();
    showTtsConfigMessage("听书配置已保存", "success");
  } catch (error) {
    showTtsConfigMessage(error.message, "error");
  } finally { finish(); $("refreshMimoBalanceBtn").disabled = false; }
}

async function refreshMimoBalance() {
  const button = $("refreshMimoBalanceBtn");
  if (button.disabled || $("saveTtsConfigBtn").disabled) return;
  $("saveTtsConfigBtn").disabled = true;
  const finish = window.TransUI.busyButton(button);
  showTtsConfigMessage("正在查询余额…", "pending", "balance");
  try {
    const updated = await loadMimoBalance({ force: true });
    showTtsConfigMessage(updated ? "余额已更新" : "余额查询失败，请查看下方提示", updated ? "success" : "error", "balance");
  } finally { finish(); $("saveTtsConfigBtn").disabled = false; }
}

async function changeQuickVoice() {
  const select = $("quickVoiceSelect");
  if (!select) return;
  resizeQuickVoiceSelect();
  const voiceId = select.value;
  if (!voiceId || !readerState.ttsConfig) return;
  const wasReading = readerState.reading;
  if (wasReading) stopListening(false);
  setListenStatus("正在切换音色");
  try {
    const data = await api("/api/reader/tts-config", {
      method: "PUT",
      body: JSON.stringify(ttsConfigPayload({
        enabled: readerState.ttsConfig.enabled,
        api_key: "",
        voice_id: voiceId,
      })),
    });
    readerState.ttsConfig = data.config;
    if (readerState.reading) stopListening(false);
    renderTtsConfig();
    setListenStatus(wasReading ? "音色已切换，请重新开始朗读" : "音色已切换");
  } catch (error) {
    setListenStatus(error.message);
    renderQuickVoiceOptions(readerState.ttsConfig || {});
  }
}

$("uploadForm").addEventListener("submit", uploadBook);
$("bookFile").addEventListener("change", () => {
  if (activeImportCount() >= 2) {
    $("bookFile").value = "";
    $("selectedFileName").textContent = "TXT / EPUB / PDF，最大 50MB";
    setUploadMessage("已有 2 本书正在导入，请等待至少一本完成", "error");
    return;
  }
  const file = $("bookFile").files[0];
  $("selectedFileName").textContent = file ? file.name : "TXT / EPUB / PDF，最大 50MB";
  setUploadMessage(file ? "已选择文件，正在导入" : "选择文件后导入到本地书架");
  if (file) $("uploadForm").requestSubmit();
});
$("chapterSelectBtn").addEventListener("click", openChapterSelect);
$("closeChapterSelectBtn").addEventListener("click", () => $("chapterSelectDialog").close());
$("chapterSelectList").addEventListener("click", (event) => {
  const button = event.target.closest(".chapter-select-option");
  if (button) selectChapter(button.dataset.chapterIndex);
});
$("prevChapterBtn").addEventListener("click", () => moveChapter(-1));
$("nextChapterBtn").addEventListener("click", () => moveChapter(1));
$("listenPauseBtn").addEventListener("click", () => toggleListeningPause().catch((error) => setListenStatus(error.message)));
$("listenStopBtn").addEventListener("click", () => stopListening());
$("playbackRateSelect").addEventListener("change", updatePlaybackRate);
$("quickVoiceSelect")?.addEventListener("change", () => changeQuickVoice().catch((error) => setListenStatus(error.message)));
$("sleepTimerBtn")?.addEventListener("click", openSleepTimerDialog);
$("sleepChapterBtn").addEventListener("click", () => {
  const stream = readerState.ttsStream;
  const segment = stream && playbackSegmentAtTime(stream.sentences, readerState.ttsAudio.currentTime, 0);
  clearSleepTimer(true, segment?.chapterIndex ?? readerState.currentChapter);
  setListenStatus("本章结束后停止");
  $("sleepTimerDialog").close();
});
$("applySleepCustomBtn")?.addEventListener("click", applyCustomSleepTimer);
$("clearSleepTimerBtn")?.addEventListener("click", () => {
  clearSleepTimer(true);
  setListenStatus(ttsReady() ? "定时已取消" : "听书未启用");
  $("sleepTimerDialog").close();
});
document.querySelectorAll("[data-sleep-minutes]").forEach((button) => {
  button.addEventListener("click", () => {
    scheduleSleepTimer(Number(button.dataset.sleepMinutes));
    $("sleepTimerDialog").close();
  });
});
$("saveTtsConfigBtn").addEventListener("click", () => saveTtsConfig());
// This form isolates the API secret from unrelated search inputs. Save remains
// an explicit button action; Enter must not navigate or submit the secret.
$("ttsServiceConfigForm").addEventListener("submit", event => event.preventDefault());
$("refreshMimoBalanceBtn")?.addEventListener("click", () => refreshMimoBalance());
$("ttsModel").addEventListener("change", () => renderTtsVoiceOptions());
$("ttsStylePrompt").addEventListener("input", resizeTtsStylePrompt);
$("shelfBtn").addEventListener("click", returnToShelf);
$("statisticsBtn").addEventListener("click", () => {
  renderStatistics();
  openReaderDialog($("statisticsDialog"));
  refreshAudioStatistics();
});
$("resumeLatestProgressBtn").addEventListener("click", resumeLatestProgress);
$("refreshStatisticsBtn").addEventListener("click", () => refreshAudioStatistics(true));
$("statisticsDialog").addEventListener("close", () => {
  if (!$("statisticsDialog").open) {
    readerState.statisticsController?.abort();
    renderBooks();
  }
});
$("manageBtn").addEventListener("click", () => {
  renderManageBooks();
  openReaderDialog($("manageDialog"));
});
$("ttsBtn").addEventListener("click", () => {
  loadTtsConfig().catch((error) => showTtsConfigMessage(error.message, "error"));
  openReaderDialog($("ttsDialog"));
  window.requestAnimationFrame(resizeTtsStylePrompt);
});
$("settingsBtn").addEventListener("click", () => {
  openReaderDialog($("settingsDialog"));
  activateCachedReaderFonts();
});
$("closeManageBtn").addEventListener("click", () => $("manageDialog").close());
$("manageDialog").addEventListener("close", () => {
  readerState.tocEditRequestId += 1;
  setUploadMessage("");
  renderImportJobs();
});
$("cancelDeleteBookBtn")?.addEventListener("click", closeDeleteBookConfirm);
$("confirmDeleteBookBtn")?.addEventListener("click", confirmDeleteBook);
$("cancelActionConfirmBtn")?.addEventListener("click", () => closeActionConfirmation(false));
$("confirmActionConfirmBtn")?.addEventListener("click", () => closeActionConfirmation(true));
$("closeStatisticsBtn").addEventListener("click", () => $("statisticsDialog").close());
$("bookMetadataForm").addEventListener("submit", saveBookMetadata);
$("closeBookMetadataBtn").addEventListener("click", () => $("bookMetadataDialog").close());
$("closeTocEditBtn").addEventListener("click", () => $("tocEditDialog").close());
$("closeTocLineBtn").addEventListener("click", () => $("tocLineDialog").close());
$("tocLineSearch").addEventListener("input", renderTocLineRows);
$("closeSettingsBtn").addEventListener("click", () => $("settingsDialog").close());

$("closeOfflineCacheBtn")?.addEventListener("click", closeOfflineCacheManager);
$("selectAllOfflineBtn")?.addEventListener("click", () => selectOfflineChapterRange("all"));
$("selectRangeOfflineBtn")?.addEventListener("click", openOfflineChapterRangeDialog);
$("offlineRangeForm")?.addEventListener("submit", applyOfflineChapterNumberRange);
$("closeOfflineRangeBtn")?.addEventListener("click", () => $("offlineRangeDialog").close());
$("clearOfflineSelectionBtn")?.addEventListener("click", () => selectOfflineChapterRange("clear"));
$("cancelOfflineJobBtn")?.addEventListener("click", cancelOfflineJob);
$("retryOfflineJobBtn")?.addEventListener("click", retryOfflineCache);
$("cacheAndDownloadOfflineBtn")?.addEventListener("click", () => createOfflineCache(true));
$("cacheServerOfflineBtn")?.addEventListener("click", () => createOfflineCache(false));
$("deleteLocalOfflineBtn")?.addEventListener("click", () => deleteSelectedLocalOffline());
$("unpinServerOfflineBtn")?.addEventListener("click", () => unpinSelectedServerOffline());
$("closeTtsBtn").addEventListener("click", () => $("ttsDialog").close());
$("closeSleepTimerBtn")?.addEventListener("click", () => $("sleepTimerDialog").close());
$("offlineCacheDialog")?.addEventListener("close", restoreOfflineCacheParent);
window.addEventListener("resize", () => {
  resizeQuickVoiceSelect();
  resizeTtsStylePrompt();
  updateOfflineProgressDensity();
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
    markUserScrollIntent();
  }
});
document.addEventListener("visibilitychange", () => {
  if (readerState.currentBookId) recordPlaybackEvent(document.visibilityState === "visible" ? "visible" : "hidden");
  else if (document.visibilityState === "visible") flushPlaybackEvents();
  if (document.visibilityState === "visible") {
    saveProgressSoon();
    refreshSelectedReaderFont();
    syncReaderWakeLock();
    refreshMimoBalanceWhenVisible();
  } else {
    flushPendingProgress(true);
    releaseReaderWakeLock();
  }
});
window.addEventListener("pageshow", () => {
  refreshSelectedReaderFont();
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
  window.clearTimeout(ttsCacheStatsRetryTimer);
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
  stopListening(false);
  // The statistics endpoint needs this session; send before revoking it.
  await Promise.allSettled([flushPendingProgress(), ...readerState.statisticsRequests]);
  readerState.wakeLockWanted = false;
  readerState.offlineDownloadWakeLockWanted = false;
  releaseReaderWakeLock();
  await api("/logout", { method: "POST", body: "{}" });
  readerNotes.signOut();
  window.location.href = "/login";
});

const readerPages = setupReaderPages();
setupReaderViewport();
restoreReaderSettings();
initializeMediaSession();
window.history.replaceState({ readerView: "shelf" }, "", window.location.href);
if (window.localStorage.getItem("readerFontFamily") === "yshi-written") ensureReaderFontLoaded("yshi-written").then((loaded) => {
  if (loaded && window.localStorage.getItem("readerFontFamily") === "yshi-written") {
    updateReaderFontFamily("yshi-written", false, false);
  }
});
pruneStoredReaderFonts();
// Shelf rendering depends on the reader modules loaded after this script.
document.addEventListener("DOMContentLoaded", () => {
  Promise.all([loadBooks(), loadImportJobs(), loadTtsConfig()]).catch((error) => setStatus(error.message));
}, { once: true });

document.addEventListener("freeze", () => { if (readerState.reading) recordPlaybackEvent("freeze"); });
document.addEventListener("resume", () => { if (readerState.reading) recordPlaybackEvent("resume"); flushPlaybackEvents(); });
if (playbackEvents.length) playbackEventFlushTimer = window.setTimeout(flushPlaybackEvents, 1000);
