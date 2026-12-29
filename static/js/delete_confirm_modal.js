/**
 * Global Delete / Destructive Action Confirmation Popup Modal
 * --------------------------------------------------------------------------
 * Replaces browser-native confirm() dialogs and protects unguarded delete/remove
 * buttons with a single consistent, accessible in-page modal across all panels.
 *
 * Usage:
 *   - Declarative on <form>, <button>, or <a>:
 *       data-dg-confirm="Delete this item?"
 *       data-dg-confirm-title="Confirm Delete"
 *       data-dg-confirm-subtext="This action cannot be undone."
 *       data-dg-confirm-btn="Yes, Delete"
 *       data-dg-confirm-cancel="Cancel"
 *   - Also honors superuser legacy `data-confirm-msg` attribute.
 *   - Opt out (e.g. dedicated confirmation pages / OTP modals):
 *       data-dg-confirm-skip="1"
 *   - Programmatic API:
 *       window.dgConfirmPopup({ title, message, subtext, confirmText, cancelText })
 *         -> Promise<boolean>
 */
(function () {
  "use strict";

  if (window.__dgConfirmModalInitialized) return;
  window.__dgConfirmModalInitialized = true;

  var MODAL_ID = "dgConfirmPopupModal";
  var STYLE_ID = "dgConfirmPopupStyles";
  var activeResolver = null;
  var lastFocusedEl = null;

  function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    var style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = [
      ".dg-cpop-backdrop{position:fixed;inset:0;z-index:100050;background:rgba(15,23,42,.58);backdrop-filter:blur(3px);display:none;align-items:center;justify-content:center;padding:16px;animation:dgCpopFade .14s ease-out}",
      ".dg-cpop-backdrop.is-open{display:flex}",
      "@keyframes dgCpopFade{from{opacity:0}to{opacity:1}}",
      "@keyframes dgCpopSlide{from{opacity:0;transform:translateY(8px) scale(.98)}to{opacity:1;transform:none}}",
      ".dg-cpop-card{position:relative;width:min(100%,440px);background:var(--card-bg,#fff);color:var(--text-primary,#0f172a);border:1px solid var(--border-color,#e2e8f0);border-radius:16px;box-shadow:0 24px 64px rgba(15,23,42,.32);overflow:hidden;animation:dgCpopSlide .16s ease-out;font-family:inherit}",
      ".dg-cpop-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:16px 18px 12px;border-bottom:1px solid var(--border-color,#f1f5f9)}",
      ".dg-cpop-title-wrap{display:flex;align-items:center;gap:11px;min-width:0}",
      ".dg-cpop-icon{width:38px;height:38px;border-radius:10px;background:#fee2e2;color:#dc2626;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;font-size:16px}",
      ".dg-cpop-title{margin:0;font-size:16px;font-weight:800;line-height:1.3;color:var(--text-primary,#0f172a)}",
      ".dg-cpop-close{width:32px;height:32px;border:0;border-radius:8px;background:transparent;color:var(--text-secondary,#64748b);font-size:21px;line-height:1;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0;transition:background .15s,color .15s}",
      ".dg-cpop-close:hover{background:var(--surface-subtle,#f1f5f9);color:var(--text-primary,#0f172a)}",
      ".dg-cpop-body{padding:16px 18px 18px}",
      ".dg-cpop-msg{margin:0;font-size:14px;line-height:1.55;color:var(--text-primary,#1e293b);white-space:pre-line;overflow-wrap:anywhere}",
      ".dg-cpop-sub{margin:8px 0 0;font-size:12.5px;line-height:1.45;color:var(--text-secondary,#64748b)}",
      ".dg-cpop-actions{display:flex;justify-content:flex-end;gap:10px;flex-wrap:wrap;padding:0 18px 18px}",
      ".dg-cpop-btn{appearance:none;border-radius:10px;padding:9px 16px;font:inherit;font-size:13.5px;font-weight:700;line-height:1.25;cursor:pointer;transition:background .15s,border-color .15s,transform .1s;display:inline-flex;align-items:center;justify-content:center;gap:6px}",
      ".dg-cpop-btn:active{transform:translateY(1px)}",
      ".dg-cpop-btn--cancel{background:var(--surface-subtle,#f8fafc);color:var(--text-primary,#334155);border:1px solid var(--border-color,#cbd5e1)}",
      ".dg-cpop-btn--cancel:hover{background:#e2e8f0}",
      ".dg-cpop-btn--confirm{background:#dc2626;color:#fff;border:1px solid #dc2626}",
      ".dg-cpop-btn--confirm:hover{background:#b91c1c;border-color:#b91c1c}",
      "[data-theme='dark'] .dg-cpop-card{background:#1e293b;color:#f8fafc;border-color:#334155}",
      "[data-theme='dark'] .dg-cpop-head{border-bottom-color:#334155}",
      "[data-theme='dark'] .dg-cpop-title,[data-theme='dark'] .dg-cpop-msg{color:#f1f5f9}",
      "[data-theme='dark'] .dg-cpop-sub,[data-theme='dark'] .dg-cpop-close{color:#94a3b8}",
      "[data-theme='dark'] .dg-cpop-close:hover{background:#334155;color:#f8fafc}",
      "[data-theme='dark'] .dg-cpop-icon{background:rgba(220,38,38,.2);color:#f87171}",
      "[data-theme='dark'] .dg-cpop-btn--cancel{background:#0f172a;color:#e2e8f0;border-color:#475569}",
      "[data-theme='dark'] .dg-cpop-btn--cancel:hover{background:#334155}"
    ].join("");
    document.head.appendChild(style);
  }

  function ensureModal() {
    ensureStyles();
    var existing = document.getElementById(MODAL_ID);
    if (existing) return existing;

    var wrap = document.createElement("div");
    wrap.id = MODAL_ID;
    wrap.className = "dg-cpop-backdrop";
    wrap.setAttribute("role", "dialog");
    wrap.setAttribute("aria-modal", "true");
    wrap.setAttribute("aria-labelledby", "dgCpopTitle");
    wrap.setAttribute("data-dg-confirm-skip", "1");
    wrap.innerHTML = [
      '<div class="dg-cpop-card">',
      '  <div class="dg-cpop-head">',
      '    <div class="dg-cpop-title-wrap">',
      '      <span class="dg-cpop-icon" aria-hidden="true">',
      '        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">',
      '          <polyline points="3 6 5 6 21 6"></polyline>',
      '          <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"></path>',
      '          <line x1="10" y1="11" x2="10" y2="17"></line>',
      '          <line x1="14" y1="11" x2="14" y2="17"></line>',
      "        </svg>",
      "      </span>",
      '      <h3 class="dg-cpop-title" id="dgCpopTitle">Confirm Delete</h3>',
      "    </div>",
      '    <button type="button" class="dg-cpop-close" id="dgCpopCloseBtn" aria-label="Close confirmation popup" title="Close">&times;</button>',
      "  </div>",
      '  <div class="dg-cpop-body">',
      '    <p class="dg-cpop-msg" id="dgCpopMsg">Are you sure you want to delete this item?</p>',
      '    <p class="dg-cpop-sub" id="dgCpopSub">This action cannot be undone.</p>',
      "  </div>",
      '  <div class="dg-cpop-actions">',
      '    <button type="button" class="dg-cpop-btn dg-cpop-btn--cancel" id="dgCpopCancelBtn">Cancel</button>',
      '    <button type="button" class="dg-cpop-btn dg-cpop-btn--confirm" id="dgCpopConfirmBtn">Yes, Delete</button>',
      "  </div>",
      "</div>"
    ].join("");

    document.body.appendChild(wrap);

    function finish(result) {
      wrap.classList.remove("is-open");
      var resolver = activeResolver;
      activeResolver = null;
      if (lastFocusedEl && typeof lastFocusedEl.focus === "function") {
        try { lastFocusedEl.focus(); } catch (_) {}
      }
      lastFocusedEl = null;
      if (resolver) resolver(result);
    }

    wrap.querySelector("#dgCpopCloseBtn").addEventListener("click", function () { finish(false); });
    wrap.querySelector("#dgCpopCancelBtn").addEventListener("click", function () { finish(false); });
    wrap.querySelector("#dgCpopConfirmBtn").addEventListener("click", function () { finish(true); });
    wrap.addEventListener("click", function (ev) {
      if (ev.target === wrap) finish(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && wrap.classList.contains("is-open")) {
        ev.preventDefault();
        finish(false);
      }
    });

    return wrap;
  }

  function showConfirmPopup(opts) {
    opts = opts || {};
    if (!document.body) {
      return Promise.resolve(window.confirm(opts.message || "Are you sure?"));
    }
    var modal = ensureModal();
    if (activeResolver) {
      try { activeResolver(false); } catch (_) {}
      activeResolver = null;
    }
    lastFocusedEl = document.activeElement;

    var titleEl = modal.querySelector("#dgCpopTitle");
    var msgEl = modal.querySelector("#dgCpopMsg");
    var subEl = modal.querySelector("#dgCpopSub");
    var cancelBtn = modal.querySelector("#dgCpopCancelBtn");
    var confirmBtn = modal.querySelector("#dgCpopConfirmBtn");

    titleEl.textContent = opts.title || "Confirm Delete";
    msgEl.textContent = opts.message || "Are you sure you want to proceed?";
    var subtext = opts.subtext !== undefined ? opts.subtext : "This action cannot be undone.";
    if (subtext) {
      subEl.textContent = subtext;
      subEl.style.display = "block";
    } else {
      subEl.style.display = "none";
    }
    cancelBtn.textContent = opts.cancelText || "Cancel";
    confirmBtn.textContent = opts.confirmText || "Yes, Delete";

    modal.classList.add("is-open");
    setTimeout(function () {
      try { confirmBtn.focus(); } catch (_) {}
    }, 30);

    return new Promise(function (resolve) {
      activeResolver = resolve;
    });
  }

  window.dgConfirmPopup = showConfirmPopup;

  function isSkipped(el) {
    if (!el || !el.closest) return false;
    return Boolean(
      el.closest('[data-dg-confirm-skip="1"]') ||
      el.closest("#dcDeleteClassroomModal") ||
      el.closest(".js-open-delete-classroom") ||
      el.closest("#tcdRemoveTeacherModal") ||
      el.closest("#expenseDeleteModal") ||
      el.closest(".delete-member-btn")
    );
  }

  function extractOpts(el, fallbackMsg, fallbackTitle, fallbackBtn) {
    return {
      title: (el && el.getAttribute("data-dg-confirm-title")) || fallbackTitle || "Confirm Delete",
      message: (el && (el.getAttribute("data-dg-confirm") || el.getAttribute("data-confirm-msg"))) || fallbackMsg || "Are you sure you want to delete this item?",
      subtext: el && el.hasAttribute("data-dg-confirm-subtext") ? el.getAttribute("data-dg-confirm-subtext") : "This action cannot be undone.",
      confirmText: (el && el.getAttribute("data-dg-confirm-btn")) || fallbackBtn || "Yes, Delete",
      cancelText: (el && el.getAttribute("data-dg-confirm-cancel")) || "Cancel"
    };
  }

  function autoDetectDeleteFormOpts(form, submitter) {
    if (!form) return null;
    var actionAttr = (form.getAttribute("action") || "").toLowerCase();
    var method = (form.getAttribute("method") || "get").toLowerCase();
    if (method !== "post") return null;
    if (/\/(logout|signout)\/?$/.test(actionAttr)) return null;

    var btnText = submitter ? ((submitter.textContent || "") + " " + (submitter.getAttribute("title") || "") + " " + (submitter.getAttribute("aria-label") || "")).trim() : "";
    var isDeleteUrl = /\/(delete|remove|purge)(\/|\?|$)/.test(actionAttr);
    var isDeleteBtn = submitter && /^(delete|remove|purge)\b/i.test((submitter.textContent || "").trim());
    if (isDeleteUrl || isDeleteBtn) {
      return {
        title: /remove/i.test(btnText || actionAttr) ? "Confirm Removal" : "Confirm Delete",
        message: "Are you sure you want to proceed with this deletion?",
        subtext: "This action cannot be undone.",
        confirmText: /remove/i.test(btnText) ? "Yes, Remove" : "Yes, Delete",
        cancelText: "Cancel"
      };
    }
    return null;
  }

  function submitFormWithButton(form, btn) {
    if (!form) return;
    form.dataset.dgConfirmedOnce = "1";
    if (btn) {
      btn.dataset.dgConfirmedOnce = "1";
      if (btn.name && !form.querySelector('input[type="hidden"][data-dg-submitter="1"][name="' + CSS.escape(btn.name) + '"]')) {
        var hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.name = btn.name;
        hidden.value = btn.value || "";
        hidden.setAttribute("data-dg-submitter", "1");
        form.appendChild(hidden);
      }
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit(btn);
        return;
      }
    }
    form.submit();
  }

  function getCsrfTokenValue() {
    var inp = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (inp && inp.value) return inp.value;
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function submitPostUrl(url) {
    var token = getCsrfTokenValue();
    if (!token) {
      window.location.href = url;
      return;
    }
    var form = document.createElement("form");
    form.method = "POST";
    form.action = url;
    form.style.display = "none";
    form.setAttribute("data-dg-confirm-skip", "1");
    var csrfInput = document.createElement("input");
    csrfInput.type = "hidden";
    csrfInput.name = "csrfmiddlewaretoken";
    csrfInput.value = token;
    form.appendChild(csrfInput);
    document.body.appendChild(form);
    form.submit();
  }

  // Capture clicks on buttons/links explicitly carrying data-dg-confirm
  document.addEventListener("click", function (ev) {
    var target = ev.target && ev.target.closest ? ev.target.closest("[data-dg-confirm]") : null;
    if (!target || target.tagName === "FORM") return;
    if (isSkipped(target) || target.disabled) return;
    if (target.dataset.dgConfirmedOnce === "1") {
      delete target.dataset.dgConfirmedOnce;
      return;
    }

    ev.preventDefault();
    ev.stopImmediatePropagation();

    var opts = extractOpts(target);
    showConfirmPopup(opts).then(function (confirmed) {
      if (!confirmed) return;
      if (target.tagName === "A" && target.href) {
        if (target.getAttribute("data-dg-confirm-post") === "1") {
          submitPostUrl(target.href);
        } else {
          window.location.href = target.href;
        }
        return;
      }
      var targetForm = target.form || target.closest("form");
      if (targetForm) {
        targetForm.dataset.dgConfirmedOnce = "1";
        target.dataset.dgConfirmedOnce = "1";
        // Re-trigger native click so inline onclick tab-saving and settings handlers run cleanly
        target.click();
        setTimeout(function () {
          delete targetForm.dataset.dgConfirmedOnce;
          delete target.dataset.dgConfirmedOnce;
        }, 100);
      }
    });
  }, true);

  // Capture form submissions carrying data-dg-confirm, data-confirm-msg, or delete/remove URLs
  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form || form.tagName !== "FORM") return;
    if (isSkipped(form)) return;
    var submitter = ev.submitter || null;
    if (submitter && isSkipped(submitter)) return;

    if (form.dataset.dgConfirmedOnce === "1" || (submitter && submitter.dataset.dgConfirmedOnce === "1")) {
      delete form.dataset.dgConfirmedOnce;
      if (submitter) delete submitter.dataset.dgConfirmedOnce;
      return;
    }

    var opts = null;
    if (form.hasAttribute("data-dg-confirm") || form.hasAttribute("data-confirm-msg")) {
      opts = extractOpts(form);
    } else {
      opts = autoDetectDeleteFormOpts(form, submitter);
    }
    if (!opts) return;

    ev.preventDefault();
    ev.stopImmediatePropagation();

    showConfirmPopup(opts).then(function (confirmed) {
      if (!confirmed) return;
      submitFormWithButton(form, submitter);
    });
  }, true);
})();
