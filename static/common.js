/* Mojo TTS — shared browser helpers (no dependencies, no build step). */
(function () {
  "use strict";

  const Mojo = {};

  // ---------------------------------------------------------------- DOM ----

  Mojo.$ = function (selector, root) {
    return (root || document).querySelector(selector);
  };

  Mojo.$$ = function (selector, root) {
    return Array.from((root || document).querySelectorAll(selector));
  };

  Mojo.esc = function (value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  };

  Mojo.attr = function (value) {
    return Mojo.esc(value).replace(/\n/g, "&#10;");
  };

  Mojo.debounce = function (fn, wait) {
    let timer = null;
    return function () {
      const args = arguments;
      const ctx = this;
      clearTimeout(timer);
      timer = setTimeout(function () {
        fn.apply(ctx, args);
      }, wait || 250);
    };
  };

  Mojo.on = function (root, eventName, selector, handler) {
    root.addEventListener(eventName, function (event) {
      const target = event.target.closest(selector);
      if (target && root.contains(target)) handler(event, target);
    });
  };

  // ------------------------------------------------------------ formats ----

  const nf = new Intl.NumberFormat("vi-VN");

  Mojo.fmt = {
    num: function (value) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      return nf.format(Math.round(Number(value)));
    },
    num1: function (value) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      return new Intl.NumberFormat("vi-VN", { maximumFractionDigits: 1 }).format(Number(value));
    },
    pct: function (value, digits) {
      if (value === null || value === undefined) return "—";
      const n = Number(value) * 100;
      return n.toFixed(digits === undefined ? 1 : digits) + "%";
    },
    bytes: function (value) {
      const n = Number(value || 0);
      if (n < 1024) return n + " B";
      const units = ["KB", "MB", "GB", "TB"];
      let v = n / 1024;
      let i = 0;
      while (v >= 1024 && i < units.length - 1) {
        v /= 1024;
        i += 1;
      }
      return v.toFixed(v >= 100 ? 0 : 1) + " " + units[i];
    },
    secs: function (value, digits) {
      if (value === null || value === undefined) return "—";
      const n = Number(value);
      if (!isFinite(n)) return "—";
      if (n < 60) return n.toFixed(digits === undefined ? 1 : digits) + "s";
      const m = Math.floor(n / 60);
      const s = Math.round(n - m * 60);
      if (m < 60) return m + "m " + String(s).padStart(2, "0") + "s";
      const h = Math.floor(m / 60);
      return h + "h " + String(m - h * 60).padStart(2, "0") + "m";
    },
    ms: function (value) {
      if (value === null || value === undefined) return "—";
      const n = Number(value);
      if (n >= 1000) return (n / 1000).toFixed(2) + "s";
      return Math.round(n) + "ms";
    },
    date: function (iso) {
      if (!iso) return "—";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return String(iso);
      return d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric" });
    },
    datetime: function (iso) {
      if (!iso) return "—";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return String(iso);
      return d.toLocaleString("vi-VN", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    },
    timeAgo: function (iso) {
      if (!iso) return "—";
      const d = new Date(iso);
      if (isNaN(d.getTime())) return String(iso);
      const diff = (Date.now() - d.getTime()) / 1000;
      if (diff < 60) return "vừa xong";
      if (diff < 3600) return Math.floor(diff / 60) + " phút trước";
      if (diff < 86400) return Math.floor(diff / 3600) + " giờ trước";
      if (diff < 86400 * 30) return Math.floor(diff / 86400) + " ngày trước";
      return Mojo.fmt.date(iso);
    },
    last4: function (value) {
      const text = String(value || "");
      if (text.length <= 10) return text;
      return text.slice(0, 6) + "…" + text.slice(-4);
    },
  };

  Mojo.statusBadge = function (status) {
    const map = {
      succeeded: ["ok", "thành công"],
      failed: ["danger", "lỗi"],
      processing: ["warn", "đang xử lý"],
      queued: ["accent", "đang chờ"],
      active: ["ok", "hoạt động"],
      revoked: ["danger", "đã thu hồi"],
      expired: ["warn", "hết hạn"],
    };
    const entry = map[status] || ["", status || "—"];
    return '<span class="badge ' + entry[0] + '">' + Mojo.esc(entry[1]) + "</span>";
  };

  // -------------------------------------------------------------- toasts ---

  function toastStack() {
    let stack = Mojo.$("#toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "toast-stack";
      stack.className = "toast-stack";
      document.body.appendChild(stack);
    }
    return stack;
  }

  Mojo.toast = function (message, type, timeout) {
    const stack = toastStack();
    const node = document.createElement("div");
    node.className = "toast " + (type || "");
    node.textContent = String(message);
    stack.appendChild(node);
    setTimeout(function () {
      node.style.transition = "opacity .25s";
      node.style.opacity = "0";
      setTimeout(function () {
        node.remove();
      }, 280);
    }, timeout || (type === "error" ? 6500 : 3800));
  };

  // ----------------------------------------------------------- API client --

  function parseError(status, payload, fallback) {
    let message = fallback || "Yêu cầu thất bại (HTTP " + status + ")";
    let code = "http_error";
    let param = null;
    let requestId = null;
    if (payload && payload.error) {
      message = payload.error.message || message;
      code = payload.error.code || code;
      param = payload.error.param || null;
      requestId = payload.error.request_id || null;
    } else if (payload && typeof payload.detail === "string") {
      message = payload.detail;
    }
    const err = new Error(message);
    err.status = status;
    err.code = code;
    err.param = param;
    err.requestId = requestId;
    err.payload = payload;
    return err;
  }

  /**
   * Perform an API call.
   * options: { method, body (object|FormData), csrf, headers, responseType ('json'|'text'|'blob'), timeoutMs }
   * Returns parsed body for json/text, or { blob, response } for blob? — instead
   * for responseType 'blob' resolves to { blob, response }.
   */
  Mojo.api = async function (path, options) {
    options = options || {};
    const headers = new Headers(options.headers || {});
    let body = options.body;
    if (body !== undefined && body !== null && !(body instanceof FormData) && !(body instanceof Blob)) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(body);
    }
    if (options.csrf) headers.set("X-CSRF-Token", options.csrf);
    const controller = new AbortController();
    let timer = null;
    if (options.timeoutMs) {
      timer = setTimeout(function () {
        controller.abort();
      }, options.timeoutMs);
    }
    let response;
    try {
      response = await fetch(path, {
        method: options.method || "GET",
        headers: headers,
        body: body === null ? undefined : body,
        credentials: "same-origin",
        signal: controller.signal,
      });
    } catch (networkError) {
      if (networkError && networkError.name === "AbortError") {
        const err = new Error("Yêu cầu quá thời gian chờ.");
        err.status = 0;
        err.code = "timeout";
        throw err;
      }
      const err = new Error("Không kết nối được máy chủ. Kiểm tra mạng hoặc thử lại.");
      err.status = 0;
      err.code = "network_error";
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
    }

    const kind = options.responseType || "json";
    if (!response.ok) {
      let payload = null;
      try {
        const text = await response.text();
        payload = text ? JSON.parse(text) : null;
      } catch (_) {
        payload = null;
      }
      throw parseError(response.status, payload);
    }
    if (kind === "blob") {
      const blob = await response.blob();
      return { blob: blob, response: response };
    }
    if (kind === "text") return await response.text();
    if (response.status === 204) return null;
    const contentType = response.headers.get("content-type") || "";
    if (contentType.indexOf("application/json") === -1) {
      return await response.text();
    }
    return await response.json();
  };

  // ------------------------------------------------------------- copying ---

  Mojo.copy = async function (text, button) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        document.execCommand("copy");
        area.remove();
      }
      Mojo.toast("Đã sao chép vào bộ nhớ tạm.", "ok", 1800);
      if (button) {
        const old = button.textContent;
        button.textContent = "Đã chép ✓";
        setTimeout(function () {
          button.textContent = old;
        }, 1200);
      }
    } catch (_) {
      Mojo.toast("Không thể sao chép tự động. Hãy chọn và sao chép thủ công.", "warn");
    }
  };

  // -------------------------------------------------------------- modals ---

  Mojo.openModal = function (html, options) {
    options = options || {};
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = '<div class="modal ' + (options.wide ? "wide" : "") + '">' + html + "</div>";
    const close = function () {
      document.removeEventListener("keydown", onKey);
      backdrop.remove();
      if (options.onClose) options.onClose();
    };
    const onKey = function (event) {
      if (event.key === "Escape") close();
    };
    backdrop.addEventListener("mousedown", function (event) {
      if (event.target === backdrop) close();
    });
    document.addEventListener("keydown", onKey);
    Mojo.on(backdrop, "click", "[data-modal-close]", function (event) {
      event.preventDefault();
      close();
    });
    document.body.appendChild(backdrop);
    backdrop.closeModal = close;
    return backdrop;
  };

  Mojo.confirmDialog = function (opts) {
    return new Promise(function (resolve) {
      let settled = false;
      const finish = function (value) {
        if (settled) return;
        settled = true;
        resolve(value);
      };
      const modal = Mojo.openModal(
        '<div class="modal-head"><h3>' +
          Mojo.esc(opts.title || "Xác nhận") +
          '</h3><button class="btn btn-sm btn-ghost" data-modal-close>✕</button></div>' +
          '<p class="muted">' +
          Mojo.esc(opts.message || "") +
          "</p>" +
          (opts.input
            ? '<div style="margin-top:12px"><label class="field">' +
              Mojo.esc(opts.input.label || "") +
              '<input type="text" id="confirm-input" placeholder="' +
              Mojo.attr(opts.input.placeholder || "") +
              '" value="' + Mojo.attr(opts.input.value || "") + '" /></label></div>'
            : "") +
          '<div class="modal-actions"><button class="btn" data-modal-close>Hủy</button>' +
          '<button class="btn ' +
          (opts.danger ? "btn-danger" : "btn-primary") +
          '" id="confirm-ok">' +
          Mojo.esc(opts.confirmText || "Xác nhận") +
          "</button></div>",
        {
          onClose: function () {
            finish(null);
          },
        }
      );
      const input = Mojo.$("#confirm-input", modal);
      if (input) input.focus();
      Mojo.$("#confirm-ok", modal).addEventListener("click", function () {
        finish(input ? input.value : true);
        modal.closeModal();
      });
    });
  };

  // ------------------------------------------------------------- download --

  Mojo.extFor = function (format) {
    if (format === "pcm") return "pcm";
    return format || "mp3";
  };

  Mojo.mimeFor = function (format) {
    const map = {
      mp3: "audio/mpeg",
      wav: "audio/wav",
      flac: "audio/flac",
      opus: "audio/ogg",
      aac: "audio/aac",
      pcm: "application/octet-stream",
    };
    return map[format] || "application/octet-stream";
  };

  Mojo.downloadBlob = function (blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 4000);
  };

  Mojo.readError = function (error) {
    if (!error) return "Đã có lỗi xảy ra.";
    let msg = error.message || String(error);
    if (error.param) msg += " (trường: " + error.param + ")";
    if (error.requestId) msg += " · request " + error.requestId;
    return msg;
  };

  window.Mojo = Mojo;
})();
