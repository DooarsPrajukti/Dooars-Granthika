/**
 * core/qr_scanner.js
 * Lightweight camera QR / Barcode scanner modal using the native BarcodeDetector API
 * (works on Chrome / Edge / Android; USB barcode scanners also work directly in any input).
 */
(function () {
  'use strict';

  let activeStream = null;
  let rafId = null;

  function stopStream() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (activeStream) {
      activeStream.getTracks().forEach(t => t.stop());
      activeStream = null;
    }
  }

  function ensureModal() {
    let modal = document.getElementById('dgCameraScanModal');
    if (modal) return modal;

    modal = document.createElement('div');
    modal.id = 'dgCameraScanModal';
    modal.style.cssText = 'display:none;position:fixed;inset:0;z-index:10050;background:rgba(15,23,42,.65);align-items:center;justify-content:center;padding:1rem;';
    modal.innerHTML = `
      <div style="background:#fff;border-radius:14px;max-width:440px;width:100%;padding:1.25rem;box-shadow:0 20px 50px rgba(0,0,0,.3);position:relative;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:.75rem;">
          <h3 id="dgScanTitle" style="margin:0;font-size:1.05rem;font-weight:700;color:#0f172a;">Scan QR / Barcode</h3>
          <button type="button" id="dgScanClose" style="background:none;border:none;font-size:1.25rem;color:#64748b;cursor:pointer;">&times;</button>
        </div>
        <div style="position:relative;border-radius:10px;overflow:hidden;background:#0f172a;aspect-ratio:4/3;display:flex;align-items:center;justify-content:center;">
          <video id="dgScanVideo" autoplay playsinline muted style="width:100%;height:100%;object-fit:cover;"></video>
          <div style="position:absolute;inset:18%;border:2px dashed rgba(52,211,153,.85);border-radius:10px;pointer-events:none;"></div>
        </div>
        <p id="dgScanStatus" style="margin:.75rem 0 0;font-size:.85rem;color:#475569;text-align:center;">
          Point camera at a QR code or barcode (or use a USB scanner directly in the input box).
        </p>
      </div>
    `;
    document.body.appendChild(modal);

    const closeBtn = document.getElementById('dgScanClose');
    closeBtn.addEventListener('click', () => closeScanner());
    modal.addEventListener('click', e => { if (e.target === modal) closeScanner(); });
    return modal;
  }

  function closeScanner() {
    stopStream();
    const modal = document.getElementById('dgCameraScanModal');
    if (modal) modal.style.display = 'none';
  }

  window.openBarcodeCameraScanner = async function ({ title, onDetected }) {
    const modal = ensureModal();
    const titleEl = document.getElementById('dgScanTitle');
    const statusEl = document.getElementById('dgScanStatus');
    const videoEl = document.getElementById('dgScanVideo');

    if (titleEl) titleEl.textContent = title || 'Scan QR / Barcode';
    modal.style.display = 'flex';

    if (!('BarcodeDetector' in window)) {
      if (statusEl) {
        statusEl.textContent = 'Camera BarcodeDetector is not supported in this browser. Please use Chrome/Edge or a USB barcode scanner.';
      }
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (statusEl) statusEl.textContent = 'Camera access is unavailable on this connection/device.';
      return;
    }

    try {
      const detector = new window.BarcodeDetector({
        formats: ['qr_code', 'code_128', 'code_39', 'ean_13', 'ean_8', 'upc_a'],
      });
      activeStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment' },
        audio: false,
      });
      videoEl.srcObject = activeStream;
      if (statusEl) statusEl.textContent = 'Scanning… hold code steady inside the frame.';

      const scanFrame = async () => {
        if (!activeStream) return;
        try {
          if (videoEl.readyState >= 2) {
            const codes = await detector.detect(videoEl);
            if (codes && codes.length > 0 && codes[0].rawValue) {
              const val = codes[0].rawValue.trim();
              closeScanner();
              if (typeof onDetected === 'function') onDetected(val);
              return;
            }
          }
        } catch (_e) {
          // Ignore single-frame detection errors
        }
        rafId = requestAnimationFrame(scanFrame);
      };
      rafId = requestAnimationFrame(scanFrame);
    } catch (err) {
      if (statusEl) statusEl.textContent = `Could not start camera: ${err.message || err}`;
    }
  };
})();
