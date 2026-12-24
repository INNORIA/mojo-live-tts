/* Mojo Studio — user web app (vanilla JS). */
(function () {
  "use strict";

  const $ = Mojo.$;
  const cfg = window.MOJO_CONFIG || {};
  const MAX_CHARS = cfg.maxTextChars || 5000;

  const state = {
    csrf: null,
    me: null,
    mode: "clone",
    selectedVoice: null,
    voices: [],
    voiceTotal: 0,
    voiceOffset: 0,
    voiceHasMore: false,
    voiceSeq: 0,
    voiceLoading: false,
    previewAudio: null,
    previewButton: null,
    historyOffset: 0,
    historyHasMore: false,
    historyLoaded: false,
    audioCache: new Map(),
    resultUrl: null,
    lastResult: null,
    busy: false,
    booted: false,
  };

  // ------------------------------------------------------------- elements --

  const els = {
    authView: $("#auth-view"),
    appView: $("#app-view"),
    loginForm: $("#login-form"),
    loginKey: $("#login-key"),
    loginSubmit: $("#login-submit"),
    loginError: $("#login-error"),
    engineBadge: $("#engine-badge"),
    keyChip: $("#key-chip"),
    logoutBtn: $("#logout-btn"),
    modeTabs: Mojo.$$(".mode-tab"),
    modePanels: {
      clone: $("#mode-clone"),
      design: $("#mode-design"),
      auto: $("#mode-auto"),
    },
    selectedVoice: $("#selected-voice"),
    selectedVoiceAvatar: $("#selected-voice-avatar"),
    selectedVoiceName: $("#selected-voice-name"),
    selectedVoiceSub: $("#selected-voice-sub"),
    selectedVoicePlay: $("#selected-voice-play"),
    selectedVoiceClear: $("#selected-voice-clear"),
    voiceSearch: $("#voice-search"),
    voiceLanguage: $("#voice-language"),
    voiceGender: $("#voice-gender"),
    voiceCount: $("#voice-count"),
    cloneableBadge: $("#cloneable-badge"),
    voiceResults: $("#voice-results"),
    voiceLoadMore: $("#voice-load-more"),
    instruct: $("#instruct"),
    text: $("#text"),
    charCounter: $("#char-counter"),
    language: $("#language"),
    responseFormat: $("#response-format"),
    speed: $("#speed"),
    speedValue: $("#speed-value"),
    useDuration: $("#use-duration"),
    duration: $("#duration"),
    optNumStep: $("#opt-num-step"),
    optGuidance: $("#opt-guidance"),
    optTShift: $("#opt-t-shift"),
    optNormalize: $("#opt-normalize"),
    optDenoise: $("#opt-denoise"),
    generateBtn: $("#generate-btn"),
    generateIcon: $("#generate-icon"),
    generateLabel: $("#generate-label"),
    generateHint: $("#generate-hint"),
    clearFormBtn: $("#clear-form-btn"),
    ttsError: $("#tts-error"),
    resultPanel: $("#result-panel"),
    resultAudio: $("#result-audio"),
    resultMeta: $("#result-meta"),
    resultSub: $("#result-sub"),
    resultDownload: $("#result-download"),
    resultClose: $("#result-close"),
    quotaBadge: $("#quota-badge"),
    quotaLabel: $("#quota-label"),
    quotaBar: $("#quota-bar"),
    quotaFill: $("#quota-fill"),
    quotaUsed: $("#quota-used"),
    quotaReset: $("#quota-reset"),
    statMonthRequests: $("#stat-month-requests"),
    statMonthChars: $("#stat-month-chars"),
    statTotalRequests: $("#stat-total-requests"),
    statAudioSeconds: $("#stat-audio-seconds"),
    rateLimitText: $("#rate-limit-text"),
    keyMeta: $("#key-meta"),
    keyExpiry: $("#key-expiry"),
    historyList: $("#history-list"),
    historyMore: $("#history-more"),
    historyRefresh: $("#history-refresh"),
    curlExample: $("#curl-example"),
    copyCurl: $("#copy-curl"),
  };

  // ------------------------------------------------------------- helpers --

  function initials(name) {
    const text = String(name || "?").trim();
    if (!text) return "?";
    const parts = text.replace(/[^\p{L}\p{N}\s]/gu, " ").split(/\s+/).filter(Boolean);
    if (!parts.length) return text.slice(0, 1).toUpperCase();
    if (parts.length === 1) return parts[0].slice(0, 1).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function genderLabel(value) {
    if (value === "female") return "Nữ";
    if (value === "male") return "Nam";
    return value || "";
  }

  function voiceSubtitle(v) {
    const parts = [];
    if (v.language) parts.push(String(v.language).toUpperCase());
    if (v.gender) parts.push(genderLabel(v.gender));
    if (v.provider) parts.push(v.provider);
    if (v.styles && v.styles.length) parts.push(v.styles.slice(0, 2).join(", "));
    return parts.join(" · ");
  }

  function modeLabel(mode) {
    if (mode === "clone") return "Clone giọng";
    if (mode === "design") return "Thiết kế giọng";
    return "Tự động";
  }

  function isAuthError(err) {
    if (!err || err.status !== 401) return false;
    return [
      "user_session_invalid",
      "key_revoked",
      "key_expired",
      "unauthenticated",
      "invalid_api_key",
    ].indexOf(err.code) !== -1;
  }

  function showError(message) {
    els.ttsError.textContent = message;
    els.ttsError.hidden = false;
  }

  function hideError() {
    els.ttsError.hidden = true;
    els.ttsError.textContent = "";
  }

  function updateCurl() {
    const origin = window.location.origin;
    const voice = state.selectedVoice ? state.selectedVoice.id : "<voice_id>";
    const text = $("#text") ? "" : "";
    void text;
    const sampleText = "Xin chào, đây là Mojo TTS.";
    els.curlExample.textContent =
      'curl -X POST "' + origin + '/v1/tts" \\\n' +
      '  -H "Authorization: Bearer mjk_..." \\\n' +
      '  -H "Content-Type: application/json" \\\n' +
      "  -d '{\"model\":\"" + (cfg.modelId || "mojo-tts-1") + "\",\"text\":\"" + sampleText +
      '","voice_id":"' + voice + '","response_format":"mp3"}\' \\\n' +
      "  --output out.mp3";
  }

  // ---------------------------------------------------------------- auth ---

  function showAuth(message) {
    els.appView.hidden = true;
    els.authView.hidden = false;
    if (message) {
      els.loginError.textContent = message;
      els.loginError.hidden = false;
    } else {
      els.loginError.hidden = true;
    }
    setTimeout(function () {
      els.loginKey.focus();
    }, 30);
  }

  function showApp() {
    els.authView.hidden = true;
    els.appView.hidden = false;
  }

  async function handleLogin(event) {
    event.preventDefault();
    const raw = els.loginKey.value.trim();
    if (!raw) {
      els.loginError.textContent = "Vui lòng nhập API key.";
      els.loginError.hidden = false;
      return;
    }
    els.loginSubmit.disabled = true;
    els.loginSubmit.textContent = "Đang kiểm tra…";
    els.loginError.hidden = true;
    try {
      const data = await Mojo.api("/api/user/login", {
        method: "POST",
        body: { api_key: raw },
      });
      state.csrf = data.csrf_token || null;
      els.loginKey.value = "";
      const me = await Mojo.api("/api/user/me");
      enterApp(me);
      Mojo.toast("Đăng nhập thành công. Chúc bạn tạo giọng vui vẻ!", "ok", 2200);
    } catch (err) {
      els.loginError.textContent = Mojo.readError(err);
      els.loginError.hidden = false;
    } finally {
      els.loginSubmit.disabled = false;
      els.loginSubmit.textContent = "Vào Studio";
    }
  }

  async function handleLogout() {
    try {
      await Mojo.api("/api/user/logout", { method: "POST", csrf: state.csrf });
    } catch (_) {
      /* ignore */
    }
    resetSession();
    showAuth();
    Mojo.toast("Đã đăng xuất.", "ok", 1800);
  }

  function resetSession() {
    state.csrf = null;
    state.me = null;
    state.selectedVoice = null;
    state.voices = [];
    state.voiceOffset = 0;
    state.historyOffset = 0;
    state.historyHasMore = false;
    state.historyLoaded = false;
    if (state.resultUrl) {
      URL.revokeObjectURL(state.resultUrl);
      state.resultUrl = null;
    }
    state.lastResult = null;
    state.audioCache.forEach(function (url) {
      URL.revokeObjectURL(url);
    });
    state.audioCache.clear();
    els.historyList.innerHTML = "";
    els.voiceResults.innerHTML = "";
    els.resultPanel.hidden = true;
    els.selectedVoice.hidden = true;
    document.querySelectorAll("audio").forEach(function (a) {
      a.pause();
    });
  }

  function enterApp(me) {
    showApp();
    applyMe(me);
    loadFacets();
    loadVoices(true);
    loadHistory(true);
    updateCurl();
  }

  // ---------------------------------------------------------------- me -----

  function applyMe(me) {
    if (!me) return;
    state.me = me;
    if (me.csrf_token) state.csrf = me.csrf_token;
    const key = me.key || me.user || {};
    const usage = key.usage || {};
    const quota = me.quota || {};

    els.keyChip.textContent = (key.name || "key") + " · " + (key.masked_key || "");
    els.keyMeta.textContent = key.masked_key || "—";
    els.keyExpiry.textContent = key.expires_at ? Mojo.fmt.datetime(key.expires_at) : "Không hết hạn";

    // Engine badge
    const status = (me.server && me.server.engine_status) || "unknown";
    els.engineBadge.className = "badge " + (status === "ready" ? "ok" : status === "error" ? "danger" : "warn");
    els.engineBadge.textContent = "engine: " + status;

    // Quota
    const used = Number(quota.used || 0);
    const unlimited = !!quota.unlimited || quota.limit === null || quota.limit === undefined;
    const limit = unlimited ? null : Number(quota.limit);
    els.quotaLabel.textContent = "Ký tự đã dùng trong tháng (UTC)";
    if (unlimited) {
      els.quotaBadge.textContent = "∞ Không giới hạn";
      els.quotaBadge.className = "badge ok";
      els.quotaFill.style.width = "0%";
      els.quotaBar.className = "quota-bar";
      els.quotaUsed.textContent = Mojo.fmt.num(used) + " ký tự đã dùng";
    } else {
      const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 100;
      els.quotaBadge.textContent = Mojo.fmt.pct(limit > 0 ? used / limit : 1, 0);
      els.quotaBadge.className = "badge " + (pct >= 90 ? "danger" : pct >= 75 ? "warn" : "accent");
      els.quotaFill.style.width = pct.toFixed(1) + "%";
      els.quotaBar.className = "quota-bar" + (pct >= 90 ? " danger" : pct >= 75 ? " warn" : "");
      els.quotaUsed.textContent = Mojo.fmt.num(used) + " / " + Mojo.fmt.num(limit) + " ký tự";
    }
    els.quotaReset.textContent = quota.resets_at ? "Đặt lại " + Mojo.fmt.date(quota.resets_at) : "";

    els.statMonthRequests.textContent = Mojo.fmt.num(usage.month_requests || 0);
    els.statMonthChars.textContent = Mojo.fmt.num(usage.month_characters || 0);
    els.statTotalRequests.textContent = Mojo.fmt.num(usage.total_requests || 0);
    els.statAudioSeconds.textContent = Mojo.fmt.secs(usage.audio_seconds || 0, 0);

    const rl = me.rate_limit || {};
    const resetText = rl.reset_after_seconds > 0 ? " · mở lại sau " + Math.ceil(rl.reset_after_seconds) + "s" : "";
    els.rateLimitText.textContent = (rl.remaining !== undefined ? rl.remaining : "—") + "/" + (rl.limit_rpm || "—") + " còn lại" + resetText;
  }

  async function refreshMe() {
    try {
      const me = await Mojo.api("/api/user/me");
      applyMe(me);
    } catch (err) {
      if (isAuthError(err)) showAuth(err.message);
    }
  }

  // -------------------------------------------------------------- voices ---

  async function loadFacets() {
    try {
      const facets = await Mojo.api("/v1/voices/facets");
      const select = els.voiceLanguage;
      const current = select.value;
      const options = ['<option value="">Mọi ngôn ngữ</option>'];
      (facets.languages || []).slice(0, 40).forEach(function (item) {
        options.push(
          '<option value="' + Mojo.attr(item.value) + '">' +
            Mojo.esc(String(item.value).toUpperCase()) + " (" + Mojo.fmt.num(item.count) + ")</option>"
        );
      });
      select.innerHTML = options.join("");
      if (current) select.value = current;
    } catch (_) {
      /* filters still work with free text */
    }
  }

  function voiceQuery(offset) {
    const params = new URLSearchParams();
    const q = els.voiceSearch.value.trim();
    if (q) params.set("q", q);
    if (els.voiceLanguage.value) params.set("language", els.voiceLanguage.value);
    if (els.voiceGender.value) params.set("gender", els.voiceGender.value);
    params.set("cloneable", "true");
    params.set("sort", "recommended");
    params.set("limit", "24");
    params.set("offset", String(offset));
    return params.toString();
  }

  async function loadVoices(reset) {
    const seq = ++state.voiceSeq;
    const offset = reset ? 0 : state.voiceOffset;
    if (reset) {
      els.voiceResults.innerHTML = '<div class="empty">Đang tải…</div>';
      els.voiceLoadMore.hidden = true;
    }
    els.voiceLoadMore.disabled = true;
    try {
      const data = await Mojo.api("/v1/voices?" + voiceQuery(offset));
      if (seq !== state.voiceSeq) return;
      const items = data.data || [];
      if (reset) {
        state.voices = items;
        state.voiceOffset = items.length;
        els.voiceResults.innerHTML = "";
      } else {
        state.voices = state.voices.concat(items);
        state.voiceOffset += items.length;
      }
      state.voiceTotal = data.total || 0;
      state.voiceHasMore = !!data.has_more;
      if (!items.length && reset) {
        els.voiceResults.innerHTML = '<div class="empty">Không tìm thấy giọng phù hợp. Thử từ khoá khác.</div>';
      } else {
        appendVoiceItems(items);
      }
      els.voiceCount.textContent =
        "Hiển thị " + Mojo.fmt.num(state.voices.length) + " / " + Mojo.fmt.num(state.voiceTotal) + " giọng clone được";
      els.voiceLoadMore.hidden = !state.voiceHasMore;
      markSelectedVoice();
    } catch (err) {
      if (seq !== state.voiceSeq) return;
      els.voiceResults.innerHTML = '<div class="empty">Không tải được catalog giọng: ' + Mojo.esc(Mojo.readError(err)) + "</div>";
      els.voiceCount.textContent = "Lỗi tải catalog";
    } finally {
      els.voiceLoadMore.disabled = false;
    }
  }

  function appendVoiceItems(items) {
    const frag = document.createDocumentFragment();
    items.forEach(function (v) {
      const node = document.createElement("div");
      node.className = "voice-item";
      node.dataset.id = v.id;
      const desc = v.description || voiceSubtitle(v) || "Không có mô tả";
      node.innerHTML =
        '<div class="voice-avatar">' + Mojo.esc(initials(v.name)) + "</div>" +
        '<div class="voice-main">' +
          '<div class="voice-name truncate">' + Mojo.esc(v.name || v.id) + "</div>" +
          '<div class="voice-sub" title="' + Mojo.attr(desc) + '">' + Mojo.esc(voiceSubtitle(v) || desc) + "</div>" +
        "</div>" +
        '<button type="button" class="btn btn-sm icon-btn" data-play-voice title="Nghe giọng mẫu">▶</button>';
      frag.appendChild(node);
    });
    els.voiceResults.appendChild(frag);
  }

  function markSelectedVoice() {
    const id = state.selectedVoice ? state.selectedVoice.id : null;
    Mojo.$$(".voice-item", els.voiceResults).forEach(function (node) {
      node.classList.toggle("selected", !!id && node.dataset.id === id);
    });
  }

  function selectVoice(voice) {
    state.selectedVoice = voice;
    if (voice) {
      els.selectedVoice.hidden = false;
      els.selectedVoiceAvatar.textContent = initials(voice.name);
      els.selectedVoiceName.textContent = voice.name || voice.id;
      els.selectedVoiceSub.textContent = voiceSubtitle(voice) || voice.id;
      updateCurl();
    } else {
      els.selectedVoice.hidden = true;
      stopPreview();
    }
    markSelectedVoice();
  }

  function findVoice(id) {
    let found = null;
    state.voices.forEach(function (v) {
      if (v.id === id) found = v;
    });
    if (!found && state.selectedVoice && state.selectedVoice.id === id) found = state.selectedVoice;
    return found;
  }

  function stopPreview() {
    if (state.previewAudio) {
      state.previewAudio.pause();
      state.previewAudio = null;
    }
    if (state.previewButton) {
      state.previewButton.textContent = "▶";
      state.previewButton = null;
    }
  }

  function playSample(voiceId, button) {
    if (!voiceId) return;
    if (state.previewAudio && state.previewAudio.dataset.voiceId === voiceId) {
      stopPreview();
      return;
    }
    stopPreview();
    const audio = new Audio("/v1/voices/" + encodeURIComponent(voiceId) + "/sample");
    state.previewAudio = audio;
    state.previewButton = button || null;
    audio.dataset.voiceId = voiceId;
    if (button) button.textContent = "■";
    const cleanup = function () {
      if (state.previewAudio === audio) {
        state.previewAudio = null;
        if (state.previewButton === button) state.previewButton = null;
        if (button) button.textContent = "▶";
      }
    };
    audio.addEventListener("ended", cleanup);
    audio.addEventListener("pause", cleanup);
    audio.addEventListener("error", function () {
      cleanup();
      Mojo.toast("Không phát được giọng mẫu của giọng này.", "error");
    });
    const promise = audio.play();
    if (promise && promise.catch) {
      promise.catch(function () {
        cleanup();
      });
    }
  }

  // ---------------------------------------------------------------- modes --

  function setMode(mode) {
    state.mode = mode;
    els.modeTabs.forEach(function (tab) {
      tab.classList.toggle("active", tab.dataset.mode === mode);
    });
    Object.keys(els.modePanels).forEach(function (name) {
      els.modePanels[name].hidden = name !== mode;
    });
    hideError();
    updateCurl();
  }

  // ------------------------------------------------------------ text char --

  function updateCounter() {
    const len = els.text.value.length;
    els.charCounter.textContent = Mojo.fmt.num(len) + " / " + Mojo.fmt.num(MAX_CHARS);
    els.charCounter.classList.toggle("over", len > MAX_CHARS);
  }

  // -------------------------------------------------------------- generate -

  function buildPayload() {
    const text = els.text.value.trim();
    if (!text) {
      return { error: "Vui lòng nhập nội dung cần đọc." };
    }
    if (text.length > MAX_CHARS) {
      return { error: "Nội dung vượt quá giới hạn " + Mojo.fmt.num(MAX_CHARS) + " ký tự." };
    }
    const payload = {
      model: cfg.modelId || "mojo-tts-1",
      text: text,
      response_format: els.responseFormat.value || cfg.defaultFormat || "mp3",
      speed: Number(els.speed.value) || 1.0,
    };
    if (els.language.value) payload.language = els.language.value;

    if (state.mode === "clone") {
      if (!state.selectedVoice) {
        return { error: "Hãy chọn một giọng trong catalog (hoặc chuyển sang chế độ khác)." };
      }
      payload.voice_id = state.selectedVoice.id;
    } else if (state.mode === "design") {
      const instruct = els.instruct.value.trim();
      if (!instruct) {
        return { error: "Hãy mô tả giọng bạn muốn ở ô “Mô tả giọng”." };
      }
      payload.instruct = instruct;
    }

    if (els.useDuration.checked) {
      const duration = Number(els.duration.value);
      if (!isFinite(duration) || duration < 0.5 || duration > 300) {
        return { error: "Thời lượng phải nằm trong khoảng 0.5 – 300 giây." };
      }
      payload.duration = duration;
    }

    const options = {};
    const numStep = els.optNumStep.value.trim();
    if (numStep !== "") options.num_step = Number(numStep);
    const guidance = els.optGuidance.value.trim();
    if (guidance !== "") options.guidance_scale = Number(guidance);
    const tShift = els.optTShift.value.trim();
    if (tShift !== "") options.t_shift = Number(tShift);
    if (!els.optNormalize.checked) options.normalize_text = false;
    if (!els.optDenoise.checked) options.denoise = false;
    if (Object.keys(options).length) payload.options = options;

    return { payload: payload };
  }

  function setBusy(busy) {
    state.busy = busy;
    els.generateBtn.disabled = busy;
    els.generateBtn.classList.toggle("btn-primary", !busy);
    if (busy) {
      els.generateIcon.innerHTML = '<span class="spinner"></span>';
      els.generateLabel.textContent = "Đang tổng hợp…";
      els.generateHint.textContent = "Đang xếp hàng / suy luận trên engine. Lần đầu có thể lâu hơn.";
    } else {
      els.generateIcon.textContent = "♪";
      els.generateLabel.textContent = "Tạo giọng nói";
      els.generateHint.textContent = "Audio trả về ngay khi tổng hợp xong.";
    }
  }

  function showResult(data) {
    const { blob, response, format, requestId } = data;
    if (state.resultUrl) URL.revokeObjectURL(state.resultUrl);
    state.resultUrl = URL.createObjectURL(blob);
    state.lastResult = data;
    els.resultAudio.src = state.resultUrl;
    els.resultPanel.hidden = false;

    const h = function (name) {
      return response.headers.get(name) || "";
    };
    const mode = h("X-Mojo-Mode") || (state.mode === "clone" ? "clone" : state.mode);
    const audioSeconds = Number(h("X-Mojo-Audio-Duration-Seconds") || 0);
    const processing = h("X-Mojo-Processing-Ms");
    const queue = h("X-Mojo-Queue-Ms");
    const quotaRemaining = h("X-Mojo-Quota-Remaining");
    const quotaLimit = h("X-Mojo-Quota-Limit");
    const meta = [
      ["Chế độ", modeLabel(mode)],
      ["Thời lượng audio", audioSeconds ? audioSeconds.toFixed(2) + "s" : "—"],
      ["Xử lý", processing ? Mojo.fmt.ms(Number(processing)) : "—"],
      ["Hàng đợi", queue ? Mojo.fmt.ms(Number(queue)) : "—"],
      ["Định dạng", String(format).toUpperCase()],
      ["Dung lượng", Mojo.fmt.bytes(blob.size)],
      [
        "Hạn mức còn lại",
        quotaRemaining === "unlimited" || quotaLimit === "unlimited"
          ? "∞"
          : quotaRemaining
            ? Mojo.fmt.num(quotaRemaining) + (quotaLimit ? " / " + Mojo.fmt.num(quotaLimit) : "")
            : "—",
      ],
    ];
    els.resultMeta.innerHTML = meta
      .map(function (pair) {
        return (
          '<div class="meta-item"><div class="k">' + Mojo.esc(pair[0]) + '</div><div class="v">' +
          Mojo.esc(pair[1]) + "</div></div>"
        );
      })
      .join("");
    els.resultSub.textContent = "Request " + requestId + " · model " + (cfg.modelId || "mojo-tts-1");
    els.resultPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    const playPromise = els.resultAudio.play();
    if (playPromise && playPromise.catch) playPromise.catch(function () {});
  }

  async function generate() {
    if (state.busy) return;
    hideError();
    const built = buildPayload();
    if (built.error) {
      showError(built.error);
      return;
    }
    setBusy(true);
    try {
      const res = await Mojo.api("/api/user/tts", {
        method: "POST",
        body: built.payload,
        csrf: state.csrf,
        responseType: "blob",
        timeoutMs: 15 * 60 * 1000,
      });
      const response = res.response;
      const requestId = response.headers.get("X-Mojo-Request-Id") || response.headers.get("X-Request-Id") || "tts";
      const format = built.payload.response_format || "mp3";
      showResult({ blob: res.blob, response: response, format: format, requestId: requestId });
      Mojo.toast("Đã tạo giọng nói xong.", "ok", 2200);
      await refreshMe();
      await loadHistory(true);
    } catch (err) {
      if (isAuthError(err)) {
        showAuth(err.message);
        return;
      }
      showError(Mojo.readError(err));
      await refreshMe();
      await loadHistory(true);
    } finally {
      setBusy(false);
    }
  }

  // -------------------------------------------------------------- history --

  function historyItemHtml(item) {
    const voiceLabel = item.voice_name || (item.mode === "design" ? "Thiết kế giọng" : item.mode === "auto" ? "Tự động" : item.voice_id || "—");
    const bits = [
      Mojo.fmt.timeAgo(item.created_at),
      modeLabel(item.mode),
      voiceLabel,
      String(item.response_format || "").toUpperCase(),
    ].filter(Boolean);
    const duration = item.audio_duration_seconds ? " · " + Number(item.audio_duration_seconds).toFixed(1) + "s" : "";
    const proc = item.processing_ms ? " · " + Mojo.fmt.ms(item.processing_ms) : "";
    const actions = [];
    if (item.status === "succeeded" && item.has_audio) {
      actions.push('<button type="button" class="btn btn-sm" data-play-request>▶ Nghe</button>');
      actions.push('<button type="button" class="btn btn-sm" data-download-request title="Tải audio">⬇</button>');
    }
    return (
      '<div class="voice-item" style="cursor:default;flex-direction:column;align-items:stretch;gap:6px" data-request-id="' +
      Mojo.attr(item.id) + '" data-format="' + Mojo.attr(item.response_format || "mp3") + '">' +
        '<div class="row row-between" style="gap:8px;align-items:flex-start">' +
          '<div class="voice-main">' +
            '<div class="voice-name truncate" title="' + Mojo.attr(item.text_preview || "") + '">' +
              Mojo.esc(item.text_preview || "(trống)") +
            "</div>" +
            '<div class="voice-sub">' + Mojo.esc(bits.join(" · ")) + Mojo.esc(duration + proc) + "</div>" +
          "</div>" +
          Mojo.statusBadge(item.status) +
        "</div>" +
        (item.status === "failed"
          ? '<div class="small text-danger">' + Mojo.esc(item.error_message || item.error_code || "Lỗi không xác định") + "</div>"
          : "") +
        (actions.length
          ? '<div class="row" style="gap:6px">' + actions.join("") +
            '<span class="small muted" style="margin-left:auto">' + Mojo.fmt.num(item.text_chars) + " ký tự</span></div>"
          : "") +
        '<audio controls preload="none" hidden style="width:100%;height:34px"></audio>' +
      "</div>"
    );
  }

  async function loadHistory(reset) {
    const offset = reset ? 0 : state.historyOffset;
    if (reset) els.historyList.innerHTML = '<div class="empty">Đang tải…</div>';
    els.historyMore.disabled = true;
    try {
      const data = await Mojo.api("/api/user/requests?limit=10&offset=" + offset);
      const items = data.data || [];
      if (reset) els.historyList.innerHTML = "";
      if (!items.length && reset) {
        els.historyList.innerHTML = '<div class="empty">Chưa có yêu cầu nào. Hãy tạo giọng nói đầu tiên!</div>';
      } else {
        const html = items.map(historyItemHtml).join("");
        els.historyList.insertAdjacentHTML("beforeend", html);
      }
      state.historyOffset = offset + items.length;
      state.historyHasMore = !!data.has_more;
      els.historyMore.hidden = !state.historyHasMore;
      state.historyLoaded = true;
    } catch (err) {
      if (isAuthError(err)) {
        showAuth(err.message);
        return;
      }
      if (reset) {
        els.historyList.innerHTML = '<div class="empty">Không tải được lịch sử: ' + Mojo.esc(Mojo.readError(err)) + "</div>";
      } else {
        Mojo.toast(Mojo.readError(err), "error");
      }
    } finally {
      els.historyMore.disabled = false;
    }
  }

  async function fetchAudioUrl(requestId) {
    if (state.audioCache.has(requestId)) return state.audioCache.get(requestId);
    const res = await Mojo.api("/api/user/requests/" + encodeURIComponent(requestId) + "/audio", {
      responseType: "blob",
    });
    const url = URL.createObjectURL(res.blob);
    state.audioCache.set(requestId, url);
    return url;
  }

  async function onHistoryClick(event) {
    const item = event.target.closest("[data-request-id]");
    if (!item) return;
    const requestId = item.dataset.requestId;
    const audio = item.querySelector("audio");
    if (event.target.closest("[data-play-request]")) {
      event.preventDefault();
      const button = event.target.closest("[data-play-request]");
      if (!audio.hidden && !audio.paused) {
        audio.pause();
        button.textContent = "▶ Nghe";
        return;
      }
      button.disabled = true;
      try {
        const url = await fetchAudioUrl(requestId);
        audio.src = url;
        audio.hidden = false;
        audio.onended = function () {
          button.textContent = "▶ Nghe";
        };
        audio.onpause = function () {
          button.textContent = "▶ Nghe";
        };
        audio.onplay = function () {
          button.textContent = "■ Dừng";
        };
        await audio.play();
      } catch (err) {
        if (isAuthError(err)) {
          showAuth(err.message);
          return;
        }
        Mojo.toast(Mojo.readError(err), "error");
      } finally {
        button.disabled = false;
      }
      return;
    }
    if (event.target.closest("[data-download-request]")) {
      event.preventDefault();
      const btn = event.target.closest("[data-download-request]");
      btn.disabled = true;
      try {
        const url = await fetchAudioUrl(requestId);
        const blob = await (await fetch(url)).blob();
        Mojo.downloadBlob(blob, requestId + "." + (item.dataset.format || "mp3"));
      } catch (err) {
        if (isAuthError(err)) {
          showAuth(err.message);
          return;
        }
        Mojo.toast(Mojo.readError(err), "error");
      } finally {
        btn.disabled = false;
      }
    }
  }

  // ---------------------------------------------------------------- wiring --

  function bindEvents() {
    els.loginForm.addEventListener("submit", handleLogin);
    els.logoutBtn.addEventListener("click", handleLogout);

    els.modeTabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        setMode(tab.dataset.mode);
      });
    });

    els.text.addEventListener("input", updateCounter);
    els.text.addEventListener("keydown", function (event) {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        generate();
      }
    });

    els.instruct.addEventListener("input", updateCurl);

    els.speed.addEventListener("input", function () {
      els.speedValue.textContent = Number(els.speed.value).toFixed(2) + "×";
    });

    els.useDuration.addEventListener("change", function () {
      els.duration.disabled = !els.useDuration.checked;
      if (els.useDuration.checked) els.duration.focus();
    });

    els.voiceSearch.addEventListener(
      "input",
      Mojo.debounce(function () {
        loadVoices(true);
      }, 320)
    );
    els.voiceLanguage.addEventListener("change", function () {
      loadVoices(true);
    });
    els.voiceGender.addEventListener("change", function () {
      loadVoices(true);
    });
    els.voiceLoadMore.addEventListener("click", function () {
      loadVoices(false);
    });

    Mojo.on(els.voiceResults, "click", ".voice-item", function (event, item) {
      const playBtn = event.target.closest("[data-play-voice]");
      if (playBtn) {
        event.stopPropagation();
        playSample(item.dataset.id, playBtn);
        return;
      }
      const voice = findVoice(item.dataset.id);
      if (voice) {
        selectVoice(voice);
        Mojo.toast("Đã chọn giọng: " + (voice.name || voice.id), "ok", 1600);
      }
    });

    els.selectedVoicePlay.addEventListener("click", function () {
      if (state.selectedVoice) playSample(state.selectedVoice.id, els.selectedVoicePlay);
    });
    els.selectedVoiceClear.addEventListener("click", function () {
      selectVoice(null);
    });

    els.generateBtn.addEventListener("click", generate);
    els.clearFormBtn.addEventListener("click", function () {
      els.text.value = "";
      updateCounter();
      hideError();
    });

    els.resultClose.addEventListener("click", function () {
      els.resultAudio.pause();
      els.resultPanel.hidden = true;
    });
    els.resultDownload.addEventListener("click", function () {
      if (!state.lastResult) return;
      Mojo.downloadBlob(
        state.lastResult.blob,
        "mojo-" + state.lastResult.requestId + "." + Mojo.extFor(state.lastResult.format)
      );
    });

    els.historyMore.addEventListener("click", function () {
      loadHistory(false);
    });
    els.historyRefresh.addEventListener("click", function () {
      loadHistory(true);
      refreshMe();
    });
    els.historyList.addEventListener("click", onHistoryClick);

    els.copyCurl.addEventListener("click", function () {
      Mojo.copy(els.curlExample.textContent, els.copyCurl);
    });
  }

  async function boot() {
    if (state.booted) return;
    state.booted = true;
    bindEvents();
    updateCounter();
    els.speedValue.textContent = Number(els.speed.value).toFixed(2) + "×";
    setMode("clone");
    els.curlExample.textContent =
      els.curlExample.textContent.replace("{{ public_base or '' }}", window.location.origin);
    try {
      const me = await Mojo.api("/api/user/me");
      state.csrf = me.csrf_token || null;
      enterApp(me);
    } catch (err) {
      showAuth();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
