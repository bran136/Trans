/* TXT table of contents editor and chapter splitting. */
const readerToc = (() => {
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
    if (trimmed === chapter.title) return;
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
      if (data.split !== false) {
        showTocEditMessage("标题已添加，正在清理本机离线缓存…");
        await discardLocalOfflineBook(bookId);
      }
      if (readerState.currentBookId === bookId) {
        showTocEditMessage("正在刷新当前阅读内容…");
        if (data.split === false) await openBook(bookId, readerState.currentChapter, readerState.currentSentence);
        else await openBook(bookId, chapter.index, 0);
      }
      showTocEditMessage("标题已添加", "success");
    } catch (error) {
      if ($("tocLineDialog").open) showTocLineMessage(error.message, "error");
      else showTocEditMessage(error.message, "error");
    } finally {
      setTocMutationBusy(false);
    }
  }

  function bindControls() {
    $("closeTocEditBtn").addEventListener("click", () => $("tocEditDialog").close());
    $("closeTocLineBtn").addEventListener("click", () => $("tocLineDialog").close());
    $("tocLineSearch").addEventListener("input", renderTocLineRows);
  }

  return {
    openTocEditor, bindControls,
  };
})();
