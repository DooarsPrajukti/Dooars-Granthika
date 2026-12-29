/**
 * scan_return.js
 * Single-Scan Book QR / Barcode Search for Return.
 * - Uses Phone / Device Camera automatically when no USB scanner is inserted.
 * - Switches automatically to USB Barcode Scanner when inserted (<= 25ms burst / WebUSB/HID/Serial).
 * - Immediately redirects to /transactions/<pk>/return/ once an active loan matches.
 * - All Confirm Return / Condition / Payment clicks happen on the Return page.
 */
(function () {
  'use strict';

  var SCAN_COOLDOWN_MS = 1800;
  var HW_INTER_KEY_MS = 25;
  var HW_MIN_LENGTH = 4;
  var BOOK_FORMATS = ['code_128', 'code_39', 'ean_13', 'ean_8', 'qr_code'];

  function loadHtml5QrScript() {
    if (window.Html5Qrcode) return Promise.resolve();
    return new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = 'https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js';
      s.onload = resolve;
      s.onerror = function () {
        reject(new Error('Camera barcode detector unavailable in this browser.'));
      };
      document.head.appendChild(s);
    });
  }

  function initScanReturnPage() {
    var videoEl = document.getElementById('srCameraVideo');
    if (!videoEl) return;

    var html5Host = document.getElementById('srHtml5QrHost');
    var scanGuide = document.getElementById('srScanGuide');
    var scanGuideLabel = document.getElementById('srScanGuideLabel');
    var camStatePill = document.getElementById('srCamStatePill');
    var camErrorBox = document.getElementById('srCameraErrorBox');
    var camErrorText = document.getElementById('srCameraErrorText');
    var retryCameraBtn = document.getElementById('srRetryCameraBtn');
    var feedbackBar = document.getElementById('srFeedbackBar');
    var switchCameraBtn = document.getElementById('srSwitchCameraBtn');
    var resetBtn = document.getElementById('srResetBtn');

    var camAvailVal = document.getElementById('srCamAvailVal');
    var camPermVal = document.getElementById('srCamPermVal');
    var extScannerVal = document.getElementById('srExtScannerVal');
    var currentStepVal = document.getElementById('srCurrentStepVal');

    var lookupBadge = document.getElementById('srLookupBadge');
    var lookupError = document.getElementById('srLookupError');
    var lookupEmpty = document.getElementById('srLookupEmpty');
    var lookupResult = document.getElementById('srLookupResult');
    var lookupTitle = document.getElementById('srLookupTitle');
    var lookupMeta = document.getElementById('srLookupMeta');
    var lookupCopyVal = document.getElementById('srLookupCopyVal');
    var lookupMemberVal = document.getElementById('srLookupMemberVal');
    var lookupTxnVal = document.getElementById('srLookupTxnVal');

    var isRedirecting = false;
    var isRequestInFlight = false;
    var stream = null;
    var rafId = null;
    var detector = null;
    var html5Qr = null;
    var lastDetectedByCode = Object.create(null);

    function playScanFeedback(kind) {
      if (window.DGScanFeedback && typeof window.DGScanFeedback.play === 'function') {
        window.DGScanFeedback.play(kind);
      }
    }
    if (window.DGScanFeedback && typeof window.DGScanFeedback.bindUnlock === 'function') {
      window.DGScanFeedback.bindUnlock();
    }

    function setDeviceStatus(el, text, cls) {
      if (!el) return;
      el.textContent = text;
      el.className = 'sr-device-chip__val' + (cls ? ' ' + cls : '');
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
        camStatePill.textContent = 'Camera Off';
        camStatePill.className = 'sr-pill sr-pill--err';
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
      if (camStatePill) {
        if (isRedirecting) {
          camStatePill.textContent = 'Matched — Opening Return Page';
        } else if (usbGate && usbGate.isConnected()) {
          camStatePill.textContent = 'Paused (USB Active)';
        } else {
          camStatePill.textContent = 'Camera Off';
        }
        camStatePill.className = 'sr-pill';
      }
    }

    function isDuplicateDetection(normCode) {
      var now = Date.now();
      var last = lastDetectedByCode[normCode] || 0;
      if (now - last < SCAN_COOLDOWN_MS) return true;
      lastDetectedByCode[normCode] = now;
      return false;
    }

    async function lookupBookAndOpenReturn(rawCode, sourceLabel) {
      if (isRedirecting || isRequestInFlight) return;
      isRequestInFlight = true;
      if (lookupError) lookupError.classList.add('is-hidden');
      if (lookupBadge) {
        lookupBadge.textContent = 'Searching...';
        lookupBadge.className = 'sr-pill';
      }
      setFeedback('Searching active loan for ' + rawCode + ' (' + sourceLabel + ')...', false);

      try {
        var resp = await fetch(
          window.SCAN_RETURN_LOOKUP_URL + '?code=' + encodeURIComponent(rawCode),
          { credentials: 'same-origin' }
        );
        var data = await resp.json();

        if (!resp.ok || !data.found || !data.active_loan || !data.return_url) {
          if (lookupResult) lookupResult.classList.add('is-hidden');
          if (lookupEmpty) lookupEmpty.classList.remove('is-hidden');
          if (lookupBadge) {
            lookupBadge.textContent = 'Not Issued / Invalid';
            lookupBadge.className = 'sr-pill sr-pill--err';
          }
          if (lookupError) {
            lookupError.textContent = data.error || 'No active loan found for scanned Book QR / Barcode.';
            lookupError.classList.remove('is-hidden');
          }
          playScanFeedback('error');
          setFeedback(data.error || 'Book has no active loan. Scan another Book QR / Barcode.', true);
          return;
        }

        isRedirecting = true;
        if (lookupEmpty) lookupEmpty.classList.add('is-hidden');
        if (lookupResult) lookupResult.classList.remove('is-hidden');
        if (lookupTitle) lookupTitle.textContent = data.book_title || 'Matched Book';
        if (lookupMeta) lookupMeta.textContent = data.book_author ? ('by ' + data.book_author) : 'Active Loan Found';
        if (lookupCopyVal) lookupCopyVal.textContent = data.copy_id || rawCode;
        if (lookupMemberVal) lookupMemberVal.textContent = data.member_name ? (data.member_name + ' (' + (data.member_id || '') + ')') : '—';
        if (lookupTxnVal) lookupTxnVal.textContent = data.transaction_id || '—';
        if (lookupBadge) {
          lookupBadge.textContent = 'Found — Opening Return';
          lookupBadge.className = 'sr-pill sr-pill--ok';
        }
        setDeviceStatus(currentStepVal, 'Opening Return Page...', 'sr-device-chip__val--ok');
        setFeedback('Match found! Opening Return Page...', false);

        playScanFeedback('scan-ok');
        await stopCamera();
        setTimeout(function () {
          window.location.assign(data.return_url);
        }, 200);
      } catch (_err) {
        setFeedback('Network error looking up book barcode. Scan again.', true);
      } finally {
        isRequestInFlight = false;
      }
    }

    function onRawBarcodeDetected(rawValue, sourceLabel) {
      var trimmed = String(rawValue || '').trim();
      var norm = trimmed.replace(/\s+/g, '').toUpperCase();
      if (!norm || isRedirecting || isRequestInFlight) return;
      if (isDuplicateDetection(norm)) return;
      lookupBookAndOpenReturn(trimmed, sourceLabel);
    }

    async function initNativeDetector(formats) {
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
      if (isRedirecting) return;
      if (usbGate && usbGate.isConnected()) {
        setDeviceStatus(camAvailVal, 'Paused (USB Mode)', 'sr-device-chip__val--muted');
        if (camStatePill) {
          camStatePill.textContent = 'Paused (USB Active)';
          camStatePill.className = 'sr-pill';
        }
        return;
      }

      if (!window.isSecureContext && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
        setDeviceStatus(camAvailVal, 'Requires HTTPS', 'sr-device-chip__val--err');
        setDeviceStatus(camPermVal, 'Blocked (Non-HTTPS)', 'sr-device-chip__val--err');
        showCamError('Camera requires HTTPS. Plug in a USB barcode scanner to scan directly.');
        return;
      }
      if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
        setDeviceStatus(camAvailVal, 'Unavailable', 'sr-device-chip__val--err');
        setDeviceStatus(camPermVal, 'Unsupported', 'sr-device-chip__val--err');
        showCamError('Camera API unavailable here — plug in a USB barcode scanner to scan directly.');
        return;
      }

      setDeviceStatus(camPermVal, 'Requesting...');
      setFeedback('Starting camera for Book QR / Barcode scan...', false);

      try {
        if ('BarcodeDetector' in window) {
          var nativeOk = await initNativeDetector(BOOK_FORMATS);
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

            setDeviceStatus(camAvailVal, 'Available', 'sr-device-chip__val--ok');
            setDeviceStatus(camPermVal, 'Granted', 'sr-device-chip__val--ok');
            if (camStatePill) {
              camStatePill.textContent = 'Camera Active';
              camStatePill.className = 'sr-pill sr-pill--live';
            }
            setFeedback('Camera active — scan Book QR Code or Barcode.', false);

            var tick = async function () {
              if (!stream || isRedirecting) return;
              try {
                if (detector && videoEl.readyState >= 2) {
                  var hits = await detector.detect(videoEl);
                  if (hits && hits.length > 0 && hits[0].rawValue) {
                    onRawBarcodeDetected(hits[0].rawValue, 'Camera');
                  }
                }
              } catch (_e) {}
              if (stream && !isRedirecting) {
                rafId = requestAnimationFrame(tick);
              }
            };
            rafId = requestAnimationFrame(tick);
            return;
          }
        }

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
            onRawBarcodeDetected(decodedText, 'Camera');
          },
          function () {}
        );
        setDeviceStatus(camAvailVal, 'Available', 'sr-device-chip__val--ok');
        setDeviceStatus(camPermVal, 'Granted', 'sr-device-chip__val--ok');
        if (camStatePill) {
          camStatePill.textContent = 'Camera Active';
          camStatePill.className = 'sr-pill sr-pill--live';
        }
        setFeedback('Camera active — scan Book QR Code or Barcode.', false);
      } catch (err) {
        var msg = 'Unable to open camera. Plug in a USB barcode scanner to scan directly.';
        if (err && (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError')) {
          setDeviceStatus(camAvailVal, 'Permission Blocked', 'sr-device-chip__val--err');
          setDeviceStatus(camPermVal, 'Denied', 'sr-device-chip__val--err');
          msg = 'Camera permission denied. Allow access (Retry Camera) or plug in a USB Barcode Scanner.';
        } else if (err && (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError')) {
          setDeviceStatus(camAvailVal, 'Unavailable', 'sr-device-chip__val--err');
          setDeviceStatus(camPermVal, 'No Camera', 'sr-device-chip__val--err');
          msg = 'No camera device found — plug in a USB Barcode Scanner to scan directly.';
        } else if (err && err.message) {
          setDeviceStatus(camAvailVal, 'Unavailable', 'sr-device-chip__val--err');
          msg = err.message;
        }
        showCamError(msg);
      }
    }

    async function resetScanState() {
      isRedirecting = false;
      isRequestInFlight = false;
      lastDetectedByCode = Object.create(null);
      if (lookupError) {
        lookupError.textContent = '';
        lookupError.classList.add('is-hidden');
      }
      if (lookupEmpty) lookupEmpty.classList.remove('is-hidden');
      if (lookupResult) lookupResult.classList.add('is-hidden');
      if (lookupBadge) {
        lookupBadge.textContent = 'Ready to Scan';
        lookupBadge.className = 'sr-pill sr-pill--live';
      }
      setDeviceStatus(currentStepVal, 'Book QR / Barcode Search');
      if (usbGate && usbGate.isConnected()) {
        await stopCamera();
        setFeedback('USB Barcode Scanner connected — scan Book QR / Barcode.', false);
      } else {
        await startCamera();
      }
    }

    function switchListTab(name) {
      document.querySelectorAll('.sr-list-tab[data-list-tab]').forEach(function (t) {
        t.classList.toggle('is-active', t.getAttribute('data-list-tab') === name);
      });
      document.querySelectorAll('.sr-list-panel[data-list-panel]').forEach(function (p) {
        p.classList.toggle('is-hidden', p.getAttribute('data-list-panel') !== name);
      });
    }

    document.addEventListener('click', function (e) {
      var tab = e.target && e.target.closest ? e.target.closest('.sr-list-tab[data-list-tab]') : null;
      if (tab) {
        switchListTab(tab.getAttribute('data-list-tab'));
      }
    });

    var usbGate = window.DGUsbScannerGate
      ? window.DGUsbScannerGate.create({
          interKeyMs: HW_INTER_KEY_MS,
          minLength: HW_MIN_LENGTH,
          onUsbStateChange: function (connected, reason) {
            if (connected) {
              setDeviceStatus(extScannerVal, 'Connected (USB)', 'sr-device-chip__val--ok');
              setDeviceStatus(camAvailVal, 'Paused (USB Mode)', 'sr-device-chip__val--muted');
              if (switchCameraBtn) switchCameraBtn.classList.remove('is-hidden');
              if (scanGuideLabel) scanGuideLabel.textContent = 'USB Barcode Scanner Active (Camera Paused)';
              stopCamera();
              if (reason !== 'usb-burst') {
                setFeedback('USB Barcode Scanner connected — Camera paused. Scan Book QR / Barcode directly.', false);
              }
            } else {
              setDeviceStatus(extScannerVal, 'Not Connected', 'sr-device-chip__val--muted');
              if (switchCameraBtn) switchCameraBtn.classList.add('is-hidden');
              if (scanGuideLabel) scanGuideLabel.textContent = 'Align Book QR Code or Barcode inside frame';
              if (reason !== 'init' && !isRedirecting) {
                startCamera();
              }
            }
          },
        })
      : null;

    // Zero-click Plug-and-Play USB Barcode Scanner listener (<= 25ms burst only; ignores normal typing)
    document.addEventListener('keydown', function (e) {
      if (isRedirecting || !usbGate) return;
      var result = usbGate.feedKeydown(e);
      if (result && result.matched && result.code) {
        onRawBarcodeDetected(result.code, 'USB Scanner');
      }
    });

    if (usbGate) {
      usbGate.bindHardwareListeners();
    }

    retryCameraBtn?.addEventListener('click', function () {
      if (usbGate) usbGate.setConnected(false, 'manual-camera');
      else startCamera();
    });
    switchCameraBtn?.addEventListener('click', function () {
      if (usbGate) usbGate.setConnected(false, 'manual-camera');
      else startCamera();
    });
    resetBtn?.addEventListener('click', resetScanState);

    window.addEventListener('pagehide', function () { stopCamera(); });
    window.addEventListener('beforeunload', function () { stopCamera(); });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) stopCamera();
    });

    startCamera();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initScanReturnPage);
  } else {
    initScanReturnPage();
  }
})();
