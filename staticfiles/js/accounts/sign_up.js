/**
 * Sign Up / Multi-Step Library Registration
 * Preserves Django POST fields, location_cascade.js dropdowns, conditional
 * academic Institution Name handling, logo validation, and Email OTP submit.
 */
(function () {
  "use strict";

  var emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  var phoneRegex = /^[+\d][\d\s\-().]{6,19}$/;

  var STEP1_FIELDS = ["libraryName", "instituteType"];
  var STEP2_FIELDS = ["instituteEmail", "phoneNumber", "address", "country", "state", "district"];
  var OPTIONAL_FIELDS = [];
  var REQUIRED_DECLARATION_IDS = ["declaration_terms", "declaration_privacy", "declaration_authority"];

  var ACADEMIC_TYPES = new Set([
    "Institution", "academic_library", "school_library", "college_library",
    "university_library", "professional_technical_library",
    "research_institution_library", "open_distance_learning_library",
    "institution_managed"
  ]);

  var FIELD_LABELS = {
    libraryLogo: "Library Logo",
    libraryName: "Library Name",
    instituteType: "Library Type",
    instituteName: "Institution Name",
    instituteEmail: "Official Email",
    phoneNumber: "Phone Number",
    address: "Address",
    country: "Country",
    state: "State",
    district: "District",
    adminFullName: "Administrator Full Name",
    declaration: "Required Declarations"
  };

  function showMessage(message, type) {
    var msgBox = document.getElementById("status-msg");
    if (!msgBox) return;
    msgBox.textContent = message;
    msgBox.className = "auth-alert " + (type || "error");
    msgBox.classList.remove("is-hidden");
  }

  function clearMessage() {
    var msgBox = document.getElementById("status-msg");
    if (!msgBox) return;
    msgBox.textContent = "";
    msgBox.className = "auth-alert error is-hidden";
  }

  function setSubmitErrorHint(message) {
    var hint = document.getElementById("submit-error-hint");
    if (!hint) return;
    if (!message) {
      hint.textContent = "";
      hint.classList.add("is-hidden");
    } else {
      hint.textContent = message;
      hint.classList.remove("is-hidden");
    }
  }

  function validateField(fieldId) {
    var field = document.getElementById(fieldId);
    var group = document.getElementById(fieldId + "-group");
    if (!field || !group) return true;

    var value = (field.value || "").trim();
    var isOptional = OPTIONAL_FIELDS.indexOf(fieldId) !== -1;
    var isValid = true;

    if (!value) {
      if (isOptional) {
        group.classList.remove("error", "success");
        return true;
      }
      isValid = false;
    } else if (fieldId === "instituteEmail") {
      isValid = emailRegex.test(value);
    } else if (fieldId === "phoneNumber") {
      isValid = phoneRegex.test(value);
    }

    group.classList.toggle("error", !isValid);
    group.classList.toggle("success", isValid);
    return isValid;
  }

  function validateInstituteName() {
    var group = document.getElementById("instituteName-group");
    if (!group || group.style.display === "none" || group.classList.contains("is-hidden")) return true;
    var field = document.getElementById("instituteName");
    var isValid = (field && field.value ? field.value.trim().length > 0 : false);
    group.classList.toggle("error", !isValid);
    group.classList.toggle("success", isValid);
    return isValid;
  }

  function validateAdminFullName() {
    var field = document.getElementById("adminFullName");
    var group = document.getElementById("adminFullName-group");
    if (!field || !group) return true;
    var isValid = field.value.trim().length > 0;
    group.classList.toggle("error", !isValid);
    group.classList.toggle("success", isValid);
    return isValid;
  }

  function validateDeclaration() {
    var box = document.getElementById("declaration-group");
    if (!box) return true;
    var boxes = REQUIRED_DECLARATION_IDS
      .map(function (id) { return document.getElementById(id); })
      .filter(Boolean);
    if (!boxes.length) return true;
    var isChecked = boxes.every(function (cb) { return cb.checked; });
    box.classList.toggle("error", !isChecked);
    return isChecked;
  }

  function validateLibraryLogo() {
    var input = document.getElementById("libraryLogo");
    var group = document.getElementById("libraryLogo-group");
    var logoError = document.getElementById("logoError");
    if (!input) return true;
    var file = input.files && input.files[0];
    var ok = Boolean(file && ["image/jpeg", "image/png"].indexOf(file.type) !== -1 && file.size <= 2 * 1024 * 1024);
    if (group) {
      group.classList.toggle("error", !ok);
      group.classList.toggle("is-invalid", !ok);
    }
    if (logoError) {
      logoError.textContent = "Library logo is required (JPG or PNG under 2 MB).";
      logoError.classList.toggle("is-visible", !ok);
    }
    return ok;
  }

  function validateStep(stepNum) {
    var invalid = [];
    if (stepNum === 1) {
      if (!validateLibraryLogo()) invalid.push(FIELD_LABELS.libraryLogo);
      STEP1_FIELDS.forEach(function (id) {
        if (!validateField(id)) invalid.push(FIELD_LABELS[id] || id);
      });
      if (!validateInstituteName()) invalid.push(FIELD_LABELS.instituteName);
    } else if (stepNum === 2) {
      STEP2_FIELDS.forEach(function (id) {
        if (!validateField(id)) invalid.push(FIELD_LABELS[id] || id);
      });
    } else if (stepNum === 3) {
      if (!validateAdminFullName()) invalid.push(FIELD_LABELS.adminFullName);
      if (!validateDeclaration()) invalid.push(FIELD_LABELS.declaration);
    }
    return invalid;
  }

  function resetButton() {
    var btn = document.getElementById("registerBtn");
    var btnText = btn ? btn.querySelector(".btn-text") : null;
    if (!btn) return;
    btn.disabled = false;
    btn.classList.remove("is-loading");
    if (btnText) btnText.textContent = "Send Verification OTP";
  }

  document.addEventListener("DOMContentLoaded", function () {
    resetButton();

    var wizard = document.getElementById("signupWizard");
    var form = document.getElementById("registrationForm");
    if (!wizard || !form) return;

    var panes = Array.from(wizard.querySelectorAll("[data-signup-pane]"));
    var stepItems = Array.from(wizard.querySelectorAll("[data-step-indicator]"));
    var currentStep = 1;

    function toggleInstituteNameGroup() {
      var instituteType = document.getElementById("instituteType");
      var instituteNameGroup = document.getElementById("instituteName-group");
      var instituteNameInput = document.getElementById("instituteName");
      var reviewInstRow = document.getElementById("review-inst-row");
      if (!instituteType || !instituteNameGroup || !instituteNameInput) return;

      if (ACADEMIC_TYPES.has(instituteType.value)) {
        instituteNameGroup.style.display = "";
        if (reviewInstRow) reviewInstRow.style.display = "";
      } else {
        instituteNameGroup.style.display = "none";
        instituteNameInput.value = "";
        instituteNameGroup.classList.remove("error", "success");
        if (reviewInstRow) reviewInstRow.style.display = "none";
      }
    }

    function populateReview() {
      function valOf(id) {
        var el = document.getElementById(id);
        if (!el) return "—";
        if (el.tagName === "SELECT") {
          var opt = el.options[el.selectedIndex];
          return (opt && opt.value) ? opt.text : "—";
        }
        return (el.value || "").trim() || "—";
      }

      var map = {
        libraryName: valOf("libraryName"),
        instituteType: valOf("instituteType"),
        instituteName: valOf("instituteName"),
        instituteEmail: valOf("instituteEmail"),
        phoneNumber: valOf("phoneNumber"),
        address: valOf("address"),
        districtState: (valOf("district") !== "—" ? valOf("district") + ", " : "") + valOf("state"),
        country: valOf("country"),
        adminFullName: valOf("adminFullName")
      };

      var logoInput = document.getElementById("libraryLogo");
      var logoFile = logoInput && logoInput.files && logoInput.files[0];
      map.libraryLogo = logoFile ? logoFile.name : "—";

      wizard.querySelectorAll("[data-signup-review]").forEach(function (el) {
        var key = el.dataset.signupReview;
        if (key in map) el.textContent = map[key];
      });
    }

    function goToStep(target) {
      currentStep = Math.max(1, Math.min(4, target));
      clearMessage();
      setSubmitErrorHint("");

      panes.forEach(function (pane) {
        var num = parseInt(pane.dataset.signupPane, 10);
        pane.classList.toggle("is-hidden", num !== currentStep);
      });
      stepItems.forEach(function (item) {
        var num = parseInt(item.dataset.stepIndicator, 10);
        item.classList.toggle("is-active", num === currentStep);
        item.classList.toggle("is-done", num < currentStep);
        item.classList.toggle("is-clickable", num <= currentStep);
        if (num === currentStep) item.setAttribute("aria-current", "step");
        else item.removeAttribute("aria-current");
      });

      if (currentStep === 4) {
        toggleInstituteNameGroup();
        populateReview();
      }
      window.scrollTo({ top: 0, behavior: "smooth" });
    }

    // Logo upload preview & validation
    var logoInput = document.getElementById("libraryLogo");
    var logoPreview = document.getElementById("logoPreview");
    var logoPlaceholderBadge = document.getElementById("logoPlaceholderBadge");
    var logoFileName = document.getElementById("logoFileName");
    var logoError = document.getElementById("logoError");

    if (logoInput) {
      logoInput.addEventListener("change", function () {
        var file = this.files && this.files[0];
        if (logoError) logoError.classList.remove("is-visible");

        if (!file) {
          if (logoFileName) logoFileName.textContent = "No file chosen";
          if (logoPreview) logoPreview.classList.add("is-hidden");
          if (logoPlaceholderBadge) logoPlaceholderBadge.hidden = false;
          validateLibraryLogo();
          return;
        }

        if (["image/jpeg", "image/png"].indexOf(file.type) === -1 || file.size > 2 * 1024 * 1024) {
          this.value = "";
          if (logoFileName) logoFileName.textContent = "No file chosen";
          if (logoPreview) logoPreview.classList.add("is-hidden");
          if (logoPlaceholderBadge) logoPlaceholderBadge.hidden = false;
          validateLibraryLogo();
          return;
        }

        var logoGroup = document.getElementById("libraryLogo-group");
        if (logoGroup) logoGroup.classList.remove("error", "is-invalid");
        if (logoError) logoError.classList.remove("is-visible");
        if (logoFileName) logoFileName.textContent = file.name;
        var reader = new FileReader();
        reader.onload = function (ev) {
          if (logoPreview) {
            logoPreview.src = ev.target.result;
            logoPreview.classList.remove("is-hidden");
          }
          if (logoPlaceholderBadge) logoPlaceholderBadge.hidden = true;
        };
        reader.readAsDataURL(file);
      });
    }

    // Live field validation listeners
    STEP1_FIELDS.concat(STEP2_FIELDS).forEach(function (fieldId) {
      var field = document.getElementById(fieldId);
      if (!field) return;
      field.addEventListener("blur", function () { validateField(fieldId); });
      field.addEventListener("change", function () { validateField(fieldId); });
      field.addEventListener("input", function () {
        var group = document.getElementById(fieldId + "-group");
        if (group && group.classList.contains("error")) validateField(fieldId);
      });
    });

    var instNameInput = document.getElementById("instituteName");
    if (instNameInput) {
      instNameInput.addEventListener("blur", validateInstituteName);
      instNameInput.addEventListener("input", function () {
        var grp = document.getElementById("instituteName-group");
        if (grp && grp.classList.contains("error")) validateInstituteName();
      });
    }

    var adminNameInput = document.getElementById("adminFullName");
    if (adminNameInput) {
      adminNameInput.addEventListener("blur", validateAdminFullName);
      adminNameInput.addEventListener("input", function () {
        var grp = document.getElementById("adminFullName-group");
        if (grp && grp.classList.contains("error")) validateAdminFullName();
      });
    }

    REQUIRED_DECLARATION_IDS.forEach(function (id) {
      var cb = document.getElementById(id);
      if (cb) {
        cb.addEventListener("change", function () {
          var grp = document.getElementById("declaration-group");
          if (grp && grp.classList.contains("error")) validateDeclaration();
        });
      }
    });

    var instituteTypeSelect = document.getElementById("instituteType");
    if (instituteTypeSelect) {
      toggleInstituteNameGroup();
      instituteTypeSelect.addEventListener("change", toggleInstituteNameGroup);
    }

    wizard.querySelectorAll("[data-signup-next]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var nextStep = parseInt(btn.dataset.signupNext, 10);
        var invalid = validateStep(currentStep);
        if (invalid.length > 0) {
          showMessage("Please complete or fix: " + invalid.join(", "), "error");
          var firstErr = wizard.querySelector("[data-signup-pane='" + currentStep + "'] .error input, [data-signup-pane='" + currentStep + "'] .error select");
          if (firstErr) firstErr.focus();
          return;
        }
        goToStep(nextStep);
      });
    });

    wizard.querySelectorAll("[data-signup-prev], [data-signup-jump]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = parseInt(btn.dataset.signupPrev || btn.dataset.signupJump, 10);
        goToStep(target);
      });
    });

    stepItems.forEach(function (item) {
      item.addEventListener("click", function () {
        var target = parseInt(item.dataset.stepIndicator, 10);
        if (target < currentStep) goToStep(target);
      });
    });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      for (var s = 1; s <= 3; s++) {
        var invalid = validateStep(s);
        if (invalid.length > 0) {
          goToStep(s);
          var msg = "Please complete or fix: " + invalid.join(", ");
          showMessage(msg, "error");
          setSubmitErrorHint(msg);
          return;
        }
      }

      setSubmitErrorHint("");
      var btn = document.getElementById("registerBtn");
      var btnText = btn ? btn.querySelector(".btn-text") : null;
      if (btn) {
        btn.disabled = true;
        btn.classList.add("is-loading");
      }
      if (btnText) btnText.textContent = "Sending OTP...";

      HTMLFormElement.prototype.submit.call(this);
    });

    goToStep(1);
  });

  window.addEventListener("pageshow", resetButton);
})();
