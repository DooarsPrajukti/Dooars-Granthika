/**
 * Sign Up / Registration Authentication
 * Django POST only — no pywebview dependency.
 */

const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const phoneRegex = /^[+\d][\d\s\-().]{6,19}$/;

const FIELD_IDS = [
  "libraryName", "instituteType", "instituteEmail",
  "phoneNumber", "address", "country", "state", "district"
];

const FIELD_LABELS = {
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
  declaration: "Required Declarations (Terms, Privacy Policy, Institutional Authority)"
};

// instituteName validated separately (conditional on instituteType)
const OPTIONAL_FIELDS = ["phoneNumber"];

// ===========================
// Message Display
// ===========================
function showMessage(message, type = "success", autoHide = true) {
  const msgBox = document.getElementById("status-msg");
  if (!msgBox) return;
  msgBox.textContent = message;
  msgBox.className = `status ${type}`;
  if (autoHide) {
    setTimeout(() => {
      if (msgBox.textContent === message) {
        msgBox.textContent = "";
        msgBox.className = "status";
      }
    }, type === "success" ? 8000 : 6000);
  }
}

function setSubmitErrorHint(message) {
  const hint = document.getElementById("submit-error-hint");
  if (!hint) return;
  if (!message) {
    hint.textContent = "";
    hint.style.display = "none";
  } else {
    hint.textContent = message;
    hint.style.display = "block";
  }
}

// ===========================
// Field Validation
// ===========================
function validateField(fieldId) {
  const field = document.getElementById(fieldId);
  const group = document.getElementById(fieldId + "-group");
  if (!field || !group) return true;

  const value      = (field.value || "").trim();
  const isOptional = OPTIONAL_FIELDS.includes(fieldId);
  let   isValid    = true;

  if (!value) {
    if (isOptional) {
      group.classList.remove("error", "success");
      return true;
    }
    isValid = false;
  } else if (fieldId === "instituteType") {
    isValid = value !== "";
  } else if (fieldId === "instituteEmail") {
    isValid = emailRegex.test(value);
  } else if (fieldId === "phoneNumber") {
    isValid = phoneRegex.test(value);
  }

  group.classList.toggle("error",   !isValid);
  group.classList.toggle("success",  isValid);
  return isValid;
}

// ===========================
// Admin Name Validation
// ===========================
function validateAdminFullName() {
  const field = document.getElementById("adminFullName");
  const group = document.getElementById("adminFullName-group");
  if (!field || !group) return true;
  const isValid = field.value.trim().length > 0;
  group.classList.toggle("error",   !isValid);
  group.classList.toggle("success",  isValid);
  return isValid;
}

// ===========================
// Institution Name Validation
// (required for academic / institutional types)
// ===========================
function validateInstituteName() {
  const group = document.getElementById("instituteName-group");
  if (!group || group.style.display === "none") return true;
  const field   = document.getElementById("instituteName");
  const isValid = (field?.value || "").trim().length > 0;
  group.classList.toggle("error",   !isValid);
  group.classList.toggle("success",  isValid);
  return isValid;
}

// ===========================
// Declaration Validation (3 separate required acknowledgements)
// ===========================
const REQUIRED_DECLARATION_IDS = [
  "declaration_terms",
  "declaration_privacy",
  "declaration_authority"
];

function validateDeclaration() {
  const box = document.getElementById("declaration-group");
  if (!box) return true;
  const boxes = REQUIRED_DECLARATION_IDS
    .map(id => document.getElementById(id))
    .filter(Boolean);
  if (!boxes.length) return true;
  const isChecked = boxes.every(cb => cb.checked);
  box.classList.toggle("error", !isChecked);
  return isChecked;
}

// ===========================
// Full Form Validation (evaluates every field without short-circuiting)
// ===========================
function validateForm() {
  const invalidLabels = [];

  FIELD_IDS.forEach(id => {
    if (!validateField(id)) {
      invalidLabels.push(FIELD_LABELS[id] || id);
    }
  });
  if (!validateInstituteName()) {
    invalidLabels.push(FIELD_LABELS.instituteName);
  }
  if (!validateAdminFullName()) {
    invalidLabels.push(FIELD_LABELS.adminFullName);
  }
  if (!validateDeclaration()) {
    invalidLabels.push(FIELD_LABELS.declaration);
  }

  return invalidLabels;
}

// ===========================
// Reset Button State
// ===========================
function resetButton() {
  const btn     = document.getElementById("registerBtn");
  const btnText = btn?.querySelector(".btn-text");
  if (!btn) return;
  btn.disabled = false;
  btn.classList.remove("loading");
  if (btnText) btnText.textContent = "Send Verification OTP";
}

// ===========================
// Init
// ===========================
document.addEventListener("DOMContentLoaded", function () {
  resetButton();

  // ── Logo upload: live preview + validation ────────────────────
  const logoInput    = document.getElementById("libraryLogo");
  const logoPreview  = document.getElementById("logoPreview");
  const logoWrap     = document.getElementById("logoPreviewWrap");
  const logoFileName = document.getElementById("logoFileName");
  const logoError    = document.getElementById("logoError");

  logoInput?.addEventListener("change", function () {
    const file = this.files[0];
    logoError.classList.remove("visible");

    if (!file) {
      logoFileName.textContent = "No file chosen";
      logoWrap.classList.remove("has-upload");
      return;
    }

    if (!["image/jpeg", "image/png"].includes(file.type)) {
      logoError.classList.add("visible");
      this.value = "";
      logoFileName.textContent = "No file chosen";
      logoWrap.classList.remove("has-upload");
      return;
    }

    if (file.size > 2 * 1024 * 1024) {
      logoError.classList.add("visible");
      this.value = "";
      logoFileName.textContent = "No file chosen";
      logoWrap.classList.remove("has-upload");
      return;
    }

    logoFileName.textContent = file.name;
    logoWrap.classList.add("has-upload");
    const reader = new FileReader();
    reader.onload = e => { logoPreview.src = e.target.result; };
    reader.readAsDataURL(file);
  });

  // ── Main fields: blur + live re-validation ────────────────────
  FIELD_IDS.forEach(fieldId => {
    const field = document.getElementById(fieldId);
    if (!field) return;
    field.addEventListener("blur", () => validateField(fieldId));
    field.addEventListener("change", () => {
      const group = document.getElementById(fieldId + "-group");
      if (field.value.trim()) {
        validateField(fieldId);
      } else if (group) {
        group.classList.remove("success");
      }
      setSubmitErrorHint("");
    });
    field.addEventListener("input", () => {
      if (document.getElementById(fieldId + "-group")?.classList.contains("error")) {
        validateField(fieldId);
      }
      setSubmitErrorHint("");
    });
  });

  // ── Admin full name ───────────────────────────────────────────
  const nameField = document.getElementById("adminFullName");
  nameField?.addEventListener("blur", validateAdminFullName);
  nameField?.addEventListener("input", () => {
    if (document.getElementById("adminFullName-group")?.classList.contains("error")) {
      validateAdminFullName();
    }
    setSubmitErrorHint("");
  });

  // ── Institution name ──────────────────────────────────────────
  const instField = document.getElementById("instituteName");
  instField?.addEventListener("blur", validateInstituteName);
  instField?.addEventListener("input", () => {
    if (document.getElementById("instituteName-group")?.classList.contains("error")) {
      validateInstituteName();
    }
    setSubmitErrorHint("");
  });

  // ── Declaration checkboxes ────────────────────────────────────
  REQUIRED_DECLARATION_IDS.forEach(id => {
    document.getElementById(id)
      ?.addEventListener("change", () => {
        if (document.getElementById("declaration-group")?.classList.contains("error")) {
          validateDeclaration();
        }
        setSubmitErrorHint("");
      });
  });

  // ── Institute type → show / hide institution name ─────────────
  const instituteType      = document.getElementById("instituteType");
  const instituteNameGroup = document.getElementById("instituteName-group");
  const instituteNameInput = document.getElementById("instituteName");
  const ACADEMIC_TYPES     = new Set([
    "Institution", "academic_library", "school_library", "college_library",
    "university_library", "professional_technical_library",
    "research_institution_library", "open_distance_learning_library",
    "institution_managed"
  ]);

  function toggleInstituteNameGroup() {
    if (!instituteType || !instituteNameGroup || !instituteNameInput) return;
    if (ACADEMIC_TYPES.has(instituteType.value)) {
      instituteNameGroup.style.display = "block";
    } else {
      instituteNameGroup.style.display = "none";
      instituteNameInput.value = "";
      instituteNameGroup.classList.remove("error", "success");
    }
  }

  if (instituteType && instituteNameGroup && instituteNameInput) {
    toggleInstituteNameGroup();
    instituteType.addEventListener("change", toggleInstituteNameGroup);
  }

  // ── Form submit ───────────────────────────────────────────────
  document.getElementById("registrationForm")
    ?.addEventListener("submit", function (e) {
      e.preventDefault();

      const invalidLabels = validateForm();
      if (invalidLabels.length > 0) {
        const msg = "⚠️ Please complete or fix: " + invalidLabels.join(", ");
        showMessage(msg, "error", false);
        setSubmitErrorHint(msg);
        document.querySelector(".form-group.error")
          ?.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }

      setSubmitErrorHint("");
      const btn     = document.getElementById("registerBtn");
      const btnText = btn?.querySelector(".btn-text");
      if (btn)     btn.disabled = true;
      if (btn)     btn.classList.add("loading");
      if (btnText) btnText.textContent = "Sending OTP...";

      HTMLFormElement.prototype.submit.call(this);
    });
});

window.addEventListener("pageshow", resetButton);
