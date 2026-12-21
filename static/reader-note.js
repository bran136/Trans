// Decorations never change the Markdown text stored in the per-book note.
// Parse the line marker before looking for emphasis so "* **text**" keeps its bold text.
function noteBlock(text) {
  if (/^(?:-{3,}|\*{3,}|_{3,})[ \t]*$/.test(text)) return { type: 'rule', length: text.length };
  const heading = /^(#{1,3})[ \t]+/.exec(text);
  if (heading) return { type: 'h' + heading[1].length, length: heading[0].length };
  const quote = /^>[ \t]*/.exec(text);
  if (quote) return { type: 'quote', length: quote[0].length };
  const list = /^([-+*]|\d{1,9}\.)[ \t]+/.exec(text);
  if (!list) return null;
  const marker = list[1], length = list[0].length;
  if (marker.endsWith('.')) {
    return { type: 'list', length, label: marker, next: (parseInt(marker, 10) + 1) + '. ' };
  }
  const task = /^\[([ xX])\](?:[ \t]+|$)/.exec(text.slice(length));
  if (!task) return { type: 'list', length, label: '•', next: marker + ' ' };
  return { type: 'list', length: length + task[0].length, checkAt: length + 1,
    checked: task[1] !== ' ', next: marker + ' [ ] ' };
}

function continueNoteList(view) {
  const { doc, selection } = view.state;
  if (view.composing || !selection.main.empty || selection.ranges.length !== 1) return false;
  const at = selection.main.head;
  const line = doc.lineAt(at);
  const block = noteBlock(line.text);
  if (block?.type !== 'list' || at < line.from + block.length) return false;
  const empty = !line.text.slice(block.length).trim();
  const from = empty ? line.from : at;
  const insert = empty ? '' : '\n' + block.next;
  view.dispatch({
    changes: { from, to: empty ? line.to : at, insert },
    selection: { anchor: from + insert.length },
    scrollIntoView: true, userEvent: 'input.type',
  });
  return true;
}

function* noteInlineTokens(text, offset = 0) {
  const tokens = /`([^`]+)`|\*\*(?=\S)([^*]+)\*\*|\*(?=\S)([^*]+)\*|~~(?=\S)([^~]+)~~|==(?=\S)((?:[^=]|=(?!=))+)==|!?\[([^\[\]]*)\]\(((?:[^()\s]|\([^()\s]*\))+)\)|https?:\/\/[^\s<>"'`，。！？、；：“”‘’（）【】]+/gi;
  for (const match of text.slice(offset).matchAll(tokens)) {
    const [raw, code, strong, em, del, highlight, label, destination] = match;
    const from = offset + match.index, to = from + raw.length;
    if (code || strong || em || del || highlight) {
      // Spaced operators in ordinary text (e.g. "2 * 3 * 4") are not delimiters.
      if (!code && /\s$/.test(strong || em || del || highlight)) continue;
      const size = code || em ? 1 : 2;
      yield { from, to, start: from + size, end: to - size,
        kind: code ? 'code' : strong ? 'strong' : em ? 'em' : del ? 'del' : 'highlight' };
      continue;
    }
    // Do not turn images, HTML or relative paths into embedded resources.
    if (raw.startsWith('!') || label === '') continue;
    let address = destination || raw.replace(/[.,;:!?]+$/, '');
    // Keep balanced parentheses in paths, but not enclosing prose punctuation.
    if (!destination && address.endsWith(')')) {
      const extra = (address.match(/\)/g) || []).length - (address.match(/\(/g) || []).length;
      if (extra > 0) address = address.slice(0, -Math.min(extra, /\)+$/.exec(address)[0].length));
    }
    if (!/^https?:\/\//i.test(address)) continue;
    let url;
    try { url = new URL(address); } catch { continue; }
    if (url.username || url.password) continue;
    const start = label ? from + 1 : from;
    const end = start + (label || address).length;
    yield { from, to: label ? to : end, start, end, kind: 'link', href: url.href };
  }
}

function createNoteEditor(cm, field) {
  const { EditorView, EditorState, ViewPlugin, Decoration } = cm;
  const hidden = Decoration.replace({});
  const marker = Decoration.mark({ class: 'note-marker' });

  class ListMarker extends cm.WidgetType {
    constructor(block) { super(); this.block = block; }
    eq(other) {
      return this.block.label === other.block.label && this.block.checked === other.block.checked;
    }
    ignoreEvent() { return this.block.checked !== undefined; }
    toDOM(view) {
      const prefix = document.createElement(this.block.label ? 'span' : 'label');
      prefix.className = 'note-prefix';
      if (this.block.label) {
        prefix.textContent = this.block.label;
      } else {
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.checked = this.block.checked;
        box.setAttribute('aria-label', '标记任务完成');
        prefix.addEventListener('mousedown', event => event.preventDefault());
        box.addEventListener('change', () => {
          // Resolve the current line on click. Earlier edits may have moved this widget.
          const line = view.state.doc.lineAt(view.posAtDOM(prefix));
          const task = noteBlock(line.text);
          if (task?.checkAt === undefined) return;
          const from = line.from + task.checkAt;
          view.dispatch({ changes: { from, to: from + 1, insert: box.checked ? 'x' : ' ' }, userEvent: 'input' });
        });
        prefix.append(box);
      }
      return prefix;
    }
  }

  function decorate(view) {
    const ranges = [];
    const { doc, selection } = view.state;
    const first = doc.lineAt(view.viewport.from).number;
    const last = doc.lineAt(view.viewport.to).number;
    for (let n = first; n <= last; n++) {
      const { from, to, text } = doc.line(n);
      const active = view.hasFocus && selection.main.from <= to && selection.main.to >= from;
      const syntax = active ? marker : hidden;
      const block = noteBlock(text);
      if (block?.type === 'list') {
        const width = Math.max(1.6, (block.label?.length || 0) * .75 + .5);
        ranges.push(Decoration.line({ class: 'note-list', attributes: { style: `--note-indent:${width}em` } }).range(from));
        const editing = active && selection.main.from < from + block.length;
        const prefix = editing ? Decoration.mark({ class: 'note-marker note-prefix' })
          : Decoration.replace({ widget: new ListMarker(block) });
        ranges.push(prefix.range(from, from + block.length));
      } else if (block) {
        const type = block.type === 'rule' && active ? 'marker' : block.type;
        ranges.push(Decoration.line({ class: 'note-' + type }).range(from));
        ranges.push(syntax.range(from, from + block.length));
      }
      for (const token of noteInlineTokens(text, block?.length || 0)) {
        if (token.start > token.from) ranges.push(syntax.range(from + token.from, from + token.start));
        const style = { class: 'note-' + token.kind };
        if (token.href) {
          style.tagName = 'a';
          style.attributes = { href: token.href, title: token.href, target: '_blank', rel: 'noopener noreferrer' };
        }
        ranges.push(Decoration.mark(style).range(from + token.start, from + token.end));
        if (token.end < token.to) ranges.push(syntax.range(from + token.end, from + token.to));
      }
    }
    return Decoration.set(ranges, true);
  }

  const markdown = ViewPlugin.fromClass(class {
    constructor(view) { this.decorations = decorate(view); }
    update(update) {
      if (update.docChanged || update.selectionSet || update.viewportChanged || update.focusChanged) {
        this.decorations = decorate(update.view);
      }
    }
  }, { decorations: plugin => plugin.decorations });

  const limit = $('bookNoteLimit');
  const editor = new EditorView({
    doc: field.value,
    extensions: [
      markdown, EditorView.lineWrapping, cm.placeholder(field.placeholder),
      cm.history(), cm.keymap.of([{ key: 'Enter', run: continueNoteList }, ...cm.historyKeymap, ...cm.defaultKeymap]),
      EditorView.contentAttributes.of({ 'aria-label': field.getAttribute('aria-label') }),
      EditorState.changeFilter.of(transaction => {
        if (!transaction.docChanged) return true;
        limit.hidden = transaction.newDoc.length <= field.maxLength;
        return limit.hidden;
      }),
      EditorView.domEventHandlers({
        compositionstart() { field.dispatchEvent(new Event('compositionstart')); },
        compositionend() { field.dispatchEvent(new Event('compositionend')); },
        mousedown(event) {
          if (event.target.closest('a.note-link') && !event.currentTarget.contains(document.activeElement)) {
            event.preventDefault();
            return true;
          }
        },
        click(event, view) {
          const link = event.target.closest('a.note-link');
          if (!link) return;
          event.preventDefault();
          if (!view.hasFocus || event.ctrlKey || event.metaKey) window.open(link.href, '_blank', 'noopener,noreferrer');
          return true;
        },
      }),
      EditorView.updateListener.of(update => {
        if (!update.docChanged) return;
        field.value = update.state.doc.toString();
        field.dispatchEvent(new Event('input'));
      }),
    ],
  });
  field.after(editor.dom);
  field.hidden = true;
  return () => {
    editor.contentDOM.blur();
    editor.destroy();
    field.hidden = false;
    limit.hidden = true;
  };
}
