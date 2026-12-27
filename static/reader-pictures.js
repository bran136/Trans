/* The zoom surface owns its gestures. The chapter DOM never moves or resizes. */
const readerPictures = (() => {
  const dialog = $('pictureDialog'), stage = $('pictureStage'), image = $('picture');
  const points = new Map();
  let scale = 1, x = 0, y = 0, start, lastTap = 0, timer, opener;
  const clamp = (value, limit) => Math.max(-limit, Math.min(limit, value));
  function draw() {
    x = clamp(x, Math.max(0, (image.offsetWidth * scale - stage.clientWidth) / 2));
    y = clamp(y, Math.max(0, (image.offsetHeight * scale - stage.clientHeight) / 2));
    image.style.transform = 'translate(' + x + 'px,' + y + 'px) scale(' + scale + ')';
    $('pictureReset').textContent = Math.round(scale * 100) + '%';
    $('pictureOut').disabled = scale <= 1;
    $('pictureIn').disabled = scale >= 6;
  }
  function zoom(value, focusX = 0, focusY = 0) {
    const next = Math.min(6, Math.max(1, value));
    x = focusX - (focusX - x) * next / scale;
    y = focusY - (focusY - y) * next / scale;
    scale = next;
    draw();
  }
  function prepare(content) {
    if (dialog.open) dialog.close();
    for (const img of content.querySelectorAll('img')) {
      img.tabIndex = 0;
      img.setAttribute('role', 'button');
      img.setAttribute('aria-label', '放大查看插图');
      img.setAttribute('aria-haspopup', 'dialog');
      img.draggable = false;
      const open = event => {
        event.preventDefault();
        event.stopPropagation();
        opener = img;
        image.src = img.src;
        image.alt = img.alt || '插图';
        openReaderDialog(dialog);
        zoom(1);
      };
      img.onclick = open;
      img.onkeydown = event => { if (event.key === 'Enter' || event.key === ' ') open(event); };
    }
  }
  function position() {
    const [a, b = a] = points.values();
    const box = stage.getBoundingClientRect();
    return { x: (a.clientX + b.clientX - box.width) / 2 - box.left,
      y: (a.clientY + b.clientY - box.height) / 2 - box.top,
      distance: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) };
  }
  stage.onpointerdown = event => {
    if (event.button !== 0) return;
    clearTimeout(timer);
    stage.setPointerCapture(event.pointerId);
    points.set(event.pointerId, event);
    start = { ...position(), moved: points.size > 1 };
  };
  stage.onpointermove = event => {
    if (!points.has(event.pointerId)) return;
    const previous = position();
    points.set(event.pointerId, event);
    const p = position();
    if (Math.hypot(p.x - start.x, p.y - start.y) > 7) start.moved = true;
    x += p.x - previous.x;
    y += p.y - previous.y;
    zoom(previous.distance ? scale * p.distance / previous.distance : scale, p.x, p.y);
  };
  function finish(event) {
    if (!points.has(event.pointerId)) return;
    const p = position();
    points.delete(event.pointerId);
    if (event.type !== 'pointerup' || points.size) return;
    if (start.moved) {
      if (scale === 1 && p.y - start.y > 80 && p.y - start.y > Math.abs(p.x - start.x)) dialog.close();
    } else if (Date.now() - lastTap < 320) {
      lastTap = 0;
      zoom(scale > 1 ? 1 : 2.5, p.x, p.y);
    } else {
      lastTap = Date.now();
      timer = setTimeout(() => dialog.close(), 330);
    }
  }
  stage.onpointerup = stage.onpointercancel = stage.onlostpointercapture = finish;
  stage.onwheel = event => { event.preventDefault(); zoom(scale * (event.deltaY < 0 ? 1.2 : 1 / 1.2)); };
  $('pictureIn').onclick = () => zoom(scale * 1.5);
  $('pictureOut').onclick = () => zoom(scale / 1.5);
  $('pictureReset').onclick = () => zoom(1);
  $('pictureClose').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    lastTap = 0;
    points.clear();
    image.removeAttribute('src');
    if (opener?.isConnected) opener.focus({ preventScroll: true });
  });
  new ResizeObserver(() => { if (dialog.open) draw(); }).observe(stage);
  return { prepare };
})();
