/* Browser audio store, pack validation, disk usage and removal. */
const TTS_OFFLINE_DB_NAME = "trans-reader-offline-v1";
const TTS_OFFLINE_DB_VERSION = 8;
const TTS_OFFLINE_PACK_STORE = "packs";
const TTS_OFFLINE_PACK_META_STORE = "pack-meta";

let ttsOfflineDbPromise = null;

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
      readerOffline.showOfflineCacheProgress("正在校准本机缓存索引", "", bookId);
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
