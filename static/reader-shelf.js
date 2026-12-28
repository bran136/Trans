/* Imports, shelf listings, metadata and deletion. */
const BOOK_DATE_FORMATTER = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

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
      renderManageBooks();
      openReaderDialog($("manageDialog"));
      openBookMetadataEditor(book);
    }
  }
}

function renderBooks() {
  $("bookCount").textContent = `${readerState.books.length} 本`;
  renderBookList($("bookList"));
  if ($("manageDialog").open) renderManageBooks();
  if ($("statisticsDialog").open) readerStatistics.renderStatistics();
}

function filterLibraryBooks(books, inputId) {
  const query = $(inputId).value.trim().toLocaleLowerCase();
  return query ? books.filter(book => `${book.title || ""} ${book.author || ""}`.toLocaleLowerCase().includes(query)) : books;
}

function renderBookList(list) {
  if (!readerState.books.length) {
    list.innerHTML = '<div class="book-item"><strong>暂无书籍</strong><span>导入 TXT、EPUB 或 PDF</span></div>';
    return;
  }
  const shelfBooks = readerLibrary.filter(filterLibraryBooks(recentlyOpenedBooks(), "shelfSearch"));
  $("bookCount").textContent = shelfBooks.length !== readerState.books.length ? `${shelfBooks.length} / ${readerState.books.length} 本` : `${readerState.books.length} 本`;
  if (!shelfBooks.length) {
    list.innerHTML = '<div class="manage-empty">没有匹配的书籍</div>';
    return;
  }
  // Statistics may update the shelf. Keep unchanged images mounted, including lazy ones.
  const cards = new Map(shelfBooks.map(book => [book.id, null]));
  for (const node of Array.from(list.children)) {
    if (cards.has(node.dataset.bookId)) cards.set(node.dataset.bookId, node);
    else node.remove();
  }
  shelfBooks.forEach((book, index) => {
    let button = cards.get(book.id);
    if (!button) {
      button = document.createElement("button");
      button.type = "button";
      button.className = "book-item";
      button.dataset.bookId = book.id;
      button.innerHTML = '<strong></strong><span class="shelf-meta"></span><small></small>';
    }
    button.classList.toggle("active", book.id === readerState.currentBookId);
    const caption = readerLibrary.caption(book);
    const label = `${book.title} · ${caption}`;
    if (button.title !== label) button.title = label;
    const setText = (selector, value) => {
      const node = button.querySelector(selector);
      if (node.textContent !== value) node.textContent = value;
    };
    setText("strong", book.title);
    setText(".shelf-meta", `${formatBookAuthor(book)} · ${formatProgress(book)}`);
    setText("small", caption);
    readerLibrary.updateCover(button, book);
    button.onclick = () => openBook(book.id, book.progress?.chapter || 0, book.progress?.sentence || 0);
    if (list.children[index] !== button) list.insertBefore(button, list.children[index] || null);
  });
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
    row.querySelector('[data-action="toc-edit"]')?.addEventListener("click", () => readerToc.openTocEditor(book));
    row.querySelector('[data-action="reparse"]').addEventListener("click", () => reparseBook(book));
    row.querySelector('[data-action="clear-toc"]')?.addEventListener("click", () => clearBookToc(book));
    row.querySelector('[data-action="offline-cache"]').addEventListener("click", () => readerOffline.openOfflineCacheManager(book));
    row.querySelector('[data-action="delete"]').addEventListener("click", () => openDeleteBookConfirm(book));
    list.appendChild(row);
  });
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
    readerChat.discard(book.id);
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

function bindShelfControls() {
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

  $("manageBtn").addEventListener("click", () => {
    renderManageBooks();
    openReaderDialog($("manageDialog"));
  });

  $("closeManageBtn").addEventListener("click", () => $("manageDialog").close());
  $("manageDialog").addEventListener("close", () => {
    readerState.tocEditRequestId += 1;
    setUploadMessage("");
    renderImportJobs();
  });
  $("cancelDeleteBookBtn")?.addEventListener("click", closeDeleteBookConfirm);
  $("confirmDeleteBookBtn")?.addEventListener("click", confirmDeleteBook);

  $("bookMetadataForm").addEventListener("submit", saveBookMetadata);
  $("closeBookMetadataBtn").addEventListener("click", () => $("bookMetadataDialog").close());
}
