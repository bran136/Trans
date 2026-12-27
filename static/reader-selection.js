// Work in the same UTF-16 coordinates as the book, without including the
// extra spaces and paragraph breaks inserted for display.
function adjustablePassage(sentences, offsets, passage) {
  const text = sentences.map(sentence => sentence.text).join('');
  const segments = typeof Intl.Segmenter === 'function'
    ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(text) : null;
  function character(index) {
    const part = segments?.containing?.(index);
    if (part) return part;
    // Older browsers still need to treat surrogate pairs as a single step.
    if (index > 0 && text.codePointAt(index - 1) > 0xffff) index--;
    return { index, segment: String.fromCodePoint(text.codePointAt(index)) };
  }
  function step(index, direction) {
    if (direction < 0) return index ? character(index - 1).index : 0;
    if (index === text.length) return index;
    const part = character(index);
    return part.index + part.segment.length;
  }
  let start = step(offsets[passage.sentence] + passage.start + 1, -1);
  let end = step(offsets[passage.last] + passage.end - 1, 1);

  function move(edge, direction) {
    if (edge === 'start') start = Math.min(step(start, direction), step(end, -1));
    else end = Math.max(step(end, direction), step(start, 1));
  }
  function sentenceAt(index, hint) {
    while (offsets[hint] > index) hint--;
    while (offsets[hint + 1] <= index) hint++;
    return hint;
  }
  function value() {
    const sentence = sentenceAt(start, passage.sentence);
    const last = sentenceAt(end - 1, passage.last);
    return { chapter: passage.chapter, sentence, start: start - offsets[sentence],
      last, end: end - offsets[last], quote: text.slice(start, end) };
  }
  function context() {
    let left = start, right = end;
    for (let i = 0; i < 10; i++) {
      left = step(left, -1);
      right = step(right, 1);
    }
    return { before: text.slice(left, start), after: text.slice(end, right),
      first: start === 0, last: end === text.length, single: step(start, 1) === end };
  }
  return { move, value, context };
}

function setupHighlightEditor(save) {
  const dialog = $('highlightRangeDialog'), preview = $('highlightPreview');
  const controls = dialog.querySelectorAll('[data-edge]');
  const confirm = $('confirmHighlight');
  let range;
  function render(edge) {
    const { before, after, first, last, single } = range.context();
    const { quote } = range.value();
    preview.children[0].textContent = before;
    preview.children[1].textContent = quote;
    preview.children[2].textContent = after;
    preview.scrollTop = edge === 'end' ? preview.scrollHeight : 0;
    for (const button of controls) {
      const back = button.dataset.step === '-1';
      button.disabled = button.dataset.edge === 'start' ? (back ? first : single) : (back ? single : last);
    }
    const tooLong = Array.from(quote).length > 2000;
    $('highlightLimit').hidden = !tooLong;
    confirm.disabled = tooLong || !quote.trim();
  }
  for (const button of controls) {
    button.onclick = () => {
      range.move(button.dataset.edge, Number(button.dataset.step));
      render(button.dataset.edge);
    };
  }
  $('cancelHighlight').onclick = () => dialog.close();
  confirm.onclick = () => {
    if (!dialog.open || confirm.disabled) return;
    const passage = range.value();
    dialog.close();
    save(passage);
  };
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    range = null;
    for (const part of preview.children) part.textContent = '';
  });
  return {
    open(passage) {
      range = adjustablePassage(readerState.sentences, readerState.sentenceOffsets, passage);
      openReaderDialog(dialog);
      render('start');
    },
    close() { if (dialog.open) dialog.close(); },
  };
}
