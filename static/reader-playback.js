/* Media session, playback diagnostics, sleep timer and controls for the shared stream. */
let mediaVolumeAdjustmentSupported = null;
const TTS_SLEEP_FADE_SECONDS = 7;
const TTS_AUDIO_READY_TIMEOUT_MS = 3 * 60 * 1000;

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
  readerStatistics.syncListeningStatistics();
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

function bindPlaybackControls() {
  $("listenPauseBtn").addEventListener("click", () => toggleListeningPause().catch((error) => setListenStatus(error.message)));
  $("listenStopBtn").addEventListener("click", () => stopListening());
  $("playbackRateSelect").addEventListener("change", updatePlaybackRate);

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

  $("closeSleepTimerBtn")?.addEventListener("click", () => $("sleepTimerDialog").close());
}
