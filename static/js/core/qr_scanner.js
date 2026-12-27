/**
 * Shared Barcode & QR Scanner utility for Dooars Granthika.
 *
 * Supported input channels:
 *   1. Mobile / desktop camera via native BarcodeDetector (QR + Code128/Code39/EAN13)
 *      or html5-qrcode fallback when BarcodeDetector is unavailable.
 *   2. USB barcode / QR / keyboard-emulating HID RFID readers typing into focused inputs
 *      and ending with Enter.
 *
 * Note on RFID hardware: generic browser JS supports keyboard-emulating HID RFID readers
 * automatically when an input is focused. Dedicated serial/WebHID/proprietary vendor SDK
 * RFID readers require a dedicated native bridge or WebHID/WebSerial integration (not bundled).
 */
(function () {
  if (window.__dgQrScannerLoaded) return;
  window.__dgQrScannerLoaded = true;

  var COOLDOWN_MS = 1600;
  var _recentScans = Object.create(null);

  function loadHtml5QrCode() {
    if (window.Html5Qrcode) return Promise.resolve();
    return new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = 'https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js';
      s.onload = resolve;
      s.onerror = function () {
        reject(new Error('Camera scanner library failed to load. Check internet connection or type the code manually.'));
      };
      document.head.appendChild(s);
    });
  }

  function isDuplicateCode(code) {
    var now = Date.now();
    var last = _recentScans[code] || 0;
    if (now - last < COOLDOWN_MS) return true;
    _recentScans[code] = now;
    return false;
  }

  function makeEl(tag, styles, text) {
    var node = document.createElement(tag);
    if (styles) Object.assign(node.style, styles);
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  window.DGScanner = {
    isDuplicateCode: isDuplicateCode,

    /**
     * Bind a text input so USB barcode / keyboard-wedge HID readers that send Enter
     * resolve cleanly without triggering unintended parent form submission.
     */
    bindUsbInput: function (inputEl, onScan, opts) {
      if (!inputEl || typeof onScan !== 'function') return function () {};
      var dedupe = !opts || opts.dedupe !== false;
      function handleKey(e) {
        if (e.key !== 'Enter') return;
        var val = (inputEl.value || '').trim();
        if (!val) return;
        e.preventDefault();
        if (dedupe && isDuplicateCode(val)) return;
        onScan(val);
      }
      inputEl.addEventListener('keydown', handleKey);
      return function () {
        inputEl.removeEventListener('keydown', handleKey);
      };
    },
  };

  window.openBarcodeCameraScanner = async function (opts) {
    var cfg = opts || {};
    var title = cfg.title || 'Scan QR / Barcode';
    var onDetected = cfg.onDetected;
    var validateCode = cfg.validateCode;
    var formats = cfg.formats || ['qr_code', 'code_128', 'code_39', 'ean_13'];
    var barcodeOnly = cfg.barcodeOnly === true;
    var scanHint = barcodeOnly
      ? 'Scanning active — point camera at the Member ID barcode.'
      : 'Scanning active — point camera at QR code or barcode.';

    // Close any previous open scanner first to prevent duplicate streams
    var existingOverlay = document.getElementById('dg-qr-scanner-overlay');
    if (existingOverlay && typeof existingOverlay.__dgCleanup === 'function') {
      existingOverlay.__dgCleanup();
    }

    var overlay = makeEl('div', {
      position: 'fixed',
      inset: '0',
      background: 'rgba(15, 23, 42, 0.72)',
      backdropFilter: 'blur(3px)',
      zIndex: '99999',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      padding: '16px',
    });
    overlay.id = 'dg-qr-scanner-overlay';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-labelledby', 'dg-qr-scanner-title');

    var card = makeEl('div', {
      background: '#FFFFFF',
      borderRadius: '16px',
      border: '1px solid #E5E7EB',
      borderTop: '4px solid #06B6D4',
      maxWidth: '460px',
      width: '100%',
      padding: '18px',
      boxShadow: '0 24px 60px rgba(0, 0, 0, 0.25)',
      fontFamily: 'Inter, system-ui, sans-serif',
      color: '#273244',
    });

    var header = makeEl('div', {
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      marginBottom: '12px',
      gap: '8px',
    });

    var titleWrap = makeEl('div', { display: 'flex', alignItems: 'center', gap: '8px' });
    var titleBadge = makeEl('span', {
      width: '28px',
      height: '28px',
      borderRadius: '8px',
      background: '#ECFEFF',
      color: '#0E7490',
      display: 'inline-flex',
      alignItems: 'center',
      justifyContent: 'center',
      fontSize: '13px',
    });
    var icon = makeEl('i');
    icon.className = barcodeOnly ? 'fas fa-barcode' : 'fas fa-qrcode';
    icon.setAttribute('aria-hidden', 'true');
    titleBadge.appendChild(icon);

    var titleEl = makeEl('strong', { fontSize: '1rem', fontWeight: '700', color: '#273244' }, title);
    titleEl.id = 'dg-qr-scanner-title';
    titleWrap.appendChild(titleBadge);
    titleWrap.appendChild(titleEl);

    var closeBtn = makeEl('button', {
      border: '1px solid #E5E7EB',
      background: '#FFFFFF',
      color: '#273244',
      borderRadius: '8px',
      padding: '6px 12px',
      cursor: 'pointer',
      fontWeight: '600',
      fontSize: '13px',
    }, 'Close');
    closeBtn.type = 'button';

    header.appendChild(titleWrap);
    header.appendChild(closeBtn);

    var videoHost = makeEl('div', {
      width: '100%',
      minHeight: '240px',
      borderRadius: '12px',
      overflow: 'hidden',
      background: '#F8FAFC',
      border: '1px solid #E5E7EB',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      position: 'relative',
    });
    videoHost.id = 'dg-qr-scanner-host';

    var loadingNote = makeEl('div', {
      padding: '20px',
      textAlign: 'center',
      fontSize: '13px',
      color: '#64748B',
    }, 'Requesting camera permission...');
    videoHost.appendChild(loadingNote);

    var statusBar = makeEl('p', {
      margin: '12px 0 6px',
      fontSize: '13px',
      fontWeight: '600',
      color: '#0E7490',
      textAlign: 'center',
      minHeight: '20px',
    }, 'Starting camera stream...');

    var fallbackRow = makeEl('div', {
      marginTop: '10px',
      paddingTop: '10px',
      borderTop: '1px solid #E5E7EB',
      display: 'flex',
      gap: '8px',
      alignItems: 'center',
    });
    var manualInput = makeEl('input', {
      flex: '1',
      minWidth: '0',
      padding: '8px 10px',
      border: '1px solid #E5E7EB',
      borderRadius: '8px',
      fontSize: '13px',
      background: '#FFFFFF',
      color: '#273244',
    });
    manualInput.type = 'text';
    manualInput.placeholder = cfg.placeholder || 'Paste Book ID or scan with USB reader...';
    manualInput.setAttribute('aria-label', 'Manual code fallback');

    var manualApplyBtn = makeEl('button', {
      padding: '8px 14px',
      borderRadius: '8px',
      border: 'none',
      background: '#2563EB',
      color: '#FFFFFF',
      fontWeight: '600',
      fontSize: '13px',
      cursor: 'pointer',
      whiteSpace: 'nowrap',
    }, 'Use Code');
    manualApplyBtn.type = 'button';

    fallbackRow.appendChild(manualInput);
    fallbackRow.appendChild(manualApplyBtn);

    card.appendChild(header);
    card.appendChild(videoHost);
    card.appendChild(statusBar);
    card.appendChild(fallbackRow);
    overlay.appendChild(card);
    document.body.appendChild(overlay);

    var active = true;
    var stream = null;
    var html5Qr = null;
    var rafId = null;

    function setStatus(text, tone) {
      statusBar.textContent = text;
      if (tone === 'error') statusBar.style.color = '#DC2626';
      else if (tone === 'success') statusBar.style.color = '#16A34A';
      else statusBar.style.color = '#0E7490';
    }

    async function cleanup() {
      if (!active) return;
      active = false;
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pagehide', cleanup);
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      if (stream) {
        stream.getTracks().forEach(function (t) {
          try { t.stop(); } catch (_e) {}
        });
        stream = null;
      }
      if (html5Qr) {
        try { await html5Qr.stop(); } catch (_e) {}
        try { html5Qr.clear(); } catch (_e) {}
        html5Qr = null;
      }
      if (overlay.parentNode) overlay.remove();
    }
    overlay.__dgCleanup = cleanup;

    function onKeyDown(e) {
      if (e.key === 'Escape') {
        e.preventDefault();
        cleanup();
      }
    }

    function acceptCode(rawValue, skipDedupe) {
      var code = (rawValue || '').trim();
      if (!code) {
        setStatus('Invalid or empty code. Paste or scan a Book ID and try again.', 'error');
        manualInput.focus();
        return;
      }
      if (typeof validateCode === 'function' && !validateCode(code)) {
        setStatus('Code did not match expected format.', 'error');
        return;
      }
      if (!skipDedupe && isDuplicateCode(code)) {
        return;
      }
      setStatus('Using code: ' + code, 'success');
      if (typeof onDetected === 'function') {
        setTimeout(function () {
          cleanup();
          onDetected(code);
        }, 150);
      } else {
        cleanup();
      }
    }

    closeBtn.addEventListener('click', cleanup);
    overlay.addEventListener('click', function (e) {
      if (e.target === overlay) cleanup();
    });
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('pagehide', cleanup);

    manualApplyBtn.addEventListener('click', function () {
      acceptCode(manualInput.value, true);
    });
    manualInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        acceptCode(manualInput.value, true);
      }
    });

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
      videoHost.replaceChildren(
        makeEl('div', { padding: '20px', textAlign: 'center', fontSize: '13px', color: '#64748B' },
          'Camera API unavailable in this browser/context (requires HTTPS or localhost). Use USB scanner or manual entry below.')
      );
      setStatus('Camera unavailable — manual / USB input ready.', 'error');
      manualInput.focus();
      return;
    }

    try {
      if ('BarcodeDetector' in window) {
        var nativeFormats = formats.slice();
        var nativeSupported = true;
        if (typeof window.BarcodeDetector.getSupportedFormats === 'function') {
          var supported = await window.BarcodeDetector.getSupportedFormats();
          nativeFormats = formats.filter(function (f) { return supported.includes(f); });
          nativeSupported = nativeFormats.length > 0;
        }
        if (nativeSupported) {
          var detector = new window.BarcodeDetector({ formats: nativeFormats });
          stream = await navigator.mediaDevices.getUserMedia({
            video: { facingMode: { ideal: 'environment' } },
            audio: false,
          });
          if (!active) {
            stream.getTracks().forEach(function (t) { t.stop(); });
            return;
          }
          var video = makeEl('video', { width: '100%', display: 'block', borderRadius: '10px' });
          video.setAttribute('playsinline', '');
          video.muted = true;
          video.srcObject = stream;
          await video.play();
          videoHost.replaceChildren(video);
          setStatus(scanHint, 'info');

          var tick = async function () {
            if (!active) return;
            try {
              if (video.readyState >= 2) {
                var codes = await detector.detect(video);
                if (codes && codes.length > 0 && codes[0].rawValue) {
                  acceptCode(codes[0].rawValue);
                  if (!active) return;
                }
              }
            } catch (_e) {}
            rafId = requestAnimationFrame(tick);
          };
          rafId = requestAnimationFrame(tick);
          return;
        }
      }

      await loadHtml5QrCode();
      if (!active) return;
      videoHost.replaceChildren();
      var html5Options = {};
      if (window.Html5QrcodeSupportedFormats) {
        var formatNames = {
          qr_code: 'QR_CODE', code_128: 'CODE_128', code_39: 'CODE_39',
          ean_13: 'EAN_13', ean_8: 'EAN_8', upc_a: 'UPC_A', upc_e: 'UPC_E',
          itf: 'ITF', codabar: 'CODABAR',
        };
        html5Options.formatsToSupport = formats
          .map(function (format) { return window.Html5QrcodeSupportedFormats[formatNames[format]]; })
          .filter(function (format) { return format !== undefined; });
      }
      html5Qr = new window.Html5Qrcode(videoHost.id, html5Options);
      await html5Qr.start(
        { facingMode: 'environment' },
        barcodeOnly ? { fps: 10 } : { fps: 10, qrbox: { width: 220, height: 220 } },
        function (decodedText) {
          acceptCode(decodedText);
        },
        function () {}
      );
      setStatus(scanHint, 'info');
    } catch (err) {
      var msg = (err && err.name === 'NotAllowedError')
        ? 'Camera permission denied. Allow camera access or use manual / USB input below.'
        : ((err && err.message) ? err.message : 'Unable to start camera. Use manual / USB input below.');
      videoHost.replaceChildren(
        makeEl('div', { padding: '20px', textAlign: 'center', fontSize: '13px', color: '#DC2626' }, msg)
      );
      setStatus(msg, 'error');
      manualInput.focus();
    }
  };
})();
