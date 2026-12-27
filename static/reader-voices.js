/* MiMo balance, TTS settings, voice selection and server cache status. */
const readerVoices = (() => {
  let ttsCacheStatsRetryTimer = null;

  function showTtsConfigMessage(text, type = "", source = "") {
    const message = $("ttsConfigMessage");
    message.dataset.source = source;
    message.className = `reader-config-message ${type}`.trim();
    window.TransUI.feedback(message, text || "", type || "info");
  }

  function formatBalanceTime(timestamp) {
    if (!timestamp) return "未更新";
    const date = new Date(Number(timestamp) * 1000);
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    const hours = String(date.getHours()).padStart(2, "0");
    const minutes = String(date.getMinutes()).padStart(2, "0");
    const seconds = String(date.getSeconds()).padStart(2, "0");
    return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`;
  }

  function formatMimoBalance() {
    const balance = readerState.mimoBalance;
    if (!ttsReady()) return "";
    const hasBalance = !!balance?.total_balance && !!balance?.currency;
    const symbol = hasBalance ? (balance.currency === "CNY" ? "¥" : `${balance.currency} `) : "";
    const value = hasBalance ? `${symbol}${balance.total_balance}` : "";
    if (readerState.mimoBalanceError) {
      const seconds = Math.ceil((readerState.mimoBalanceRetryAt - Date.now()) / 1000);
      const retry = seconds > 0 ? `，${seconds} 秒后重试` : "";
      const previous = hasBalance ? `${value}（上次更新 ${formatBalanceTime(balance.updated_at)}） · ` : "";
      return `MiMo 余额：${previous}${readerState.mimoBalanceError}${retry}`;
    }
    if (!hasBalance) return "MiMo 余额：查询中…";
    return `MiMo 余额：${value} · 更新于 ${formatBalanceTime(balance.updated_at)}`;
  }

  function renderMimoBalance() {
    const node = $("mimoBalance");
    const panel = $("mimoBalancePanel");
    if (!node) return;
    node.textContent = formatMimoBalance();
    if (panel) panel.hidden = !ttsReady();
  }

  function stopMimoBalanceCountdown() {
    window.clearInterval(readerState.mimoBalanceCountdownTimer);
    readerState.mimoBalanceCountdownTimer = null;
  }

  function startMimoBalanceCountdown() {
    stopMimoBalanceCountdown();
    renderMimoBalance();
    readerState.mimoBalanceCountdownTimer = window.setInterval(() => {
      renderMimoBalance();
      if (!readerState.mimoBalanceRetryAt || Date.now() >= readerState.mimoBalanceRetryAt) {
        stopMimoBalanceCountdown();
      }
    }, 1000);
  }

  function scheduleMimoBalanceRefresh(seconds = 900) {
    window.clearTimeout(readerState.mimoBalanceTimer);
    const delay = Math.max(1, Math.min(seconds, 900)) * 1000;
    readerState.mimoBalanceRefreshAt = Date.now() + delay;
    readerState.mimoBalanceTimer = window.setTimeout(loadMimoBalance, delay);
  }

  async function loadMimoBalance(options = {}) {
    const force = !!options.force;
    if (!force && $("refreshMimoBalanceBtn").classList.contains("ui-busy")) return false;
    if ((!force && document.hidden) || !ttsReady()) return false;
    const requestId = ++readerState.mimoBalanceRequestId;
    window.clearTimeout(readerState.mimoBalanceTimer);
    readerState.mimoBalanceRefreshAt = Infinity;
    window.clearTimeout(readerState.mimoBalanceRetryTimer);
    readerState.mimoBalanceRetryAt = 0;
    stopMimoBalanceCountdown();
    renderMimoBalance();
    try {
      const data = await api(`/api/reader/mimo-balance${force ? "?force=1" : ""}`);
      if (requestId !== readerState.mimoBalanceRequestId) return false;
      readerState.mimoBalance = data.balance;
      readerState.ttsConfig.balance_status = data.balance;
      readerState.mimoBalanceError = "";
      scheduleMimoBalanceRefresh(data.refresh_after);
      renderMimoBalance();
      const message = $("ttsConfigMessage");
      if (message.dataset.source === "balance" && message.dataset.feedback === "error") showTtsConfigMessage("");
      return true;
    } catch (error) {
      if (requestId !== readerState.mimoBalanceRequestId) return false;
      if (error.data && "balance" in error.data) readerState.mimoBalance = error.data.balance;
      readerState.mimoBalanceError = error.message || "查询失败";
      const paused = ["invalid_key", "unsupported_gateway", "config_changed", "request_failed"].includes(error.code);
      const shouldRetry = !options.retry && (!error.code || error.code === "temporary_failure");
      if (shouldRetry) {
        readerState.mimoBalanceRetryAt = Date.now() + 15 * 1000;
        readerState.mimoBalanceRetryTimer = window.setTimeout(() => loadMimoBalance({ force, retry: true }), 15 * 1000);
        startMimoBalanceCountdown();
      }
      if (paused) {
        readerState.mimoBalanceRefreshAt = Infinity;
        window.clearTimeout(readerState.mimoBalanceTimer);
        readerState.mimoBalanceTimer = null;
      } else {
        scheduleMimoBalanceRefresh();
      }
      renderMimoBalance();
      return false;
    }
  }

  function startMimoBalanceRefresh() {
    window.clearTimeout(readerState.mimoBalanceTimer);
    window.clearTimeout(readerState.mimoBalanceRetryTimer);
    stopMimoBalanceCountdown();
    readerState.mimoBalanceRequestId++;
    readerState.mimoBalanceRefreshAt = 0;
    readerState.mimoBalanceError = "";
    readerState.mimoBalanceRetryAt = 0;
    if (!ttsReady()) readerState.mimoBalance = null;
    renderMimoBalance();
    loadMimoBalance();
  }

  function refreshMimoBalanceWhenVisible() {
    if (document.hidden || !ttsReady()) return;
    if (Date.now() >= readerState.mimoBalanceRefreshAt) {
      loadMimoBalance();
    }
  }

  function renderTtsCacheStats(stats = {}) {
    const node = $("ttsCacheStats");
    if (!node) return;
    if (stats.ready === false) {
      node.textContent = stats.refreshing ? "正在后台统计音频缓存…" : "缓存统计尚未就绪，请重新打开";
      return;
    }
    const entries = Number(stats.cache_entries ?? stats.entries ?? 0);
    const fixed = Number(stats.fixed_entries ?? stats.pinned_entries ?? 0);
    node.textContent = "缓存 " + entries + "句 · " + formatBytes(
      stats.cache_disk_size_bytes ?? stats.disk_size_bytes ?? stats.size_bytes,
    )
      + "/" + formatBytes(stats.limit_bytes)
      + " · 固定 " + fixed + "句/" + formatBytes(
        stats.fixed_disk_size_bytes ?? stats.pinned_disk_size_bytes ?? stats.pinned_size_bytes ?? 0,
      )
      + " · 有效" + (stats.ttl_days || 7) + "天 · 更新" + formatCacheTime(stats.newest_accessed_at);
  }

  function scheduleTtsCacheStatsRetry(stats, attempt = 0) {
    window.clearTimeout(ttsCacheStatsRetryTimer);
    if (!stats?.refreshing || !$("ttsDialog").open || attempt >= 60) return;
    ttsCacheStatsRetryTimer = window.setTimeout(async () => {
      if (!$("ttsDialog").open) return;
      try {
        const data = await api("/api/reader/tts-config");
        const latest = data.config?.cache_stats || {};
        if (readerState.ttsConfig) readerState.ttsConfig.cache_stats = latest;
        renderTtsCacheStats(latest);
        scheduleTtsCacheStatsRetry(latest, attempt + 1);
      } catch {
        // The regular config reload will retry later.
      }
    }, 5000);
  }

  async function loadTtsConfig() {
    const data = await api("/api/reader/tts-config");
    readerState.ttsConfig = data.config;
    renderTtsConfig();
    scheduleTtsCacheStatsRetry(data.config?.cache_stats || {});
  }

  function resizeTtsStylePrompt() {
    const textarea = $("ttsStylePrompt");
    if (!textarea) return;
    if (!window.matchMedia("(max-width: 760px)").matches) {
      textarea.style.height = "";
      textarea.style.overflowY = "";
      return;
    }
    textarea.style.height = "auto";
    const maxHeight = Math.max(38, Math.min(180, Math.round(window.innerHeight * 0.28)));
    const contentHeight = Math.max(38, textarea.scrollHeight);
    textarea.style.height = `${Math.min(contentHeight, maxHeight)}px`;
    textarea.style.overflowY = contentHeight > maxHeight ? "auto" : "hidden";
  }

  function renderTtsConfig() {
    const config = readerState.ttsConfig || {};
    readerState.mimoBalance = config.balance_status || null;
    $("ttsEnabled").checked = !!config.enabled;
    $("ttsApiKey").value = "";
    $("ttsApiKey").placeholder = config.api_key_configured ? "已配置，留空不修改" : "未配置";
    $("ttsBaseUrl").value = config.base_url || "";
    $("ttsBaseUrl").disabled = !config.allow_custom_base_url;
    $("ttsBaseUrl").title = "服务端接口地址只能在服务器 .env 中修改";
    $("ttsModel").innerHTML = "";
    const modelOptions = config.model_options || [];
    const models = modelOptions.includes(config.model) ? modelOptions : [config.model, ...modelOptions].filter(Boolean);
    const modelLabels = {
      "mimo-v2.5-tts": "mimo-v2.5-tts · 预置音色",
    };
    models.forEach((model) => $("ttsModel").appendChild(selectOption(modelLabels[model] || model, model, model === config.model)));
    renderTtsVoiceOptions(config);
    $("ttsChunkChars").value = config.chunk_chars ?? 260;
    $("ttsStylePrompt").value = config.style_prompt || "";
    window.requestAnimationFrame(resizeTtsStylePrompt);
    $("ttsCacheEnabled").checked = config.cache_enabled !== false;
    renderTtsCacheStats(config.cache_stats || {});
    renderQuickVoiceOptions(config);
    if ($("listenToolbar")) $("listenToolbar").hidden = !ttsReady(config);
    setListenStatus(ttsReady(config) ? "点击句子可从该句开始读" : "听书未启用");
    startMimoBalanceRefresh();
  }

  function ttsVoicesForModel(config = readerState.ttsConfig || {}, model = "") {
    const selectedModel = model || $("ttsModel")?.value || config.model || "mimo-v2.5-tts";
    const allVoices = config.voice_options || [];
    return allVoices.filter((voice) => voice.id !== "mimo_default" && (voice.models || []).includes(selectedModel));
  }

  function voiceOptionLabel(voice) {
    return `${voice.name || voice.id} · ${voice.language || ""}${voice.gender ? ` ${voice.gender}` : ""}`.trim();
  }

  function selectedTtsVoiceId(config) {
    return !config.voice_id || config.voice_id === "mimo_default" ? "冰糖" : config.voice_id;
  }

  function renderTtsVoiceOptions(config = readerState.ttsConfig || {}) {
    const voices = ttsVoicesForModel(config);
    const selectedVoice = selectedTtsVoiceId(config);
    $("ttsVoiceId").innerHTML = "";
    $("ttsVoiceId").disabled = false;
    voices.forEach((voice) => {
      $("ttsVoiceId").appendChild(selectOption(voiceOptionLabel(voice), voice.id, voice.id === selectedVoice));
    });
    if (selectedVoice && !voices.some((voice) => voice.id === selectedVoice)) {
      $("ttsVoiceId").appendChild(selectOption(selectedVoice, selectedVoice, true));
    }
  }

  function renderQuickVoiceOptions(config = readerState.ttsConfig || {}) {
    const select = $("quickVoiceSelect");
    if (!select) return;
    select.innerHTML = "";
    const voices = ttsVoicesForModel(config, config.model);
    const selectedVoice = selectedTtsVoiceId(config);
    voices.forEach((voice) => {
      select.appendChild(selectOption(voiceOptionLabel(voice), voice.id, voice.id === selectedVoice));
    });
    if (selectedVoice && !voices.some((voice) => voice.id === selectedVoice)) {
      select.appendChild(selectOption(selectedVoice, selectedVoice, true));
    }
    select.disabled = !ttsReady(config);
    resizeQuickVoiceSelect();
  }

  function resizeQuickVoiceSelect() {
    const select = $("quickVoiceSelect");
    if (!select) return;
    if (window.matchMedia("(max-width: 760px)").matches) {
      select.style.width = "";
      return;
    }
    const label = select.selectedOptions?.[0]?.textContent || select.value || "";
    const canvas = resizeQuickVoiceSelect.canvas || document.createElement("canvas");
    resizeQuickVoiceSelect.canvas = canvas;
    const context = canvas.getContext("2d");
    const style = window.getComputedStyle(select);
    context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const measured = Math.ceil(context.measureText(label).width);
    const width = Math.min(Math.max(measured + 64, 178), 360);
    select.style.width = `${width}px`;
  }

  function ttsConfigPayload(overrides = {}) {
    const config = readerState.ttsConfig || {};
    return {
      enabled: $("ttsEnabled") ? $("ttsEnabled").checked : !!config.enabled,
      api_key: $("ttsApiKey") ? $("ttsApiKey").value : "",
      base_url: config.allow_custom_base_url
        ? ($("ttsBaseUrl")?.value || config.base_url)
        : config.base_url,
      model: $("ttsModel")?.value || config.model,
      voice_id: $("ttsVoiceId")?.value || config.voice_id,
      style_prompt: $("ttsStylePrompt")?.value ?? config.style_prompt ?? "",
      chunk_chars: Number($("ttsChunkChars")?.value || config.chunk_chars || 260),
      cache_enabled: $("ttsCacheEnabled") ? $("ttsCacheEnabled").checked : config.cache_enabled !== false,
      ...overrides,
    };
  }

  async function saveTtsConfig() {
    const button = $("saveTtsConfigBtn");
    if (button.disabled || $("refreshMimoBalanceBtn").disabled) return;
    const previousConfigured = !!readerState.ttsConfig?.api_key_configured;
    const payload = ttsConfigPayload();
    if (payload.enabled && !payload.api_key && !previousConfigured) {
      showTtsConfigMessage("请先配置 API Key", "error");
      return;
    }
    const finish = window.TransUI.busyButton(button);
    $("refreshMimoBalanceBtn").disabled = true;
    try {
      showTtsConfigMessage("正在保存…", "pending");
      const data = await api("/api/reader/tts-config", { method: "PUT", body: JSON.stringify(payload) });
      readerState.ttsConfig = data.config;
      if (readerState.reading) stopListening(false);
      renderTtsConfig();
      showTtsConfigMessage("听书配置已保存", "success");
    } catch (error) {
      showTtsConfigMessage(error.message, "error");
    } finally { finish(); $("refreshMimoBalanceBtn").disabled = false; }
  }

  async function refreshMimoBalance() {
    const button = $("refreshMimoBalanceBtn");
    if (button.disabled || $("saveTtsConfigBtn").disabled) return;
    $("saveTtsConfigBtn").disabled = true;
    const finish = window.TransUI.busyButton(button);
    showTtsConfigMessage("正在查询余额…", "pending", "balance");
    try {
      const updated = await loadMimoBalance({ force: true });
      showTtsConfigMessage(updated ? "余额已更新" : "余额查询失败，请查看下方提示", updated ? "success" : "error", "balance");
    } finally { finish(); $("saveTtsConfigBtn").disabled = false; }
  }

  async function changeQuickVoice() {
    const select = $("quickVoiceSelect");
    if (!select) return;
    resizeQuickVoiceSelect();
    const voiceId = select.value;
    if (!voiceId || !readerState.ttsConfig) return;
    const wasReading = readerState.reading;
    if (wasReading) stopListening(false);
    setListenStatus("正在切换音色");
    try {
      const data = await api("/api/reader/tts-config", {
        method: "PUT",
        body: JSON.stringify(ttsConfigPayload({
          enabled: readerState.ttsConfig.enabled,
          api_key: "",
          voice_id: voiceId,
        })),
      });
      readerState.ttsConfig = data.config;
      if (readerState.reading) stopListening(false);
      renderTtsConfig();
      setListenStatus(wasReading ? "音色已切换，请重新开始朗读" : "音色已切换");
    } catch (error) {
      setListenStatus(error.message);
      renderQuickVoiceOptions(readerState.ttsConfig || {});
    }
  }

  function bindControls() {
    $("quickVoiceSelect")?.addEventListener("change", () => changeQuickVoice().catch((error) => setListenStatus(error.message)));

    $("saveTtsConfigBtn").addEventListener("click", () => saveTtsConfig());
    // This form isolates the API secret from unrelated search inputs. Save remains
    // an explicit button action; Enter must not navigate or submit the secret.
    $("ttsServiceConfigForm").addEventListener("submit", event => event.preventDefault());
    $("refreshMimoBalanceBtn")?.addEventListener("click", () => refreshMimoBalance());
    $("ttsModel").addEventListener("change", () => renderTtsVoiceOptions());
    $("ttsStylePrompt").addEventListener("input", resizeTtsStylePrompt);

    $("ttsBtn").addEventListener("click", () => {
      loadTtsConfig().catch((error) => showTtsConfigMessage(error.message, "error"));
      openReaderDialog($("ttsDialog"));
      window.requestAnimationFrame(resizeTtsStylePrompt);
    });

    $("closeTtsBtn").addEventListener("click", () => $("ttsDialog").close());
  }

  function stopCacheStatsRetry() {
    window.clearTimeout(ttsCacheStatsRetryTimer);
  }

  return {
    refreshMimoBalanceWhenVisible, loadTtsConfig, resizeTtsStylePrompt, resizeQuickVoiceSelect,
    bindControls, stopCacheStatsRetry,
  };
})();
