/* Offline cache manager, chapter selection, server jobs and local downloads. */
const readerOffline = (() => {
  const TTS_OFFLINE_DOWNLOAD_WORKERS = 6;
  const TTS_OFFLINE_MAX_CHAPTERS = 300;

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
      readerStatistics.refreshAudioStatistics();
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
      readerStatistics.refreshLocalAudioStatistics();
      readerStatistics.notifyAudioStatistics(bookId, "cache_changed");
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
      readerStatistics.refreshLocalAudioStatistics();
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

  function bindControls() {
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

    $("offlineCacheDialog")?.addEventListener("close", restoreOfflineCacheParent);
  }

  return {
    updateOfflineProgressDensity, showOfflineCacheProgress, openOfflineCacheManager, bindControls,
  };
})();
