/**
 * usb_scanner_gate.js
 * Shared zero-click USB Barcode Scanner connection & camera/scanner switch gate
 * for Scan to Issue and Scan to Return.
 *
 * Behavior:
 * - Initial state when no USB scanner is connected: Not Connected (Camera active).
 * - Blocks human keyboard typing (only genuine hardware scanner bursts <= 25ms
 *   inter-key cadence or OS/Browser WebUSB/WebHID/WebSerial device insertion activate USB mode).
 * - Switching to USB Connected pauses Camera; unplugging or clicking Use Camera
 *   resumes Camera automatically.
 */
(function (global) {
  'use strict';

  var BARCODE_CHAR_RE = /^[A-Za-z0-9\-_/.:]+$/;

  function createUsbScannerGate(opts) {
    var interKeyMs = Number(opts && opts.interKeyMs) || 25;
    var terminatorGapMs = Number(opts && opts.terminatorGapMs) || 35;
    var minLength = Number(opts && opts.minLength) || 4;
    var onUsbStateChange = typeof (opts && opts.onUsbStateChange) === 'function' ? opts.onUsbStateChange : function () {};

    var usbConnected = false;
    var hwBuffer = '';
    var hwStartAt = 0;
    var hwLastKeyAt = 0;

    function resetBuffer() {
      hwBuffer = '';
      hwStartAt = 0;
      hwLastKeyAt = 0;
    }

    function setConnected(nextConnected, reason) {
      var boolNext = !!nextConnected;
      var changed = usbConnected !== boolNext;
      usbConnected = boolNext;
      if (changed || reason === 'init') {
        onUsbStateChange(usbConnected, reason || (usbConnected ? 'connected' : 'disconnected'));
      }
    }

    function isConnected() {
      return usbConnected;
    }

    function feedKeydown(e) {
      if (!e) return { matched: false };
      if (e.repeat) {
        // Holding down a keyboard key repeats fast on OS; never treat as a USB scanner
        resetBuffer();
        return { matched: false };
      }
      if (e.ctrlKey || e.metaKey || e.altKey) {
        return { matched: false };
      }
      var targetTag = e.target && e.target.tagName ? e.target.tagName.toLowerCase() : '';
      if (targetTag === 'input' || targetTag === 'textarea' || targetTag === 'select') {
        return { matched: false };
      }

      var now = typeof performance !== 'undefined' && typeof performance.now === 'function'
        ? performance.now()
        : Date.now();

      if (e.key === 'Enter' || e.key === 'Tab') {
        var gapToEnd = hwLastKeyAt ? (now - hwLastKeyAt) : Infinity;
        var charCount = hwBuffer.length;
        var candidate = hwBuffer;
        var burstSpan = hwStartAt && hwLastKeyAt ? (hwLastKeyAt - hwStartAt) : Infinity;
        var avgGap = charCount > 1 ? (burstSpan / (charCount - 1)) : Infinity;
        resetBuffer();

        var isValidBurst = (
          charCount >= minLength &&
          BARCODE_CHAR_RE.test(candidate) &&
          gapToEnd <= terminatorGapMs &&
          avgGap <= interKeyMs
        );
        if (isValidBurst) {
          if (typeof e.preventDefault === 'function') e.preventDefault();
          if (!usbConnected) {
            setConnected(true, 'usb-burst');
          }
          return { matched: true, code: candidate };
        }
        return { matched: false };
      }

      if (e.key && e.key.length === 1) {
        if (!BARCODE_CHAR_RE.test(e.key)) {
          resetBuffer();
          return { matched: false };
        }
        if (!hwBuffer) {
          hwBuffer = e.key;
          hwStartAt = now;
          hwLastKeyAt = now;
          return { matched: false };
        }
        var gap = now - hwLastKeyAt;
        if (gap > interKeyMs) {
          // Too slow for a hardware USB scanner — restart candidate buffer from current char
          hwBuffer = e.key;
          hwStartAt = now;
          hwLastKeyAt = now;
          return { matched: false };
        }
        hwBuffer += e.key;
        hwLastKeyAt = now;
      }
      return { matched: false };
    }

    async function checkBrowserUsbDevices() {
      var found = 0;
      try {
        if (navigator.usb && typeof navigator.usb.getDevices === 'function') {
          var usbDevs = await navigator.usb.getDevices();
          if (usbDevs && usbDevs.length) found += usbDevs.length;
        }
      } catch (_e) {}
      try {
        if (navigator.hid && typeof navigator.hid.getDevices === 'function') {
          var hidDevs = await navigator.hid.getDevices();
          if (hidDevs && hidDevs.length) found += hidDevs.length;
        }
      } catch (_e) {}
      try {
        if (navigator.serial && typeof navigator.serial.getPorts === 'function') {
          var ports = await navigator.serial.getPorts();
          if (ports && ports.length) found += ports.length;
        }
      } catch (_e) {}
      return found > 0;
    }

    function bindHardwareListeners() {
      var handleConnect = function () {
        setConnected(true, 'usb-connect');
      };
      var handleDisconnect = async function () {
        var stillPresent = await checkBrowserUsbDevices();
        if (!stillPresent) {
          setConnected(false, 'usb-disconnect');
        }
      };

      if (navigator.usb && typeof navigator.usb.addEventListener === 'function') {
        navigator.usb.addEventListener('connect', handleConnect);
        navigator.usb.addEventListener('disconnect', handleDisconnect);
      }
      if (navigator.hid && typeof navigator.hid.addEventListener === 'function') {
        navigator.hid.addEventListener('connect', handleConnect);
        navigator.hid.addEventListener('disconnect', handleDisconnect);
      }
      if (navigator.serial && typeof navigator.serial.addEventListener === 'function') {
        navigator.serial.addEventListener('connect', handleConnect);
        navigator.serial.addEventListener('disconnect', handleDisconnect);
      }

      checkBrowserUsbDevices().then(function (hasDevice) {
        setConnected(hasDevice, 'init');
      });
    }

    return {
      isConnected: isConnected,
      setConnected: setConnected,
      resetBuffer: resetBuffer,
      feedKeydown: feedKeydown,
      bindHardwareListeners: bindHardwareListeners,
    };
  }

  var _sharedAudioCtx = null;
  var _audioUnlocked = false;

  function unlockSharedAudio() {
    try {
      var Ctx = global.AudioContext || global.webkitAudioContext;
      if (!Ctx) return;
      if (!_sharedAudioCtx) _sharedAudioCtx = new Ctx();
      if (_sharedAudioCtx.state === 'suspended' && typeof _sharedAudioCtx.resume === 'function') {
        _sharedAudioCtx.resume().catch(function () {});
      }
    } catch (_e) {}
  }

  function bindAudioUnlock() {
    if (_audioUnlocked || !global.document || !global.document.addEventListener) return;
    _audioUnlocked = true;
    ['pointerdown', 'keydown', 'touchstart'].forEach(function (evtName) {
      global.document.addEventListener(evtName, unlockSharedAudio, { once: true, passive: true });
    });
  }

  function playToneSequence(freqs, durationsMs) {
    try {
      var Ctx = global.AudioContext || global.webkitAudioContext;
      if (!Ctx) return;
      if (!_sharedAudioCtx) _sharedAudioCtx = new Ctx();
      if (_sharedAudioCtx.state === 'suspended' && typeof _sharedAudioCtx.resume === 'function') {
        _sharedAudioCtx.resume().catch(function () {});
      }
      var t = _sharedAudioCtx.currentTime;
      freqs.forEach(function (hz, idx) {
        var durSec = (durationsMs[idx] || 100) / 1000;
        var osc = _sharedAudioCtx.createOscillator();
        var gain = _sharedAudioCtx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(hz, t);
        gain.gain.setValueAtTime(0.001, t);
        gain.gain.exponentialRampToValueAtTime(0.22, t + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.001, t + durSec);
        osc.connect(gain);
        gain.connect(_sharedAudioCtx.destination);
        osc.start(t);
        osc.stop(t + durSec + 0.015);
        t += durSec + 0.03;
      });
    } catch (_e) {}
  }

  function playScanFeedback(kind) {
    if (kind === 'member-ok' || kind === 'scan-ok') {
      try { if (global.navigator && global.navigator.vibrate) global.navigator.vibrate(95); } catch (_e) {}
      playToneSequence([880, 1175], [85, 110]);
    } else if (kind === 'book-issued') {
      try { if (global.navigator && global.navigator.vibrate) global.navigator.vibrate([90, 50, 130]); } catch (_e) {}
      playToneSequence([1046, 1318], [95, 150]);
    } else if (kind === 'error') {
      try { if (global.navigator && global.navigator.vibrate) global.navigator.vibrate([45, 40, 45]); } catch (_e) {}
      playToneSequence([310, 240], [90, 110]);
    }
  }

  global.DGUsbScannerGate = {
    create: createUsbScannerGate,
  };
  global.DGScanFeedback = {
    bindUnlock: bindAudioUnlock,
    play: playScanFeedback,
  };
})(window);
