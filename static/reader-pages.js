/* One chapter DOM for both modes. Only the presentation uses page numbers. */
function setupReaderPages() {
  const view = $("readingView"), viewport = $("bookContent"), flow = $("bookFlow");
  const enabled = () => view.classList.contains("paged");
  const active = () => enabled() && !view.hidden && readerState.currentBookId
    && readerState.currentBookId === readerState.displayedBookId;
  let columns = 1, count = 1, spread = 0, stride = 0, anchor = null;
  let anchorLine = 0, scrollOffset = null;
  let pending = false, gesture = null, suppressClick = false, frame = 0;

  function slide(offset = 0, animate = false) {
    const motion = animate && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    flow.style.transition = motion ? "transform 220ms ease-out" : "none";
    flow.style.transform = "translateX(" + (offset - spread * stride) + "px)";
  }

  // Both rects share the same transform, including during a swipe.
  function spreadOf(element, line = 0) {
    if (!element || !stride) return 0;
    const rects = element.getClientRects();
    const left = rects[Math.min(line, rects.length - 1)]?.left ?? 0;
    return Math.max(0, Math.floor((left - flow.getBoundingClientRect().left + 1) / stride));
  }

  function atEnd() {
    return stride > 0 && (spread + 1) * columns >= count;
  }

  function display(index, animate = false) {
    spread = Math.max(0, Math.min(index, Math.ceil(count / columns) - 1));
    slide(0, animate);
    const first = spread * columns + 1;
    const label = columns === 2 && first < count ? first + "–" + (first + 1) : first;
    $("pageNumber").textContent = label + " / " + count + " 页";
    $("prevPage").disabled = !spread && !readerState.currentChapter;
    $("nextPage").disabled = atEnd() && readerState.currentChapter + 1 >= readerState.chapters.length;
  }

  function layout() {
    if (!active() || !viewport.clientWidth || !flow.clientHeight) return;
    const width = viewport.clientWidth;
    columns = width >= 900 && !view.closest(".mobile-reading") ? 2 : 1;
    const gap = Math.min(112, Math.max(32, Math.round(width * .065)));
    // Use integral column widths to avoid accumulating fractional offsets in long chapters.
    const unit = Math.floor(width / columns);
    stride = unit * columns;
    viewport.classList.toggle("spread", columns === 2);
    flow.style.width = (stride - gap) + "px";
    flow.style.setProperty("--columns", columns);
    flow.style.setProperty("--gap", gap + "px");
    flow.style.setProperty("--page-height", flow.clientHeight + "px");
    const end = flow.lastElementChild?.getClientRects();
    const last = end?.[end.length - 1];
    count = last ? Math.max(1, Math.round((last.left - flow.getBoundingClientRect().left) / unit) + 1) : 1;
    display(anchor === "end" ? Infinity : spreadOf(anchor, anchorLine));
  }

  function reflow() {
    if (!active() || frame) return;
    frame = requestAnimationFrame(() => { frame = 0; layout(); });
  }

  function open(index) {
    scrollOffset = null;
    gesture = null;
    anchorLine = 0;
    anchor = index ? readerState.sentenceElements[index] : null;
    layout();
  }

  function follow(element, behavior) {
    if (!active() || !element) return;
    const target = spreadOf(element);
    // A sentence may wrap from the previous page onto the current one.
    if (target < spread && behavior === "smooth") {
      const rects = element.getClientRects();
      if (rects.length && rects[rects.length - 1].left - flow.getBoundingClientRect().left >= spread * stride) return;
    }
    anchorLine = 0;
    scrollOffset = null;
    // A passage may be repainted after deletion or a search. Retain the
    // sentence and line as the resize anchor, never a disposable wrapper.
    const sentence = element.matches?.("u.reader-line") && element.closest(".reader-sentence");
    if (sentence) {
      const top = element.getClientRects()[0]?.top;
      const line = Array.from(sentence.getClientRects()).findIndex((rect, i) =>
        rect.top <= top && rect.bottom >= top && spreadOf(sentence, i) === target);
      anchorLine = Math.max(0, line);
    }
    anchor = sentence || element;
    if (target !== spread) display(target, behavior === "smooth" && Math.abs(target - spread) === 1);
  }

  function firstMatching(elements, predicate) {
    let low = 0, high = elements.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (predicate(elements[mid])) high = mid;
      else low = mid + 1;
    }
    return low;
  }

  // A question refers to the highlighted sentence if it is still on screen.
  // Otherwise use the first visible text, including a continuation across pages.
  function questionSentence() {
    const spans = readerState.sentenceElements;
    const current = readerState.currentSentence;
    if (!spans.length) return -1;
    if (enabled()) {
      if (!stride) return -1;
      const reaches = span => spreadOf(span, Infinity) >= spread;
      if (spans[current] && reaches(spans[current]) && spreadOf(spans[current]) <= spread) return current;
      const first = firstMatching(spans, reaches);
      return spans[first] && spreadOf(spans[first]) <= spread ? first : -1;
    }
    const bounds = viewport.getBoundingClientRect();
    const top = Math.max(0, bounds.top, $("listenToolbar").getBoundingClientRect().bottom);
    const bottom = Math.min(bounds.bottom, window.innerHeight);
    if (bottom <= top) return -1;
    const visible = span => {
      const rect = span.getBoundingClientRect();
      return rect.bottom > top && rect.top < bottom && rect.bottom > rect.top;
    };
    if (spans[current] && visible(spans[current])) return current;
    const first = firstMatching(spans, span => span.getBoundingClientRect().bottom > top);
    return spans[first] && visible(spans[first]) ? first : -1;
  }

  function land(index, animate = true) {
    scrollOffset = null;
    display(index, animate);
    const spans = readerState.sentenceElements;
    let sentence = firstMatching(spans, span => spreadOf(span) >= spread);
    anchorLine = 0;
    anchor = spans[sentence];
    if (!anchor || spreadOf(anchor) !== spread) {
      // A whole page may contain only a figure or a continuation of a long sentence.
      // Keep the visible block as the layout anchor, without inventing sentence IDs.
      sentence = Math.max(0, sentence - 1);
      const blocks = flow.children;
      const block = blocks[firstMatching(blocks, el => spreadOf(el) >= spread)];
      if (block && spreadOf(block) === spread) {
        anchor = block;
      } else {
        anchor = spans[sentence];
        const left = flow.getBoundingClientRect().left + spread * stride;
        if (anchor) anchorLine = firstMatching(anchor.getClientRects(), rect => rect.left >= left);
      }
    }
    if (index === Infinity) anchor = "end";
    else if (!spread) anchor = null;
    if (readerState.reading || !spans.length) return;
    highlightSentence(sentence);
    readerState.progressSentence = sentence;
    readerState.chapterComplete = atEnd();
    saveProgressSoon();
  }

  async function turn(delta) {
    if (!active() || pending) return;
    markUserScrollIntent();
    const next = spread + delta;
    if (next >= 0 && next * columns < count) return land(next);
    slide(0, true);
    pending = true;
    try {
      await moveChapter(delta, delta < 0);
    } catch (error) {
      $("pageNumber").textContent = "加载失败，请重试";
    } finally {
      pending = false;
    }
  }

  function scrollAnchor() {
    if (readerState.reading) return activeSentenceElement();
    if (!viewport.scrollTop) return null;
    const top = Math.max(viewport.getBoundingClientRect().top, $("listenToolbar").getBoundingClientRect().bottom);
    const spans = readerState.sentenceElements;
    return spans[firstMatching(spans, span => span.getBoundingClientRect().bottom > top)] || spans.at(-1);
  }

  const offset = row => row.getBoundingClientRect().top - viewport.getBoundingClientRect().top;

  function preservePosition(change) {
    const row = !enabled() && !view.hidden && scrollAnchor();
    const top = row && offset(row);
    change();
    if (row) viewport.scrollTop += offset(row) - top;
    reflow();
  }

  function mode(paged) {
    const change = !view.hidden && enabled() !== paged;
    if (change && paged) {
      anchorLine = 0;
      anchor = scrollAnchor();
      // A round trip should not recenter the first visible sentence on every switch.
      scrollOffset = anchor ? offset(anchor) : null;
      if (!readerState.reading && !readerState.progressFollowsAudio) {
        readerState.progressSentence = Number(anchor?.dataset.index || 0);
      }
    }
    view.classList.toggle("paged", paged);
    for (const button of $("readingMode").children) {
      button.setAttribute("aria-pressed", String((button.dataset.mode === "pages") === paged));
    }
    if (paged) {
      viewport.scrollTop = 0;
      layout();
    } else {
      gesture = null;
      flow.removeAttribute("style");
      if (change) {
        const element = anchor === "end" ? flow.lastElementChild : anchor;
        if (element && scrollOffset !== null) viewport.scrollTop += offset(element) - scrollOffset;
        else if (element) element.scrollIntoView({ block: "center", behavior: "instant" });
        else viewport.scrollTop = 0;
      }
    }
  }

  for (const button of $("readingMode").children) button.addEventListener("click", () => {
    if (button.getAttribute("aria-pressed") === "true") return;
    localStorage.setItem("readerMode", button.dataset.mode);
    mode(button.dataset.mode === "pages");
  });
  mode(localStorage.getItem("readerMode") === "pages");
  new ResizeObserver(reflow).observe(viewport);
  new MutationObserver(reflow).observe(viewport, { attributes: true, attributeFilter: ["style"] });
  document.fonts?.addEventListener("loadingdone", reflow);
  flow.addEventListener("load", reflow, true);
  flow.addEventListener("focusin", event => follow(event.target, "instant"));
  $("prevPage").addEventListener("click", () => turn(-1));
  $("nextPage").addEventListener("click", () => turn(1));

  // A selection left in the notes editor must not consume the next page gesture.
  function textSelection() {
    const selection = getSelection();
    if (selection && !selection.isCollapsed &&
        (viewport.contains(selection.anchorNode) || viewport.contains(selection.focusNode))) return selection;
    return null;
  }
  document.addEventListener("keydown", event => {
    if (!active() || readerState.actionConfirmResolve || event.defaultPrevented || event.shiftKey || event.altKey || event.metaKey || event.ctrlKey
        || document.querySelector("dialog[open]") || event.target.closest("input,select,textarea,[contenteditable],.reader-panel")) return;
    const direction = { ArrowLeft: -1, PageUp: -1, ArrowRight: 1, PageDown: 1 }[event.key];
    if (direction && !textSelection()) {
      event.preventDefault();
      turn(direction);
    }
  });

  // Give native text selection priority over turning the page, including
  // WebKit's delay between a long press and the first selectionchange.
  function cancelSwipe() {
    if (!gesture) return;
    if (viewport.hasPointerCapture(gesture.id)) viewport.releasePointerCapture(gesture.id);
    if (gesture.dx) slide(0, true);
    gesture = null;
    suppressClick = true;
  }
  document.addEventListener("selectionchange", () => {
    if (gesture && textSelection()) cancelSwipe();
  });
  viewport.addEventListener("pointerdown", event => {
    suppressClick = false;
    if (!event.isPrimary && gesture) cancelSwipe();
    if (!active() || pending || event.pointerType === "mouse" || !event.isPrimary) return;
    if (textSelection()) {
      suppressClick = true;
      return;
    }
    gesture = { id: event.pointerId, x: event.clientX, y: event.clientY, dx: 0,
      started: event.timeStamp, text: !!event.target.closest(".reader-sentence") };
  });
  viewport.addEventListener("pointermove", event => {
    if (!gesture || gesture.id !== event.pointerId) return;
    if (textSelection() || (!gesture.dx && gesture.text && event.timeStamp - gesture.started >= 350)) {
      cancelSwipe();
      return;
    }
    const dx = event.clientX - gesture.x;
    const dy = Math.abs(event.clientY - gesture.y);
    if (!gesture.dx && dy >= 9 && dy > Math.abs(dx)) {
      suppressClick = true;
      gesture = null;
      return;
    }
    if (!gesture.dx && Math.abs(dx) < 9) return;
    if (!gesture.dx) viewport.setPointerCapture(event.pointerId);
    suppressClick = true;
    gesture.dx = dx;
    const edge = dx > 0 ? spread === 0 : atEnd();
    slide(edge ? dx / 5 : dx);
  });
  function finish(event) {
    if (!gesture || gesture.id !== event.pointerId) return;
    if (textSelection()) return cancelSwipe();
    const dx = gesture.dx;
    gesture = null;
    if (event.type === "pointerup" && Math.abs(dx) >= Math.min(65, stride * .13)) turn(dx > 0 ? -1 : 1);
    else if (dx) slide(0, true);
  }
  viewport.addEventListener("pointerup", finish);
  viewport.addEventListener("pointercancel", finish);
  viewport.addEventListener("click", event => {
    if (!active() || !event.detail) return;
    if (!suppressClick && (event.target.closest("button,a,img,.reader-line") || textSelection())) return;
    const x = (event.clientX - viewport.getBoundingClientRect().left) / viewport.clientWidth;
    if (!suppressClick && x > .15 && x < .85) return;
    event.preventDefault();
    event.stopPropagation();
    if (!suppressClick) turn(x < .5 ? -1 : 1);
  }, true);
  return { enabled, atEnd, open, follow, preservePosition, textSelection, questionSentence,
    last: () => land(Infinity, false) };
}

// All typography sliders reflow around the same reading position. Range inputs
// enforce min/max and step for stored values as well as pointer/keyboard edits.
function setupReadingSliders(pages) {
  const weights = { 300: "偏细", 400: "标准", 500: "稍粗", 600: "较粗", 700: "粗体" };
  const controls = [
    ["font", "readerFontSize", "--reader-font-size", "px"],
    ["lineHeight", "readerLineHeight", "--reader-line-height", ""],
    ["paragraphSpacing", "readerParagraphSpacing", "--reader-paragraph-spacing", "em"],
    ["fontWeight", "readerFontWeight", "--reader-font-weight", ""],
  ];
  for (const [id, key, property, unit] of controls) {
    const input = $(id + "Input");
    const saved = localStorage.getItem(key);
    if (saved && Number.isFinite(Number(saved))) input.value = saved;
    function apply() {
      const label = id === "fontWeight" ? weights[input.value] : Number(input.step) < 1 ? input.valueAsNumber.toFixed(2) + " 倍" : input.value;
      $(id + "Value").textContent = label;
      input.setAttribute("aria-valuetext", label);
      pages.preservePosition(() => $("bookContent").style.setProperty(property, input.value + unit));
    }
    input.addEventListener("input", apply);
    input.addEventListener("change", () => localStorage.setItem(key, input.value));
    apply();
  }
}
