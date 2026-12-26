/* =============================================================
   book_form.js  —  Dooars Granthika  |  Add / Edit Book form
   Place at:  static/js/books/book_form.js

   Depends on:  books.js  (loaded before this file)
   Django context values are injected via data-* attributes on
   <div id="bookFormMeta"> in the template.
   ============================================================= */

"use strict";

(function () {

  /* ── Read Django-rendered context from the DOM ── */
  const meta       = document.getElementById("bookFormMeta");
  const importStep = meta ? meta.dataset.importStep : "";   // "preview" | ""


  /* ─────────────────────────────────────────────────────────
     1.  TAB SWITCHING  (Manual Entry  /  Import from Excel)
  ───────────────────────────────────────────────────────── */

  const tabBtns   = document.querySelectorAll(".form-tab-btn");
  const tabPanels = document.querySelectorAll(".tab-panel");

  function activateTab(name) {
    tabBtns.forEach(function (b) {
      b.classList.toggle("active", b.dataset.tab === name);
    });
    tabPanels.forEach(function (p) {
      p.classList.toggle("active", p.id === "tab-" + name);
    });
  }

  tabBtns.forEach(function (btn) {
    btn.addEventListener("click", function () {
      activateTab(btn.dataset.tab);
    });
  });

  /* Auto-open the import tab when the server returned a preview */
  if (importStep === "preview") {
    activateTab("import");
  }


  /* ─────────────────────────────────────────────────────────
     2.  MANUAL TAB — inline new-category option inside Category
  ───────────────────────────────────────────────────────── */

  var catDrop    = document.getElementById("id_category");
  var newCatWrap = document.getElementById("newCategoryFieldWrap");
  var newCat     = document.getElementById("id_new_category");
  var hint       = document.getElementById("newCatHint");

  if (catDrop && newCat) {
    function existingCatNames() {
      return Array.from(catDrop.options)
        .filter(function (o) { return o.value && o.value !== "__new__"; })
        .map(function (o) { return o.text.trim().toLowerCase(); });
    }

    function showHint(text, color, bg) {
      if (!hint) return;
      hint.textContent      = text;
      hint.style.color      = color;
      hint.style.background = bg;
      hint.style.display    = "inline-block";
    }

    function hideHint() {
      if (hint) hint.style.display = "none";
    }

    function checkDuplicate(v) {
      if (!v) { hideHint(); return; }
      if (existingCatNames().includes(v.toLowerCase())) {
        showHint("↩ Reuses existing", "#009EAE", "#E4F4FC");
      } else {
        showHint("✦ New category", "#16A34A", "#DCFCE7");
      }
    }

    function syncNewCategoryField(shouldFocus) {
      var creating = catDrop.value === "__new__";
      if (newCatWrap) newCatWrap.hidden = !creating;
      newCat.required = creating;
      if (creating) {
        checkDuplicate(newCat.value.trim());
        if (shouldFocus) newCat.focus();
      } else {
        newCat.value = "";
        newCat.classList.remove("is-invalid");
        hideHint();
      }
    }

    syncNewCategoryField(false);

    catDrop.addEventListener("change", function () {
      syncNewCategoryField(catDrop.value === "__new__");
    });

    newCat.addEventListener("input", function () {
      var v = this.value.trim();
      if (v) {
        this.classList.remove("is-invalid");
      }
      checkDuplicate(v);
    });
  }


  /* ─────────────────────────────────────────────────────────
     3.  COVER IMAGE — live preview, drag-drop & validation
  ───────────────────────────────────────────────────────── */

  var coverDropzone     = document.getElementById("coverDropzone");
  var coverPane         = document.getElementById("coverPreviewPane");
  var coverInput        = document.getElementById("id_cover_image");
  var coverPreviewImg   = document.getElementById("coverPreviewImg");
  var coverPlaceholder  = document.getElementById("coverPlaceholder");
  var coverFilenameWrap = document.getElementById("coverFilenameWrap");
  var coverFilenameTxt  = document.getElementById("coverFilenameTxt");
  var coverClearBtn     = document.getElementById("coverClearBtn");
  var coverErrorBox     = document.getElementById("coverErrorBox");
  var coverErrorTxt     = document.getElementById("coverErrorTxt");
  var coverOverlay      = coverPane ? coverPane.querySelector(".cover-preview-overlay") : null;

  var MAX_COVER_BYTES = 5 * 1024 * 1024;
  var ALLOWED_COVER_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
  var ALLOWED_COVER_EXTS = new Set(["jpg", "jpeg", "png", "webp"]);
  var activeCoverUrl = "";

  if (coverPreviewImg && coverPreviewImg.getAttribute("src")) {
    coverPreviewImg.dataset.origSrc = coverPreviewImg.getAttribute("src");
  }

  function showCoverError(msg) {
    if (coverErrorTxt) coverErrorTxt.textContent = msg;
    if (coverErrorBox) coverErrorBox.hidden = false;
  }

  function clearCoverError() {
    if (coverErrorTxt) coverErrorTxt.textContent = "";
    if (coverErrorBox) coverErrorBox.hidden = true;
  }

  function formatFileSize(bytes) {
    if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(2) + " MB";
    return Math.max(1, Math.round(bytes / 1024)) + " KB";
  }

  function validateCoverFile(file) {
    if (!file) return false;
    var ext = (file.name.split(".").pop() || "").toLowerCase();
    var mimeOk = file.type ? ALLOWED_COVER_TYPES.has(file.type.toLowerCase()) : false;
    if (!mimeOk && !ALLOWED_COVER_EXTS.has(ext)) {
      showCoverError("Unsupported format. Please select a JPEG, PNG, or WEBP image.");
      return false;
    }
    if (file.size > MAX_COVER_BYTES) {
      showCoverError("Image is larger than 5 MB. Please choose a smaller file.");
      return false;
    }
    return true;
  }

  function resetCoverPreview() {
    if (activeCoverUrl) {
      URL.revokeObjectURL(activeCoverUrl);
      activeCoverUrl = "";
    }
    if (!coverPreviewImg) return;
    var origSrc = coverPreviewImg.dataset.origSrc || "";
    if (origSrc) {
      coverPreviewImg.src = origSrc;
      coverPreviewImg.style.display = "block";
      if (coverPlaceholder) coverPlaceholder.style.display = "none";
      if (coverOverlay) coverOverlay.style.display = "";
    } else {
      coverPreviewImg.removeAttribute("src");
      coverPreviewImg.style.display = "none";
      if (coverPlaceholder) coverPlaceholder.style.display = "";
      if (coverOverlay) coverOverlay.style.display = "none";
    }
    if (coverFilenameWrap) coverFilenameWrap.style.display = "none";
    if (coverFilenameTxt) coverFilenameTxt.textContent = "";
  }

  function applyCoverFile(file) {
    clearCoverError();
    if (!file) {
      resetCoverPreview();
      return;
    }
    if (!validateCoverFile(file)) {
      if (coverInput) coverInput.value = "";
      resetCoverPreview();
      return;
    }

    if (activeCoverUrl) {
      URL.revokeObjectURL(activeCoverUrl);
      activeCoverUrl = "";
    }

    if (coverFilenameTxt) {
      coverFilenameTxt.textContent = file.name + " (" + formatFileSize(file.size) + ")";
    }
    if (coverFilenameWrap) coverFilenameWrap.style.display = "flex";

    var revealPreview = function (src) {
      if (!coverPreviewImg) return;
      coverPreviewImg.src = src;
      coverPreviewImg.style.display = "block";
      if (coverPlaceholder) coverPlaceholder.style.display = "none";
      if (coverOverlay) coverOverlay.style.display = "";
    };

    if (typeof URL !== "undefined" && typeof URL.createObjectURL === "function") {
      activeCoverUrl = URL.createObjectURL(file);
      revealPreview(activeCoverUrl);
    } else if (typeof FileReader !== "undefined") {
      var reader = new FileReader();
      reader.onload = function (e) {
        revealPreview(e.target.result);
      };
      reader.readAsDataURL(file);
    }
  }

  if (coverInput) {
    coverInput.addEventListener("change", function () {
      var file = this.files && this.files[0] ? this.files[0] : null;
      applyCoverFile(file);
    });
  }

  if (coverClearBtn) {
    coverClearBtn.addEventListener("click", function (e) {
      e.preventDefault();
      e.stopPropagation();
      clearCoverError();
      if (coverInput) coverInput.value = "";
      resetCoverPreview();
    });
  }

  if (coverPane && coverInput) {
    coverPane.addEventListener("click", function (e) {
      if (coverClearBtn && coverClearBtn.contains(e.target)) return;
      coverInput.click();
    });
    coverPane.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        coverInput.click();
      }
    });
  }

  if (coverDropzone && coverInput) {
    coverDropzone.addEventListener("dragover", function (e) {
      e.preventDefault();
      coverDropzone.classList.add("is-dragover");
    });
    coverDropzone.addEventListener("dragleave", function (e) {
      if (!coverDropzone.contains(e.relatedTarget)) {
        coverDropzone.classList.remove("is-dragover");
      }
    });
    coverDropzone.addEventListener("drop", function (e) {
      e.preventDefault();
      coverDropzone.classList.remove("is-dragover");
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
        var droppedFile = e.dataTransfer.files[0];
        if (typeof DataTransfer !== "undefined") {
          var dt = new DataTransfer();
          dt.items.add(droppedFile);
          coverInput.files = dt.files;
        }
        applyCoverFile(droppedFile);
      }
    });
  }


  /* ─────────────────────────────────────────────────────────
     3B. LIVE CATALOG PREVIEW & REQUIRED FIELD VALIDATION
  ───────────────────────────────────────────────────────── */

  var titleInput   = document.getElementById("id_title");
  var authorInput  = document.getElementById("id_author");
  var isbnInput    = document.getElementById("id_isbn");
  var priceInput   = document.getElementById("id_price");
  var copiesInput  = document.getElementById("id_total_copies");
  var previewTitle = document.getElementById("previewBookTitle");
  var previewAuthor = document.getElementById("previewBookAuthor");
  var previewIsbn  = document.getElementById("previewBookIsbn");
  var previewPrice = document.getElementById("previewBookPrice");

  function syncBookSummaryPreview() {
    if (previewTitle && titleInput) {
      previewTitle.textContent = titleInput.value.trim() || "Untitled Book";
    }
    if (previewAuthor && authorInput) {
      previewAuthor.textContent = authorInput.value.trim() || "Author name";
    }
    if (previewIsbn && isbnInput) {
      var isbnVal = isbnInput.value.trim();
      previewIsbn.textContent = isbnVal ? "ISBN: " + isbnVal : "ISBN: —";
    }
    if (previewPrice && priceInput) {
      var rawPrice = parseFloat(priceInput.value);
      previewPrice.textContent = isNaN(rawPrice) ? "₹0.00" : "₹" + rawPrice.toFixed(2);
    }
  }

  [titleInput, authorInput, isbnInput, priceInput].forEach(function (field) {
    if (field) {
      field.addEventListener("input", syncBookSummaryPreview);
    }
  });
  syncBookSummaryPreview();

  var publisherInput     = document.getElementById("id_publisher");
  var pubYearInput       = document.getElementById("id_publication_year");
  var shelfLocationInput = document.getElementById("id_shelf_location");

  var bookForm = document.getElementById("bookForm");
  if (bookForm) {
    var requiredFields = [
      titleInput,
      authorInput,
      isbnInput,
      catDrop && catDrop.hasAttribute("required") ? catDrop : null,
      publisherInput,
      pubYearInput,
      copiesInput,
      shelfLocationInput,
      priceInput
    ].filter(Boolean);
    requiredFields.forEach(function (field) {
      var eventName = field.tagName === "SELECT" ? "change" : "input";
      field.addEventListener(eventName, function () {
        if (field.checkValidity()) {
          field.classList.remove("is-invalid");
        }
      });
    });

    bookForm.addEventListener("submit", function (e) {
      var hasInvalid = false;
      requiredFields.forEach(function (field) {
        if (!field.checkValidity()) {
          field.classList.add("is-invalid");
          hasInvalid = true;
        } else {
          field.classList.remove("is-invalid");
        }
      });
      if (catDrop && catDrop.value === "__new__" && newCat && !newCat.value.trim()) {
        newCat.classList.add("is-invalid");
        hasInvalid = true;
      }
      if (hasInvalid) {
        e.preventDefault();
        var firstInvalid = bookForm.querySelector(".is-invalid");
        if (firstInvalid) firstInvalid.focus();
      }
    });
  }


  /* ─────────────────────────────────────────────────────────
     4.  IMPORT TAB — drag-and-drop + file name display
  ───────────────────────────────────────────────────────── */

  var uploadZone  = document.getElementById("uploadZone");
  var excelInput  = document.getElementById("excelFileInput");
  var filenameWrap = document.getElementById("uploadFilename");
  var filenameTxt  = document.getElementById("uploadFilenameTxt");
  var previewBtn   = document.getElementById("uploadPreviewBtn");

  function setSelectedFile(file) {
    if (filenameTxt)  filenameTxt.textContent    = file.name;
    if (filenameWrap) filenameWrap.style.display = "block";
    if (previewBtn)   previewBtn.disabled        = false;
  }

  if (excelInput) {
    excelInput.addEventListener("change", function () {
      if (this.files.length) setSelectedFile(this.files[0]);
    });
  }

  if (uploadZone) {
    uploadZone.addEventListener("dragover", function (e) {
      e.preventDefault();
      uploadZone.classList.add("drag-over");
    });

    uploadZone.addEventListener("dragleave", function () {
      uploadZone.classList.remove("drag-over");
    });

    uploadZone.addEventListener("drop", function (e) {
      e.preventDefault();
      uploadZone.classList.remove("drag-over");
      if (e.dataTransfer.files.length) {
        excelInput.files = e.dataTransfer.files;
        setSelectedFile(e.dataTransfer.files[0]);
      }
    });
  }


  /* ─────────────────────────────────────────────────────────
     4.  IMPORT PREVIEW — select-all checkbox sync
  ───────────────────────────────────────────────────────── */

  var selectAllChk = document.getElementById("selectAllChk");
  var rowChks      = Array.from(document.querySelectorAll(".row-chk"));

  function syncSelectAll() {
    if (!selectAllChk || !rowChks.length) return;
    var checkedCount = rowChks.filter(function (c) { return c.checked; }).length;
    selectAllChk.checked       = checkedCount === rowChks.length;
    selectAllChk.indeterminate = checkedCount > 0 && checkedCount < rowChks.length;
  }

  if (selectAllChk && rowChks.length) {
    syncSelectAll();

    selectAllChk.addEventListener("change", function () {
      rowChks.forEach(function (c) { c.checked = selectAllChk.checked; });
    });

    rowChks.forEach(function (c) {
      c.addEventListener("change", syncSelectAll);
    });
  }


  /* ─────────────────────────────────────────────────────────
     5.  IMPORT CONFIRM — prevent double-submit
  ───────────────────────────────────────────────────────── */

  var confirmForm = document.getElementById("importConfirmForm");
  var confirmBtn  = document.getElementById("confirmImportBtn");

  if (confirmForm && confirmBtn) {
    confirmForm.addEventListener("submit", function () {
      confirmBtn.disabled   = true;
      confirmBtn.innerHTML  = '<i class="fas fa-spinner fa-spin"></i> Importing…';
    });
  }

})();