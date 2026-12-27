/* Reading preferences, font downloads and activation. */
const readerFonts = (() => {
  const FONT_OPTIONS = [
    { id: "lxgw-wenkai", name: "霞鹜文楷", family: '"ReaderLXGWWenKai", "LXGW WenKai", "霞鹜文楷", KaiTi, "楷体", serif', reliableOnIOS: true },
    { id: "source-serif", name: "思源宋体", family: '"ReaderSourceHanSerif", "Source Han Serif CN", "思源宋体", SimSun, "宋体", serif', reliableOnIOS: true },
    { id: "source-sans", name: "思源黑体", family: '"ReaderSourceHanSans", "Source Han Sans CN", "思源黑体", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
    { id: "jason", name: "清松手写体", family: '"ReaderJasonHandwriting", "清松手写体", "JasonHandwriting", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
    { id: "yshi-written", name: "写意体", family: '"ReaderYShiWritten", "YShi-Written", "写意体", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
    { id: "peak-plus", name: "随峰体Plus", family: '"ReaderThePeakFontPlus", "The Peak Font Plus", "随峰体Plus", "隨峰體Plus", "Microsoft YaHei", sans-serif', reliableOnIOS: true },
    { id: "system", name: "系统字体", family: '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "微软雅黑", Arial, sans-serif', reliableOnIOS: true },
    { id: "kai", name: "楷体", family: '"ReaderKai", serif', reliableOnIOS: true },
  ];
  const FONT_FAMILIES = Object.fromEntries(FONT_OPTIONS.map((font) => [font.id, font.family]));
  const FONT_WEB_FAMILIES = {
    jason: "ReaderJasonHandwriting",
    "source-serif": "ReaderSourceHanSerif",
    "source-sans": "ReaderSourceHanSans",
    "lxgw-wenkai": "ReaderLXGWWenKai",
    "yshi-written": "ReaderYShiWritten",
    "peak-plus": "ReaderThePeakFontPlus",
  };
  const FONT_DOWNLOAD_SIZES = {
    jason: "4.1 MiB",
    "source-serif": "8.0 MiB",
    "source-sans": "5.9 MiB",
    "lxgw-wenkai": "7.6 MiB",
    "yshi-written": "1.7 MiB",
    "peak-plus": "8.0 MiB",
  };
  const FONT_ASSET_URLS = {
    jason: "/static/fonts/JasonHandwriting1.woff2?v=a937a66f",
    "source-serif": "/static/fonts/SourceHanSerifCN-Regular.woff2?v=46fe8158",
    "source-sans": "/static/fonts/SourceHanSansCN-Regular.woff2?v=e766621f",
    "lxgw-wenkai": "/static/fonts/LXGWWenKai-Regular.woff2?v=8c92d1b4",
    "yshi-written": "/static/fonts/YShiWritten-Regular.woff2?v=943d3985",
    "peak-plus": "/static/fonts/ThePeakFontPlus-Regular.woff2?v=5f91f0d2",
  };
  const FONT_CACHE_NAME = "reader-font-assets-v1";
  const fontLoadPromises = new Map();
  const fontActivationPromises = new Map();
  const loadedReaderFontIds = window.readerLoadedFontIds instanceof Set
    ? window.readerLoadedFontIds
    : new Set();
  window.readerLoadedFontIds = loadedReaderFontIds;
  let fontApplyGeneration = 0;

  function availableFontOptions() {
    return FONT_OPTIONS.filter((font) =>
      (font.id !== "kai" || localKaiLoaded) && (!isIOSLike() || font.reliableOnIOS));
  }

  function normalizeFontId(fontId) {
    const options = availableFontOptions();
    return options.some((font) => font.id === fontId) ? fontId : "system";
  }

  async function openReaderFontCache() {
    if (!("caches" in window)) return null;
    try {
      return await window.caches.open(FONT_CACHE_NAME);
    } catch {
      return null;
    }
  }

  function readerFontRequest(url) {
    return new Request(new URL(url, window.location.href).href, {
      credentials: "same-origin",
    });
  }

  async function locallyCachedFontResponse(fontId) {
    const url = FONT_ASSET_URLS[fontId];
    if (!url) return null;
    const cache = await openReaderFontCache();
    if (!cache) return null;
    const stored = await cache.match(readerFontRequest(url), { ignoreVary: true }).catch(() => null);
    return stored?.ok ? stored : null;
  }

  async function downloadAndStoreReaderFont(fontId, forceRetry = false) {
    const url = FONT_ASSET_URLS[fontId];
    if (!url) return false;
    try {
      const response = await fetch(url, {
        cache: forceRetry ? "reload" : "default",
        credentials: "same-origin",
        mode: "same-origin",
      });
      if (!response.ok) return false;
      const cache = await openReaderFontCache();
      if (cache) await cache.put(readerFontRequest(url), response.clone()).catch(() => {});
      return loadReaderFontFromResponse(fontId, response);
    } catch {
      return false;
    }
  }

  async function loadReaderFontFromResponse(fontId, response) {
    const webFamily = FONT_WEB_FAMILIES[fontId];
    if (!webFamily || typeof FontFace !== "function" || !document.fonts?.add || !response) return false;
    try {
      const face = new FontFace(webFamily, await response.arrayBuffer(), {
        style: "normal",
        weight: "400",
      });
      await face.load();
      document.fonts.add(face);
      const loaded = face.status === "loaded";
      if (loaded) loadedReaderFontIds.add(fontId);
      return loaded;
    } catch {
      return false;
    }
  }

  function isReaderFontLoaded(fontId) {
    return loadedReaderFontIds.has(fontId);
  }

  async function pruneStoredReaderFonts() {
    const cache = await openReaderFontCache();
    if (!cache) return;
    const currentUrls = new Set(Object.values(FONT_ASSET_URLS).map((url) => new URL(url, window.location.href).href));
    const requests = await cache.keys().catch(() => []);
    await Promise.all(requests
      .filter((request) => !currentUrls.has(request.url))
      .map((request) => cache.delete(request)));
  }

  let localKaiLoaded = false;
  let localKaiPromise;

  async function activateLocalKaiFont() {
    if (!localKaiPromise) {
      localKaiPromise = (async () => {
        if (typeof FontFace !== "function" || !document.fonts?.add) return false;
        const names = ["Kaiti SC", "Kaiti SC Regular", "STKaiti", "KaiTi", "楷体", "Kaiti TC", "Kaiti TC Regular"];
        const face = new FontFace("ReaderKai",
          names.map((name) => `local("${name}")`).join(", "), { style: "normal", weight: "400" });
        await face.load();
        document.fonts.add(face);
        localKaiLoaded = true;
        return true;
      })().catch(() => false);
    }
    return localKaiPromise;
  }

  function setFontLoadState(fontId, state) {
    const status = document.querySelector(`.font-load-status[data-font="${fontId}"]`);
    const loadButton = document.querySelector(`.font-load-button[data-font="${fontId}"]`);
    if (!status) return;
    const labels = {
      idle: "未加载",
      loading: "加载中",
      ready: "已加载",
      failed: "加载失败",
    };
    const size = FONT_DOWNLOAD_SIZES[fontId];
    status.dataset.state = state;
    status.textContent = `${labels[state] || labels.idle}${size ? ` · ${size}` : ""}`;
    if (loadButton) {
      loadButton.disabled = state === "loading" || state === "ready";
      loadButton.textContent = state === "failed" ? "重试" : state === "ready" ? "完成" : state === "loading" ? "加载中" : "加载";
    }
  }

  function waitForFontStatusPaint() {
    return new Promise((resolve) => {
      window.requestAnimationFrame(() => window.requestAnimationFrame(resolve));
    });
  }

  async function ensureReaderFontLoaded(fontId, forceRetry = false) {
    const webFamily = FONT_WEB_FAMILIES[fontId];
    if (!webFamily) return true;
    if (!document.fonts?.add || typeof FontFace !== "function") {
      setFontLoadState(fontId, "ready");
      return true;
    }
    if (isReaderFontLoaded(fontId)) {
      setFontLoadState(fontId, "ready");
      return true;
    }
    const activated = await activateCachedReaderFont(fontId);
    if (activated) {
      setFontLoadState(fontId, "ready");
      return true;
    }
    if (!fontLoadPromises.has(fontId)) {
      setFontLoadState(fontId, "loading");
      const loadPromise = (forceRetry
        ? waitForFontStatusPaint().then(() => downloadAndStoreReaderFont(fontId, true))
        : downloadAndStoreReaderFont(fontId))
        .catch(() => false)
        .finally(() => fontLoadPromises.delete(fontId));
      fontLoadPromises.set(fontId, loadPromise);
    }
    const loaded = await fontLoadPromises.get(fontId);
    setFontLoadState(fontId, loaded ? "ready" : "failed");
    return loaded;
  }

  async function activateCachedReaderFont(fontId) {
    const webFamily = FONT_WEB_FAMILIES[fontId];
    if (!webFamily) return true;
    if (isReaderFontLoaded(fontId)) {
      setFontLoadState(fontId, "ready");
      return true;
    }
    if (fontLoadPromises.has(fontId)) {
      return fontLoadPromises.get(fontId);
    }
    if (!fontActivationPromises.has(fontId)) {
      const activationPromise = (async () => {
        const cachedResponse = await locallyCachedFontResponse(fontId);
        if (!cachedResponse) return false;
        setFontLoadState(fontId, "loading");
        return loadReaderFontFromResponse(fontId, cachedResponse);
      })()
        .catch(() => false)
        .finally(() => fontActivationPromises.delete(fontId));
      fontActivationPromises.set(fontId, activationPromise);
    }
    const loaded = await fontActivationPromises.get(fontId);
    setFontLoadState(fontId, loaded ? "ready" : "idle");
    return loaded;
  }

  function activateCachedReaderFonts() {
    availableFontOptions().forEach((font) => {
      if (!FONT_WEB_FAMILIES[font.id]) return;
      activateCachedReaderFont(font.id).then((loaded) => {
        if (!loaded) return;
        const button = document.querySelector(`.font-option[data-font="${font.id}"]`);
        if (button) button.style.fontFamily = font.family;
      });
    });
  }

  async function updateReaderFontFamily(fontId = "", announce = true, allowDownload = true) {
    const active = document.querySelector(".font-option.active");
    const value = normalizeFontId(fontId || active?.dataset.font || "system");
    const generation = ++fontApplyGeneration;
    const content = $("bookContent");
    const readingStyle = $("readingView").style;
    const applyFamily = family => readerPages.preservePosition(() => {
      if (FONT_WEB_FAMILIES[value] && family !== FONT_FAMILIES.system) {
        readingStyle.removeProperty("--reader-font-family");
        void content.offsetWidth;
      }
      readingStyle.setProperty("--reader-font-family", family);
    });
    window.localStorage.setItem("readerFontFamily", value);
    document.querySelectorAll(".font-option").forEach((button) => {
      button.classList.toggle("active", button.dataset.font === value);
    });
    if (!FONT_WEB_FAMILIES[value]) {
      content.dataset.fontState = "ready";
      applyFamily(FONT_FAMILIES[value] || FONT_FAMILIES.system);
      return;
    }
    content.dataset.fontState = "loading";
    if (announce && readerState.currentBook) {
      const fontName = FONT_OPTIONS.find((font) => font.id === value)?.name || "字体";
      setStatus(`正在加载${fontName}`);
    }
    const loaded = allowDownload
      ? await ensureReaderFontLoaded(value)
      : await activateCachedReaderFont(value);
    if (generation !== fontApplyGeneration) return;
    if (!loaded) {
      content.dataset.fontState = "failed";
      applyFamily(FONT_FAMILIES.system);
      if (announce) setStatus("字体加载失败，已临时使用系统字体");
      return;
    }
    content.dataset.fontState = "ready";
    applyFamily(FONT_FAMILIES[value]);
    if (announce && readerState.currentBook) setStatus(readerState.currentBook.title);
    const selectedButton = document.querySelector(`.font-option[data-font="${value}"]`);
    if (selectedButton) selectedButton.style.fontFamily = FONT_FAMILIES[value];
  }

  async function refreshSelectedReaderFont() {
    await activateLocalKaiFont();
    const value = normalizeFontId(window.localStorage.getItem("readerFontFamily") || "system");
    updateReaderFontFamily(value, false, false);
  }

  function renderFontPicker() {
    const picker = $("fontPicker");
    if (!picker) return;
    picker.innerHTML = "";
    availableFontOptions().forEach((font) => {
      const card = document.createElement("div");
      card.className = "font-option-card";
      const button = document.createElement("button");
      button.className = "font-option";
      button.type = "button";
      button.dataset.font = font.id;
      button.textContent = font.name;
      button.addEventListener("click", () => {
        document.querySelectorAll(".font-option").forEach((item) => item.classList.remove("active"));
        button.classList.add("active");
        button.blur();
        updateReaderFontFamily(font.id);
      });
      card.appendChild(button);

      const tools = document.createElement("div");
      tools.className = "font-load-tools";
      const status = document.createElement("span");
      status.className = "font-load-status";
      status.dataset.font = font.id;
      status.setAttribute("aria-live", "polite");
      tools.appendChild(status);
      if (FONT_WEB_FAMILIES[font.id]) {
        const loadButton = document.createElement("button");
        loadButton.className = "font-load-button";
        loadButton.type = "button";
        loadButton.dataset.font = font.id;
        loadButton.setAttribute("aria-label", `预先加载${font.name}`);
        loadButton.addEventListener("click", async () => {
          const retry = status.dataset.state === "failed";
          const loaded = await ensureReaderFontLoaded(font.id, retry);
          if (loaded) {
            button.style.fontFamily = font.family;
            if (button.classList.contains("active")) updateReaderFontFamily(font.id, false);
          }
        });
        tools.appendChild(loadButton);
        const loaded = isReaderFontLoaded(font.id);
        card.appendChild(tools);
        picker.appendChild(card);
        setFontLoadState(font.id, loaded ? "ready" : "idle");
        return;
      }
      status.dataset.state = "ready";
      status.textContent = font.id === "kai" ? "本机楷体" : "无需加载";
      button.style.fontFamily = font.family;
      card.appendChild(tools);
      picker.appendChild(card);
    });
  }

  async function restoreReaderSettings() {
    setupReadingSliders(readerPages);
    await activateLocalKaiFont();
    renderFontPicker();
    const savedFamily = window.localStorage.getItem("readerFontFamily");
    const fontId = normalizeFontId(FONT_FAMILIES[savedFamily] ? savedFamily : "system");
    if (fontId !== savedFamily) window.localStorage.setItem("readerFontFamily", fontId);
    const activeFont = document.querySelector(`.font-option[data-font="${fontId}"]`);
    if (activeFont) activeFont.classList.add("active");
    const savedPlaybackRate = Number(window.localStorage.getItem("readerPlaybackRate"));
    if ($("playbackRateSelect")) {
      $("playbackRateSelect").value = [0.8, 1, 1.2, 1.5, 2].includes(savedPlaybackRate)
        ? String(savedPlaybackRate)
        : "1";
    }
    updatePlaybackRate();
    updateReaderFontFamily(fontId, false, false);
  }

  function bindControls() {
    $("settingsBtn").addEventListener("click", () => {
      openReaderDialog($("settingsDialog"));
      activateCachedReaderFonts();
    });

    $("closeSettingsBtn").addEventListener("click", () => $("settingsDialog").close());
  }

  return {
    pruneStoredReaderFonts, ensureReaderFontLoaded, updateReaderFontFamily, refreshSelectedReaderFont,
    restoreReaderSettings, bindControls,
  };
})();
