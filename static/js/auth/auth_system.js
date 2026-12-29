/**
 * Dooars Granthika — Shared Auth & Multi-Step Onboarding Interactions
 * Handles:
 *   - Loading submit button guard (prevents double submission, preserves formnovalidate actions)
 *   - Numeric 6-digit OTP cleanup & paste convenience
 *   - Reusable Dropzone + Live Image / PDF File Validation & Previews
 *   - Generic Multi-Step Wizard navigation, per-step validation, & Step 4 Review rendering
 */
(function () {
  "use strict";

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(2) + " MB";
  }

  // ── Auto-dismiss transient auth alerts ───────────────────────────────────
  document.querySelectorAll(".auth-alert[data-auto-dismiss]").forEach(function (alertEl) {
    var ms = parseInt(alertEl.dataset.autoDismiss || "4000", 10);
    var closeBtn = alertEl.querySelector(".auth-alert__close");
    var dismissed = false;

    function dismissAlert() {
      if (dismissed) return;
      dismissed = true;
      alertEl.classList.add("is-dismissing");
      setTimeout(function () {
        if (alertEl.parentNode) alertEl.parentNode.removeChild(alertEl);
      }, 260);
    }

    if (closeBtn) {
      closeBtn.addEventListener("click", dismissAlert);
    }
    if (ms > 0) {
      setTimeout(dismissAlert, ms);
    }
  });

  // ── OTP input numeric filter ─────────────────────────────────────────────
  document.querySelectorAll('input[name="otp_code"]').forEach(function (input) {
    input.addEventListener("input", function () {
      var cleaned = (this.value || "").replace(/\D/g, "").slice(0, 6);
      if (this.value !== cleaned) this.value = cleaned;
    });
  });

  // ── Loading state for non-wizard auth forms ──────────────────────────────
  document.querySelectorAll("form[data-auth-form]").forEach(function (form) {
    var lastClickedSubmitter = null;
    form.querySelectorAll('button[type="submit"]').forEach(function (btn) {
      btn.addEventListener("click", function () {
        lastClickedSubmitter = btn;
      });
    });

    form.addEventListener("submit", function (e) {
      var submitter = e.submitter || lastClickedSubmitter;
      if (submitter && submitter.hasAttribute("formnovalidate")) {
        return;
      }
      if (!form.checkValidity()) {
        form.querySelectorAll("[required]").forEach(function (el) {
          var field = el.closest(".auth-field");
          if (field) {
            field.classList.toggle("is-invalid", !el.checkValidity());
          }
        });
        e.preventDefault();
        return;
      }
      var btn = submitter || form.querySelector(".auth-btn-primary");
      if (btn) {
        // Preserve the submitter's name/value before disabling it. Browsers
        // omit disabled controls from the submitted form data, and OTP flows
        // use this value to distinguish verify/reset/resend actions.
        var actionSource = submitter || btn;
        if (actionSource && actionSource.name && actionSource.value) {
          var preservedAction = document.createElement("input");
          preservedAction.type = "hidden";
          preservedAction.name = actionSource.name;
          preservedAction.value = actionSource.value;
          form.appendChild(preservedAction);
        }
        btn.disabled = true;
        btn.classList.add("is-loading");
        var textSpan = btn.querySelector("[data-btn-label]");
        if (textSpan && btn.dataset.loadingText) {
          textSpan.textContent = btn.dataset.loadingText;
        }
      }
    });
  });

  // ── Reusable FileUpload dropzones ────────────────────────────────────────
  document.querySelectorAll("[data-dropzone]").forEach(function (zone) {
    var input = zone.querySelector('input[type="file"]');
    var previewBox = zone.parentElement.querySelector("[data-file-preview]");
    var previewImg = previewBox ? previewBox.querySelector("[data-file-thumb]") : null;
    var previewName = previewBox ? previewBox.querySelector("[data-file-name]") : null;
    var previewSize = previewBox ? previewBox.querySelector("[data-file-size]") : null;
    var errorEl = zone.parentElement.querySelector("[data-file-error]");
    var maxBytes = parseInt(zone.dataset.maxBytes || "0", 10);
    var allowedTypes = (zone.dataset.allowedMimes || "")
      .split(",")
      .map(function (s) { return s.trim().toLowerCase(); })
      .filter(Boolean);

    if (!input) return;

    function clearError() {
      if (errorEl) {
        errorEl.textContent = "";
        errorEl.classList.remove("is-visible");
      }
      var field = zone.closest(".auth-field");
      if (field) field.classList.remove("is-invalid");
    }

    function showError(msg) {
      if (errorEl) {
        errorEl.textContent = msg;
        errorEl.classList.add("is-visible");
      }
      var field = zone.closest(".auth-field");
      if (field) field.classList.add("is-invalid");
    }

    function handleFiles(file) {
      clearError();
      if (!file) {
        if (previewBox) previewBox.classList.add("is-hidden");
        return;
      }
      if (allowedTypes.length && allowedTypes.indexOf((file.type || "").toLowerCase()) === -1) {
        showError(zone.dataset.typeError || "Unsupported file format selected.");
        input.value = "";
        if (previewBox) previewBox.classList.add("is-hidden");
        return;
      }
      if (maxBytes > 0 && file.size > maxBytes) {
        showError(zone.dataset.sizeError || "File exceeds the maximum allowed size.");
        input.value = "";
        if (previewBox) previewBox.classList.add("is-hidden");
        return;
      }
      if (previewBox) previewBox.classList.remove("is-hidden");
      if (previewName) previewName.textContent = file.name;
      if (previewSize) previewSize.textContent = formatBytes(file.size);
      if (previewImg) {
        if (file.type && file.type.indexOf("image/") === 0) {
          previewImg.src = URL.createObjectURL(file);
          previewImg.classList.remove("is-hidden");
        } else {
          previewImg.removeAttribute("src");
          previewImg.classList.add("is-hidden");
        }
      }
    }

    ["dragenter", "dragover"].forEach(function (evt) {
      zone.addEventListener(evt, function (e) {
        e.preventDefault();
        zone.classList.add("is-dragover");
      });
    });
    ["dragleave", "drop"].forEach(function (evt) {
      zone.addEventListener(evt, function () {
        zone.classList.remove("is-dragover");
      });
    });
    input.addEventListener("change", function () {
      handleFiles(this.files && this.files[0]);
    });
  });

  // ── Generic 4-Step Wizard (used by Apply for Membership) ─────────────────
  document.querySelectorAll("[data-wizard]").forEach(function (wizard) {
    var form = wizard.closest("form") || wizard.querySelector("form");
    var panes = Array.from(wizard.querySelectorAll("[data-step-pane]"));
    var stepItems = Array.from(wizard.querySelectorAll("[data-step-indicator]"));
    var currentStep = parseInt(wizard.dataset.initialStep || "1", 10);
    var totalSteps = panes.length;

    function updateStep(target) {
      currentStep = Math.max(1, Math.min(totalSteps, target));
      panes.forEach(function (pane) {
        var stepNum = parseInt(pane.dataset.stepPane, 10);
        pane.classList.toggle("is-hidden", stepNum !== currentStep);
      });
      stepItems.forEach(function (item) {
        var stepNum = parseInt(item.dataset.stepIndicator, 10);
        item.classList.toggle("is-active", stepNum === currentStep);
        item.classList.toggle("is-done", stepNum < currentStep);
        item.classList.toggle("is-clickable", stepNum <= currentStep);
        if (stepNum === currentStep) {
          item.setAttribute("aria-current", "step");
        } else {
          item.removeAttribute("aria-current");
        }
      });
      if (currentStep === totalSteps) {
        populateReview();
      }
    }

    function validatePane(stepNum) {
      var pane = panes.find(function (p) { return parseInt(p.dataset.stepPane, 10) === stepNum; });
      if (!pane) return true;
      var firstInvalid = null;
      var valid = true;

      pane.querySelectorAll("input, select, textarea").forEach(function (el) {
        if (el.disabled || el.type === "hidden") return;
        var field = el.closest(".auth-field");
        if (el.closest(".is-hidden")) return;

        var ok = true;
        var errMsg = "";
        var val = (el.value || "").trim();

        if (el.hasAttribute("required")) {
          if (el.type === "checkbox") ok = el.checked;
          else if (el.type === "file") ok = el.files && el.files.length > 0;
          else ok = val.length > 0;
          if (!ok) errMsg = el.dataset.requiredMsg || "This field is required.";
        }
        if (ok && val && el.type === "email") {
          ok = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(val);
          if (!ok) errMsg = "Enter a valid email address.";
        }
        if (ok && val && el.dataset.phoneTen !== undefined) {
          var digits = val.replace(/\D/g, "");
          ok = digits.length === 10;
          if (!ok) errMsg = "Enter a valid 10-digit mobile number.";
        }
        if (ok && val && el.type === "date" && el.dataset.pastDate !== undefined) {
          var today = new Date().toISOString().slice(0, 10);
          ok = val < today;
          if (!ok) errMsg = "Date of birth must be in the past.";
        }

        if (field) {
          field.classList.toggle("is-invalid", !ok);
          var errBox = field.querySelector("[data-client-error]") || field.querySelector("[data-file-error]");
          if (errBox) {
            errBox.textContent = ok ? "" : errMsg;
            errBox.classList.toggle("is-visible", !ok);
          }
        }
        if (!ok) {
          valid = false;
          if (!firstInvalid) firstInvalid = el;
        }
      });

      if (firstInvalid) {
        firstInvalid.focus({ preventScroll: false });
      }
      return valid;
    }

    function populateReview() {
      wizard.querySelectorAll("[data-review-for]").forEach(function (target) {
        var name = target.dataset.reviewFor;
        var source = wizard.querySelector('[name="' + name + '"]');
        if (!source) return;
        if (source.tagName === "SELECT") {
          var opt = source.options[source.selectedIndex];
          target.textContent = (opt && opt.value) ? opt.text : "—";
        } else if (source.type === "file") {
          var f = source.files && source.files[0];
          target.textContent = f ? f.name + " (" + formatBytes(f.size) + ")" : "Not uploaded";
        } else {
          target.textContent = (source.value || "").trim() || "—";
        }
      });

      wizard.querySelectorAll("[data-review-img-for]").forEach(function (img) {
        var name = img.dataset.reviewImgFor;
        var source = wizard.querySelector('[name="' + name + '"]');
        var f = source && source.files && source.files[0];
        if (f && f.type && f.type.indexOf("image/") === 0) {
          img.src = URL.createObjectURL(f);
          img.classList.remove("is-hidden");
        } else {
          img.removeAttribute("src");
          img.classList.add("is-hidden");
        }
      });
    }

    wizard.querySelectorAll("[data-next-step]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (validatePane(currentStep)) {
          updateStep(currentStep + 1);
          window.scrollTo({ top: 0, behavior: "smooth" });
        }
      });
    });

    wizard.querySelectorAll("[data-prev-step]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        updateStep(currentStep - 1);
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });

    wizard.querySelectorAll("[data-jump-step]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = parseInt(btn.dataset.jumpStep, 10);
        if (target <= currentStep || validatePane(currentStep)) {
          updateStep(target);
          window.scrollTo({ top: 0, behavior: "smooth" });
        }
      });
    });

    stepItems.forEach(function (item) {
      item.addEventListener("click", function () {
        var target = parseInt(item.dataset.stepIndicator, 10);
        if (target < currentStep) {
          updateStep(target);
        }
      });
    });

    if (form) {
      form.addEventListener("submit", function (e) {
        for (var s = 1; s <= totalSteps; s++) {
          if (!validatePane(s)) {
            e.preventDefault();
            updateStep(s);
            return;
          }
        }
        var progressBox = wizard.querySelector("[data-upload-progress]");
        if (progressBox) progressBox.classList.remove("is-hidden");
        var submitBtn = form.querySelector('[type="submit"]');
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.classList.add("is-loading");
          var label = submitBtn.querySelector("[data-btn-label]");
          if (label) label.textContent = submitBtn.dataset.loadingText || "Submitting...";
        }
      });
    }

    updateStep(currentStep);
  });
})();
