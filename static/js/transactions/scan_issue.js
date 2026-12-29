/**
 * scan_issue.js
 * Pure camera-based Two-Step Automatic Scan to Issue controller.
 * Zero manual input fields, zero manual issue buttons.
 */
(function () {
  'use strict';

  var SCAN_COOLDOWN_MS = 1800;
  var HW_INTER_KEY_MS = 25;
  var HW_MIN_LENGTH = 4;
  var STEP1_FORMATS = ['code_128', 'code_39', 'qr_code'];
  var STEP2_FORMATS = ['code_128', 'code_39', 'ean_13', 'ean_8', 'qr_code'];

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function getCsrfToken() {
    if (window.SCAN_ISSUE_CSRF_TOKEN) return window.SCAN_ISSUE_CSRF_TOKEN;
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function loadHtml5QrScript() {
    if (window.Html5Qrcode) return Promise.resolve();
    return new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = 'https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js';
      s.onload = resolve;
      s.onerror = function () {
        reject(new Error('Camera barcode scanner could not be initialized in this browser.'));
      };
      document.head.appendChild(s);
    });
  }

  function initScanIssuePage() {
    var videoEl = document.getElementById('siCameraVideo');
    if (!videoEl) return;

    var html5Host = document.getElementById('siHtml5QrHost');
    var scanGuide = document.getElementById('siScanGuide');
    var scanGuideLabel = document.getElementById('siScanGuideLabel');
    var camHeading = document.getElementById('siCamHeading');
    var camSubheading = document.getElementById('siCamSubheading');
    var camStatePill = document.getElementById('siCamStatePill');
    var camErrorBox = document.getElementById('siCameraErrorBox');
    var camErrorText = document.getElementById('siCameraErrorText');
    var retryCameraBtn = document.getElementById('siRetryCameraBtn');
    var feedbackBar = document.getElementById('siFeedbackBar');
    var switchCameraBtn = document.getElementById('siSwitchCameraBtn');
    var camModeVal = document.getElementById('siCamModeVal');
    var usbScannerVal = document.getElementById('siUsbScannerVal');
    var restartBtn = document.getElementById('siRestartWorkflowBtn');

    var step1Pill = document.getElementById('siStep1Pill');
    var step1StatusText = document.getElementById('siStep1StatusText');
    var step2Pill = document.getElementById('siStep2Pill');
    var step2StatusText = document.getElementById('siStep2StatusText');

    var studentBadge = document.getElementById('siStudentBadge');
    var studentError = document.getElementById('siStudentError');
    var studentEmpty = document.getElementById('siStudentEmpty');
    var studentInfo = document.getElementById('siStudentInfo');
    var studentPhoto = document.getElementById('siStudentPhoto');
    var studentInitial = document.getElementById('siStudentInitial');
    var studentName = document.getElementById('siStudentName');
    var studentMeta = document.getElementById('siStudentMeta');
    var studentId = document.getElementById('siStudentId');
    var studentRoll = document.getElementById('siStudentRoll');
    var studentLoans = document.getElementById('siStudentLoans');
    var studentSlots = document.getElementById('siStudentSlots');

    var bookBadge = document.getElementById('siBookBadge');
    var bookError = document.getElementById('siBookError');
    var bookEmpty = document.getElementById('siBookEmpty');
    var bookInfo = document.getElementById('siBookInfo');
    var bookTitle = document.getElementById('siBookTitle');
    var bookAuthor = document.getElementById('siBookAuthor');
    var bookIdEl = document.getElementById('siBookId');
    var bookAccession = document.getElementById('siBookAccession');
    var bookRetryRow = document.getElementById('siBookRetryRow');
    var retryBookScanBtn = document.getElementById('siRetryBookScanBtn');

    var successCard = document.getElementById('siSuccessCard');
    var workspaceGrid = document.getElementById('siWorkspaceGrid');
    var successTitle = document.getElementById('siSuccessTitle');
    var successMsg = document.getElementById('siSuccessMsg');
    var successStatus = document.getElementById('siSuccessStatus');
    var successGrid = document.getElementById('siSuccessGrid');
    var txnDetailLink = document.getElementById('siTxnDetailLink');
    var nextScanBtn = document.getElementById('siNextScanBtn');

    var sessionCard = document.getElementById('siSessionCard');
    var sessionList = document.getElementById('siSessionList');

    var currentStep = 'student'; // 'student' | 'book' | 'done'
    var verifiedMember = null;
    var isRequestInFlight = false;
    var stream = null;
    var rafId = null;
    var detector = null;
    var html5Qr = null;
    var scannerEngine = null; // 'native' | 'html5'
    var lastDetectedByCode = Object.create(null);
    var ignoreStudentBarcodeUntil = 0;

    function playScanFeedback(kind) {
      if (window.DGScanFeedback && typeof window.DGScanFeedback.play === 'function') {
        window.DGScanFeedback.play(kind);
      }
    }
    if (window.DGScanFeedback && typeof window.DGScanFeedback.bindUnlock === 'function') {
      window.DGScanFeedback.bindUnlock();
    }

    function setFeedback(text, isError) {
      if (!feedbackBar) return;
      feedbackBar.textContent = text;
      feedbackBar.classList.toggle('is-error', !!isError);
    }

    function showCamError(msg) {
      if (camErrorBox && camErrorText) {
        camErrorText.textContent = msg;
        camErrorBox.classList.remove('is-hidden');
      }
      if (camStatePill) {
        camStatePill.textContent = 'Camera Stopped';
        camStatePill.classList.remove('is-live');
      }
      setFeedback(msg, true);
    }

    function hideCamError() {
      if (camErrorBox) camErrorBox.classList.add('is-hidden');
    }

    async function stopCamera() {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      detector = null;
      if (stream) {
        stream.getTracks().forEach(function (track) {
          try { track.stop(); } catch (_e) {}
        });
        stream = null;
      }
      if (videoEl) {
        try { videoEl.pause(); } catch (_e) {}
        videoEl.srcObject = null;
      }
      if (html5Qr) {
        try { await html5Qr.stop(); } catch (_e) {}
        try { html5Qr.clear(); } catch (_e) {}
        html5Qr = null;
      }
      scannerEngine = null;
      if (camStatePill) {
        camStatePill.textContent = usbGate && usbGate.isConnected() ? 'Paused (USB Active)' : 'Camera Off';
        camStatePill.classList.remove('is-live');
      }
    }

    function updateStepperUI() {
      if (currentStep === 'student') {
        step1Pill.className = 'si-step is-active';
        step2Pill.className = 'si-step is-waiting';
        if (step1StatusText) step1StatusText.textContent = 'Scanning automatically...';
        if (step2StatusText) step2StatusText.textContent = 'Starts automatically after Step 1';
        if (camHeading) camHeading.textContent = 'Step 1: Scan Student ID Card Barcode (Camera or Barcode Scanner)';
        if (camSubheading) camSubheading.textContent = 'Hold the Student ID card barcode in front of camera or scan with a hardware barcode scanner.';
        if (scanGuideLabel) scanGuideLabel.textContent = 'Align Student ID Barcode inside frame';
      } else if (currentStep === 'book') {
        step1Pill.className = 'si-step is-complete';
        step2Pill.className = 'si-step is-active';
        if (step1StatusText) step1StatusText.textContent = 'Student verified (Read-Only)';
        if (step2StatusText) step2StatusText.textContent = 'Scanning Book Barcode for auto-issue...';
        if (camHeading) camHeading.textContent = 'Step 2: Scan Book Barcode (Camera or Barcode Scanner — Auto-Issue)';
        if (camSubheading) camSubheading.textContent = 'Scan via camera or hardware barcode scanner — issues automatically after validation.';
        if (scanGuideLabel) scanGuideLabel.textContent = 'Align Book Copy Barcode inside frame';
      } else {
        step1Pill.className = 'si-step is-complete';
        step2Pill.className = 'si-step is-complete';
        if (step2StatusText) step2StatusText.textContent = 'Book issued & camera closed';
      }
    }

    function resetBookUI() {
      if (bookBadge) {
        bookBadge.textContent = verifiedMember ? 'Scanning Book...' : 'Waiting for Step 1';
        bookBadge.className = 'si-badge';
      }
      if (bookError) {
        bookError.textContent = '';
        bookError.classList.add('is-hidden');
      }
      if (bookEmpty) bookEmpty.classList.remove('is-hidden');
      if (bookInfo) bookInfo.classList.add('is-hidden');
      if (bookRetryRow) bookRetryRow.classList.add('is-hidden');
    }

    function renderStudentReadOnly(data) {
      if (studentEmpty) studentEmpty.classList.add('is-hidden');
      if (studentInfo) studentInfo.classList.remove('is-hidden');
      if (studentBadge) {
        studentBadge.textContent = 'Verified';
        studentBadge.className = 'si-badge si-badge--ok';
      }
      if (studentInitial) studentInitial.textContent = (data.name || 'S')[0].toUpperCase();
      if (studentPhoto && studentInitial) {
        if (data.photo_url) {
          studentPhoto.onerror = function () {
            studentPhoto.style.display = 'none';
            studentInitial.style.display = 'flex';
          };
          studentPhoto.src = data.photo_url;
          studentPhoto.style.display = 'block';
          studentInitial.style.display = 'none';
        } else {
          studentPhoto.style.display = 'none';
          studentInitial.style.display = 'flex';
        }
      }
      if (studentName) studentName.textContent = data.name || '—';
      if (studentMeta) studentMeta.textContent = [data.role, data.department, data.course, data.status_display].filter(Boolean).join(' · ');
      if (studentId) studentId.textContent = data.member_id || '—';
      if (studentRoll) studentRoll.textContent = data.roll_number || '—';
      if (studentLoans) studentLoans.textContent = String(data.active_loans != null ? data.active_loans : 0);
      if (studentSlots) studentSlots.textContent = data.slots === -1 ? 'Unlimited' : String(data.slots != null ? data.slots : '—');
    }

    function renderBookReadOnly(info) {
      if (bookEmpty) bookEmpty.classList.add('is-hidden');
      if (bookInfo) bookInfo.classList.remove('is-hidden');
      if (bookTitle) bookTitle.textContent = info.book_title || '—';
      if (bookAuthor) bookAuthor.textContent = info.book_author || '—';
      if (bookIdEl) bookIdEl.textContent = info.book_id != null ? String(info.book_id) : '—';
      if (bookAccession) bookAccession.textContent = info.accession_number || info.copy_id || '—';
    }

    function isDuplicateDetection(normCode) {
      var now = Date.now();
      var last = lastDetectedByCode[normCode] || 0;
      if (now - last < SCAN_COOLDOWN_MS) return true;
      lastDetectedByCode[normCode] = now;
      return false;
    }

    async function handleStudentBarcode(code) {
      if (currentStep !== 'student' || isRequestInFlight) return;
      isRequestInFlight = true;
      if (studentError) studentError.classList.add('is-hidden');
      setFeedback('Validating Student ID barcode: ' + code + '...', false);

      try {
        var resp = await fetch(
          window.SCAN_ISSUE_MEMBER_URL + '?barcode=' + encodeURIComponent(code),
          { credentials: 'same-origin' }
        );
        var data = await resp.json();
        if (!resp.ok || !data.found || !data.eligible) {
          verifiedMember = null;
          if (studentBadge) {
            studentBadge.textContent = 'Invalid / Ineligible';
            studentBadge.className = 'si-badge si-badge--err';
          }
          if (studentError) {
            studentError.textContent = data.error || 'Student validation failed.';
            studentError.classList.remove('is-hidden');
          }
          playScanFeedback('error');
          setFeedback(data.error || 'Invalid student barcode — scan a valid Student ID card.', true);
          return;
        }

        verifiedMember = data;
        ignoreStudentBarcodeUntil = Date.now() + 1400;
        renderStudentReadOnly(data);
        currentStep = 'book';
        resetBookUI();
        updateStepperUI();
        playScanFeedback('member-ok');
        setFeedback('Student verified! Scan Book Barcode next.', false);

        // Re-initialize native BarcodeDetector formats for Book Barcodes smoothly
        if (scannerEngine === 'native' && 'BarcodeDetector' in window) {
          await initNativeDetectorForStep(STEP2_FORMATS);
        }
      } catch (_err) {
        setFeedback('Network error validating Student barcode. Hold card steady to retry.', true);
      } finally {
        isRequestInFlight = false;
      }
    }

    async function handleBookBarcode(code) {
      if (currentStep !== 'book' || !verifiedMember || isRequestInFlight) return;
      if (Date.now() < ignoreStudentBarcodeUntil && code === verifiedMember.member_id.toUpperCase()) {
        return;
      }
      isRequestInFlight = true;
      if (bookError) bookError.classList.add('is-hidden');
      if (bookRetryRow) bookRetryRow.classList.add('is-hidden');
      if (bookBadge) {
        bookBadge.textContent = 'Validating & Issuing...';
        bookBadge.className = 'si-badge';
      }
      setFeedback('Validating Book barcode ' + code + ' & issuing automatically...', false);

      try {
        var resp = await fetch(window.SCAN_ISSUE_EXECUTE_URL, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCsrfToken(),
          },
          body: JSON.stringify({
            member_barcode: verifiedMember.member_id,
            book_barcode: code,
          }),
        });
        var data = await resp.json();

        if (!resp.ok || !data.success) {
          if (data.book_title || data.accession_number) {
            renderBookReadOnly(data);
          }
          if (bookBadge) {
            bookBadge.textContent = 'Issue Blocked';
            bookBadge.className = 'si-badge si-badge--err';
          }
          if (bookError) {
            bookError.textContent = data.error || 'Book issue validation failed.';
            bookError.classList.remove('is-hidden');
          }
          if (bookRetryRow) bookRetryRow.classList.remove('is-hidden');
          playScanFeedback('error');
          setFeedback(data.error || 'Validation failed. Scan another Book Barcode or click Retry.', true);
          return;
        }

        currentStep = 'done';
        updateStepperUI();
        renderBookReadOnly(data);
        if (bookBadge) {
          bookBadge.textContent = 'Issued';
          bookBadge.className = 'si-badge si-badge--ok';
        }
        await stopCamera();
        playScanFeedback('book-issued');

        // Hide the scanner & book barcode workspace underneath so only the notification + full details show
        if (workspaceGrid) workspaceGrid.classList.add('is-hidden');

        if (successCard) {
          successCard.classList.remove('is-hidden');
          if (successTitle) {
            successTitle.textContent = 'Book Issued: ' + (data.book_title || 'Book') + ' → ' + (data.member_name || '');
          }
          if (successMsg) {
            successMsg.textContent = data.message || (
              '"' + (data.book_title || 'Book') + '" issued to ' + (data.member_name || 'Member') +
              ' for ' + (data.loan_duration_label || (data.loan_duration_days ? data.loan_duration_days + ' days' : '—')) + '.'
            );
          }
          if (successStatus) successStatus.textContent = data.transaction_status || 'Issued';
          if (txnDetailLink && data.detail_url) txnDetailLink.href = data.detail_url;
          if (successGrid) {
            var durText = data.loan_duration_label || (data.loan_duration_days ? data.loan_duration_days + ' days' : '—');
            successGrid.innerHTML =
              '<div><small>Issued To</small><br><strong>' + escHtml(data.member_name) + '</strong></div>' +
              '<div><small>Member / Student ID</small><br><strong>' + escHtml(data.member_id) + (data.roll_number ? ' (' + escHtml(data.roll_number) + ')' : '') + '</strong></div>' +
              '<div><small>Book Issued</small><br><strong>' + escHtml(data.book_title) + '</strong></div>' +
              '<div><small>Copy / Accession ID</small><br><strong>' + escHtml(data.accession_number || data.copy_id) + '</strong></div>' +
              '<div><small>Issued Duration</small><br><strong>' + escHtml(durText) + '</strong></div>' +
              '<div><small>Issue Date</small><br><strong>' + escHtml(data.issue_date) + '</strong></div>' +
              '<div><small>Due Date</small><br><strong>' + escHtml(data.due_display) + '</strong></div>' +
              '<div><small>Transaction ID &amp; Status</small><br><strong>' + escHtml(data.transaction_id) + ' (' + escHtml(data.transaction_status || 'Issued') + ')</strong></div>';
          }
        }
        if (sessionCard && sessionList) {
          sessionCard.classList.remove('is-hidden');
          var row = document.createElement('div');
          row.className = 'si-session-item';
          row.innerHTML =
            '<span><strong>' + escHtml(data.book_title) + '</strong> (' + escHtml(data.accession_number) + ') &rarr; ' + escHtml(data.member_name) + ' (' + escHtml(data.member_id) + ')</span>' +
            '<a href="' + escHtml(data.detail_url) + '">' + escHtml(data.transaction_id) + '</a>';
          sessionList.prepend(row);
        }
        setFeedback('Book issued automatically! Camera released cleanly.', false);
      } catch (_err) {
        setFeedback('Network error during automatic book issue. Scan again or retry.', true);
      } finally {
        isRequestInFlight = false;
      }
    }

    function onRawBarcodeDetected(rawValue) {
      var code = String(rawValue || '').replace(/\s+/g, '').toUpperCase();
      if (!code || currentStep === 'done' || isRequestInFlight) return;
      if (isDuplicateDetection(code)) return;

      if (currentStep === 'student') {
        handleStudentBarcode(code);
      } else if (currentStep === 'book') {
        handleBookBarcode(code);
      }
    }

    async function initNativeDetectorForStep(formats) {
      if (!('BarcodeDetector' in window)) return false;
      var activeFormats = formats.slice();
      if (typeof window.BarcodeDetector.getSupportedFormats === 'function') {
        var supported = await window.BarcodeDetector.getSupportedFormats();
        activeFormats = formats.filter(function (f) { return supported.indexOf(f) !== -1; });
        if (!activeFormats.length) return false;
      }
      detector = new window.BarcodeDetector({ formats: activeFormats });
      return true;
    }

    async function startCamera() {
      await stopCamera();
      hideCamError();
      if (usbGate && usbGate.isConnected()) {
        if (camModeVal) camModeVal.textContent = 'Paused (USB Scanner Active)';
        if (camStatePill) {
          camStatePill.textContent = 'Paused (USB Active)';
          camStatePill.classList.remove('is-live');
        }
        return;
      }

      if (!window.isSecureContext && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
        showCamError('Camera access requires HTTPS. Use HTTPS for camera or scan directly with a USB hardware barcode scanner.');
        return;
      }
      if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
        showCamError('Camera API is unavailable here — USB / wireless hardware barcode scanner remains active & ready.');
        return;
      }

      setFeedback('Requesting camera permission...', false);

      try {
        if ('BarcodeDetector' in window) {
          var formats = currentStep === 'book' ? STEP2_FORMATS : STEP1_FORMATS;
          var nativeOk = await initNativeDetectorForStep(formats);
          if (nativeOk) {
            stream = await navigator.mediaDevices.getUserMedia({
              video: { facingMode: { ideal: 'environment' } },
              audio: false,
            });
            videoEl.classList.remove('is-hidden');
            if (html5Host) html5Host.classList.add('is-hidden');
            if (scanGuide) scanGuide.classList.remove('is-hidden');
            videoEl.srcObject = stream;
            await videoEl.play();
            scannerEngine = 'native';

            if (camStatePill) {
              camStatePill.textContent = 'Camera Active';
              camStatePill.classList.add('is-live');
            }
            setFeedback(
              currentStep === 'book'
                ? 'Camera active — scan Book Barcode.'
                : 'Camera active — scan Student ID Card Barcode.',
              false
            );

            var tick = async function () {
              if (!stream || currentStep === 'done') return;
              try {
                if (detector && videoEl.readyState >= 2) {
                  var hits = await detector.detect(videoEl);
                  if (hits && hits.length > 0 && hits[0].rawValue) {
                    onRawBarcodeDetected(hits[0].rawValue);
                  }
                }
              } catch (_e) {}
              if (stream && currentStep !== 'done') {
                rafId = requestAnimationFrame(tick);
              }
            };
            rafId = requestAnimationFrame(tick);
            return;
          }
        }

        // Camera-only fallback via Html5Qrcode if native BarcodeDetector is absent
        await loadHtml5QrScript();
        if (!window.Html5Qrcode) {
          throw new Error('Barcode detection is not supported in this browser.');
        }
        videoEl.classList.add('is-hidden');
        if (scanGuide) scanGuide.classList.add('is-hidden');
        if (html5Host) {
          html5Host.classList.remove('is-hidden');
          html5Host.innerHTML = '';
        }
        html5Qr = new window.Html5Qrcode(html5Host.id);
        await html5Qr.start(
          { facingMode: 'environment' },
          { fps: 10 },
          function (decodedText) {
            onRawBarcodeDetected(decodedText);
          },
          function () {}
        );
        scannerEngine = 'html5';
        if (camStatePill) {
          camStatePill.textContent = 'Camera Active';
          camStatePill.classList.add('is-live');
        }
        setFeedback('Camera active — scan Student ID Card Barcode.', false);
      } catch (err) {
        var msg = 'Unable to open device camera. Hardware barcode scanner remains active & ready.';
        if (err && (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError')) {
          msg = 'Camera permission denied. Allow browser camera access (click Retry Camera) or use your hardware barcode scanner directly.';
        } else if (err && (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError')) {
          msg = 'No camera device detected — USB / Wireless hardware barcode scanner is active & ready.';
        } else if (err && err.message) {
          msg = err.message + ' Hardware barcode scanner remains active.';
        }
        showCamError(msg);
      }
    }

    async function resetWorkflowAndRestartCamera() {
      currentStep = 'student';
      verifiedMember = null;
      isRequestInFlight = false;
      lastDetectedByCode = Object.create(null);
      if (successCard) successCard.classList.add('is-hidden');
      if (workspaceGrid) workspaceGrid.classList.remove('is-hidden');
      if (studentBadge) {
        studentBadge.textContent = 'Pending Scan';
        studentBadge.className = 'si-badge';
      }
      if (studentError) {
        studentError.textContent = '';
        studentError.classList.add('is-hidden');
      }
      if (studentEmpty) studentEmpty.classList.remove('is-hidden');
      if (studentInfo) studentInfo.classList.add('is-hidden');
      resetBookUI();
      updateStepperUI();
      if (usbGate && usbGate.isConnected()) {
        await stopCamera();
        setFeedback('USB Barcode Scanner connected — scan Student ID Card barcode.', false);
      } else {
        await startCamera();
      }
    }

    var usbGate = window.DGUsbScannerGate
      ? window.DGUsbScannerGate.create({
          interKeyMs: HW_INTER_KEY_MS,
          minLength: HW_MIN_LENGTH,
          onUsbStateChange: function (connected, reason) {
            if (connected) {
              if (usbScannerVal) {
                usbScannerVal.textContent = 'Connected (USB)';
                usbScannerVal.className = 'si-device-chip__val si-device-chip__val--ok';
              }
              if (camModeVal) camModeVal.textContent = 'Paused (USB Scanner Active)';
              if (switchCameraBtn) switchCameraBtn.classList.remove('is-hidden');
              if (scanGuideLabel) scanGuideLabel.textContent = 'USB Barcode Scanner Active (Camera Paused)';
              stopCamera();
              if (reason !== 'usb-burst') {
                setFeedback('USB Barcode Scanner connected — Camera paused. Scan directly via USB scanner.', false);
              }
            } else {
              if (usbScannerVal) {
                usbScannerVal.textContent = 'Not Connected';
                usbScannerVal.className = 'si-device-chip__val si-device-chip__val--muted';
              }
              if (camModeVal) camModeVal.textContent = 'Active (Phone / Device Camera)';
              if (switchCameraBtn) switchCameraBtn.classList.add('is-hidden');
              updateStepperUI();
              if (reason !== 'init' && currentStep !== 'done') {
                startCamera();
              }
            }
          },
        })
      : null;

    retryCameraBtn?.addEventListener('click', function () {
      if (usbGate) usbGate.setConnected(false, 'manual-camera');
      else startCamera();
    });
    switchCameraBtn?.addEventListener('click', function () {
      if (usbGate) usbGate.setConnected(false, 'manual-camera');
      else startCamera();
    });
    retryBookScanBtn?.addEventListener('click', function () {
      if (currentStep !== 'book') return;
      lastDetectedByCode = Object.create(null);
      if (bookError) bookError.classList.add('is-hidden');
      if (bookRetryRow) bookRetryRow.classList.add('is-hidden');
      if (bookBadge) {
        bookBadge.textContent = 'Scanning Book...';
        bookBadge.className = 'si-badge';
      }
      setFeedback(
        usbGate && usbGate.isConnected()
          ? 'Scan Book Barcode via USB Barcode Scanner...'
          : 'Hold Book Barcode inside camera frame...',
        false
      );
    });
    restartBtn?.addEventListener('click', resetWorkflowAndRestartCamera);
    nextScanBtn?.addEventListener('click', resetWorkflowAndRestartCamera);

    // Zero-click Plug-and-Play USB Barcode Scanner listener (<= 25ms hardware burst only; blocks normal typing)
    document.addEventListener('keydown', function (e) {
      if (currentStep === 'done') return;
      if (!usbGate) return;
      var result = usbGate.feedKeydown(e);
      if (result && result.matched && result.code) {
        onRawBarcodeDetected(result.code);
      }
    });

    if (usbGate) {
      usbGate.bindHardwareListeners();
    }

    window.addEventListener('pagehide', function () { stopCamera(); });
    window.addEventListener('beforeunload', function () { stopCamera(); });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) stopCamera();
    });

    updateStepperUI();
    startCamera();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initScanIssuePage);
  } else {
    initScanIssuePage();
  }
})();
