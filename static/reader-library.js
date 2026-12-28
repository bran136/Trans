/* Keep shelf preferences independent from reading progress and the source cover. */
const readerLibrary = (() => {
  const labels = { unread: '未读', reading: '在读', finished: '已读' };
  const tags = $('shelfTag'), status = $('shelfStatus'), sort = $('shelfSort');
  let session;
  function state(book) {
    const choice = book.library?.status;
    if (choice && choice !== 'auto') return choice;
    return book.progress?.chapter || book.progress?.sentence || book.progress?.percent || book.progress_version ? 'reading' : 'unread';
  }
  function syncTags(select) {
    const all = [...new Set(readerState.books.flatMap(book => book.library?.tags || []))].sort((a, b) => a.localeCompare(b));
    // Replacing options on every statistics refresh would close the open picker.
    if (select.options.length === all.length + 1 && all.every((tag, i) => select.options[i + 1].value === tag)) return;
    const previous = select.value;
    select.replaceChildren(new Option('全部分类', ''), ...all.map(tag => new Option(tag, tag)));
    select.value = all.includes(previous) ? previous : '';
  }
  function filter(books) {
    syncTags(tags);
    return books.filter(book =>
      (!tags.value || book.library?.tags?.includes(tags.value)) &&
      (!status.value || (status.value === 'favorite' ? book.library?.favorite : state(book) === status.value))
    ).sort((a, b) => Number(!!b.library?.pinned) - Number(!!a.library?.pinned) ||
      (sort.value === 'added' ? b.created_at - a.created_at : sort.value === 'title' ? a.title.localeCompare(b.title) : 0));
  }
  for (const field of [tags, status, sort]) field.addEventListener('change', () => renderBookList($('bookList')));

  function caption(book) {
    const library = book.library || {};
    return [library.pinned && '置顶', library.favorite && '★', labels[state(book)], ...(library.tags || [])].filter(Boolean).join(' · ');
  }

  function updateCover(button, book) {
    const previous = button.querySelector('.shelf-cover');
    // An original cover can have the same URL after restoring a different edition.
    const revision = book.content_revision || '';
    if (book.cover_url && previous?.getAttribute('src') === book.cover_url && previous.dataset.revision === revision) return;
    const shortTitle = () => Array.from(button.querySelector('strong').textContent).slice(0, 14).join('');
    if (!book.cover_url && previous?.tagName === 'SPAN') {
      const title = shortTitle();
      if (previous.textContent !== title) previous.textContent = title;
      return;
    }
    function fallback() {
      const face = document.createElement('span');
      face.className = 'shelf-cover';
      face.setAttribute('aria-hidden', 'true');
      face.style.setProperty('--cover-hue', String(parseInt(book.id.slice(0, 4), 16) % 360));
      face.textContent = shortTitle();
      return face;
    }
    const cover = book.cover_url ? new Image() : fallback();
    if (book.cover_url) {
      cover.className = 'shelf-cover';
      cover.dataset.revision = revision;
      cover.loading = 'lazy';
      cover.alt = '';
      cover.onerror = () => cover.replaceWith(fallback());
      cover.src = book.cover_url;
    }
    if (previous) previous.replaceWith(cover);
    else button.prepend(cover);
  }

  function edit(book) {
    session = { book };
    saving(false);
    const library = book.library || {};
    $('libraryTags').value = (library.tags || []).join('，');
    $('libraryStatus').value = library.status || 'auto';
    $('libraryFavorite').checked = !!library.favorite;
    $('libraryPinned').checked = !!library.pinned;
    $('coverFile').value = '';
    $('coverPreview').hidden = !book.cover_url;
    if (book.cover_url) $('coverPreview').src = book.cover_url;
    $('resetCover').disabled = !library.custom;
  }
  $('chooseCover').onclick = () => $('coverFile').click();
  $('resetCover').onclick = () => {
    session.cover = '';
    $('coverFile').value = '';
    $('coverPreview').hidden = true;
    $('resetCover').disabled = true;
    showBookMetadataMessage('保存后将使用默认封面');
  };
  $('coverFile').onchange = async event => {
    const file = event.target.files[0], own = session;
    if (!file) return;
    const url = URL.createObjectURL(file);
    own.loading = true;
    showBookMetadataMessage('正在处理封面…', 'pending');
    try {
      if (file.size > 10 * 1024 * 1024 || !/^image\/(png|jpeg|webp)$/.test(file.type)) throw Error();
      const image = new Image();
      image.src = url;
      await image.decode();
      if (own !== session || file !== $('coverFile').files[0]) return;
      const canvas = document.createElement('canvas');
      const scale = Math.min(1, 420 / image.width, 600 / image.height);
      canvas.width = Math.max(1, Math.round(image.width * scale));
      canvas.height = Math.max(1, Math.round(image.height * scale));
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = 'white';
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      let data = canvas.toDataURL('image/jpeg', .82);
      if (data.length > 160000) data = canvas.toDataURL('image/jpeg', .55);
      if (data.length > 160000 || !data.includes(',')) throw Error();
      own.cover = data.split(',')[1];
      $('coverPreview').src = data;
      $('coverPreview').hidden = false;
      $('resetCover').disabled = false;
      showBookMetadataMessage('');
    } catch {
      if (own === session && file === $('coverFile').files[0]) showBookMetadataMessage('请选择 10 MB 以内的 JPG、PNG 或 WebP 图片', 'error');
    } finally {
      URL.revokeObjectURL(url);
      if (file === $('coverFile').files[0] || !$('coverFile').files.length) own.loading = false;
    }
  };
  function saving(busy) {
    for (const field of $('bookMetadataForm').querySelectorAll('input,select,button:not(#closeBookMetadataBtn)')) field.disabled = busy;
    if (!busy) $('resetCover').disabled = !(session.cover ?? session.book.library?.custom);
  }
  function payload(title, author) {
    if (session.loading) throw Error('请等待封面处理完成');
    const { book, cover } = session;
    const data = { library: {
      tags: [...new Set($('libraryTags').value.split(/[,，]/).map(t => t.trim()).filter(Boolean))],
      status: $('libraryStatus').value, favorite: $('libraryFavorite').checked, pinned: $('libraryPinned').checked,
      version: book.library?.version || '', cover,
    } };
    if (title !== book.title) data.title = title;
    if (author !== (book.author || '')) data.author = author;
    return data;
  }
  return { edit, filter, syncTags, caption, updateCover, payload, saving, session: () => session };
})();
