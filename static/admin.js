/* Mojo TTS — admin dashboard (vanilla JS, no dependencies, no build step). */
(function () {
  "use strict";

  const $ = Mojo.$;
  const esc = Mojo.esc;
  const attr = Mojo.attr;
  const fmt = Mojo.fmt;
  const cfg = window.MOJO_CONFIG || {};
  const MAX_CHARS = cfg.maxTextChars || 5000;
  const TABS = ["overview", "requests", "keys", "voices", "playground", "audit", "system"];

  const state = {
    csrf: null,
    me: null,
    tab: null,
    overviewDays: 14,
    overview: null,
    overviewChart: null,
    keys: { offset: 0, limit: 25, total: 0, q: "", status: "" },
    requests: { offset: 0, limit: 25, total: 0, keysLoaded: false },
    audit: { offset: 0, limit: 50, total: 0 },
    pg: {
      voices: [],
      offset: 0,
      total: 0,
      hasMore: false,
      seq: 0,
      busy: false,
      blobUrl: null,
      lastMeta: null,
      previewAudio: null,
      previewBtn: null,
      bound: false,
    },
  };

  // ------------------------------------------------------------- elements --

  const els = {
    authView: $("#auth-view"),
    appView: $("#app-view"),
    loginForm: $("#login-form"),
    loginUsername: $("#login-username"),
    loginPassword: $("#login-password"),
    loginSubmit: $("#login-submit"),
    loginError: $("#login-error"),
    engineBadge: $("#engine-badge"),
    adminChip: $("#admin-chip"),
    logoutBtn: $("#logout-btn"),
    navBtns: Mojo.$$(".nav-btn[data-tab]"),
    tabPanels: Mojo.$$(".tab-panel"),

    // overview
    overviewSub: $("#overview-sub"),
    overviewDays: $("#overview-days"),
    overviewRefresh: $("#overview-refresh"),
    overviewKpis: $("#overview-kpis"),
    overviewChart: $("#overview-chart"),
    overviewChartHint: $("#overview-chart-hint"),
    overviewByMode: $("#overview-by-mode"),
    overviewByFormat: $("#overview-by-format"),
    overviewBySource: $("#overview-by-source"),
    overviewByService: $("#overview-by-service"),
    overviewTopVoices: $("#overview-top-voices"),
    overviewTopKeys: $("#overview-top-keys"),
    overviewRecent: $("#overview-recent"),
    overviewErrors: $("#overview-errors"),
    overviewStatus: $("#overview-status"),

    // keys
    keysBody: $("#keys-tbody"),
    keysPager: $("#keys-pager"),
    keysQ: $("#keys-q"),
    keysStatus: $("#keys-status"),
    keysFilterBtn: $("#keys-filter-btn"),
    keysRefresh: $("#keys-refresh"),
    keysCreateBtn: $("#keys-create-btn"),

    // requests
    reqRefresh: $("#req-refresh"),
    reqFilterBtn: $("#req-filter-btn"),
    reqResetBtn: $("#req-reset-btn"),
    reqStatus: $("#req-status"),
    reqMode: $("#req-mode"),
    reqFormat: $("#req-format"),
    reqKey: $("#req-key"),
    reqQ: $("#req-q"),
    reqFrom: $("#req-from"),
    reqTo: $("#req-to"),
    reqBody: $("#req-tbody"),
    reqPager: $("#req-pager"),

    // voices
    voicesRefresh: $("#voices-refresh"),
    voicesSyncBtn: $("#voices-sync-btn"),
    voicesForceBtn: $("#voices-force-btn"),
    voicesKpis: $("#voices-kpis"),
    voicesInfo: $("#voices-info"),
    voicesRuns: $("#voices-runs"),

    // playground
    pgMode: $("#pg-mode"),
    pgVoiceField: $("#pg-voice-field"),
    pgVoiceId: $("#pg-voice-id"),
    pgVoiceList: $("#pg-voice-list"),
    pgInstructField: $("#pg-instruct-field"),
    pgInstruct: $("#pg-instruct"),
    pgText: $("#pg-text"),
    pgCounter: $("#pg-counter"),
    pgVoiceHint: $("#pg-voice-hint"),
    pgLanguage: $("#pg-language"),
    pgFormat: $("#pg-format"),
    pgSpeed: $("#pg-speed"),
    pgSpeedValue: $("#pg-speed-value"),
    pgNumStep: $("#pg-num-step"),
    pgGuidance: $("#pg-guidance"),
    pgDuration: $("#pg-duration"),
    pgRunBtn: $("#pg-run-btn"),
    pgRunIcon: $("#pg-run-icon"),
    pgRunLabel: $("#pg-run-label"),
    pgHint: $("#pg-hint"),
    pgError: $("#pg-error"),
    pgResult: $("#pg-result"),
    pgAudio: $("#pg-audio"),
    pgMeta: $("#pg-meta"),
    pgSub: $("#pg-sub"),
    pgDownload: $("#pg-download"),
    pgClose: $("#pg-close"),
    pgVoiceCount: $("#pg-voice-count"),
    pgVoiceSearch: $("#pg-voice-search"),
    pgVoiceResults: $("#pg-voice-results"),

    // audit
    auditRefresh: $("#audit-refresh"),
    auditFilterBtn: $("#audit-filter-btn"),
    auditResetBtn: $("#audit-reset-btn"),
    auditAction: $("#audit-action"),
    auditActor: $("#audit-actor"),
    auditDays: $("#audit-days"),
    auditBody: $("#audit-tbody"),
    auditPager: $("#audit-pager"),

    // system
    systemRefresh: $("#system-refresh"),
    engineReloadBtn: $("#engine-reload-btn"),
    systemKpis: $("#system-kpis"),
    systemEngine: $("#system-engine"),
    systemEngineBadge: $("#system-engine-badge"),
    systemEngineJson: $("#system-engine-json"),
    systemStorage: $("#system-storage"),
    systemDb: $("#system-db"),
    systemCatalog: $("#system-catalog"),
    systemSettings: $("#system-settings"),
    rcForm: $("#rc-form"),
    rcStatus: $("#rc-status"),
    rcDeployHint: $("#rc-deploy-hint"),
    rcError: $("#rc-error"),
    rcApply: $("#rc-apply"),
    rcDeploy: $("#rc-deploy"),
    rcLlmMode: $("#rc-llm-mode"),
    rcLlmPreset: $("#rc-llm-preset"),
    rcLlmModel: $("#rc-llm-model"),
    rcLlmUrl: $("#rc-llm-url"),
    rcAsrPreset: $("#rc-asr-preset"),
    rcAsrModel: $("#rc-asr-model"),
    rcLlmUtil: $("#rc-llm-util"),
    rcAsrUtil: $("#rc-asr-util"),
    rcNumStep: $("#rc-num-step"),
    rcSpeed: $("#rc-speed"),
  };

  // -------------------------------------------------------------- helpers --

  function isAuthError(err) {
    return !!err && err.status === 401;
  }

  function initials(name) {
    const text = String(name || "?").trim();
    if (!text) return "?";
    const parts = text.replace(/[^\p{L}\p{N}\s]/gu, " ").split(/\s+/).filter(Boolean);
    if (!parts.length) return text.slice(0, 1).toUpperCase();
    if (parts.length === 1) return parts[0].slice(0, 1).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function modeLabel(mode) {
    if (mode === "clone") return "Clone giọng";
    if (mode === "design") return "Thiết kế giọng";
    if (mode === "auto") return "Tự động";
    return mode || "—";
  }

  function sourceLabel(source) {
    const map = {
      api: "Native API",
      openai: "OpenAI API",
      studio: "Studio",
      playground: "Playground",
      user: "User web",
    };
    return map[source] || source || "—";
  }

  function serviceLabel(service) {
    const map = { tts: "TTS (ký tự)", asr: "ASR (giây audio)", llm: "LLM (token)" };
    return map[service] || service || "—";
  }

  function serviceUnit(service) {
    if (service === "asr") return "giây";
    if (service === "llm") return "token";
    return "ký tự";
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

  function shortId(value) {
    const text = String(value || "");
    if (text.length <= 16) return text;
    return text.slice(0, 8) + "…" + text.slice(-4);
  }

  function textPreviewCell(value) {
    const text = String(value || "");
    if (!text) return '<span class="muted">—</span>';
    return '<span title="' + attr(text) + '">' + esc(text.length > 70 ? text.slice(0, 70) + "…" : text) + "</span>";
  }

  function voiceCell(row) {
    if (row.voice_name) {
      return (
        '<div class="truncate" style="max-width:220px" title="' +
        attr(row.voice_id || row.voice_name) +
        '">' +
        esc(row.voice_name) +
        "</div>"
      );
    }
    if (row.mode === "design") return '<span class="muted">Thiết kế giọng (instruct)</span>';
    if (row.mode === "auto") return '<span class="muted">Tự động</span>';
    return row.voice_id
      ? '<span title="' + attr(row.voice_id) + '">' + esc(shortId(row.voice_id)) + "</span>"
      : '<span class="muted">—</span>';
  }

  function keyCell(row) {
    if (!row.api_key_id) return '<span class="muted">—</span>';
    const label = row.key_name || row.key_prefix || shortId(row.api_key_id);
    const sub = row.key_prefix && row.key_name ? '<div class="small muted">' + esc(row.key_prefix) + "…</div>" : "";
    return '<div class="truncate" style="max-width:170px" title="' + attr(row.key_name || row.api_key_id) + '">' + esc(label) + "</div>" + sub;
  }

  function renderPager(container, total, limit, offset, onPage) {
    const from = total ? offset + 1 : 0;
    const to = Math.min(offset + limit, total);
    container.innerHTML =
      "<span>Hiển thị " + fmt.num(from) + "–" + fmt.num(to) + " / " + fmt.num(total) + "</span>" +
      '<span class="row" style="gap:6px">' +
      '<button type="button" class="btn btn-sm" data-page="' + Math.max(0, offset - limit) + '"' + (offset <= 0 ? " disabled" : "") + ">← Trước</button>" +
      '<button type="button" class="btn btn-sm" data-page="' + (offset + limit) + '"' + (to >= total ? " disabled" : "") + ">Sau →</button>" +
      "</span>";
    container._pageHandler = onPage;
    if (!container._pagerBound) {
      container._pagerBound = true;
      Mojo.on(container, "click", "[data-page]", function (event, btn) {
        if (btn.disabled) return;
        const off = Number(btn.dataset.page || 0);
        if (typeof container._pageHandler === "function") container._pageHandler(off);
      });
    }
  }

  /** Render a key/value grid into `container`. Each entry is [label, value] or [label, html, "html"]. */
  function renderKv(container, pairs) {
    container.innerHTML = pairs
      .map(function (p) {
        const raw = p[1] === null || p[1] === undefined || p[1] === "" ? "—" : p[1];
        const val = p[2] === "html" ? raw : esc(raw);
        return '<div class="k">' + esc(p[0]) + '</div><div class="v">' + val + "</div>";
      })
      .join("");
  }

  function kpiCard(label, value, sub) {
    return (
      '<div class="kpi"><div class="k">' +
      esc(label) +
      '</div><div class="v">' +
      value +
      '</div><div class="s">' +
      (sub || "") +
      "</div></div>"
    );
  }

  function progressList(items, opts) {
    opts = opts || {};
    if (!items || !items.length) return '<div class="empty-inline small muted">Chưa có dữ liệu.</div>';
    let max = 0;
    items.forEach(function (item) {
      max = Math.max(max, Number(item.requests || 0));
    });
    const total = items.reduce(function (acc, item) {
      return acc + Number(item.requests || 0);
    }, 0);
    return items
      .map(function (item) {
        const key = item.value !== undefined ? item.value : item.service;
        const value = opts.label ? opts.label(key) : key || "—";
        const width = max ? Math.max(2, Math.round((Number(item.requests || 0) / max) * 100)) : 0;
        const pct = total ? Math.round((Number(item.requests || 0) / total) * 100) : 0;
        const usageText = item.service
          ? fmt.num(item.usage_value) + " " + serviceUnit(item.service)
          : fmt.num(item.characters) + " ký tự";
        return (
          '<div class="progress-item">' +
          '<div class="row"><span>' + esc(value) + "</span>" +
          '<span class="muted">' + fmt.num(item.requests) + " yêu cầu · " + pct + "% · " + usageText + "</span></div>" +
          '<div class="progress-track"><span style="width:' + width + '%"></span></div>' +
          "</div>"
        );
      })
      .join("");
  }

  function emptyRow(colspan, message) {
    return '<tr><td colspan="' + colspan + '" class="muted" style="text-align:center;padding:22px">' + esc(message || "Không có dữ liệu.") + "</td></tr>";
  }

  function setText(el, text) {
    if (el) el.textContent = text;
  }

  function errorToast(err, prefix) {
    if (isAuthError(err)) {
      showAuth("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
      return;
    }
    Mojo.toast((prefix ? prefix + ": " : "") + Mojo.readError(err), "error");
  }

  function localInputToIso(value) {
    if (!value) return null;
    const d = new Date(value);
    if (isNaN(d.getTime())) return null;
    return d.toISOString();
  }

  function isoToLocalInput(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "";
    const pad = function (n) {
      return String(n).padStart(2, "0");
    };
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  // ----------------------------------------------------------------- auth --

  function showAuth(message) {
    els.appView.hidden = true;
    els.authView.hidden = false;
    if (message) {
      els.loginError.textContent = message;
      els.loginError.hidden = false;
    } else {
      els.loginError.hidden = true;
    }
    state.csrf = null;
    state.me = null;
    setTimeout(function () {
      if (els.loginUsername) els.loginUsername.focus();
    }, 30);
  }

  function showApp() {
    els.authView.hidden = true;
    els.appView.hidden = false;
  }

  function updateHeader() {
    const me = state.me || {};
    const server = me.server || {};
    const engineStatus = server.engine_status || "unknown";
    const engineOk = engineStatus === "ready" || engineStatus === "succeeded";
    els.engineBadge.textContent = "engine: " + engineStatus;
    els.engineBadge.className = "badge " + (engineOk ? "ok" : engineStatus === "error" || engineStatus === "failed" ? "danger" : "warn");
    els.adminChip.textContent = (me.username || "admin") + " · quản trị";
  }

  async function handleLogin(event) {
    event.preventDefault();
    const username = els.loginUsername.value.trim();
    const password = els.loginPassword.value;
    if (!username || !password) {
      els.loginError.textContent = "Vui lòng nhập tên đăng nhập và mật khẩu.";
      els.loginError.hidden = false;
      return;
    }
    els.loginSubmit.disabled = true;
    els.loginSubmit.textContent = "Đang đăng nhập…";
    els.loginError.hidden = true;
    try {
      const data = await Mojo.api("/api/admin/login", {
        method: "POST",
        body: { username: username, password: password },
      });
      state.csrf = data.csrf_token || null;
      els.loginPassword.value = "";
      const me = await Mojo.api("/api/admin/me");
      enterApp(me);
      Mojo.toast("Đăng nhập quản trị thành công.", "ok", 2200);
    } catch (err) {
      els.loginError.textContent = Mojo.readError(err);
      els.loginError.hidden = false;
    } finally {
      els.loginSubmit.disabled = false;
      els.loginSubmit.textContent = "Đăng nhập";
    }
  }

  async function handleLogout() {
    const ok = await Mojo.confirmDialog({
      title: "Đăng xuất khỏi quản trị",
      message: "Bạn sẽ cần đăng nhập lại để tiếp tục quản lý API key và xem hoạt động.",
      confirmText: "Đăng xuất",
    });
    if (ok === null) return;
    try {
      await Mojo.api("/api/admin/logout", { method: "POST", csrf: state.csrf });
    } catch (_) {
      /* session may already be gone */
    }
    showAuth();
    Mojo.toast("Đã đăng xuất.", "ok", 1800);
  }

  function enterApp(me) {
    state.me = me;
    state.csrf = me.csrf_token || null;
    showApp();
    updateHeader();
    switchTab(tabFromHash(), { replace: true });
  }

  // ----------------------------------------------------------------- tabs --

  function tabFromHash() {
    const h = (window.location.hash || "").replace(/^#/, "");
    return TABS.indexOf(h) !== -1 ? h : "overview";
  }

  function switchTab(tab, opts) {
    opts = opts || {};
    if (TABS.indexOf(tab) === -1) tab = "overview";
    state.tab = tab;
    els.navBtns.forEach(function (btn) {
      btn.classList.toggle("active", btn.dataset.tab === tab);
    });
    els.tabPanels.forEach(function (panel) {
      panel.hidden = panel.id !== "tab-" + tab;
    });
    const targetHash = "#" + tab;
    if (window.location.hash !== targetHash && window.history && window.history.replaceState) {
      window.history.replaceState(null, "", targetHash);
    }
    loadTab(tab, !!opts.force);
  }

  function loadTab(tab, force) {
    if (tab === "overview") loadOverview();
    else if (tab === "keys") loadKeys();
    else if (tab === "requests") loadRequests();
    else if (tab === "voices") loadVoicesStatus();
    else if (tab === "playground") initPlayground();
    else if (tab === "audit") loadAudit();
    else if (tab === "system") loadSystem();
    void force;
  }

  // ------------------------------------------------------------- overview --

  async function loadOverview() {
    if (!state.me) return;
    els.overviewRefresh.disabled = true;
    try {
      const data = await Mojo.api("/api/admin/overview?days=" + encodeURIComponent(state.overviewDays));
      state.overview = data;
      renderOverview(data);
    } catch (err) {
      errorToast(err, "Không tải được tổng quan");
    } finally {
      els.overviewRefresh.disabled = false;
    }
  }

  function renderOverview(data) {
    const summary = data.summary || {};
    const period = data.period || {};
    const keysSummary = data.keys_summary || {};
    const engine = data.engine || {};
    const catalog = data.catalog || {};
    setText(
      els.overviewSub,
      fmt.num(period.days) + " ngày gần nhất (UTC) · cập nhật " + fmt.datetime(data.generated_at)
    );

    const inFlight = Number(summary.in_flight || 0);
    els.overviewKpis.innerHTML = [
      kpiCard(
        "Tổng yêu cầu",
        fmt.num(summary.requests || 0),
        inFlight ? fmt.num(inFlight) + " đang xử lý" : "trong kỳ " + fmt.num(period.days) + " ngày"
      ),
      kpiCard(
        "Thành công",
        fmt.num(summary.succeeded || 0),
        fmt.pct(summary.success_rate || 0) + " · " + fmt.num(summary.failed || 0) + " lỗi"
      ),
      kpiCard("Ký tự đã tổng hợp", fmt.num(summary.characters || 0), "tổng văn bản thành công"),
      kpiCard("ASR audio", fmt.secs(summary.asr_seconds || 0), "giây audio đã phiên âm"),
      kpiCard("LLM tokens", fmt.num(summary.llm_tokens || 0), "input + output"),
      kpiCard(
        "Thời lượng audio",
        fmt.secs(summary.audio_seconds || 0),
        fmt.bytes(summary.audio_bytes || 0) + " đầu ra"
      ),
      kpiCard(
        "Xử lý trung bình",
        summary.avg_processing_ms === null || summary.avg_processing_ms === undefined ? "—" : fmt.ms(summary.avg_processing_ms),
        summary.p95_processing_ms === null || summary.p95_processing_ms === undefined ? "chưa có dữ liệu" : "p95 " + fmt.ms(summary.p95_processing_ms)
      ),
      kpiCard("Yêu cầu / ngày", fmt.num1(summary.requests_per_day || 0), "trung bình mỗi ngày"),
      kpiCard(
        "API key",
        fmt.num(keysSummary.total || 0),
        fmt.num(keysSummary.active || 0) + " hoạt động · " + fmt.num(keysSummary.revoked || 0) + " thu hồi" + (keysSummary.expired ? " · " + fmt.num(keysSummary.expired) + " hết hạn" : "")
      ),
      kpiCard(
        "Catalog giọng nói",
        fmt.num(catalog.count || 0),
        fmt.num(catalog.cloneable_count || 0) + " clone được" + (catalog.syncing ? " · đang đồng bộ" : "")
      ),
    ].join("");

    drawOverviewChart();

    els.overviewByMode.innerHTML = progressList(data.by_mode || [], { label: modeLabel });
    els.overviewByFormat.innerHTML = progressList(data.by_format || [], {
      label: function (v) {
        return String(v || "").toUpperCase();
      },
    });
    els.overviewBySource.innerHTML = progressList(data.by_source || [], { label: sourceLabel });
    els.overviewByService.innerHTML = progressList(data.by_service || [], { label: serviceLabel });

    const voices = data.top_voices || [];
    els.overviewTopVoices.innerHTML = voices.length
      ? voices
          .map(function (v) {
            return (
              "<tr><td>" +
              (v.voice_id
                ? '<span title="' + attr(v.voice_id) + '">' + esc(v.voice_name || shortId(v.voice_id)) + "</span>"
                : '<span class="muted">' + esc(v.voice_name || "—") + "</span>") +
              '</td><td class="num">' +
              fmt.num(v.requests) +
              '</td><td class="num">' +
              fmt.num(v.characters) +
              '</td><td class="num">' +
              fmt.secs(v.audio_seconds) +
              "</td></tr>"
            );
          })
          .join("")
      : emptyRow(4, "Chưa có giọng nào được sử dụng trong kỳ.");

    const keys = data.top_keys || [];
    els.overviewTopKeys.innerHTML = keys.length
      ? keys
          .map(function (k) {
            return (
              "<tr><td>" +
              '<div style="font-weight:600">' + esc(k.key_name || k.api_key_id) + '</div><div class="small muted">' + esc(k.key_prefix || "") + "…</div>" +
              '</td><td class="num">' +
              fmt.num(k.requests) +
              '</td><td class="num">' +
              fmt.num(k.failed) +
              '</td><td class="num">' +
              fmt.num(k.characters) +
              "</td></tr>"
            );
          })
          .join("")
      : emptyRow(4, "Chưa có API key nào phát sinh yêu cầu trong kỳ.");

    const recent = data.recent_requests || [];
    els.overviewRecent.innerHTML = recent.length
      ? recent.map(recentRequestRow).join("")
      : emptyRow(9, "Chưa có yêu cầu nào.");

    const errors = data.recent_errors || [];
    els.overviewErrors.innerHTML = errors.length
      ? errors
          .map(function (r) {
            const detail =
              r.error_code || r.error_message
                ? '<div class="small text-danger">' + esc(r.error_code || "error") + (r.error_message ? ": " + esc(r.error_message) : "") + "</div>"
                : "";
            return (
              '<div class="progress-item" style="padding:8px 0;border-bottom:1px solid var(--border-soft)">' +
              '<div class="row row-between"><span class="small muted">' +
              esc(fmt.datetime(r.created_at)) +
              " · " +
              esc(sourceLabel(r.source)) +
              '</span><button type="button" class="btn btn-sm" data-open-request="' +
              attr(r.id) +
              '">Chi tiết</button></div>' +
              '<div class="small" style="margin-top:3px">' +
              esc(r.mode === "design" ? "Thiết kế giọng" : r.mode === "auto" ? "Tự động" : r.voice_name || shortId(r.voice_id || "")) +
              " · " +
              fmt.num(r.text_chars) +
              " ký tự</div>" +
              detail +
              "</div>"
            );
          })
          .join("")
      : '<div class="small muted">Không có yêu cầu lỗi nào. 🎉</div>';

    const retention = data.retention || {};
    els.overviewStatus.innerHTML =
      '<div class="progress-list">' +
      '<div class="progress-item"><div class="row"><span>Engine</span><span>' +
      Mojo.statusBadge(state.me && state.me.server ? state.me.server.engine_status : "ready") +
      "</span></div>" +
      '<div class="small muted" style="margin-top:4px">' +
      esc(engine.model || cfg.modelId || "") +
      (engine.device ? " · " + esc(engine.device) : "") +
      (engine.asr_available === false ? " · ASR không khả dụng" : "") +
      "</div></div>" +
      '<div class="progress-item"><div class="row"><span>Catalog</span><span class="badge">' +
      fmt.num(catalog.count || 0) +
      " giọng</span></div>" +
      '<div class="small muted" style="margin-top:4px">Đồng bộ: ' +
      esc(fmt.timeAgo(catalog.latest_run ? catalog.latest_run.started_at : null)) +
      (catalog.syncing ? " · đang chạy" : "") +
      "</div></div>" +
      '<div class="progress-item"><div class="row"><span>Lưu audio</span><span class="badge">' +
      (Number(retention.audio_retention_days || 0) === 0 ? "giữ vĩnh viễn" : fmt.num(retention.audio_retention_days) + " ngày") +
      "</span></div></div>" +
      "</div>";
  }

  function recentRequestRow(r) {
    return (
      '<tr data-request-row="' +
      attr(r.id) +
      '">' +
      '<td class="small">' +
      esc(fmt.datetime(r.created_at)) +
      "</td>" +
      "<td>" +
      keyCell(r) +
      "</td>" +
      "<td>" +
      esc(modeLabel(r.mode)) +
      "</td>" +
      "<td>" +
      voiceCell(r) +
      "</td>" +
      "<td>" +
      textPreviewCell(r.text_preview) +
      "</td>" +
      '<td class="num">' +
      fmt.num(r.text_chars) +
      "</td>" +
      "<td>" +
      esc(String(r.response_format || "").toUpperCase()) +
      "</td>" +
      '<td class="num">' +
      (r.audio_duration_seconds !== null && r.audio_duration_seconds !== undefined ? fmt.secs(r.audio_duration_seconds, 2) : "—") +
      "</td>" +
      '<td class="num">' +
      (r.processing_ms !== null && r.processing_ms !== undefined ? fmt.ms(r.processing_ms) : "—") +
      "</td>" +
      "<td>" +
      Mojo.statusBadge(r.status) +
      "</td>" +
      '<td><button type="button" class="btn btn-sm" data-open-request="' +
      attr(r.id) +
      '">Xem</button></td>' +
      "</tr>"
    );
  }

  // ------------------------------------------------------------- chart -----

  function niceMax(value) {
    if (value <= 1) return 4;
    const pow = Math.pow(10, Math.floor(Math.log10(value)));
    const fraction = value / pow;
    let nice;
    if (fraction <= 1) nice = 1;
    else if (fraction <= 2) nice = 2;
    else if (fraction <= 4) nice = 4;
    else if (fraction <= 5) nice = 5;
    else nice = 10;
    return nice * pow;
  }

  function drawOverviewChart() {
    const canvas = els.overviewChart;
    if (!canvas) return;
    const box = canvas.parentElement;
    const width = Math.max(260, box ? box.clientWidth : 600);
    const height = Math.max(180, box ? box.clientHeight : 230);
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const daily = (state.overview && state.overview.daily) || [];
    const padL = 40;
    const padR = 10;
    const padT = 12;
    const padB = 26;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const maxRaw = daily.reduce(function (acc, d) {
      return Math.max(acc, Number(d.requests || 0));
    }, 0);
    const maxVal = niceMax(Math.max(1, maxRaw));

    // grid
    const gridLines = 4;
    ctx.font = "11px " + (getComputedStyle(document.body).getPropertyValue("--sans") || "system-ui, sans-serif");
    ctx.textBaseline = "middle";
    ctx.textAlign = "right";
    for (let i = 0; i <= gridLines; i++) {
      const y = padT + plotH - (plotH * i) / gridLines;
      ctx.strokeStyle = i === 0 ? "rgba(148, 163, 184, 0.35)" : "rgba(148, 163, 184, 0.12)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(y) + 0.5);
      ctx.lineTo(padL + plotW, Math.round(y) + 0.5);
      ctx.stroke();
      const label = Math.round((maxVal * i) / gridLines);
      ctx.fillStyle = "rgba(148, 163, 184, 0.85)";
      ctx.fillText(String(label), padL - 7, y);
    }

    if (!daily.length) {
      state.overviewChart = null;
      return;
    }

    const slot = plotW / daily.length;
    const barW = Math.max(3, Math.min(28, slot * 0.62));
    const bars = [];
    daily.forEach(function (row, index) {
      const cx = padL + slot * index + slot / 2;
      const x = cx - barW / 2;
      const succeeded = Number(row.succeeded || 0);
      const failed = Number(row.failed || 0);
      const okH = (succeeded / maxVal) * plotH;
      const failH = (failed / maxVal) * plotH;
      const baseY = padT + plotH;
      if (okH > 0) {
        ctx.fillStyle = "#34d399";
        roundRectTop(ctx, x, baseY - okH, barW, okH, Math.min(3, barW / 2));
        ctx.fill();
      }
      if (failH > 0) {
        ctx.fillStyle = "#f87171";
        roundRectTop(ctx, x, baseY - okH - failH, barW, failH, Math.min(3, barW / 2));
        ctx.fill();
      }
      if (okH <= 0 && failH <= 0 && Number(row.requests || 0) > 0) {
        ctx.fillStyle = "rgba(148, 163, 184, 0.4)";
        ctx.fillRect(x, baseY - 2, barW, 2);
      }
      bars.push({
        x: padL + slot * index,
        w: slot,
        cx: cx,
        row: row,
      });
      // x labels
      const step = Math.ceil(daily.length / Math.max(3, Math.floor(plotW / 58)));
      if (index % step === 0 || index === daily.length - 1) {
        ctx.fillStyle = "rgba(148, 163, 184, 0.85)";
        ctx.textAlign = "center";
        ctx.textBaseline = "top";
        const parts = String(row.date || "").split("-");
        ctx.fillText(parts.length === 3 ? parts[2] + "/" + parts[1] : String(row.date || ""), cx, padT + plotH + 7);
      }
    });
    state.overviewChart = { bars: bars };
    if (maxRaw === 0) {
      ctx.fillStyle = "rgba(148, 163, 184, 0.75)";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("Chưa có yêu cầu trong khoảng thời gian này", padL + plotW / 2, padT + plotH / 2);
    }
    els.overviewChartHint.textContent = "Di chuột lên biểu đồ để xem chi tiết từng ngày.";
  }

  function roundRectTop(ctx, x, y, w, h, r) {
    const radius = Math.min(r, h, w / 2);
    ctx.beginPath();
    ctx.moveTo(x, y + h);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.lineTo(x + w - radius, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
    ctx.lineTo(x + w, y + h);
    ctx.closePath();
  }

  function onOverviewChartMove(event) {
    const info = state.overviewChart;
    if (!info || !state.overview) return;
    const rect = els.overviewChart.getBoundingClientRect();
    const x = event.clientX - rect.left;
    let found = null;
    info.bars.forEach(function (b) {
      if (x >= b.x && x <= b.x + b.w) found = b;
    });
    if (!found) {
      els.overviewChartHint.textContent = "Di chuột lên biểu đồ để xem chi tiết từng ngày.";
      return;
    }
    const d = found.row;
    els.overviewChartHint.textContent =
      d.date +
      " · " +
      fmt.num(d.requests) +
      " yêu cầu (" +
      fmt.num(d.succeeded) +
      " thành công, " +
      fmt.num(d.failed) +
      " lỗi) · " +
      fmt.num(d.characters) +
      " ký tự · audio " +
      fmt.secs(d.audio_seconds) +
      (Number(d.asr_seconds || 0) > 0 ? " · ASR " + fmt.secs(d.asr_seconds) : "") +
      (Number(d.llm_tokens || 0) > 0 ? " · LLM " + fmt.num(d.llm_tokens) + " token" : "") +
      (d.avg_processing_ms !== null && d.avg_processing_ms !== undefined ? " · TB " + fmt.ms(d.avg_processing_ms) : "");
  }

  // ----------------------------------------------------------------- keys --

  function kvBlock(pairs) {
    return (
      '<div class="kv">' +
      pairs
        .map(function (p) {
          const raw = p[1] === null || p[1] === undefined || p[1] === "" ? "—" : p[1];
          const val = p[2] === "html" ? raw : esc(raw);
          return '<div class="k">' + esc(p[0]) + '</div><div class="v">' + val + "</div>";
        })
        .join("") +
      "</div>"
    );
  }

  function quotaLine(label, used, limit, unit) {
    used = Number(used || 0);
    if (limit === null || limit === undefined) {
      return '<div class="small muted">' + label + ": " + fmt.num(used) + " " + unit + " / ∞</div>";
    }
    limit = Number(limit);
    const pct = limit ? Math.round((used / limit) * 100) : 0;
    const cls = pct >= 100 ? "text-danger" : pct >= 80 ? "text-warn" : "";
    return (
      '<div class="small ' + cls + '">' + label + ": " + fmt.num(used) + " / " + fmt.num(limit) +
      " " + unit + " (" + pct + "%)</div>"
    );
  }

  function quotaText(key) {
    const byService = key.usage && key.usage.month_by_service ? key.usage.month_by_service : {};
    return [
      quotaLine("TTS", byService.tts !== undefined ? byService.tts : key.usage && key.usage.month_characters, key.monthly_char_limit, "ký tự"),
      quotaLine("ASR", byService.asr, key.monthly_asr_seconds_limit, "giây"),
      quotaLine("LLM", byService.llm, key.monthly_llm_tokens_limit, "token"),
    ].join("");
  }

  function keyRow(k) {
    const u = k.usage || {};
    const statusBadge = Mojo.statusBadge(k.status);
    const actions =
      '<div class="row" style="gap:4px;flex-wrap:nowrap">' +
      '<button type="button" class="btn btn-sm" data-key-action="detail" data-id="' + attr(k.id) + '">Chi tiết</button>' +
      (k.status === "revoked"
        ? ""
        : '<button type="button" class="btn btn-sm" data-key-action="edit" data-id="' + attr(k.id) + '">Sửa</button>' +
          '<button type="button" class="btn btn-sm" data-key-action="rotate" data-id="' + attr(k.id) + '">Xoay vòng</button>' +
          '<button type="button" class="btn btn-sm btn-danger" data-key-action="revoke" data-id="' + attr(k.id) + '">Thu hồi</button>') +
      "</div>";
    return (
      '<tr data-key-row="' + attr(k.id) + '">' +
      "<td>" +
      '<div style="font-weight:650">' + esc(k.name) + "</div>" +
      '<div class="small muted">' + esc(k.id) + (k.notes ? " · " + esc(k.notes.length > 40 ? k.notes.slice(0, 40) + "…" : k.notes) : "") + "</div>" +
      "</td>" +
      '<td><code class="small">' + esc(k.masked_key) + "</code></td>" +
      "<td>" + statusBadge + (k.status === "revoked" && k.revoked_reason ? '<div class="small muted">' + esc(k.revoked_reason) + "</div>" : "") + "</td>" +
      '<td class="num">' + fmt.num(k.rate_limit_rpm) + "</td>" +
      "<td>" + quotaText(k) + "</td>" +
      '<td class="num">' + fmt.num(u.total_requests || 0) +
      '<div class="small muted">' + fmt.num(u.characters || 0) + " ký tự" +
      (Number((u.month_by_service || {}).asr || 0) > 0 ? " · " + fmt.secs(u.month_by_service.asr) + " ASR" : "") +
      (Number((u.month_by_service || {}).llm || 0) > 0 ? " · " + fmt.num(u.month_by_service.llm) + " LLM token" : "") +
      "</div></td>" +
      '<td class="small">' + (k.expires_at ? esc(fmt.datetime(k.expires_at)) : '<span class="muted">Không hết hạn</span>') + "</td>" +
      '<td class="small">' + (k.last_used_at ? esc(fmt.timeAgo(k.last_used_at)) : '<span class="muted">Chưa dùng</span>') + "</td>" +
      "<td>" + actions + "</td>" +
      "</tr>"
    );
  }

  async function loadKeys(offset) {
    if (!state.me) return;
    if (typeof offset === "number") state.keys.offset = Math.max(0, offset);
    const params = new URLSearchParams();
    params.set("limit", String(state.keys.limit));
    params.set("offset", String(state.keys.offset));
    if (state.keys.status) params.set("status", state.keys.status);
    if (state.keys.q) params.set("q", state.keys.q);
    try {
      const data = await Mojo.api("/api/admin/keys?" + params.toString());
      state.keys.items = data.data || [];
      state.keys.total = data.total || 0;
      state.keys.offset = data.offset || 0;
      if (state.keys.items.length) {
        els.keysBody.innerHTML = state.keys.items.map(keyRow).join("");
      } else {
        els.keysBody.innerHTML = emptyRow(9, state.keys.q || state.keys.status ? "Không tìm thấy API key phù hợp." : "Chưa có API key nào. Nhấn “Cấp key mới” để tạo.");
      }
      renderPager(els.keysPager, state.keys.total, data.limit || state.keys.limit, state.keys.offset, function (off) {
        loadKeys(off);
      });
    } catch (err) {
      errorToast(err, "Không tải được danh sách API key");
    }
  }

  function showKeyReveal(title, data) {
    const raw = data.api_key || "";
    const k = data.key || {};
    const modal = Mojo.openModal(
      '<div class="modal-head"><h3>' + esc(title) + '</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        '<div class="key-reveal">' +
        '<div class="small text-warn"><strong>Lưu ngay:</strong> ' + esc(data.warning || "Secret chỉ hiển thị một lần.") + "</div>" +
        '<code id="key-reveal-value">' + esc(raw) + "</code>" +
        '<div class="row"><button type="button" class="btn btn-primary btn-sm" id="key-reveal-copy">Sao chép key</button>' +
        '<button type="button" class="btn btn-sm" data-modal-close>Đã lưu, đóng</button></div>' +
        "</div>" +
        '<div style="margin-top:14px">' +
        kvBlock([
          ["Tên", k.name],
          ["Key ID", k.id],
          ["Masked", k.masked_key],
          ["Rate limit", fmt.num(k.rate_limit_rpm) + " req/phút"],
          ["Hạn mức TTS / tháng", k.monthly_char_limit === null || k.monthly_char_limit === undefined ? "Không giới hạn" : fmt.num(k.monthly_char_limit) + " ký tự"],
          ["Hạn mức ASR / tháng", k.monthly_asr_seconds_limit === null || k.monthly_asr_seconds_limit === undefined ? "Không giới hạn" : fmt.num(k.monthly_asr_seconds_limit) + " giây audio"],
          ["Hạn mức LLM / tháng", k.monthly_llm_tokens_limit === null || k.monthly_llm_tokens_limit === undefined ? "Không giới hạn" : fmt.num(k.monthly_llm_tokens_limit) + " token"],
          ["Hết hạn", k.expires_at ? fmt.datetime(k.expires_at) : "Không hết hạn"],
        ]) +
        "</div>" +
        '<div class="small muted" style="margin-top:12px">Dùng key này trong header <code>Authorization: Bearer &lt;key&gt;</code> hoặc đăng nhập trang người dùng tại <a href="/" target="_blank" rel="noopener">Mojo Studio</a>.</div>',
      { wide: true }
    );
    const copyBtn = Mojo.$("#key-reveal-copy", modal);
    if (copyBtn) {
      copyBtn.addEventListener("click", function (event) {
        Mojo.copy(raw, event.currentTarget);
      });
    }
  }

  function openCreateKeyModal() {
    const modal = Mojo.openModal(
      '<div class="modal-head"><h3>Cấp API key mới</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        '<form id="key-create-form" autocomplete="off">' +
        '<div class="grid-2">' +
        '<label class="field">Tên key *<input type="text" id="kc-name" maxlength="100" placeholder="Ví dụ: Agent sản xuất" required></label>' +
        '<label class="field">Hết hạn sau (ngày)<input type="number" id="kc-expires" min="1" max="3650" step="1" placeholder="Để trống = không hết hạn"></label>' +
        '<label class="field">Rate limit (req/phút)<input type="number" id="kc-rpm" min="1" max="100000" step="1" placeholder="Mặc định hệ thống"></label>' +
        '<label class="field">Hạn mức ký tự TTS / tháng<input type="number" id="kc-monthly" min="1" step="1" placeholder="Mặc định hệ thống"></label>' +
        '<label class="field">Hạn mức ASR (giây audio) / tháng<input type="number" id="kc-asr" min="1" step="1" placeholder="Mặc định hệ thống"></label>' +
        '<label class="field">Hạn mức LLM (token) / tháng<input type="number" id="kc-llm" min="1" step="1" placeholder="Mặc định hệ thống"></label>' +
        "</div>" +
        '<label class="field">Ghi chú<textarea id="kc-notes" rows="2" maxlength="1000" placeholder="Mục đích sử dụng, người phụ trách…"></textarea></label>' +
        '<div id="kc-error" class="alert error" hidden></div>' +
        '<div class="modal-actions"><button type="button" class="btn" data-modal-close>Hủy</button>' +
        '<button type="submit" class="btn btn-primary" id="kc-submit">Cấp key</button></div>' +
        "</form>",
      { wide: true }
    );
    const form = Mojo.$("#key-create-form", modal);
    const errBox = Mojo.$("#kc-error", modal);
    const submit = Mojo.$("#kc-submit", modal);
    setTimeout(function () {
      const nameInput = Mojo.$("#kc-name", modal);
      if (nameInput) nameInput.focus();
    }, 30);
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      errBox.hidden = true;
      const name = Mojo.$("#kc-name", modal).value.trim();
      if (!name) {
        errBox.textContent = "Vui lòng nhập tên key.";
        errBox.hidden = false;
        return;
      }
      const body = { name: name };
      const expires = Mojo.$("#kc-expires", modal).value.trim();
      if (expires) body.expires_in_days = Number(expires);
      const rpm = Mojo.$("#kc-rpm", modal).value.trim();
      if (rpm) body.rate_limit_rpm = Number(rpm);
      const monthly = Mojo.$("#kc-monthly", modal).value.trim();
      if (monthly) body.monthly_char_limit = Number(monthly);
      const asrLimit = Mojo.$("#kc-asr", modal).value.trim();
      if (asrLimit) body.monthly_asr_seconds_limit = Number(asrLimit);
      const llmLimit = Mojo.$("#kc-llm", modal).value.trim();
      if (llmLimit) body.monthly_llm_tokens_limit = Number(llmLimit);
      const notes = Mojo.$("#kc-notes", modal).value.trim();
      if (notes) body.notes = notes;
      submit.disabled = true;
      submit.textContent = "Đang cấp…";
      try {
        const data = await Mojo.api("/api/admin/keys", {
          method: "POST",
          body: body,
          csrf: state.csrf,
        });
        modal.closeModal();
        showKeyReveal("Đã cấp API key", data);
        Mojo.toast("Đã tạo key “" + name + "”.", "ok", 2400);
        loadKeys(0);
      } catch (err) {
        if (isAuthError(err)) {
          modal.closeModal();
          errorToast(err);
          return;
        }
        errBox.textContent = Mojo.readError(err);
        errBox.hidden = false;
      } finally {
        submit.disabled = false;
        submit.textContent = "Cấp key";
      }
    });
  }

  function findCachedKey(keyId) {
    let found = null;
    (state.keys.items || []).forEach(function (k) {
      if (k.id === keyId) found = k;
    });
    return found;
  }

  function openEditKeyModal(key) {
    const modal = Mojo.openModal(
      '<div class="modal-head"><h3>Sửa API key</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        '<div class="small muted" style="margin-bottom:10px">' + esc(key.name) + " · " + esc(key.masked_key) + "</div>" +
        '<form id="key-edit-form" autocomplete="off">' +
        '<div class="grid-2">' +
        '<label class="field">Tên key *<input type="text" id="ke-name" maxlength="100" value="' + attr(key.name) + '" required></label>' +
        '<label class="field">Hết hạn lúc (giờ địa phương)<input type="datetime-local" id="ke-expires" value="' + attr(isoToLocalInput(key.expires_at)) + '"></label>' +
        '<label class="field">Rate limit (req/phút)<input type="number" id="ke-rpm" min="1" max="100000" step="1" value="' + attr(key.rate_limit_rpm) + '"></label>' +
        '<label class="field">Hạn mức ký tự TTS / tháng<input type="number" id="ke-monthly" min="1" step="1" value="' + attr(key.monthly_char_limit === null || key.monthly_char_limit === undefined ? "" : key.monthly_char_limit) + '" placeholder="Để trống = không giới hạn"></label>' +
        '<label class="field">Hạn mức ASR (giây) / tháng<input type="number" id="ke-asr" min="1" step="1" value="' + attr(key.monthly_asr_seconds_limit === null || key.monthly_asr_seconds_limit === undefined ? "" : key.monthly_asr_seconds_limit) + '" placeholder="Để trống = không giới hạn"></label>' +
        '<label class="field">Hạn mức LLM (token) / tháng<input type="number" id="ke-llm" min="1" step="1" value="' + attr(key.monthly_llm_tokens_limit === null || key.monthly_llm_tokens_limit === undefined ? "" : key.monthly_llm_tokens_limit) + '" placeholder="Để trống = không giới hạn"></label>' +
        "</div>" +
        '<label class="field">Ghi chú<textarea id="ke-notes" rows="2" maxlength="1000">' + esc(key.notes || "") + "</textarea></label>" +
        '<div class="small muted">Xóa ngày hết hạn để key không bao giờ hết hạn. Hạn mức theo từng dịch vụ (TTS: ký tự, ASR: giây audio, LLM: input + output token) tính trên yêu cầu thành công/đang xử lý, reset đầu tháng UTC.</div>' +
        '<div id="ke-error" class="alert error" hidden></div>' +
        '<div class="modal-actions"><button type="button" class="btn" data-modal-close>Hủy</button>' +
        '<button type="submit" class="btn btn-primary" id="ke-submit">Lưu thay đổi</button></div>' +
        "</form>",
      { wide: true }
    );
    const form = Mojo.$("#key-edit-form", modal);
    const errBox = Mojo.$("#ke-error", modal);
    const submit = Mojo.$("#ke-submit", modal);
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      errBox.hidden = true;
      const body = {};
      const name = Mojo.$("#ke-name", modal).value.trim();
      if (!name) {
        errBox.textContent = "Tên key không được để trống.";
        errBox.hidden = false;
        return;
      }
      if (name !== key.name) body.name = name;
      const expVal = Mojo.$("#ke-expires", modal).value;
      const expIso = localInputToIso(expVal);
      if (expVal && !expIso) {
        errBox.textContent = "Ngày hết hạn không hợp lệ.";
        errBox.hidden = false;
        return;
      }
      const oldExpLocal = isoToLocalInput(key.expires_at);
      if (expVal !== oldExpLocal) body.expires_at = expIso;
      const rpmRaw = Mojo.$("#ke-rpm", modal).value.trim();
      const rpm = rpmRaw ? Number(rpmRaw) : null;
      if (!rpm || rpm < 1) {
        errBox.textContent = "Rate limit phải là số nguyên dương (req/phút).";
        errBox.hidden = false;
        return;
      }
      if (rpm !== Number(key.rate_limit_rpm)) body.rate_limit_rpm = rpm;
      const monthlyRaw = Mojo.$("#ke-monthly", modal).value.trim();
      const monthly = monthlyRaw ? Number(monthlyRaw) : null;
      if (monthlyRaw && (!monthly || monthly < 1)) {
        errBox.textContent = "Hạn mức tháng phải là số nguyên dương hoặc để trống.";
        errBox.hidden = false;
        return;
      }
      const oldMonthly = key.monthly_char_limit === null || key.monthly_char_limit === undefined ? null : Number(key.monthly_char_limit);
      if (monthly !== oldMonthly) body.monthly_char_limit = monthly;
      const limitFields = [
        ["ke-asr", "monthly_asr_seconds_limit", "Hạn mức ASR"],
        ["ke-llm", "monthly_llm_tokens_limit", "Hạn mức LLM"],
      ];
      for (const [id, field, label] of limitFields) {
        const raw = Mojo.$("#" + id, modal).value.trim();
        const val = raw ? Number(raw) : null;
        if (raw && (!val || val < 1)) {
          errBox.textContent = label + " phải là số nguyên dương hoặc để trống.";
          errBox.hidden = false;
          return;
        }
        const old = key[field] === null || key[field] === undefined ? null : Number(key[field]);
        if (val !== old) body[field] = val;
      }
      const notes = Mojo.$("#ke-notes", modal).value.trim();
      const oldNotes = key.notes || "";
      if (notes !== oldNotes) body.notes = notes || null;
      if (!Object.keys(body).length) {
        modal.closeModal();
        Mojo.toast("Không có thay đổi nào.", "", 1800);
        return;
      }
      submit.disabled = true;
      submit.textContent = "Đang lưu…";
      try {
        await Mojo.api("/api/admin/keys/" + encodeURIComponent(key.id), {
          method: "PATCH",
          body: body,
          csrf: state.csrf,
        });
        modal.closeModal();
        Mojo.toast("Đã cập nhật key “" + name + "”.", "ok", 2400);
        loadKeys(state.keys.offset);
      } catch (err) {
        if (isAuthError(err)) {
          modal.closeModal();
          errorToast(err);
          return;
        }
        errBox.textContent = Mojo.readError(err);
        errBox.hidden = false;
      } finally {
        submit.disabled = false;
        submit.textContent = "Lưu thay đổi";
      }
    });
  }

  async function rotateKey(key) {
    const ok = await Mojo.confirmDialog({
      title: "Xoay vòng API key",
      message:
        "Key “" + key.name + "” sẽ nhận secret mới. Secret cũ ngừng hoạt động ngay lập tức và các phiên đăng nhập bằng key này bị đăng xuất.",
      confirmText: "Xoay vòng",
    });
    if (ok === null) return;
    try {
      const data = await Mojo.api("/api/admin/keys/" + encodeURIComponent(key.id) + "/rotate", {
        method: "POST",
        csrf: state.csrf,
      });
      showKeyReveal("Đã xoay vòng API key", data);
      Mojo.toast("Đã tạo secret mới cho “" + key.name + "”.", "ok", 2400);
      loadKeys(state.keys.offset);
    } catch (err) {
      errorToast(err, "Không xoay vòng được key");
    }
  }

  async function revokeKey(key) {
    if (key.status === "revoked") return;
    const reason = await Mojo.confirmDialog({
      title: "Thu hồi API key",
      message:
        "Key “" + key.name + "” (" + key.masked_key + ") sẽ bị thu hồi vĩnh viễn và không thể khôi phục. Mọi yêu cầu dùng key này sẽ bị từ chối.",
      input: { label: "Lý do thu hồi (không bắt buộc)", placeholder: "Ví dụ: hết dự án, lộ key…" },
      danger: true,
      confirmText: "Thu hồi key",
    });
    if (reason === null) return;
    try {
      await Mojo.api("/api/admin/keys/" + encodeURIComponent(key.id) + "/revoke", {
        method: "POST",
        body: { reason: String(reason || "").trim() || null },
        csrf: state.csrf,
      });
      Mojo.toast("Đã thu hồi key “" + key.name + "”.", "ok", 2400);
      loadKeys(state.keys.offset);
    } catch (err) {
      errorToast(err, "Không thu hồi được key");
    }
  }

  async function openKeyDetail(keyId) {
    const modal = Mojo.openModal(
      '<div class="modal-head"><h3>Chi tiết API key</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        '<div id="key-detail-body" class="small muted">Đang tải…</div>',
      { wide: true }
    );
    const body = Mojo.$("#key-detail-body", modal);
    try {
      const data = await Mojo.api("/api/admin/keys/" + encodeURIComponent(keyId));
      const k = data.key || {};
      const u = data.usage || k.usage || {};
      const quota = data.quota || {};
      const quotas = data.quotas || { tts: quota };
      const rl = data.rate_limit || {};
      const recent = data.recent_requests || [];
      const quotaHtml = ["tts", "asr", "llm"]
        .map(function (svc) {
          const q = quotas[svc] || {};
          const line = q.unlimited
            ? '<span class="muted">∞</span>'
            : '<span class="' + (q.remaining === 0 ? "text-danger" : "") + '">' + fmt.num(q.used || 0) + " / " + fmt.num(q.limit) + "</span>";
          return (
            '<div><strong>' + serviceLabel(svc) + ":</strong> " + line +
            (q.unlimited ? "" : ' <span class="small muted">còn ' + fmt.num(q.remaining) + "</span>") +
            "</div>"
          );
        })
        .join("") +
        '<div class="small muted">Reset ' + esc(fmt.datetime(quota.resets_at)) + "</div>";
      body.className = "";
      body.innerHTML =
        '<div class="row row-between row-wrap" style="margin-bottom:12px">' +
        '<div><strong style="font-size:15px">' + esc(k.name) + "</strong> " + Mojo.statusBadge(k.status) +
        '<div class="small muted">' + esc(k.id) + " · " + esc(k.masked_key) + "</div></div>" +
        "</div>" +
        '<div class="stat-row" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:14px">' +
        statBox("Tổng yêu cầu", fmt.num(u.total_requests || 0)) +
        statBox("Thành công", fmt.num(u.succeeded || 0)) +
        statBox("Lỗi", fmt.num(u.failed || 0)) +
        statBox("Ký tự", fmt.num(u.characters || 0)) +
        statBox("Audio", fmt.secs(u.audio_seconds || 0)) +
        statBox("Tháng này", fmt.num(u.month_requests || 0) + " yêu cầu") +
        statBox("Ký tự tháng", fmt.num(u.month_characters || 0)) +
        statBox("ASR tháng", fmt.secs((u.month_by_service || {}).asr || 0)) +
        statBox("LLM token tháng", fmt.num((u.month_by_service || {}).llm || 0)) +
        statBox("Rate limit", fmt.num(rl.limit_rpm) + " rpm · còn " + fmt.num(rl.remaining)) +
        "</div>" +
        '<div class="grid-2">' +
        "<div>" + kvBlock([
          ["Hạn mức tháng", quotaHtml, "html"],
          ["Tạo bởi / lúc", (k.created_by || "—") + " · " + fmt.datetime(k.created_at)],
          ["Hết hạn", k.expires_at ? fmt.datetime(k.expires_at) : "Không hết hạn"],
          ["Dùng lần cuối", k.last_used_at ? fmt.datetime(k.last_used_at) : "Chưa dùng"],
          ["Thu hồi", k.revoked_at ? fmt.datetime(k.revoked_at) + (k.revoked_reason ? " · " + k.revoked_reason : "") : "—"],
          ["Ghi chú", k.notes || "—"],
        ]) + "</div>" +
        '<div><div class="section-title">Yêu cầu gần đây</div>' +
        '<div class="table-wrap"><table class="table"><thead><tr><th>Thời gian</th><th>Chế độ</th><th>Giọng / mô tả</th><th class="num">Ký tự</th><th>Định dạng</th><th>Trạng thái</th><th></th></tr></thead><tbody>' +
        (recent.length
          ? recent.slice(0, 10).map(function (r) {
              return (
                "<tr><td class=\"small\">" + esc(fmt.datetime(r.created_at)) + "</td><td>" + esc(modeLabel(r.mode)) + "</td><td>" + voiceCell(r) +
                '</td><td class="num">' + fmt.num(r.text_chars) + "</td><td>" + esc(String(r.response_format || "").toUpperCase()) +
                "</td><td>" + Mojo.statusBadge(r.status) + '</td><td><button type="button" class="btn btn-sm" data-open-request="' + attr(r.id) + '">Xem</button></td></tr>'
              );
            }).join("")
          : emptyRow(7, "Key này chưa có yêu cầu nào.")) +
        "</tbody></table></div></div>" +
        "</div>" +
        '<div class="modal-actions">' +
        (k.status !== "revoked"
          ? '<button type="button" class="btn" id="kd-edit">Sửa</button>' +
            '<button type="button" class="btn" id="kd-rotate">Xoay vòng</button>' +
            '<button type="button" class="btn btn-danger" id="kd-revoke">Thu hồi</button>'
          : "") +
        '<button type="button" class="btn btn-primary" data-modal-close>Đóng</button></div>';
      const btnEdit = Mojo.$("#kd-edit", modal);
      if (btnEdit) {
        btnEdit.addEventListener("click", function () {
          modal.closeModal();
          const cached = findCachedKey(keyId) || k;
          openEditKeyModal(cached);
        });
      }
      const btnRotate = Mojo.$("#kd-rotate", modal);
      if (btnRotate) {
        btnRotate.addEventListener("click", function () {
          modal.closeModal();
          rotateKey(findCachedKey(keyId) || k);
        });
      }
      const btnRevoke = Mojo.$("#kd-revoke", modal);
      if (btnRevoke) {
        btnRevoke.addEventListener("click", function () {
          modal.closeModal();
          revokeKey(findCachedKey(keyId) || k);
        });
      }
    } catch (err) {
      body.innerHTML = '<div class="alert error">' + esc(Mojo.readError(err)) + "</div>";
      if (isAuthError(err)) {
        modal.closeModal();
        showAuth("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
      }
    }
  }

  function statBox(label, value) {
    return '<div class="stat"><div class="k">' + esc(label) + '</div><div class="v">' + esc(value) + "</div></div>";
  }

  // ------------------------------------------------------------- requests --

  async function loadRequestKeyOptions(force) {
    if (state.requests.keysLoaded && !force) return;
    try {
      const data = await Mojo.api("/api/admin/keys?limit=200&offset=0");
      const current = els.reqKey.value;
      const options = ['<option value="">Tất cả</option>'].concat(
        (data.data || []).map(function (k) {
          return '<option value="' + attr(k.id) + '">' + esc(k.name + " · " + k.masked_key) + "</option>";
        })
      );
      els.reqKey.innerHTML = options.join("");
      if (current) els.reqKey.value = current;
      state.requests.keysLoaded = true;
    } catch (_) {
      /* the filter simply stays without options */
    }
  }

  function requestQueryParams(offset) {
    const params = new URLSearchParams();
    params.set("limit", String(state.requests.limit));
    params.set("offset", String(offset));
    const status = els.reqStatus.value;
    const mode = els.reqMode.value;
    const format = els.reqFormat.value;
    const keyId = els.reqKey.value;
    const q = els.reqQ.value.trim();
    const from = els.reqFrom.value;
    const to = els.reqTo.value;
    if (status) params.set("status", status);
    if (mode) params.set("mode", mode);
    if (format) params.set("format", format);
    if (keyId) params.set("key_id", keyId);
    if (q) params.set("q", q);
    if (from) params.set("start_date", from);
    if (to) params.set("end_date", to);
    return params;
  }

  async function loadRequests(offset) {
    if (!state.me) return;
    if (typeof offset === "number") state.requests.offset = Math.max(0, offset);
    await loadRequestKeyOptions(false);
    try {
      const data = await Mojo.api("/api/admin/requests?" + requestQueryParams(state.requests.offset).toString());
      const rows = data.data || [];
      state.requests.total = data.total || 0;
      state.requests.offset = data.offset || 0;
      if (!rows.length) {
        els.reqBody.innerHTML = emptyRow(11, "Không có yêu cầu nào khớp bộ lọc.");
      } else {
        els.reqBody.innerHTML = rows
          .map(function (r) {
            return (
              '<tr data-request-row="' + attr(r.id) + '">' +
              '<td class="small">' + esc(fmt.datetime(r.created_at)) + '<div class="small muted">' + esc(r.id) + "</div></td>" +
              "<td>" + keyCell(r) + "</td>" +
              "<td>" + esc(modeLabel(r.mode)) + "</td>" +
              "<td>" + voiceCell(r) + "</td>" +
              "<td>" + textPreviewCell(r.text_preview) + "</td>" +
              '<td class="num">' + fmt.num(r.text_chars) + "</td>" +
              "<td>" + (r.source && r.source !== "api" && r.source !== "openai" ? '<div class="small muted">' + esc(sourceLabel(r.source)) + "</div>" : "") + esc(String(r.response_format || "").toUpperCase()) + "</td>" +
              '<td class="num">' + (r.audio_duration_seconds !== null && r.audio_duration_seconds !== undefined ? fmt.secs(r.audio_duration_seconds, 2) : "—") + "</td>" +
              '<td class="num">' + (r.processing_ms !== null && r.processing_ms !== undefined ? fmt.ms(r.processing_ms) : "—") + "</td>" +
              "<td>" + Mojo.statusBadge(r.status) + "</td>" +
              '<td><button type="button" class="btn btn-sm" data-open-request="' + attr(r.id) + '">Xem</button></td>' +
              "</tr>"
            );
          })
          .join("");
      }
      renderPager(els.reqPager, state.requests.total, data.limit || state.requests.limit, state.requests.offset, function (off) {
        loadRequests(off);
      });
    } catch (err) {
      errorToast(err, "Không tải được danh sách yêu cầu");
    }
  }

  async function downloadRequestAudio(requestId, format) {
    try {
      const res = await Mojo.api("/api/admin/requests/" + encodeURIComponent(requestId) + "/audio?download=true", {
        responseType: "blob",
        timeoutMs: 120000,
      });
      Mojo.downloadBlob(res.blob, "mojo-" + requestId + "." + Mojo.extFor(format));
    } catch (err) {
      errorToast(err, "Không tải được audio");
    }
  }

  async function openRequestDetail(requestId) {
    const modal = Mojo.openModal(
      '<div class="modal-head"><h3>Chi tiết yêu cầu</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        '<div id="req-detail-body" class="small muted">Đang tải…</div>',
      { wide: true }
    );
    const body = Mojo.$("#req-detail-body", modal);
    try {
      const r = await Mojo.api("/api/admin/requests/" + encodeURIComponent(requestId));
      const audioSrc = r.has_audio ? "/api/admin/requests/" + encodeURIComponent(r.id) + "/audio" : null;
      const failedBlock =
        r.status === "failed" && (r.error_code || r.error_message)
          ? '<div class="alert error" style="margin-bottom:12px"><strong>' +
            esc(r.error_code || "Lỗi") +
            "</strong>: " +
            esc(r.error_message || "Không có mô tả") +
            (r.http_status ? " (HTTP " + esc(r.http_status) + ")" : "") +
            "</div>"
          : "";
      const audioBlock = audioSrc
        ? '<div class="card" style="margin-bottom:12px;padding:12px">' +
          '<div class="row row-between row-wrap" style="margin-bottom:8px"><strong>Audio đầu ra</strong>' +
          '<button type="button" class="btn btn-sm" id="rd-download">⬇ Tải audio (' + esc(String(r.response_format || "").toUpperCase()) + ")</button></div>" +
          '<audio controls preload="metadata" style="width:100%" src="' + attr(audioSrc) + '"></audio>' +
          "</div>"
        : '<div class="alert" style="margin-bottom:12px">Không có file audio được lưu cho yêu cầu này (có thể đã hết hạn lưu trữ hoặc yêu cầu thất bại).</div>';
      const optionsText = r.options && Object.keys(r.options).length ? JSON.stringify(r.options, null, 2) : "";
      body.className = "";
      body.innerHTML =
        failedBlock +
        '<div class="row row-between row-wrap" style="margin-bottom:10px">' +
        "<div><strong>" + esc(r.id) + "</strong> " + Mojo.statusBadge(r.status) +
        '<div class="small muted">' + esc(fmt.datetime(r.created_at)) + " · " + esc(sourceLabel(r.source)) + " · " + esc(modeLabel(r.mode)) + "</div></div>" +
        "</div>" +
        audioBlock +
        '<div class="grid-2">' +
        "<div>" +
        kvBlock([
          ["Model", r.model],
          ["Giọng nói", r.voice_id ? (r.voice_name ? r.voice_name + " (" + r.voice_id + ")" : r.voice_id) : r.mode === "design" ? "Thiết kế giọng" : "Tự động"],
          ["Mô tả giọng", r.instruct || "—"],
          ["Ngôn ngữ", r.language || "auto"],
          ["Định dạng", String(r.response_format || "").toUpperCase() + (r.content_type ? " · " + r.content_type : "")],
          ["Speed / duration", fmt.num1(r.speed || 1) + "×" + (r.duration_requested !== null && r.duration_requested !== undefined ? " · yêu cầu " + fmt.secs(r.duration_requested, 2) : "")],
          ["Ký tự", fmt.num(r.text_chars)],
          ["Sample rate", r.sample_rate ? fmt.num(r.sample_rate) + " Hz" : "—"],
          ["Audio", (r.audio_duration_seconds !== null && r.audio_duration_seconds !== undefined ? fmt.secs(r.audio_duration_seconds, 2) : "—") + " · " + fmt.bytes(r.audio_bytes || 0)],
          ["SHA-256 audio", r.audio_sha256 || "—"],
        ]) +
        "</div>" +
        "<div>" +
        kvBlock([
          ["API key", r.api_key_id ? (r.key_name || "") + " · " + r.api_key_id : "—"],
          ["Idempotency key", r.idempotency_key || "—"],
          ["Prompt cache", (r.prompt_cache_hit ? "hit" : r.prompt_cache_used ? "miss" : "không dùng")],
          ["Client IP", r.client_ip || "—"],
          ["User agent", r.user_agent || "—"],
          ["Bắt đầu", r.started_at ? fmt.datetime(r.started_at) : "—"],
          ["Kết thúc", r.finished_at ? fmt.datetime(r.finished_at) : "—"],
          ["Tổng thời gian", r.total_ms !== null && r.total_ms !== undefined ? fmt.ms(r.total_ms) : "—"],
        ]) +
        "</div>" +
        "</div>" +
        '<div class="grid-2" style="margin-top:12px">' +
        "<div><div class=\"section-title\">Thời gian xử lý</div>" +
        kvBlock([
          ["Hàng đợi", r.queue_ms !== null && r.queue_ms !== undefined ? fmt.ms(r.queue_ms) : "—"],
          ["Chuẩn bị", r.prep_ms !== null && r.prep_ms !== undefined ? fmt.ms(r.prep_ms) : "—"],
          ["Prompt (giọng)", r.prompt_ms !== null && r.prompt_ms !== undefined ? fmt.ms(r.prompt_ms) : "—"],
          ["Sinh audio", r.generate_ms !== null && r.generate_ms !== undefined ? fmt.ms(r.generate_ms) : "—"],
          ["Tổng xử lý", r.processing_ms !== null && r.processing_ms !== undefined ? fmt.ms(r.processing_ms) : "—"],
        ]) +
        "</div>" +
        '<div><div class="section-title">Tuỳ chọn nâng cao</div>' +
        (optionsText ? '<pre class="code">' + esc(optionsText) + "</pre>" : '<div class="small muted">Không có tuỳ chọn nâng cao.</div>') +
        "</div>" +
        "</div>" +
        '<div class="section-title" style="margin-top:12px">Văn bản đầu vào</div>' +
        '<pre class="code" style="max-height:180px">' + esc(r.text || "") + "</pre>" +
        '<details class="advanced" style="margin-top:12px"><summary>JSON đầy đủ</summary><pre class="code">' + esc(JSON.stringify(r, null, 2)) + "</pre></details>";
      const downloadBtn = Mojo.$("#rd-download", modal);
      if (downloadBtn) {
        downloadBtn.addEventListener("click", function () {
          downloadRequestAudio(r.id, r.response_format);
        });
      }
    } catch (err) {
      body.innerHTML = '<div class="alert error">' + esc(Mojo.readError(err)) + "</div>";
      if (isAuthError(err)) {
        modal.closeModal();
        showAuth("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
      }
    }
  }

  // --------------------------------------------------------------- voices --

  function syncStatusBadge(status) {
    if (status === "succeeded") return '<span class="badge ok">thành công</span>';
    if (status === "failed") return '<span class="badge danger">lỗi</span>';
    if (status === "running") return '<span class="badge warn">đang chạy</span>';
    return Mojo.statusBadge(status);
  }

  function renderVoicesStatus(data) {
    const latest = data.latest_run || null;
    const runs = data.recent_runs || [];
    els.voicesKpis.innerHTML = [
      kpiCard("Tổng giọng trong catalog", fmt.num(data.count || 0), "đồng bộ từ nguồn S3"),
      kpiCard("Clone được", fmt.num(data.cloneable_count || 0), "có mẫu + transcript hoặc ASR"),
      kpiCard("Trạng thái", data.syncing ? "Đang đồng bộ…" : "Sẵn sàng", data.syncing ? "tiến trình nền đang chạy" : "không có tác vụ đồng bộ"),
      kpiCard(
        "Đồng bộ gần nhất",
        latest ? fmt.timeAgo(latest.started_at) : "Chưa có",
        latest ? "kết quả: " + String(latest.status || "—") + (latest.not_modified ? " · không đổi" : "") : "chưa chạy lần nào"
      ),
      kpiCard("ASR (nhận dạng lời)", data.asr_available ? "Khả dụng" : "Không khả dụng", data.asr_available ? "giọng thiếu transcript vẫn clone được" : "giọng thiếu transcript sẽ bị bỏ qua"),
      kpiCard("Chu kỳ đồng bộ", data.sync_interval_seconds ? fmt.num(data.sync_interval_seconds) + " giây" : "Tắt", "tự động theo ETag"),
    ].join("");

    renderKv(els.voicesInfo, [
      ["Nguồn catalog", data.source_url || "—"],
      ["Interval", data.sync_interval_seconds ? fmt.num(data.sync_interval_seconds) + " giây" : "tắt tự động"],
      ["ETag hiện tại", data.etag || "—"],
      ["Cache raw", data.raw_cache_present ? "có" : "không"],
      ["Lần đồng bộ gần nhất", latest ? fmt.datetime(latest.started_at) + " · " + String(latest.status || "") + " · " + fmt.num(latest.voice_count || 0) + " giọng · " + fmt.ms(latest.duration_ms) : "—"],
      ["Lần chạy gần nhất bởi", latest ? latest.triggered_by || "—" : "—"],
    ]);

    if (!runs.length) {
      els.voicesRuns.innerHTML = emptyRow(8, "Chưa có lịch sử đồng bộ.");
      return;
    }
    els.voicesRuns.innerHTML = runs
      .map(function (run) {
        return (
          "<tr>" +
          '<td class="small">' + esc(fmt.datetime(run.started_at)) +
          (run.finished_at ? '<div class="small muted">xong lúc ' + esc(fmt.datetime(run.finished_at)) + "</div>" : "") + "</td>" +
          '<td class="small">' + esc(run.triggered_by || "—") + "</td>" +
          "<td>" + syncStatusBadge(run.status) + "</td>" +
          '<td class="num">' + fmt.num(run.voice_count || 0) + "</td>" +
          '<td class="small">' + (run.not_modified ? "Không thay đổi (ETag)" : run.status === "succeeded" ? "Đã tải lại toàn bộ" : "—") + "</td>" +
          '<td class="num">' + (run.duration_ms !== null && run.duration_ms !== undefined ? fmt.ms(run.duration_ms) : "—") + "</td>" +
          '<td class="small" title="' + attr(run.source_url || "") + '">' + esc(run.source_url || "—") + "</td>" +
          '<td class="small text-danger">' + esc(run.error || "") + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  async function loadVoicesStatus() {
    if (!state.me) return;
    try {
      const data = await Mojo.api("/api/admin/voices/status");
      renderVoicesStatus(data);
    } catch (err) {
      errorToast(err, "Không tải được trạng thái catalog");
    }
  }

  async function triggerVoiceSync(force) {
    if (force) {
      const ok = await Mojo.confirmDialog({
        title: "Đồng bộ lại toàn bộ catalog",
        message: "Bỏ qua ETag và tải lại toàn bộ danh mục giọng từ nguồn. Có thể mất vài chục giây.",
        confirmText: "Đồng bộ lại toàn bộ",
      });
      if (ok === null) return;
    }
    els.voicesSyncBtn.disabled = true;
    els.voicesForceBtn.disabled = true;
    try {
      const data = await Mojo.api("/api/admin/voices/sync" + (force ? "?force=true" : ""), {
        method: "POST",
        csrf: state.csrf,
        timeoutMs: 240000,
      });
      const res = data.result || {};
      Mojo.toast(
        "Đồng bộ hoàn tất: " +
          (res.not_modified ? "không có thay đổi" : fmt.num(res.voice_count || 0) + " giọng") +
          (res.duration_ms !== null && res.duration_ms !== undefined ? " (" + fmt.ms(res.duration_ms) + ")" : "") +
          ".",
        "ok",
        3000
      );
      if (data.status) renderVoicesStatus(data.status);
      loadVoicesStatus();
    } catch (err) {
      errorToast(err, "Đồng bộ catalog thất bại");
      loadVoicesStatus();
    } finally {
      els.voicesSyncBtn.disabled = false;
      els.voicesForceBtn.disabled = false;
    }
  }

  // ---------------------------------------------------------------- audit --

  function auditQueryParams(offset) {
    const params = new URLSearchParams();
    params.set("limit", String(state.audit.limit));
    params.set("offset", String(offset));
    const action = els.auditAction.value.trim();
    const actor = els.auditActor.value.trim();
    const days = els.auditDays.value;
    if (action) params.set("action", action);
    if (actor) params.set("actor", actor);
    if (days) params.set("days", days);
    return params;
  }

  async function loadAudit(offset) {
    if (!state.me) return;
    if (typeof offset === "number") state.audit.offset = Math.max(0, offset);
    try {
      const data = await Mojo.api("/api/admin/audit?" + auditQueryParams(state.audit.offset).toString());
      const items = data.data || [];
      state.audit.items = items;
      state.audit.total = data.total || 0;
      state.audit.offset = data.offset || 0;
      if (!items.length) {
        els.auditBody.innerHTML = emptyRow(7, "Không có bản ghi kiểm toán phù hợp.");
      } else {
        els.auditBody.innerHTML = items
          .map(function (item, index) {
            const detail = item.detail === null || item.detail === undefined ? "" : typeof item.detail === "string" ? item.detail : JSON.stringify(item.detail);
            const preview = detail.length > 64 ? detail.slice(0, 64) + "…" : detail;
            return (
              "<tr>" +
              '<td class="small">' + esc(fmt.datetime(item.created_at)) + "</td>" +
              '<td class="small">' + esc(item.actor || "—") + "</td>" +
              '<td><code class="small">' + esc(item.action || "—") + "</code></td>" +
              '<td class="small">' +
              (item.target_id
                ? '<span title="' + attr(item.target_type + ": " + item.target_id) + '">' + esc(item.target_type || "") + " · " + esc(shortId(item.target_id)) + "</span>"
                : esc(item.target_type || "—")) +
              "</td>" +
              '<td class="small">' + esc(item.ip || "—") + "</td>" +
              '<td class="small" title="' + attr(item.request_id || "") + '">' + esc(item.request_id ? shortId(item.request_id) : "—") + "</td>" +
              "<td>" +
              (detail
                ? '<button type="button" class="btn btn-sm" data-audit-detail="' + index + '">Xem</button> <span class="small muted">' + esc(preview) + "</span>"
                : '<span class="muted">—</span>') +
              "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
      renderPager(els.auditPager, state.audit.total, data.limit || state.audit.limit, state.audit.offset, function (off) {
        loadAudit(off);
      });
    } catch (err) {
      errorToast(err, "Không tải được nhật ký kiểm toán");
    }
  }

  function openAuditDetail(index) {
    const item = (state.audit.items || [])[index];
    if (!item) return;
    let detailText = "";
    if (item.detail !== null && item.detail !== undefined) {
      try {
        detailText = JSON.stringify(typeof item.detail === "string" ? JSON.parse(item.detail) : item.detail, null, 2);
      } catch (_) {
        detailText = String(item.detail);
      }
    }
    Mojo.openModal(
      '<div class="modal-head"><h3>Chi tiết nhật ký</h3><button type="button" class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
        kvBlock([
          ["Thời gian", fmt.datetime(item.created_at)],
          ["Actor", item.actor],
          ["Hành động", item.action],
          ["Đối tượng", (item.target_type || "—") + (item.target_id ? " · " + item.target_id : "")],
          ["IP", item.ip],
          ["Request ID", item.request_id],
        ]) +
        '<div class="section-title" style="margin-top:14px">Dữ liệu chi tiết</div>' +
        '<pre class="code">' + esc(detailText || "—") + "</pre>",
      { wide: true }
    );
  }

  // ----------------------------------------------------------- playground --

  function showPgError(message) {
    els.pgError.textContent = message;
    els.pgError.hidden = false;
  }

  function hidePgError() {
    els.pgError.hidden = true;
    els.pgError.textContent = "";
  }

  function updatePgCounter() {
    const len = els.pgText.value.length;
    els.pgCounter.textContent = fmt.num(len) + " / " + fmt.num(MAX_CHARS);
    els.pgCounter.classList.toggle("text-danger", len > MAX_CHARS);
  }

  function updatePgFields() {
    const mode = els.pgMode.value;
    els.pgVoiceField.hidden = mode !== "clone";
    els.pgInstructField.hidden = mode !== "design";
    if (mode === "auto") {
      els.pgHint.textContent = "Tự động: OmniVoice tự chọn giọng phù hợp với nội dung.";
    } else if (mode === "design") {
      els.pgHint.textContent = "Thiết kế giọng: dùng các thẻ ngắn cách nhau bằng dấu phẩy, ví dụ \"female, young adult, moderate pitch, vietnamese accent\".";
    } else {
      els.pgHint.textContent = "Clone giọng: chọn giọng từ catalog hoặc dán voice_id.";
    }
  }

  function updatePgVoiceHint(voice) {
    const id = els.pgVoiceId.value.trim();
    if (!id) {
      els.pgVoiceHint.textContent = "Chọn một giọng clone được từ catalog bên dưới.";
      return;
    }
    const v =
      voice ||
      state.pg.voices.find(function (item) {
        return item.id === id;
      }) ||
      null;
    if (v) {
      els.pgVoiceHint.textContent = "Đã chọn: " + (v.name || v.id) + (v.language ? " · " + String(v.language).toUpperCase() : "");
    } else {
      els.pgVoiceHint.textContent = "Voice ID: " + id;
    }
  }

  function markPgSelected() {
    const id = els.pgVoiceId.value.trim();
    Mojo.$$(".voice-item", els.pgVoiceResults).forEach(function (node) {
      node.classList.toggle("selected", !!id && node.dataset.id === id);
    });
  }

  function stopPgPreview() {
    if (state.pg.previewAudio) {
      try {
        state.pg.previewAudio.pause();
      } catch (_) {
        /* noop */
      }
      state.pg.previewAudio = null;
    }
    if (state.pg.previewBtn) {
      state.pg.previewBtn.textContent = "▶";
      state.pg.previewBtn = null;
    }
  }

  function playPgSample(voiceId, btn) {
    if (!voiceId) return;
    if (state.pg.previewAudio && state.pg.previewBtn === btn) {
      stopPgPreview();
      return;
    }
    stopPgPreview();
    const audio = new Audio("/v1/voices/" + encodeURIComponent(voiceId) + "/sample");
    state.pg.previewAudio = audio;
    state.pg.previewBtn = btn;
    btn.textContent = "■";
    audio.addEventListener("ended", stopPgPreview);
    audio.addEventListener("error", function () {
      stopPgPreview();
      Mojo.toast("Không phát được giọng mẫu.", "error");
    });
    const p = audio.play();
    if (p && p.catch) {
      p.catch(function () {
        stopPgPreview();
        Mojo.toast("Không phát được giọng mẫu.", "error");
      });
    }
  }

  function selectPlaygroundVoice(voiceId) {
    els.pgVoiceId.value = voiceId;
    updatePgVoiceHint(null);
    markPgSelected();
  }

  function renderPgLoadMore() {
    const old = Mojo.$("#pg-voice-more", els.pgVoiceResults);
    if (old) old.remove();
    if (!state.pg.hasMore) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.id = "pg-voice-more";
    btn.className = "btn btn-sm";
    btn.style.width = "100%";
    btn.style.marginTop = "8px";
    btn.textContent = "Tải thêm giọng";
    btn.addEventListener("click", function () {
      btn.disabled = true;
      btn.textContent = "Đang tải…";
      loadPlaygroundVoices(false);
    });
    els.pgVoiceResults.appendChild(btn);
  }

  async function loadPlaygroundVoices(reset) {
    const seq = ++state.pg.seq;
    const offset = reset ? 0 : state.pg.offset;
    const params = new URLSearchParams();
    const q = els.pgVoiceSearch.value.trim();
    if (q) params.set("q", q);
    params.set("cloneable", "true");
    params.set("sort", "recommended");
    params.set("limit", "24");
    params.set("offset", String(offset));
    if (reset) els.pgVoiceResults.innerHTML = '<div class="empty">Đang tải…</div>';
    try {
      const data = await Mojo.api("/v1/voices?" + params.toString());
      if (seq !== state.pg.seq) return;
      const items = data.data || [];
      if (reset) {
        state.pg.voices = items;
        state.pg.offset = items.length;
        els.pgVoiceResults.innerHTML = "";
      } else {
        state.pg.voices = state.pg.voices.concat(items);
        state.pg.offset += items.length;
      }
      state.pg.total = data.total || 0;
      state.pg.hasMore = !!data.has_more;
      if (!items.length && reset) {
        els.pgVoiceResults.innerHTML = '<div class="empty">Không tìm thấy giọng phù hợp. Thử từ khoá khác.</div>';
      } else {
        const frag = document.createDocumentFragment();
        items.forEach(function (v) {
          const node = document.createElement("div");
          node.className = "voice-item";
          node.dataset.id = v.id;
          node.innerHTML =
            '<div class="voice-avatar">' + esc(initials(v.name)) + "</div>" +
            '<div class="voice-main"><div class="voice-name truncate">' + esc(v.name || v.id) + "</div>" +
            '<div class="voice-sub" title="' + attr(v.description || voiceSubtitle(v)) + '">' + esc(voiceSubtitle(v) || v.description || v.id) + "</div></div>" +
            '<button type="button" class="btn btn-sm icon-btn" data-play-voice title="Nghe giọng mẫu">▶</button>';
          frag.appendChild(node);
        });
        els.pgVoiceResults.appendChild(frag);
        renderPgLoadMore();
      }
      els.pgVoiceCount.textContent = fmt.num(state.pg.total);
      els.pgVoiceList.innerHTML = state.pg.voices
        .slice(0, 120)
        .map(function (v) {
          return '<option value="' + attr(v.id) + '">' + esc(v.name || v.id) + "</option>";
        })
        .join("");
      markPgSelected();
    } catch (err) {
      if (seq !== state.pg.seq) return;
      els.pgVoiceResults.innerHTML = '<div class="empty">Không tải được catalog: ' + esc(Mojo.readError(err)) + "</div>";
    }
  }

  function setPgBusy(busy) {
    state.pg.busy = busy;
    els.pgRunBtn.disabled = busy;
    if (busy) {
      els.pgRunIcon.innerHTML = '<span class="spinner"></span>';
      els.pgRunLabel.textContent = "Đang tổng hợp…";
    } else {
      els.pgRunIcon.textContent = "♪";
      els.pgRunLabel.textContent = "Tổng hợp thử";
    }
  }

  function showPgResult(res, format) {
    const response = res.response;
    const blob = res.blob;
    if (state.pg.blobUrl) URL.revokeObjectURL(state.pg.blobUrl);
    state.pg.blobUrl = URL.createObjectURL(blob);
    const h = function (name) {
      return response.headers.get(name) || "";
    };
    const requestId = h("X-Mojo-Request-Id") || h("X-Request-Id") || "playground";
    const mode = h("X-Mojo-Mode") || "";
    const audioSeconds = Number(h("X-Mojo-Audio-Duration-Seconds") || 0);
    const processing = h("X-Mojo-Processing-Ms");
    const queue = h("X-Mojo-Queue-Ms");
    state.pg.lastMeta = { requestId: requestId, format: format };
    els.pgAudio.src = state.pg.blobUrl;
    els.pgResult.hidden = false;
    const meta = [
      ["Chế độ", mode ? modeLabel(mode) : "—"],
      ["Thời lượng audio", audioSeconds ? audioSeconds.toFixed(2) + "s" : "—"],
      ["Xử lý", processing ? fmt.ms(Number(processing)) : "—"],
      ["Hàng đợi", queue ? fmt.ms(Number(queue)) : "—"],
      ["Định dạng", String(format || "").toUpperCase()],
      ["Dung lượng", fmt.bytes(blob.size)],
      ["Request", requestId],
      ["Model", cfg.modelId || "mojo-tts-1"],
    ];
    els.pgMeta.innerHTML = meta
      .map(function (pair) {
        return '<div class="meta-item"><div class="k">' + esc(pair[0]) + '</div><div class="v">' + esc(pair[1]) + "</div></div>";
      })
      .join("");
    els.pgSub.textContent = "Nguồn: playground · Không tính vào hạn mức hay rate limit của API key nào.";
    const playPromise = els.pgAudio.play();
    if (playPromise && playPromise.catch) playPromise.catch(function () {});
    els.pgResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function runPlayground() {
    if (state.pg.busy) return;
    hidePgError();
    const mode = els.pgMode.value;
    const text = els.pgText.value.trim();
    if (!text) {
      showPgError("Vui lòng nhập nội dung cần đọc.");
      return;
    }
    if (text.length > MAX_CHARS) {
      showPgError("Nội dung vượt quá giới hạn " + fmt.num(MAX_CHARS) + " ký tự (hiện " + fmt.num(text.length) + ").");
      return;
    }
    const payload = {
      model: cfg.modelId || "mojo-tts-1",
      text: text,
      response_format: els.pgFormat.value,
      speed: Number(els.pgSpeed.value || 1),
    };
    if (mode === "clone") {
      const vid = els.pgVoiceId.value.trim();
      if (!vid) {
        showPgError("Chế độ clone cần voice_id. Chọn một giọng bên phải hoặc nhập voice_id.");
        return;
      }
      payload.voice_id = vid;
    } else if (mode === "design") {
      const instruct = els.pgInstruct.value.trim();
      if (!instruct) {
        showPgError("Chế độ thiết kế giọng cần mô tả giọng (instruct).");
        return;
      }
      payload.instruct = instruct;
    }
    const language = els.pgLanguage.value;
    if (language) payload.language = language;
    const durRaw = els.pgDuration.value.trim();
    if (durRaw !== "") {
      const duration = Number(durRaw);
      if (!(duration >= 0.5 && duration <= 300)) {
        showPgError("duration phải trong khoảng 0.5 – 300 giây.");
        return;
      }
      payload.duration = duration;
    }
    const options = {};
    const stepRaw = els.pgNumStep.value.trim();
    if (stepRaw !== "") options.num_step = Number(stepRaw);
    const guidanceRaw = els.pgGuidance.value.trim();
    if (guidanceRaw !== "") options.guidance_scale = Number(guidanceRaw);
    if (Object.keys(options).length) payload.options = options;
    setPgBusy(true);
    try {
      const res = await Mojo.api("/api/admin/playground/tts", {
        method: "POST",
        body: payload,
        csrf: state.csrf,
        responseType: "blob",
        timeoutMs: 15 * 60 * 1000,
      });
      showPgResult(res, payload.response_format);
      Mojo.toast("Playground đã tổng hợp xong.", "ok", 2200);
    } catch (err) {
      if (isAuthError(err)) {
        showAuth("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
        return;
      }
      showPgError(Mojo.readError(err));
    } finally {
      setPgBusy(false);
    }
  }

  function bindPlayground() {
    if (state.pg.bound) return;
    state.pg.bound = true;
    els.pgMode.addEventListener("change", updatePgFields);
    els.pgText.addEventListener("input", updatePgCounter);
    els.pgSpeed.addEventListener("input", function () {
      els.pgSpeedValue.textContent = Number(els.pgSpeed.value || 1).toFixed(2) + "×";
    });
    els.pgVoiceId.addEventListener("input", function () {
      updatePgVoiceHint(null);
      markPgSelected();
    });
    els.pgVoiceId.addEventListener("change", function () {
      updatePgVoiceHint(null);
      markPgSelected();
    });
    els.pgVoiceSearch.addEventListener(
      "input",
      Mojo.debounce(function () {
        loadPlaygroundVoices(true);
      }, 300)
    );
    els.pgVoiceResults.addEventListener("click", function (event) {
      const item = event.target.closest(".voice-item");
      if (!item) return;
      const playBtn = event.target.closest("[data-play-voice]");
      if (playBtn) {
        playPgSample(item.dataset.id, playBtn);
        return;
      }
      selectPlaygroundVoice(item.dataset.id);
    });
    els.pgRunBtn.addEventListener("click", runPlayground);
    els.pgClose.addEventListener("click", function () {
      els.pgAudio.pause();
      els.pgResult.hidden = true;
    });
    els.pgDownload.addEventListener("click", function () {
      if (!state.pg.lastMeta || !state.pg.blobUrl) return;
      fetch(state.pg.blobUrl)
        .then(function (r) {
          return r.blob();
        })
        .then(function (blob) {
          Mojo.downloadBlob(blob, "mojo-playground-" + state.pg.lastMeta.requestId + "." + Mojo.extFor(state.pg.lastMeta.format));
        })
        .catch(function () {
          Mojo.toast("Không tải được audio.", "error");
        });
    });
    updatePgFields();
    updatePgCounter();
    els.pgSpeedValue.textContent = Number(els.pgSpeed.value || 1).toFixed(2) + "×";
  }

  function initPlayground() {
    bindPlayground();
    if (!state.pg.voices.length) loadPlaygroundVoices(true);
  }

  // --------------------------------------------------------------- system --

  const SETTING_LABELS = {
    engine: "Engine",
    omnivoice_model: "OmniVoice model",
    omnivoice_device: "OmniVoice device",
    omnivoice_dtype: "OmniVoice dtype",
    omnivoice_enable_asr: "Bật ASR",
    omnivoice_asr_model: "ASR model",
    admin_username: "Tài khoản admin",
    max_text_chars: "Giới hạn ký tự / yêu cầu",
    default_format: "Định dạng mặc định",
    default_rate_limit_rpm: "Rate limit mặc định (rpm)",
    default_monthly_char_limit: "Hạn mức TTS tháng mặc định (ký tự)",
    default_monthly_asr_seconds_limit: "Hạn mức ASR tháng mặc định (giây)",
    default_monthly_llm_tokens_limit: "Hạn mức LLM tháng mặc định (token)",
    default_num_step: "Số bước TTS mặc định",
    voice_data_url: "Nguồn catalog giọng nói",
    voice_sync_interval_seconds: "Chu kỳ đồng bộ catalog (giây)",
    voice_sync_on_startup: "Đồng bộ khi khởi động",
    audio_retention_days: "Lưu audio (ngày)",
    cleanup_interval_seconds: "Chu kỳ dọn dẹp (giây)",
    session_ttl_hours: "Thời hạn phiên (giờ)",
    cookie_secure: "Cookie secure",
    trust_proxy: "Tin cậy proxy",
    cors_origins: "CORS origins",
    enable_docs: "Bật Swagger /docs",
    metrics_enabled: "Metrics token đã cấu hình",
    log_level: "Log level",
    log_json: "Log JSON",
    max_body_bytes: "Giới hạn body (bytes)",
    public_base_url: "Public base URL",
    tts_queue_timeout_seconds: "Chờ hàng đợi TTS (giây)",
  };

  function displayValue(value) {
    if (value === null || value === undefined || value === "") return "—";
    if (typeof value === "boolean") return value ? "Bật" : "Tắt";
    if (Array.isArray(value)) return value.length ? value.join(", ") : "—";
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  function engineStatusClass(status) {
    if (status === "ready" || status === "succeeded") return "ok";
    if (status === "failed" || status === "error") return "danger";
    if (status === "loading") return "warn";
    return "";
  }

  function renderSystem(data) {
    const engine = data.engine || {};
    const storage = data.storage || {};
    const db = data.database || {};
    const catalog = data.catalog || {};
    const proc = data.process || {};
    const host = data.host || {};
    const settings = data.settings || {};
    const disk = storage.disk || null;
    const counts = db.counts || {};
    const status = engine.status || "unknown";
    const testStatus = function (s) {
      return typeof s === "boolean" ? (s ? "Bật" : "Tắt") : s ? displayValue(s) : "Tắt";
    };
    void testStatus;

    els.systemKpis.innerHTML = [
      kpiCard("Uptime", fmt.secs(data.uptime_seconds || 0, 0), "phiên bản " + (data.version || "—") + " · " + (data.environment || "")),
      kpiCard(
        "Yêu cầu đã nhận",
        fmt.num(counts.requests || 0),
        Object.keys(db.requests_by_status || {})
          .map(function (k) {
            return k + ": " + fmt.num(db.requests_by_status[k]);
          })
          .join(" · ") || "chưa có dữ liệu"
      ),
      kpiCard("API key", fmt.num(counts.api_keys || 0), "đã cấp trong hệ thống"),
      kpiCard("Catalog", fmt.num(catalog.count || 0), fmt.num(catalog.cloneable_count || 0) + " clone được · " + fmt.num(counts.voices || 0) + " trong DB"),
      kpiCard("Audio đã lưu", fmt.bytes(storage.stored_audio_bytes || 0), Number(storage.audio_retention_days || 0) === 0 ? "giữ vĩnh viễn" : "giữ " + fmt.num(storage.audio_retention_days) + " ngày"),
      kpiCard("Bộ nhớ tiến trình", proc.rss_bytes ? fmt.bytes(proc.rss_bytes) : "—", proc.threads ? fmt.num(proc.threads) + " thread · CPU " + fmt.num1(proc.cpu_percent || 0) + "%" : "không đọc được thông tin tiến trình"),
    ].join("");

    els.systemEngineBadge.textContent = "engine: " + status;
    els.systemEngineBadge.className = "badge " + engineStatusClass(status);
    renderKv(els.systemEngine, [
      ["Trạng thái", Mojo.statusBadge(status === "ready" ? "active" : status), "html"],
      ["Engine", engine.engine || settings.engine || "—"],
      ["Model", engine.model || settings.omnivoice_model || "—"],
      ["Thiết bị / dtype", (engine.device || "—") + " · " + (engine.dtype || "—")],
      ["Sample rate", engine.sample_rate ? fmt.num(engine.sample_rate) + " Hz" : "—"],
      ["ASR", engine.asr_enabled === false ? "Tắt" : engine.asr_available === false ? "Bật nhưng không khả dụng" : "Khả dụng" + (engine.asr_model ? " · " + engine.asr_model : "")],
      ["Prompt cache", engine.prompt_cache_enabled ? "Bật" : "Tắt"],
      ["Sẵn sàng lúc", engine.ready_at ? fmt.datetime(engine.ready_at) : "—"],
      ["Thời gian nạp", engine.load_seconds !== null && engine.load_seconds !== undefined ? fmt.secs(engine.load_seconds, 2) : "—"],
      ["Đang xử lý", fmt.num(engine.inflight || 0) + " / chờ tối đa " + fmt.secs(engine.queue_timeout_seconds || 0, 0)],
      ["Lỗi", engine.error || "—"],
    ]);
    els.systemEngineJson.textContent = JSON.stringify(engine, null, 2);

    renderKv(els.systemStorage, [
      ["Thư mục dữ liệu", storage.data_dir || "—"],
      [
        "Ổ đĩa",
        disk
          ? fmt.bytes(disk.used_bytes || 0) + " đã dùng / " + fmt.bytes(disk.total_bytes || 0) + " · còn " + fmt.bytes(disk.free_bytes || 0)
          : "không đọc được",
      ],
      ["Audio đã lưu", fmt.bytes(storage.stored_audio_bytes || 0)],
      ["Lưu audio", Number(storage.audio_retention_days || 0) === 0 ? "vĩnh viễn" : fmt.num(storage.audio_retention_days) + " ngày"],
      ["PID", proc.pid ? fmt.num(proc.pid) : "—"],
      ["RSS", proc.rss_bytes ? fmt.bytes(proc.rss_bytes) : "—"],
      ["CPU", proc.cpu_percent !== null && proc.cpu_percent !== undefined ? fmt.num1(proc.cpu_percent) + "%" : "—"],
      ["Threads", proc.threads ? fmt.num(proc.threads) : "—"],
      ["Nền tảng", host.platform || "—"],
      ["Python", host.python || "—"],
      ["CPU count", host.cpu_count ? fmt.num(host.cpu_count) : "—"],
      ["Load average", host.load_avg && host.load_avg.length ? host.load_avg.join(" · ") : "—"],
    ]);

    renderKv(els.systemDb, [
      ["Backend", db.backend || "—"],
      ["Đường dẫn", db.path || "—"],
      ["Kết nối", db.ok ? '<span class="badge ok">ổn định</span>' : '<span class="badge danger">lỗi</span>', "html"],
      ["API keys", fmt.num(counts.api_keys || 0)],
      ["Yêu cầu", fmt.num(counts.requests || 0)],
      ["Giọng trong DB", fmt.num(counts.voices || 0)],
      ["Audit logs", fmt.num(counts.audit_logs || 0)],
      [
        "Theo trạng thái",
        Object.keys(db.requests_by_status || {})
          .map(function (k) {
            return k + " " + fmt.num(db.requests_by_status[k]);
          })
          .join(" · ") || "—",
      ],
    ]);

    const latest = catalog.latest_run || null;
    renderKv(els.systemCatalog, [
      ["Giọng", fmt.num(catalog.count || 0) + " · " + fmt.num(catalog.cloneable_count || 0) + " clone được"],
      ["Đang đồng bộ", catalog.syncing ? "có" : "không"],
      ["Nguồn", catalog.source_url || "—"],
      ["Chu kỳ đồng bộ", catalog.sync_interval_seconds ? fmt.num(catalog.sync_interval_seconds) + " giây" : "tắt"],
      ["ETag", catalog.etag || "—"],
      ["Cache raw", catalog.raw_cache_present ? "có" : "không"],
      ["ASR khả dụng", catalog.asr_available ? "có" : "không"],
      ["Chạy gần nhất", latest ? fmt.datetime(latest.started_at) + " · " + String(latest.status || "") + " · " + fmt.num(latest.voice_count || 0) + " giọng" : "—"],
    ]);

    const rows = Object.keys(settings);
    els.systemSettings.innerHTML = rows.length
      ? rows
          .map(function (key) {
            return (
              '<tr><td><code class="small">' +
              esc(key) +
              '</code><div class="small muted">' +
              esc(SETTING_LABELS[key] || "") +
              "</div></td><td>" +
              esc(displayValue(settings[key])) +
              "</td></tr>"
            );
          })
          .join("")
      : emptyRow(2, "Không có cấu hình.");
  }

  async function loadSystem() {
    if (!state.me) return;
    els.systemRefresh.disabled = true;
    try {
      const data = await Mojo.api("/api/admin/system");
      state.system = data;
      renderSystem(data);
      await loadRuntimeConfig();
    } catch (err) {
      errorToast(err, "Không tải được thông tin hệ thống");
    } finally {
      els.systemRefresh.disabled = false;
    }
  }

  function fillPresetSelect(select, presets, currentModel) {
    if (!select) return;
    const options = (presets || []).map(function (p) {
      return '<option value="' + attr(p.id) + '">' + esc(p.label) + "</option>";
    });
    options.push('<option value="__custom__">Tuỳ chỉnh (HF model ID)</option>');
    const match = (presets || []).find(function (p) {
      return p.model === currentModel;
    });
    select.innerHTML = options.join("");
    select.value = match ? match.id : "__custom__";
  }

  function updateRuntimeConfigMode() {
    if (!els.rcLlmMode) return;
    const external = els.rcLlmMode.value === "external";
    if (els.rcLlmUrl) {
      els.rcLlmUrl.disabled = !external;
      const field = els.rcLlmUrl.closest(".field");
      if (field) field.hidden = !external;
    }
    if (els.rcDeploy) {
      els.rcDeploy.disabled = external;
      els.rcDeploy.title = external ? "Chế độ LLM ngoài không cần triển khai GPU" : "";
    }
  }

  async function loadRuntimeConfig() {
    if (!state.me || !els.rcForm) return;
    try {
      const data = await Mojo.api("/api/admin/runtime-config");
      state.runtimeConfig = data;
      const c = data.config || {};
      fillPresetSelect(els.rcLlmPreset, (data.presets || {}).llm, c.llm_model);
      fillPresetSelect(els.rcAsrPreset, (data.presets || {}).asr, c.asr_model);
      els.rcLlmMode.value = c.llm_mode || "local";
      els.rcLlmModel.value = c.llm_model || "";
      els.rcLlmUrl.value = c.llm_external_base_url || "";
      els.rcAsrModel.value = c.asr_model || "";
      els.rcLlmUtil.value = c.llm_gpu_utilization !== undefined ? c.llm_gpu_utilization : 0.55;
      els.rcAsrUtil.value = c.asr_gpu_utilization !== undefined ? c.asr_gpu_utilization : 0.32;
      els.rcNumStep.value = c.default_num_step === null || c.default_num_step === undefined ? "" : c.default_num_step;
      els.rcSpeed.value = c.default_speed === null || c.default_speed === undefined ? "" : c.default_speed;
      const deployReady = !!(data.deploy || {}).configured;
      els.rcStatus.textContent = deployReady ? "GitHub Actions: sẵn sàng" : "Chưa cấu hình deploy token";
      els.rcStatus.className = "badge " + (deployReady ? "ok" : "warn");
      els.rcDeployHint.textContent = deployReady
        ? "Áp dụng & triển khai tạo lại container mojo-llm / mojo-asr qua GitHub Actions (~vài phút tải model)."
        : "Để triển khai model local, đặt MOJO_DEPLOY_GITHUB_TOKEN trên server.";
      updateRuntimeConfigMode();
    } catch (err) {
      errorToast(err, "Không tải được cấu hình dịch vụ");
    }
  }

  function bindRuntimeConfig() {
    if (!els.rcForm) return;
    if (els.rcLlmPreset) {
      els.rcLlmPreset.addEventListener("change", function () {
        const presets = (state.runtimeConfig && state.runtimeConfig.presets && state.runtimeConfig.presets.llm) || [];
        const found = presets.find(function (p) {
          return p.id === els.rcLlmPreset.value;
        });
        if (found) els.rcLlmModel.value = found.model;
      });
    }
    if (els.rcAsrPreset) {
      els.rcAsrPreset.addEventListener("change", function () {
        const presets = (state.runtimeConfig && state.runtimeConfig.presets && state.runtimeConfig.presets.asr) || [];
        const found = presets.find(function (p) {
          return p.id === els.rcAsrPreset.value;
        });
        if (found) els.rcAsrModel.value = found.model;
      });
    }
    if (els.rcLlmMode) els.rcLlmMode.addEventListener("change", updateRuntimeConfigMode);
    els.rcForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      els.rcError.hidden = true;
      const deploy = !!(event.submitter && event.submitter.dataset && event.submitter.dataset.deploy === "true");
      const body = {
        llm_mode: els.rcLlmMode.value,
        llm_model: els.rcLlmModel.value.trim(),
        asr_model: els.rcAsrModel.value.trim(),
        llm_gpu_utilization: Number(els.rcLlmUtil.value),
        asr_gpu_utilization: Number(els.rcAsrUtil.value),
        default_num_step: els.rcNumStep.value.trim() ? Number(els.rcNumStep.value) : null,
        default_speed: els.rcSpeed.value.trim() ? Number(els.rcSpeed.value) : null,
        deploy: deploy,
      };
      if (body.llm_mode === "external") body.llm_external_base_url = els.rcLlmUrl.value.trim();
      const buttons = [els.rcApply, els.rcDeploy];
      buttons.forEach(function (b) {
        if (b) b.disabled = true;
      });
      try {
        const data = await Mojo.api("/api/admin/runtime-config", {
          method: "PUT",
          body: body,
          csrf: state.csrf,
          timeoutMs: 60 * 1000,
        });
        if (data.deploy && data.deploy.dispatched) {
          Mojo.toast("Đã gửi lệnh triển khai model lên GitHub Actions.", "ok", 4000);
        } else {
          Mojo.toast("Đã áp dụng cấu hình dịch vụ.", "ok", 2600);
        }
        await loadRuntimeConfig();
        loadSystem();
      } catch (err) {
        if (isAuthError(err)) return;
        els.rcError.textContent = Mojo.readError(err);
        els.rcError.hidden = false;
      } finally {
        buttons.forEach(function (b) {
          if (b) b.disabled = false;
        });
        updateRuntimeConfigMode();
      }
    });
  }

  async function reloadEngine() {
    const ok = await Mojo.confirmDialog({
      title: "Tải lại engine",
      message:
        "Chỉ nên tải lại khi engine đang dừng hoặc gặp lỗi. Thao tác này sẽ khởi tạo lại model và có thể mất vài phút. Tiếp tục?",
      confirmText: "Tải lại engine",
      danger: true,
    });
    if (ok === null) return;
    els.engineReloadBtn.disabled = true;
    els.engineReloadBtn.textContent = "Đang tải lại…";
    try {
      const data = await Mojo.api("/api/admin/engine/reload", {
        method: "POST",
        csrf: state.csrf,
        timeoutMs: 15 * 60 * 1000,
      });
      Mojo.toast("Engine đã tải lại: " + String((data.engine || {}).status || "ok") + ".", "ok", 3000);
      if (state.me) {
        state.me.server = Object.assign({}, state.me.server || {}, {
          engine_status: (data.engine || {}).status || "ready",
          engine_ready: !!(data.engine || {}).ready,
        });
        updateHeader();
      }
      loadSystem();
    } catch (err) {
      errorToast(err, "Không tải lại được engine");
      loadSystem();
    } finally {
      els.engineReloadBtn.disabled = false;
      els.engineReloadBtn.textContent = "⟳ Tải lại engine";
    }
  }

  // --------------------------------------------------------- event bindings

  function bindEvents() {
    els.loginForm.addEventListener("submit", handleLogin);
    els.logoutBtn.addEventListener("click", handleLogout);

    els.navBtns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const tab = btn.dataset.tab;
        if (state.tab === tab) loadTab(tab, true);
        else switchTab(tab);
      });
    });

    // Any "[data-goto-tab]" shortcuts inside the app.
    document.addEventListener("click", function (event) {
      const gotoBtn = event.target.closest("[data-goto-tab]");
      if (gotoBtn) {
        event.preventDefault();
        switchTab(gotoBtn.dataset.gotoTab);
        return;
      }
      const reqBtn = event.target.closest("[data-open-request]");
      if (reqBtn) {
        event.preventDefault();
        openRequestDetail(reqBtn.dataset.openRequest);
      }
    });

    // Overview
    els.overviewDays.addEventListener("change", function () {
      state.overviewDays = Number(els.overviewDays.value || 14);
      loadOverview();
    });
    els.overviewRefresh.addEventListener("click", loadOverview);
    els.overviewChart.addEventListener("mousemove", onOverviewChartMove);
    els.overviewChart.addEventListener("mouseleave", function () {
      els.overviewChartHint.textContent = "Di chuột lên biểu đồ để xem chi tiết từng ngày.";
    });
    window.addEventListener(
      "resize",
      Mojo.debounce(function () {
        if (state.tab === "overview" && state.overview) drawOverviewChart();
      }, 180)
    );

    // Keys
    els.keysRefresh.addEventListener("click", function () {
      loadKeys(state.keys.offset);
    });
    els.keysCreateBtn.addEventListener("click", openCreateKeyModal);
    els.keysFilterBtn.addEventListener("click", function () {
      state.keys.q = els.keysQ.value.trim();
      state.keys.status = els.keysStatus.value;
      loadKeys(0);
    });
    els.keysQ.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        els.keysFilterBtn.click();
      }
    });
    els.keysStatus.addEventListener("change", function () {
      els.keysFilterBtn.click();
    });
    els.keysBody.addEventListener("click", function (event) {
      const btn = event.target.closest("[data-key-action]");
      if (!btn) return;
      const key = findCachedKey(btn.dataset.id);
      if (!key) return;
      const action = btn.dataset.keyAction;
      if (action === "detail") openKeyDetail(key.id);
      else if (action === "edit") openEditKeyModal(key);
      else if (action === "rotate") rotateKey(key);
      else if (action === "revoke") revokeKey(key);
    });

    // Requests
    els.reqRefresh.addEventListener("click", function () {
      loadRequests(state.requests.offset);
    });
    els.reqFilterBtn.addEventListener("click", function () {
      loadRequests(0);
    });
    els.reqResetBtn.addEventListener("click", function () {
      els.reqStatus.value = "";
      els.reqMode.value = "";
      els.reqFormat.value = "";
      els.reqKey.value = "";
      els.reqQ.value = "";
      els.reqFrom.value = "";
      els.reqTo.value = "";
      loadRequests(0);
    });
    [els.reqStatus, els.reqMode, els.reqFormat, els.reqKey, els.reqFrom, els.reqTo].forEach(function (el) {
      if (!el) return;
      el.addEventListener("change", function () {
        loadRequests(0);
      });
    });
    els.reqQ.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        loadRequests(0);
      }
    });

    // Voices
    els.voicesRefresh.addEventListener("click", loadVoicesStatus);
    els.voicesSyncBtn.addEventListener("click", function () {
      triggerVoiceSync(false);
    });
    els.voicesForceBtn.addEventListener("click", function () {
      triggerVoiceSync(true);
    });

    // Audit
    els.auditRefresh.addEventListener("click", function () {
      loadAudit(state.audit.offset);
    });
    els.auditFilterBtn.addEventListener("click", function () {
      loadAudit(0);
    });
    els.auditResetBtn.addEventListener("click", function () {
      els.auditAction.value = "";
      els.auditActor.value = "";
      els.auditDays.value = "30";
      loadAudit(0);
    });
    [els.auditAction, els.auditActor].forEach(function (el) {
      el.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          loadAudit(0);
        }
      });
    });
    els.auditDays.addEventListener("change", function () {
      loadAudit(0);
    });
    els.auditBody.addEventListener("click", function (event) {
      const btn = event.target.closest("[data-audit-detail]");
      if (!btn) return;
      openAuditDetail(Number(btn.dataset.auditDetail));
    });

    // System
    els.systemRefresh.addEventListener("click", loadSystem);
    els.engineReloadBtn.addEventListener("click", reloadEngine);
    bindRuntimeConfig();

    // Browser hash navigation.
    window.addEventListener("hashchange", function () {
      if (!state.me) return;
      const tab = tabFromHash();
      if (tab !== state.tab) switchTab(tab);
    });
  }

  // ------------------------------------------------------------------ boot --

  async function boot() {
    bindEvents();
    try {
      const me = await Mojo.api("/api/admin/me");
      enterApp(me);
    } catch (err) {
      if (isAuthError(err)) {
        showAuth();
      } else {
        showAuth("Không kiểm tra được phiên đăng nhập: " + Mojo.readError(err));
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
