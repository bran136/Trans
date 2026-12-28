/* Combine local and server audio coverage and render the statistics panel. */
const readerStatistics = (() => {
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
        const loadReports = !readerHealth.ready();
        let data, library, audioError;
        try {
          const previous = readerState.audioStatistics;
          const query = previous?.ready ? `?${new URLSearchParams({
            since: previous.updated_at, profile: previous.profile_key, chunk: previous.chunk_chars,
          })}` : "";
          [data, library] = await Promise.all([
            api(`/api/reader/audio-statistics${query}`, { signal: controller.signal })
              .catch(error => { audioError = error; }),
            api(loadReports ? "/api/books?health=1" : "/api/books", { signal: controller.signal }),
          ]);
        } finally {
          clearTimeout(timeout);
        }
        // A failure in audio statistics should not disable the book reports.
        if (audioError) {
          if (loadReports && readerState.statisticsController === controller && $("statisticsDialog").open) {
            mergeStatisticsBooks(library.books || [], previousBooks);
            renderStatistics(library.health || {});
          }
          throw audioError;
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
        renderStatistics(loadReports ? library.health || {} : undefined);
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

  // Keep all cards attached so a hidden book still receives its inspection result.
  function filterStatistics() {
    const list = $("statisticsList");
    const issuesOnly = $("healthFilter").getAttribute("aria-pressed") === "true";
    const tag = $("statisticsTag").value;
    const matches = tag || $("statisticsSearch").value.trim()
      ? new Set(filterLibraryBooks(readerState.books, "statisticsSearch")
        .filter(book => !tag || book.library?.tags?.includes(tag)).map(book => book.id))
      : null;
    let visible = 0;
    for (const card of list.children) {
      const health = (issuesOnly || matches) && card.querySelector(".book-health");
      const hidden = (matches && !matches.has(health.dataset.health)) || (issuesOnly && !health.classList.contains("needs-review"));
      if (card.hidden !== hidden) card.hidden = hidden;
      if (!hidden) visible++;
    }
    const summary = $("statisticsSummary"), count = `${visible} 本`;
    if (summary.textContent !== count) summary.textContent = count;
    const empty = $("healthEmpty");
    empty.hidden = visible > 0;
    if (!visible) {
      empty.textContent = !list.children.length ? "暂无书籍。" : matches && !matches.size ? "没有匹配的书籍。"
        : matches ? "匹配的书籍中暂未发现异常。" : "当前检查结果中没有异常。";
    }
  }

  function renderStatistics(savedReports) {
    const list = $("statisticsList");
    if (!list) return;
    const books = recentlyOpenedBooks();
    readerLibrary.syncTags($("statisticsTag"));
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
        readerOffline.openOfflineCacheManager(book, "statisticsDialog");
      });
      readerHealth.attach(item, book);
      list.appendChild(item);
    });
    readerHealth.sync(books, savedReports);
    filterStatistics();
    list.scrollTop = scrollTop;
  }

  function bindControls() {
    const search = $("statisticsSearch"), form = $("statisticsSearchForm");
    function applyFilters() {
      filterStatistics();
      $("statisticsList").scrollTop = 0;
    }
    search.addEventListener("input", applyFilters);
    $("statisticsTag").addEventListener("change", applyFilters);
    form.addEventListener("submit", event => {
      event.preventDefault();
      applyFilters();
      search.blur();
    });
    $("statisticsBtn").addEventListener("click", () => {
      form.reset();
      $("statisticsList").scrollTop = 0;
      openReaderDialog($("statisticsDialog"));
      refreshAudioStatistics();
    });

    $("refreshStatisticsBtn").addEventListener("click", () => refreshAudioStatistics(true));
    $("statisticsDialog").addEventListener("close", () => {
      if (!$("statisticsDialog").open) {
        readerHealth.close();
        readerState.statisticsController?.abort();
        renderBooks();
      }
    });

    $("closeStatisticsBtn").addEventListener("click", () => $("statisticsDialog").close());
  }

  return {
    refreshAudioStatistics, notifyAudioStatistics, syncListeningStatistics, refreshLocalAudioStatistics,
    renderStatistics, filterStatistics, bindControls,
  };
})();
