/* ==========================================================================
   PhonePC Remote - Client Controller v2.3.1
   Features:
   - Auth (ID/PIN & QR Camera Scanner)
   - Screen Mirroring (MJPEG) & Touchpad (Direct + Trackpad)
   - Configurable Trackpad Sensitivity
   - Persistent Zoom State (Stays zoomed even when zoom tool is toggled off)
   - Clickable Zoom Indicator for 1-Tap 1x Reset
   - Multi-Touch Keyboard (Alt+Tab concurrent press, Modifier Latch)
   - Smart Shift Key (Short tap = Toggle, Long press = Hold)
   - Floating Keyboard Opacity Slider (25% ~ 100%)
   - Full QWERTY Layout with Esc, Win, Tab, Del, Arrow keys
   - Smooth Rotatable Radial Menu (Drag around menu to spin 360°)
   - 1-Tap App Update (Clear CacheStorage, unregister SW, cache-busting reload)
   ========================================================================== */

(function () {
  'use strict';

  const APP_VERSION = '2.3.1';
  const RELEASES_PAGE = 'https://github.com/TM-TOMATO/PhonePC-Remote/releases/latest';
  const isNativeApp = !!(window.AndroidBridge && typeof window.AndroidBridge.downloadAndInstallApk === 'function');

  // --------------------------------------------------------------------------
  // Storage Helpers (localStorage throws when the browser blocks site data)
  // --------------------------------------------------------------------------
  function storageGet(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  function storageSet(key, value) {
    try { localStorage.setItem(key, value); } catch (e) {}
  }

  // --------------------------------------------------------------------------
  // Connection Target Parsing (shared by URL parameters, QR codes and deep links)
  // --------------------------------------------------------------------------
  // Same rules as LinkRules.java in the Android app
  const HOST_PATTERN = /^[A-Za-z0-9.-]+(:\d{1,5})?$/;

  function cleanProto(proto) {
    const match = /^(https?):?$/i.exec(String(proto || ''));
    return match ? `${match[1].toLowerCase()}:` : '';
  }

  function guessProto(host) {
    return /\.trycloudflare\.com(:\d+)?$/i.test(host || '') ? 'https:' : 'http:';
  }

  // Returns null unless every value is valid. host is '' when the source does not name a PC.
  function makeConnectTarget(id, pin, host, proto) {
    const target = {
      id: String(id || '').replace(/\s+/g, ''),
      pin: String(pin || '').trim(),
      host: String(host || '').trim(),
      proto: ''
    };
    if (!/^\d{9}$/.test(target.id) || !/^\d{4,8}$/.test(target.pin)) return null;
    if (target.host) {
      if (!HOST_PATTERN.test(target.host)) return null;
      if (proto && !cleanProto(proto)) return null;
      target.proto = cleanProto(proto) || guessProto(target.host);
    }
    return target;
  }

  // Accepts the connect URL, a phonepc:// link, '?id=..&pin=..' and '123 456 789:1234'
  function parseConnectText(text) {
    const raw = String(text || '').trim();
    const pair = /^(\d{3}\s?\d{3}\s?\d{3})\s*:\s*(\d{4,8})$/.exec(raw);
    if (pair) return makeConnectTarget(pair[1], pair[2]);

    let url;
    try {
      url = new URL(raw, 'http://no-host.invalid/');
    } catch (e) {
      return null;
    }
    const params = url.searchParams;
    const isWebUrl = /^https?:\/\//i.test(raw);
    const paramHost = params.get('host');
    return makeConnectTarget(
      params.get('id'),
      params.get('pin'),
      paramHost || (isWebUrl ? url.host : ''),
      params.get('proto') || (isWebUrl && !paramHost ? url.protocol : '')
    );
  }

  function isKnownHost(host) {
    return host === location.host
      || host === storageGet('phonepc_last_host')
      || getSavedPcs().some((p) => isHostOfPc(p, host));
  }

  function confirmTarget(target) {
    if (!target.host || isKnownHost(target.host)) return true;
    return confirm(`처음 연결하는 PC 주소입니다.\n\n${target.host}\n\n이 PC에 연결할까요? 직접 스캔했거나 믿을 수 있는 링크일 때만 [확인]을 눌러주세요.`);
  }

  // --------------------------------------------------------------------------
  // SHA-256 & HMAC (crypto.subtle does not exist on http:// pages, which is what a PC on the same Wi-Fi serves)
  // --------------------------------------------------------------------------
  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ]);

  function sha256(bytes) {
    const hash = new Uint32Array([
      0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19
    ]);
    const padded = new Uint8Array(Math.ceil((bytes.length + 9) / 64) * 64);
    padded.set(bytes);
    padded[bytes.length] = 0x80;
    const view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, Math.floor(bytes.length / 0x20000000));
    view.setUint32(padded.length - 4, (bytes.length * 8) >>> 0);

    const w = new Uint32Array(64);
    const rotate = (x, n) => (x >>> n) | (x << (32 - n));
    for (let offset = 0; offset < padded.length; offset += 64) {
      for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
      for (let i = 16; i < 64; i++) {
        const s0 = rotate(w[i - 15], 7) ^ rotate(w[i - 15], 18) ^ (w[i - 15] >>> 3);
        const s1 = rotate(w[i - 2], 17) ^ rotate(w[i - 2], 19) ^ (w[i - 2] >>> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
      }
      let [a, b, c, d, e, f, g, h] = hash;
      for (let i = 0; i < 64; i++) {
        const t1 = (h + (rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25)) + ((e & f) ^ (~e & g)) + SHA256_K[i] + w[i]) | 0;
        const t2 = ((rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        h = g; g = f; f = e; e = (d + t1) | 0;
        d = c; c = b; b = a; a = (t1 + t2) | 0;
      }
      [a, b, c, d, e, f, g, h].forEach((value, i) => { hash[i] += value; });
    }
    const result = new Uint8Array(32);
    hash.forEach((value, i) => new DataView(result.buffer).setUint32(i * 4, value));
    return result;
  }

  function hmacSha256(key, message) {
    const inner = new Uint8Array(64 + message.length);
    const outer = new Uint8Array(64 + 32);
    inner.set(key.length > 64 ? sha256(key) : key);
    outer.set(inner.subarray(0, 64));
    for (let i = 0; i < 64; i++) {
      inner[i] ^= 0x36;
      outer[i] ^= 0x5c;
    }
    inner.set(message, 64);
    outer.set(sha256(inner), 64);
    return sha256(outer);
  }

  function toBytes(text) {
    return new TextEncoder().encode(text);
  }

  function toHex(bytes) {
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }

  // Login of a saved phone: same calculations as TrustedDevices and login_proof() in host_core.py
  function makeTokenKey(token) {
    return sha256(toBytes(token));
  }

  function getTokenKeyId(key) {
    const label = toBytes('phonepc-key-id:');
    const data = new Uint8Array(label.length + key.length);
    data.set(label);
    data.set(key, label.length);
    return toHex(sha256(data)).slice(0, 16);
  }

  function makeLoginProof(key, role, firstNonce, secondNonce) {
    return toHex(hmacSha256(key, toBytes(`${role}:${firstNonce}:${secondNonce}`)));
  }

  // ------------------------------------------------------------------ relay
  // A saved PC leaves its current addresses on a public relay, encrypted for this phone
  // (rendezvous.py on the PC, rendezvous-worker/worker.js). Away from the PC's Wi-Fi this is
  // the only way to learn an internet address that changed since the last connection.
  function deriveRelayKey(key, purpose) {
    return hmacSha256(key, toBytes(`phonepc-rendezvous:${purpose}`));
  }

  function getRelaySlot(key) {
    return toHex(sha256(toBytes(toHex(deriveRelayKey(key, 'write'))))).slice(0, 32);
  }

  // Returns the addresses the PC wrote, or null when the text was not made with this phone's key
  function openRelayAnswer(key, sealed) {
    try {
      if (sealed.slice(0, 2) !== '1.') return null;
      const binary = atob(sealed.slice(2).replace(/-/g, '+').replace(/_/g, '/'));
      const raw = Uint8Array.from(binary, (c) => c.charCodeAt(0));
      if (raw.length <= 16 + 32) return null;
      const signed = raw.subarray(0, raw.length - 32);   // nonce, then the encrypted text
      const tag = raw.subarray(raw.length - 32);
      const expected = hmacSha256(deriveRelayKey(key, 'mac'), signed);
      let difference = 0;
      for (let i = 0; i < 32; i++) difference |= tag[i] ^ expected[i];
      if (difference) return null;

      const encryptKey = deriveRelayKey(key, 'encrypt');
      const cipher = signed.subarray(16);
      const counter = new Uint8Array(20);
      counter.set(signed.subarray(0, 16));
      let text = '';
      for (let start = 0; start < cipher.length; start += 32) {
        new DataView(counter.buffer).setUint32(16, start / 32);
        const stream = hmacSha256(encryptKey, counter);
        for (let i = start; i < Math.min(start + 32, cipher.length); i++) {
          text += String.fromCharCode(cipher[i] ^ stream[i - start]);
        }
      }
      const addresses = JSON.parse(text);
      if (!addresses || typeof addresses !== 'object') return null;
      const clean = (value) => (typeof value === 'string' && HOST_PATTERN.test(value) ? value : '');
      return { lan: clean(addresses.lan), tunnel: clean(addresses.tunnel) };
    } catch (e) {
      return null;
    }
  }

  // Resolves to { lan, tunnel } or null. Never rejects, and never takes longer than RELAY_TIMEOUT_MS.
  function askRelay(key, isAutomatic) {
    const slot = getRelaySlot(key);
    const known = relayAnswers[slot];
    if (known && Date.now() - known.at < (isAutomatic ? relayReuseMs : RELAY_REUSE_MIN_MS)) return known.promise;
    if (known && isAutomatic) relayReuseMs = Math.min(relayReuseMs * 2, RELAY_REUSE_MAX_MS);

    const control = typeof AbortController === 'function' ? new AbortController() : null;
    const options = { cache: 'no-store', referrerPolicy: 'no-referrer' };
    if (control) options.signal = control.signal;
    const promise = new Promise((resolve) => {
      const timer = setTimeout(() => {
        resolve(null);
        if (control) control.abort();
      }, RELAY_TIMEOUT_MS);
      let request;
      try {
        request = fetch(`${RELAY_URL}/v1/${slot}`, options);
      } catch (e) {
        request = Promise.reject(e);
      }
      request
        .then((res) => (res.ok ? res.text() : ''))
        .then((sealed) => openRelayAnswer(key, sealed))
        .catch(() => null)
        .then((addresses) => {
          clearTimeout(timer);
          resolve(addresses);
        });
    });
    relayAnswers[slot] = { at: Date.now(), promise };
    return promise;
  }

  function makeNonce() {
    return toHex(crypto.getRandomValues(new Uint8Array(16)));
  }

  function formatPartnerId(id) {
    return id && id.length === 9 ? `${id.slice(0, 3)} ${id.slice(3, 6)} ${id.slice(6)}` : (id || '');
  }

  // --------------------------------------------------------------------------
  // State Variables
  // --------------------------------------------------------------------------
  let ws = null;
  let isAuthenticated = false;   // the current socket has answered auth_success
  let isSessionActive = false;   // logged in, stays true while reconnecting
  let currentId = '';
  let currentPin = '';
  let serverHost = storageGet('phonepc_last_host') || '';
  let serverProtocol = '';
  if (HOST_PATTERN.test(serverHost)) {
    serverProtocol = cleanProto(storageGet('phonepc_last_proto')) || guessProto(serverHost);
  } else {
    serverHost = '';
  }
  // Older versions stored the PIN here
  try { localStorage.removeItem('phonepc_last_pin'); } catch (e) {}

  let currentAuthToken = '';
  let streamToken = '';          // from auth_success, valid as long as this socket

  const CONNECT_TIMEOUT_MS = 8000;
  const RECONNECT_MIN_MS = 1000;
  const RECONNECT_MAX_MS = 6000;
  let connectTimer = null;
  let connectStartedAt = 0;
  let reconnectTimer = null;
  let reconnectDelay = RECONNECT_MIN_MS;
  let tokenRetryUsed = false;
  const REFUSAL_GRACE_MS = 3000;
  const RELAY_URL = 'https://phonepc-rendezvous.limpatchs.workers.dev';
  const RELAY_TIMEOUT_MS = 4000;
  const RELAY_REUSE_MIN_MS = 5000;     // a connection the user starts asks again after this time
  const RELAY_REUSE_START_MS = 10000;  // automatic reconnects ask less and less often
  const RELAY_REUSE_MAX_MS = 120000;
  let relayAnswers = {};         // slot -> { at, promise }
  let relayReuseMs = RELAY_REUSE_START_MS;
  let isRelayPending = false;    // the relay may still name another address for this attempt
  let connectAttempt = 0;        // changes whenever the sockets of an attempt stop counting
  let lastCandidateCloseCode;
  const MAX_REFUSED_ATTEMPTS = 3;
  let candidateSockets = [];     // saved PC login: one socket per known address, until one proves to be the PC
  let candidateCount = 0;        // addresses tried in this attempt
  let refusedCount = 0;          // of those, how many answered and did not accept this phone
  let refusedAttempts = 0;       // attempts in a row in which somebody refused
  let tokenRefusal = '';         // what the last one of them said
  let isHostProven = false;      // the PC of the current socket proved that it knows the saved token
  let hostAddresses = null;      // { lan, tunnel } as announced by the PC of this session
  let sessionRecordToken = '';   // token of the saved PC record this session belongs to

  let clickMode = 'left';      // 'left' or 'right'
  let dragMode = false;        // true = drag mode toggle ON
  let isDraggingNow = false;   // true when mouse down is currently active in drag mode
  let dragButton = 'left';     // button that is down while isDraggingNow
  let isScrollOpen = false;
  let isKbOpen = false;
  let isRadialOpen = false;

  // Touchpad tracking & sensitivity
  let lastTouchX = 0;
  let lastTouchY = 0;
  let lastTapTime = 0;
  let lastTapX = 0;
  let lastTapY = 0;
  let moveRemainderX = 0;
  let moveRemainderY = 0;
  // From the first finger down to the last finger up
  let gesture = createGesture();
  let trackpadSensitivity = 1.0; // 0.4x ~ 2.5x

  // Wheel tracking
  let lastWheelY = 0;

  // Keyboard window dragging & opacity
  let isKbDragging = false;
  let kbOffsetLeft = 0;
  let kbOffsetTop = 0;
  let keyboardOpacity = 0.95;

  // Camera video stream
  let cameraStream = null;
  let isScanningQr = false;

  // Keyboard layout mode & Shift state
  let kbMode = 'shortcuts'; // 'shortcuts' or 'qwerty'
  let isShiftActive = false;
  let shiftHoldTimer = null;
  let isShiftHolding = false;
  let shiftTouchStartTime = 0;

  // Multi-touch keyboard tracking
  const activeKeyTouches = new Map(); // touchId -> { key, btn, isLatched }
  const latchedKeys = new Set();       // keys latched ON (e.g. 'alt', 'ctrl')
  const lastModifierTapTimes = {};    // key -> timestamp for double-tap latch detection

  // Zoom state (persistent even when zoom tool toggle is OFF)
  let isZoomMode = false;
  let zoomLevel = 1.0;
  let zoomPanX = 0;
  let zoomPanY = 0;
  let lastPinchDist = 0;
  let isPanning = false;
  let panStartX = 0;
  let panStartY = 0;
  let panStartZoomX = 0;
  let panStartZoomY = 0;
  let lastZoomTapTime = 0;

  // Radial menu rotation state
  let radialAngleOffset = 0; // degrees
  let isRotatingRadial = false;
  let rotTouchStartX = 0;
  let rotTouchStartY = 0;
  let rotStartTouchAngle = 0;
  let rotInitialOffset = 0;
  let rotHasMoved = false;
  let rotSuppressedUntil = 0;

  // Custom shortcuts (loaded from localStorage)
  let customShortcuts = [
    { label: 'Ctrl+C', hotkey: 'ctrl+c' },
    { label: 'Ctrl+V', hotkey: 'ctrl+v' },
    { label: 'Ctrl+Z', hotkey: 'ctrl+z' },
    { label: 'Alt+Tab', hotkey: 'alt+tab' },
    { label: 'Win+D', hotkey: 'win+d' },
  ];

  // DOM Elements - Screens
  const authScreen = document.getElementById('auth-screen');
  const controllerScreen = document.getElementById('controller-screen');
  const cameraModal = document.getElementById('camera-scanner-modal');

  // DOM Elements - Auth
  const authForm = document.getElementById('auth-form');
  const inputPartnerId = document.getElementById('input-partner-id');
  const inputPin = document.getElementById('input-pin');
  const inputServerHost = document.getElementById('input-server-host');
  const checkAutoSavePc = document.getElementById('check-auto-save-pc');
  const authError = document.getElementById('auth-error');
  const openInAppBanner = document.getElementById('open-in-app-banner');
  const btnOpenInApp = document.getElementById('btn-open-in-app');
  const btnBannerDownload = document.getElementById('btn-banner-download');
  if (inputServerHost) {
    inputServerHost.value = serverHost || '';
  }
  if (checkAutoSavePc) {
    checkAutoSavePc.checked = false;
  }
  const btnOpenScanner = document.getElementById('btn-open-scanner');
  const btnCloseScanner = document.getElementById('btn-close-scanner');
  const qrVideo = document.getElementById('qr-video');
  const qrCanvas = document.getElementById('qr-canvas');
  const btnDisconnect = document.getElementById('btn-disconnect');

  // DOM Elements - Controller
  const connDot = document.getElementById('conn-dot');
  const connText = document.getElementById('conn-text');
  const pingText = document.getElementById('ping-text');

  const btnToggleLClick = document.getElementById('toggle-lclick');
  const btnToggleRClick = document.getElementById('toggle-rclick');
  const btnToggleDrag = document.getElementById('toggle-drag');
  const dragStatusBadge = document.getElementById('drag-status-badge');
  const btnInstallPwa = document.getElementById('btn-install-pwa');
  const toggleScreenStream = document.getElementById('toggle-screen-stream');
  const toggleTouchMode = document.getElementById('toggle-touch-mode');
  const toggleZoomBtn = document.getElementById('toggle-zoom');
  const toggleQualityBtn = document.getElementById('toggle-quality');
  const qualityIcon = document.getElementById('quality-icon');
  const qualityStatusBadge = document.getElementById('quality-status-badge');

  const touchpad = document.getElementById('touchpad');
  const touchpadHint = document.getElementById('touchpad-hint');
  const touchRipple = document.getElementById('touch-ripple');
  const screenViewport = document.getElementById('screen-viewport');
  const liveScreenImg = document.getElementById('live-screen-img');
  const zoomWrapper = document.getElementById('zoom-wrapper');

  const btnAuthUpdate = document.getElementById('btn-auth-update');
  const authAppVersion = document.getElementById('auth-app-version');

  // DOM Elements - Saved PCs & Verification Modal
  const savedPcsContainer = document.getElementById('saved-pcs-container');
  const savedPcsList = document.getElementById('saved-pcs-list');
  const btnSavePc = document.getElementById('btn-save-pc');
  const btnSettingsSavePc = document.getElementById('btn-settings-save-pc');
  const savePcModal = document.getElementById('save-pc-modal');
  const btnCancelSavePc = document.getElementById('btn-cancel-save-pc');

  function hideTouchpadHint() {
    if (touchpadHint && touchpadHint.style.display !== 'none') {
      touchpadHint.style.transition = 'opacity 0.3s ease-out';
      touchpadHint.style.opacity = '0';
      touchpadHint.style.pointerEvents = 'none';
      setTimeout(() => {
        touchpadHint.style.display = 'none';
      }, 350);
    }
  }

  let currentQuality = storageGet('phonepc_screen_quality') || 'high';

  function setQualityPreset(preset, sendToServer = true) {
    currentQuality = preset || 'high';
    try {
      localStorage.setItem('phonepc_screen_quality', currentQuality);
    } catch (e) {}

    const settingsScreenQuality = document.getElementById('settings-screen-quality');
    if (settingsScreenQuality) {
      settingsScreenQuality.value = currentQuality;
    }

    if (qualityStatusBadge) {
      if (currentQuality === 'ultra') {
        qualityStatusBadge.textContent = '원본';
        if (qualityIcon) qualityIcon.textContent = '💎';
        if (toggleQualityBtn) toggleQualityBtn.title = '화질: 초고화질 (PC 원본 해상도 85%) - 클릭 시 변경';
      } else if (currentQuality === 'high') {
        qualityStatusBadge.textContent = 'FHD';
        if (qualityIcon) qualityIcon.textContent = '✨';
        if (toggleQualityBtn) toggleQualityBtn.title = '화질: 고화질 (1080p FHD 78%) - 클릭 시 변경';
      } else {
        qualityStatusBadge.textContent = '720p';
        if (qualityIcon) qualityIcon.textContent = '⚡';
        if (toggleQualityBtn) toggleQualityBtn.title = '화질: 일반 (720p HD 60%) - 클릭 시 변경';
      }
    }

    if (sendToServer && ws && ws.readyState === WebSocket.OPEN && isAuthenticated) {
      sendPayload('screen_quality', { preset: currentQuality });
    }
  }

  let touchMode = 'direct';      // 'direct' (screen touch) or 'trackpad' (relative)
  let isScreenMirrorOn = true;

  const scrollPanel = document.getElementById('scroll-wheel-panel');
  const wheelTrack = document.getElementById('wheel-track');
  const closeScrollBtn = document.getElementById('close-scroll-btn');

  const floatingKb = document.getElementById('floating-keyboard');
  const kbDragHandle = document.getElementById('kb-drag-handle');
  const kbScaleSlider = document.getElementById('kb-scale-slider');
  const kbRatioSlider = document.getElementById('kb-ratio-slider');
  const kbHeightSlider = document.getElementById('kb-height-slider');
  const kbOpacitySlider = document.getElementById('kb-opacity-slider');
  const closeKbBtn = document.getElementById('close-kb-btn');
  const pcTextInput = document.getElementById('pc-text-input');
  const btnSendText = document.getElementById('btn-send-text');

  const kbLayoutGame = document.getElementById('kb-layout-game');
  const kbLayoutShortcuts = document.getElementById('kb-layout-shortcuts');
  const kbLayoutQwerty = document.getElementById('kb-layout-qwerty');
  const qwertyShiftBtn = document.getElementById('qwerty-shift-btn');

  const radialMenuContainer = document.getElementById('radial-menu-container');
  const mainMenuFab = document.getElementById('main-menu-fab');
  const radialItems = document.getElementById('radial-items');
  const radialBackdrop = document.getElementById('radial-backdrop');

  const radialBtnDrag = document.getElementById('radial-btn-drag');
  const radialBtnScroll = document.getElementById('radial-btn-scroll');
  const radialBtnKb = document.getElementById('radial-btn-kb');
  const radialBtnSavePc = document.getElementById('radial-btn-save-pc');
  const radialBtnSettings = document.getElementById('radial-btn-settings');

  // Settings DOM
  const settingsModal = document.getElementById('settings-modal');
  const closeSettingsBtn = document.getElementById('close-settings-btn');
  const settingsOrientation = document.getElementById('settings-orientation');
  const settingsKbLayout = document.getElementById('settings-kb-layout');
  const settingsKbScale = document.getElementById('settings-kb-scale');
  const settingsKbScaleVal = document.getElementById('settings-kb-scale-val');
  const settingsKbRatio = document.getElementById('settings-kb-ratio');
  const settingsKbRatioVal = document.getElementById('settings-kb-ratio-val');
  const settingsKbHeight = document.getElementById('settings-kb-height');
  const settingsKbHeightVal = document.getElementById('settings-kb-height-val');
  const settingsKbOpacity = document.getElementById('settings-kb-opacity');
  const kbOpacityVal = document.getElementById('kb-opacity-val');
  const settingsSensitivity = document.getElementById('settings-sensitivity');
  const sensitivityValue = document.getElementById('sensitivity-value');
  const shortcutEditorList = document.getElementById('shortcut-editor-list');
  const btnAddShortcut = document.getElementById('btn-add-shortcut');
  const btnSaveSettings = document.getElementById('btn-save-settings');

  // App Update DOM
  const btnCheckUpdate = document.getElementById('btn-check-update');
  const appCurrentVersion = document.getElementById('app-current-version');
  const appUpdateBadge = document.getElementById('app-update-badge');
  const updateToast = document.getElementById('update-toast');
  const btnToastUpdate = document.getElementById('btn-toast-update');
  const btnToastClose = document.getElementById('btn-toast-close');

  // --------------------------------------------------------------------------
  // Short Notice (does not block like alert)
  // --------------------------------------------------------------------------
  const appNotice = document.getElementById('app-notice');
  let noticeTimer = null;

  function showNotice(text) {
    if (!appNotice) return;
    appNotice.textContent = text;
    appNotice.classList.remove('hidden');
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => appNotice.classList.add('hidden'), 4000);
  }

  // --------------------------------------------------------------------------
  // Haptic Feedback Helper
  // --------------------------------------------------------------------------
  function vibrate(ms) {
    if (window.AndroidBridge && window.AndroidBridge.vibrate) {
      window.AndroidBridge.vibrate(Array.isArray(ms) ? ms[0] : ms);
    } else if (navigator.vibrate) {
      try { navigator.vibrate(ms); } catch (e) {}
    }
  }

  // --------------------------------------------------------------------------
  // Screen Wake Lock
  // --------------------------------------------------------------------------
  async function requestWakeLock() {
    if ('wakeLock' in navigator) {
      try { await navigator.wakeLock.request('screen'); } catch (err) {}
    }
  }
  requestWakeLock();

  // --------------------------------------------------------------------------
  // Orientation Lock Helpers (Portrait for Auth, Landscape for Controller)
  // --------------------------------------------------------------------------
  async function lockPortrait() {
    if (window.AndroidBridge && window.AndroidBridge.lockPortrait) {
      window.AndroidBridge.lockPortrait();
    }
    try {
      if (screen.orientation && screen.orientation.lock) {
        await screen.orientation.lock('portrait');
      }
    } catch (e) {}
  }

  async function lockLandscape() {
    if (window.AndroidBridge && window.AndroidBridge.lockLandscape) {
      window.AndroidBridge.lockLandscape();
    }
    try {
      if (screen.orientation && screen.orientation.lock) {
        await screen.orientation.lock('landscape');
      }
    } catch (e) {}
  }

  function applyControllerOrientation() {
    if (storageGet('phonepc_orientation') === 'portrait') {
      lockPortrait();
    } else {
      lockLandscape();
    }
  }

  // --------------------------------------------------------------------------
  // Server Origin & Screen Stream Lifecycle Management
  // --------------------------------------------------------------------------
  function getServerAddress() {
    const isSecure = serverProtocol === 'https:' || location.protocol === 'https:';
    return { host: serverHost || location.host, proto: isSecure ? 'https:' : 'http:' };
  }

  function setServer(host, proto) {
    serverHost = host;
    serverProtocol = proto;
    if (inputServerHost) inputServerHost.value = host;
  }

  const BLANK_IMAGE = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
  const STREAM_RETRY_MIN_MS = 800;
  const STREAM_RETRY_MAX_MS = 10000;
  let streamRetryTimer = null;
  let streamRetryDelay = STREAM_RETRY_MIN_MS;
  let streamStartedAt = 0;
  let streamMissCount = 0;
  let isPageHidden = document.visibilityState === 'hidden';

  function canStream() {
    return !!liveScreenImg && isScreenMirrorOn && isAuthenticated && !isPageHidden && !isSavePcModalOpen();
  }

  function startScreenStream(delay = 40) {
    if (!canStream()) return;
    // Clear with 1x1 transparent gif first to forcibly terminate any prior connection
    stopScreenStream();
    if (screenViewport) {
      screenViewport.classList.remove('hidden');
    }
    liveScreenImg.style.display = 'block';
    streamRetryTimer = setTimeout(() => {
      streamRetryTimer = null;
      if (!canStream()) return;
      const { host, proto } = getServerAddress();
      // Hosts before 2.3.0 send no token
      const tokenParam = streamToken ? `token=${encodeURIComponent(streamToken)}&` : '';
      streamStartedAt = Date.now();
      streamMissCount = 0;
      liveScreenImg.src = `${proto}//${host}/screen_stream?${tokenParam}t=${streamStartedAt}`;
    }, delay);
  }

  function stopScreenStream() {
    if (liveScreenImg) {
      liveScreenImg.src = BLANK_IMAGE;
    }
    if (streamRetryTimer) {
      clearTimeout(streamRetryTimer);
      streamRetryTimer = null;
    }
  }

  function restartScreenStream() {
    startScreenStream(140);
  }

  if (liveScreenImg) {
    liveScreenImg.onload = () => {
      if (!liveScreenImg.src.startsWith('data:')) streamRetryDelay = STREAM_RETRY_MIN_MS;
    };
    liveScreenImg.onerror = () => {
      if (!canStream() || liveScreenImg.src.startsWith('data:')) return;
      console.warn(`[Stream] Screen stream failed. Retrying in ${streamRetryDelay}ms...`);
      startScreenStream(streamRetryDelay);
      streamRetryDelay = Math.min(streamRetryDelay * 2, STREAM_RETRY_MAX_MS);
    };
  }

  // Chrome fires no event on the image when a running stream ends, so the host reports it in every pong
  function checkStreamAlive(pong) {
    const isMissing = pong.stream === false && canStream() && !streamRetryTimer && pong.time > streamStartedAt + 1500;
    streamMissCount = isMissing ? streamMissCount + 1 : 0;
    if (streamMissCount >= 2) {
      console.warn('[Stream] PC reports no live stream. Restarting...');
      restartScreenStream();
    }
  }

  // --------------------------------------------------------------------------
  // Phone Sleep/Wake & Screen Off/On Lifecycle Recovery
  // --------------------------------------------------------------------------
  let resumeWatchdogTimer = null;
  let lastResumeTimestamp = 0;

  function handleAppResume() {
    isPageHidden = false;
    const now = Date.now();
    // Debounce rapid events
    if (now - lastResumeTimestamp < 350) return;
    lastResumeTimestamp = now;

    console.log('[Lifecycle] App resumed / Screen turned ON. Restoring connection & screen stream...');

    requestWakeLock();

    if (!isSessionActive) return;

    applyControllerOrientation();

    if (!isAuthenticated || !ws || ws.readyState !== WebSocket.OPEN) {
      // A connect attempt that just started is left alone, one from before the sleep is replaced
      if ((!ws && !candidateSockets.length) || now - connectStartedAt > 2000) {
        console.log('[Lifecycle] WebSocket disconnected during sleep. Reconnecting immediately...');
        reconnectDelay = RECONNECT_MIN_MS;
        connectWebSocket();
      }
      return; // auth_success restarts the stream
    }

    startPingInterval();
    const pingTime = sendPing();
    // Hosts before 2.3.0 answer no pings while the confirmation window is open on the PC
    if (!isSavePcModalOpen()) {
      clearTimeout(resumeWatchdogTimer);
      resumeWatchdogTimer = setTimeout(() => {
        if (lastPongPingTime < pingTime) {
          console.warn('[Lifecycle] Resume ping watchdog timed out! Force reconnecting socket...');
          connectWebSocket();
        }
      }, 2000);
    }

    if (isAudioEnabled) sendPayload('audio_enable', { enabled: true });

    // Always refresh screen stream when screen is turned back ON!
    restartScreenStream();
  }

  function handleAppHidden() {
    console.log('[Lifecycle] App visibility changed to hidden (Screen turned OFF or minimized).');
    isPageHidden = true;
    lastResumeTimestamp = 0; // the next resume must not be debounced away
    releaseAllInputs();
    stopScreenStream();
    if (isAudioEnabled) sendPayload('audio_enable', { enabled: false });
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      handleAppResume();
    } else {
      handleAppHidden();
    }
  });

  ['pageshow', 'focus'].forEach((evt) => {
    window.addEventListener(evt, () => {
      // The first tap after using the address bar fires focus too. Restarting the stream then would swallow it.
      const isResumeNeeded = isPageHidden || !isAuthenticated;
      if (document.visibilityState === 'visible' && isResumeNeeded) handleAppResume();
    });
  });
  window.handleAppResume = handleAppResume;

  // --------------------------------------------------------------------------
  // Web Visit App Install Prompt Modal
  // --------------------------------------------------------------------------
  let deferredPrompt = null;
  const appInstallModal = document.getElementById('app-install-modal');
  const btnAcceptInstall = document.getElementById('btn-accept-install');
  const btnDeclineInstall = document.getElementById('btn-decline-install');

  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferredPrompt = e;
    if (btnInstallPwa) btnInstallPwa.classList.remove('hidden');
  });

  function checkShowInstallPrompt() {
    // 1. Don't show if already inside Android Native WebView app
    const isAndroidApp = !!window.AndroidBridge || navigator.userAgent.includes('PhonePCRemoteApp');
    if (isAndroidApp) return;

    // 2. Don't show if already running in standalone PWA window
    const isStandalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
    if (isStandalone) return;

    // 3. Don't show if user already declined in this browsing session
    try {
      if (sessionStorage.getItem('phonepc_install_dismissed') === 'true') {
        return;
      }
    } catch (e) {}

    // Show after 600ms for smooth entrance
    setTimeout(() => {
      if (appInstallModal) {
        appInstallModal.classList.remove('hidden');
      }
    }, 600);
  }

  function handleAcceptInstall() {
    if (appInstallModal) {
      appInstallModal.classList.add('hidden');
    }
    try {
      sessionStorage.setItem('phonepc_install_dismissed', 'true');
    } catch (e) {}

    const isAndroid = /Android/i.test(navigator.userAgent);
    const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);

    if (deferredPrompt) {
      deferredPrompt.prompt();
      deferredPrompt.userChoice.then(() => {
        deferredPrompt = null;
      });
    }

    if (isAndroid) {
      window.location.href = location.protocol === 'file:' ? RELEASES_PAGE : `/download/apk?t=${Date.now()}`;
      alert('📱 안드로이드 전용 앱(APK) 다운로드가 시작되었습니다.\n\n다운로드 완료 후 상단 알림창에서 파일을 터치하여 설치를 진행해 주세요!');
    } else if (isIOS) {
      alert('📱 아이폰/아이패드 설치 안내:\n\n사파리(Safari) 브라우저 하단의 [공유 버튼(⎋)]을 누른 후, [홈 화면에 추가]를 선택하시면 앱으로 설치됩니다.');
    } else {
      window.location.href = location.protocol === 'file:' ? RELEASES_PAGE : '/download/apk';
    }
  }

  function handleDeclineInstall() {
    if (appInstallModal) {
      appInstallModal.classList.add('hidden');
    }
    try {
      sessionStorage.setItem('phonepc_install_dismissed', 'true');
    } catch (e) {}
  }

  if (btnAcceptInstall) btnAcceptInstall.addEventListener('click', handleAcceptInstall);
  if (btnDeclineInstall) btnDeclineInstall.addEventListener('click', handleDeclineInstall);

  if (btnInstallPwa) {
    btnInstallPwa.addEventListener('click', handleAcceptInstall);
  }

  checkShowInstallPrompt();

  // --------------------------------------------------------------------------
  // Real-Time Audio Streaming (Web Audio API)
  // --------------------------------------------------------------------------
  const toggleAudioBtn = document.getElementById('toggle-audio');
  let audioContext = null;
  let isAudioEnabled = false;
  let nextAudioTime = 0;
  const AUDIO_SAMPLE_RATE = 48000;
  const AUDIO_CHANNELS = 2;

  function initAudioContext() {
    if (!audioContext) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        audioContext = new AudioCtx({ sampleRate: AUDIO_SAMPLE_RATE });
      }
    }
    if (audioContext && audioContext.state === 'suspended') {
      audioContext.resume();
    }
  }

  function playAudioChunk(arrayBuffer) {
    if (!isAudioEnabled || !audioContext) return;
    if (audioContext.state === 'suspended') {
      audioContext.resume();
    }

    // After a network stall the queued audio arrives at once. Drop it instead of staying behind the picture.
    if (nextAudioTime - audioContext.currentTime > 0.3) return;

    const int16Array = new Int16Array(arrayBuffer);
    const numFrames = Math.floor(int16Array.length / AUDIO_CHANNELS);
    if (numFrames <= 0) return;

    const audioBuffer = audioContext.createBuffer(AUDIO_CHANNELS, numFrames, AUDIO_SAMPLE_RATE);
    const leftChannel = audioBuffer.getChannelData(0);
    const rightChannel = audioBuffer.getChannelData(1);

    for (let i = 0; i < numFrames; i++) {
      leftChannel[i] = int16Array[i * 2] / 32768.0;
      rightChannel[i] = int16Array[i * 2 + 1] / 32768.0;
    }

    const source = audioContext.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(audioContext.destination);

    const currentTime = audioContext.currentTime;
    if (nextAudioTime < currentTime) {
      nextAudioTime = currentTime + 0.035; // 35ms jitter buffer
    }
    source.start(nextAudioTime);
    nextAudioTime += audioBuffer.duration;
  }

  function toggleAudio(forceState) {
    isAudioEnabled = typeof forceState === 'boolean' ? forceState : !isAudioEnabled;
    if (isAudioEnabled) {
      initAudioContext();
      if (toggleAudioBtn) toggleAudioBtn.classList.add('active');
      sendPayload('audio_enable', { enabled: true });
    } else {
      if (toggleAudioBtn) toggleAudioBtn.classList.remove('active');
      sendPayload('audio_enable', { enabled: false });
      nextAudioTime = 0;
    }
    vibrate(20);
  }

  if (toggleAudioBtn) {
    toggleAudioBtn.addEventListener('click', () => toggleAudio());
  }

  // --------------------------------------------------------------------------
  // WebSocket Connection & Authentication
  // --------------------------------------------------------------------------
  function detachSocket(sock) {
    sock.onopen = sock.onmessage = sock.onclose = null;
    try { sock.close(); } catch (e) {}
  }

  // The previous socket loses its handlers first, so a late close or message cannot touch the new connection
  function closeSocket() {
    releaseAllInputs();
    clearTimeout(connectTimer);
    clearTimeout(reconnectTimer);
    clearTimeout(resumeWatchdogTimer);
    stopPingInterval();
    closeSavePcModal();
    isAuthenticated = false;
    isHostProven = false;
    streamToken = '';
    connDot.className = 'dot red';
    connText.textContent = '연결 끊김';
    pingText.textContent = '--ms';

    candidateSockets.forEach(detachSocket);
    candidateSockets = [];
    connectAttempt += 1;
    isRelayPending = false;
    if (!ws) return;
    const old = ws;
    ws = null;
    detachSocket(old);
  }

  function isTunnelTarget(target) {
    return target.proto === 'https:' && /\.trycloudflare\.com$/i.test(target.host);
  }

  // Every address the PC was seen at, `first` first. An https page may only open encrypted sockets.
  function getPcTargets(pc, first) {
    const targets = [first];
    if (pc && pc.tunnel) targets.push({ host: pc.tunnel, proto: 'https:' });
    if (pc && pc.lan) targets.push({ host: pc.lan, proto: 'http:' });
    const isSecurePage = location.protocol === 'https:';
    return targets.filter((target, i) => HOST_PATTERN.test(target.host || '')
      && !(isSecurePage && target.proto !== 'https:')
      && targets.findIndex((other) => other.host === target.host) === i);
  }

  function openSocket(target) {
    try {
      const sock = new WebSocket(`${target.proto === 'https:' ? 'wss:' : 'ws:'}//${target.host}/ws`);
      sock.binaryType = 'arraybuffer';
      sock.target = target;
      return sock;
    } catch (e) {
      return null;
    }
  }

  function sendJson(sock, type, payload = {}) {
    sock.send(JSON.stringify({ type, payload }));
  }

  // The PC proves first that it knows the token, then this phone does. The token itself is not sent,
  // so whoever answers at an old address of the PC cannot keep it for later. (Somebody who relays
  // an unencrypted Wi-Fi connection to the real PC can still use that one session.)
  // Returns 'proven', 'legacy' (PC program before 2.3.0, token sent through the tunnel), '' (not our PC).
  function answerTokenLogin(sock, key, nonce, pc, msg) {
    const payload = msg.payload || {};
    if (msg.type === 'auth_challenge' && payload.proof === makeLoginProof(key, 'host', nonce, payload.nonce)) {
      sendJson(sock, 'auth_token_proof', { proof: makeLoginProof(key, 'phone', payload.nonce, nonce) });
      return 'proven';
    }
    // Only for a PC that never used the new login, and only through the tunnel: it is encrypted,
    // and nobody else can take over its address
    if (msg.type === 'auth_required' && pc && !pc.proven && isTunnelTarget(sock.target)) {
      sendJson(sock, 'auth_token', { token: pc.token, device_id: getOrCreateDeviceId() });
      return 'legacy';
    }
    return '';
  }

  // Asks the PC at target to prove that it knows a saved token, without logging in
  function checkHostKnowsToken(target, token, onProven) {
    const sock = openSocket(target);
    if (!sock) return;
    const key = makeTokenKey(token);
    const nonce = makeNonce();
    const timer = setTimeout(() => detachSocket(sock), CONNECT_TIMEOUT_MS);
    sock.onopen = () => sendJson(sock, 'auth_token_start', { key_id: getTokenKeyId(key), nonce });
    sock.onclose = () => clearTimeout(timer);
    sock.onmessage = (event) => {
      let payload = {};
      try { payload = JSON.parse(event.data).payload || {}; } catch (e) {}
      clearTimeout(timer);
      detachSocket(sock);
      if (payload.proof === makeLoginProof(key, 'host', nonce, payload.nonce)) onProven();
    };
  }

  // Opens a new socket to the current server and logs in with the current credentials
  function connectWebSocket() {
    closeSocket();
    tokenRefusal = '';
    candidateCount = refusedCount = 0;
    connectStartedAt = Date.now();
    connectTimer = setTimeout(handleConnectionLost, CONNECT_TIMEOUT_MS);

    if (currentAuthToken) {
      const pc = getSavedPcs().find((p) => p.token === currentAuthToken) || { token: currentAuthToken };
      const key = makeTokenKey(currentAuthToken);
      const first = getServerAddress();
      const tried = getPcTargets(pc, first);
      tried.forEach((target) => startTokenLogin(openSocket(target), key, pc));

      // Meanwhile the relay is asked where the PC is now
      const attempt = connectAttempt;
      isRelayPending = true;
      lastCandidateCloseCode = undefined;
      askRelay(key, isSessionActive).then((found) => {
        if (attempt !== connectAttempt) return;
        isRelayPending = false;
        const added = getPcTargets(found, first).filter((target) => !tried.some((other) => other.host === target.host));
        added.forEach((target) => startTokenLogin(openSocket(target), key, pc));
        if (!candidateSockets.length) {
          handleConnectionLost(lastCandidateCloseCode);
        } else if (added.length) {
          clearTimeout(connectTimer);
          connectTimer = setTimeout(handleConnectionLost, CONNECT_TIMEOUT_MS);
        }
      });
      return;
    }

    const sock = openSocket(getServerAddress());
    if (!sock) {
      handleConnectionLost();
      return;
    }
    bindSocket(sock);
    sock.onopen = () => {
      // The login answer gets the same time limit
      clearTimeout(connectTimer);
      connectTimer = setTimeout(handleConnectionLost, CONNECT_TIMEOUT_MS);
      sendJson(sock, 'auth', { id: currentId, pin: currentPin, device_id: getOrCreateDeviceId() });
    };
  }

  // One of these runs per address of a saved PC. The first address that proves to be the PC wins.
  function startTokenLogin(sock, key, pc) {
    if (!sock) return;
    const nonce = makeNonce();
    candidateSockets.push(sock);
    candidateCount += 1;

    const drop = (closeCode) => {
      detachSocket(sock);
      candidateSockets = candidateSockets.filter((other) => other !== sock);
      lastCandidateCloseCode = closeCode;
      if (!candidateSockets.length && !isRelayPending) handleConnectionLost(closeCode);
    };

    sock.onopen = () => sendJson(sock, 'auth_token_start', { key_id: getTokenKeyId(key), nonce });
    sock.onclose = (event) => drop(event.code);
    sock.onmessage = (event) => {
      let msg = {};
      try { msg = JSON.parse(event.data) || {}; } catch (e) {}
      const result = answerTokenLogin(sock, key, nonce, pc, msg);
      if (result) {
        candidateSockets = candidateSockets.filter((other) => other !== sock);
        candidateSockets.forEach(detachSocket);
        candidateSockets = [];
        connectAttempt += 1;       // what the relay says now comes too late
        isRelayPending = false;
        setServer(sock.target.host, sock.target.proto);
        bindSocket(sock);
        isHostProven = result === 'proven';
        tokenRefusal = '';
        clearTimeout(connectTimer);
        connectTimer = setTimeout(handleConnectionLost, CONNECT_TIMEOUT_MS);
        return;
      }

      if (msg.type === 'auth_fail') {
        tokenRefusal = (msg.payload && msg.payload.message) || '저장된 컴퓨터 등록이 해제되었습니다.';
      } else if (msg.type === 'auth_required') {
        tokenRefusal = 'PC 프로그램이 이전 버전이라 저장된 연결을 사용할 수 없습니다.\n• PC의 PhonePC Remote를 최신 버전으로 업데이트해 주세요.\n• 그 전까지는 QR 코드나 비밀번호(PIN)로 연결할 수 있습니다.';
      }
      if (msg.type === 'auth_fail' || msg.type === 'auth_required') {
        refusedCount += 1;
        // An address that has not even connected by now is not waited for much longer
        clearTimeout(connectTimer);
        connectTimer = setTimeout(giveUpSilentCandidates, REFUSAL_GRACE_MS);
      }
      drop();
    };
  }

  function giveUpSilentCandidates() {
    const isOpen = (sock) => sock.readyState === WebSocket.OPEN;
    candidateSockets.filter((sock) => !isOpen(sock)).forEach(detachSocket);
    candidateSockets = candidateSockets.filter(isOpen);
    if (candidateSockets.length || isRelayPending) {
      connectTimer = setTimeout(handleConnectionLost, CONNECT_TIMEOUT_MS);
    } else {
      handleConnectionLost();
    }
  }

  // Makes sock the socket of this session
  function bindSocket(sock) {
    ws = sock;

    // A failed connection fires close too, so there is no separate onerror
    sock.onclose = (event) => {
      if (sock === ws) handleConnectionLost(event.code);
    };

    sock.onmessage = (event) => {
      if (sock !== ws) return;
      pingPendingSince = 0;

      if (event.data instanceof ArrayBuffer) {
        playAudioChunk(event.data);
        return;
      }

      try {
        const msg = JSON.parse(event.data);
        if (msg.type === 'auth_success') {
          handleAuthSuccess(msg.payload || {});
        } else if (msg.type === 'auth_fail') {
          handleAuthFail(msg.payload?.message || '인증에 실패했습니다.');
        } else if (msg.type === 'auth_required') {
          handleAuthFail('PC와의 로그인이 만료되었습니다. 다시 연결해 주세요.');
        } else if (msg.type === 'save_pc_success') {
          if (pendingSaveSocket === sock) handleSavePcSuccess(msg.payload || {});
        } else if (msg.type === 'save_pc_rejected') {
          if (pendingSaveSocket === sock) handleSavePcRejected(msg.payload?.message || 'PC에서 등록 승인이 거부되었습니다.');
        } else if (msg.type === 'stream_ended') {
          restartScreenStream();
        } else if (msg.type === 'host_addresses') {
          handleHostAddresses(msg.payload);
        } else if (msg.type === 'pong') {
          lastPongPingTime = msg.time;
          pingText.textContent = `${Date.now() - msg.time}ms`;
          checkStreamAlive(msg);
        }
      } catch (e) {}
    };
  }

  function handleConnectionLost(closeCode) {
    if (isSavePcModalOpen()) {
      showNotice('연결이 끊겨 PC 등록이 취소되었습니다. 다시 시도해 주세요.');
    }
    const refusal = tokenRefusal;
    // Somebody else may be using an old address of the PC, so one refusal is not the PC's answer
    // while another address stayed silent. It is when everybody refused, when the PC itself
    // ended the session just before (4001), or when it keeps happening.
    const isEveryoneRefusing = refusedCount >= candidateCount;
    refusedAttempts = refusal ? refusedAttempts + 1 : 0;
    tokenRefusal = '';
    closeSocket();

    if (refusal && (isEveryoneRefusing || tokenRetryUsed || refusedAttempts >= MAX_REFUSED_ATTEMPTS)) {
      handleAuthFail(refusal);
      return;
    }

    if (isSessionActive) {
      // 4001 = the PC ended this session (new PIN or ID, phone unregistered)
      if (closeCode === 4001) {
        if (!currentAuthToken || tokenRetryUsed) {
          handleAuthFail('PC에서 연결을 종료했습니다.\n• 비밀번호(PIN)나 ID가 바뀌었다면 새 번호로 다시 연결해 주세요.');
          return;
        }
        tokenRetryUsed = true;
        connectWebSocket();
        return;
      }
      reconnectTimer = setTimeout(connectWebSocket, reconnectDelay);
      reconnectDelay = Math.min(reconnectDelay * 1.7, RECONNECT_MAX_MS);
      return;
    }

    if (currentAuthToken) {
      showAuthError('저장된 PC에 연결하지 못했습니다.\n• PC가 켜져 있고 PhonePC Remote가 실행 중인지 확인하세요.\n• PC 프로그램이 방금 다시 시작되었다면 몇 분 뒤에 다시 시도해 주세요. 새 인터넷 주소가 열리면 자동으로 찾습니다.\n• 계속 안 되면 PC와 같은 Wi-Fi에 연결하거나, PC 화면의 QR 코드를 한 번 스캔하세요.'
        + (refusal ? '\n• 응답한 PC는 이 스마트폰의 등록을 찾지 못했습니다. PC에서 등록을 해제했다면 QR 코드로 연결한 뒤 [PC 저장]을 다시 눌러 주세요.' : ''));
      return;
    }
    const target = getServerAddress();
    // A tunnel address that is only seconds old is not served yet, and the phone's network
    // then remembers for about a minute that it does not exist
    const tunnelHint = guessProto(target.host) === 'https:'
      ? '\n• PC 프로그램을 방금 켰다면 인터넷 주소가 열릴 때까지 몇 분 걸릴 수 있습니다. PC 창에 인터넷 주소가 표시된 뒤 QR 코드를 다시 스캔하세요.'
      : '';
    showAuthError(`PC에 연결할 수 없습니다 (${target.host}).\n• PC 프로그램이 켜져 있는지 확인하세요.${tunnelHint}\n• 같은 Wi-Fi인 경우 PC 주소(예: 192.168.0.2:8080)를 입력하세요.\n• PC 화면의 QR 코드를 스캔하면 주소가 자동 입력됩니다.`);
  }

  // Single entry point for every login. The credentials given here go to the given host only.
  function startLogin({ id = '', pin = '', token = '', host = '', proto = '' }) {
    // Back to the login screen first, or a failed login would leave the user on the old controller
    if (isSessionActive) endSession();
    forgetSessionLogin();

    // A token never goes to whatever address was used last
    if (host || token) setServer(host, proto);
    currentId = id;
    currentPin = pin;
    currentAuthToken = token;
    reconnectDelay = RECONNECT_MIN_MS;
    refusedAttempts = 0;
    tokenRetryUsed = false;
    inputPartnerId.value = formatPartnerId(id);
    inputPin.value = pin;

    if (!getServerAddress().host) {
      closeSocket();
      showAuthError('PC 주소를 입력하거나, 위의 [📷 PC 화면의 QR 코드 스캔]을 눌러 연결하세요.');
      return;
    }
    authError.classList.add('hidden');
    connectWebSocket();
  }

  function showAuthError(text) {
    authError.textContent = text;
    authError.classList.remove('hidden');
  }

  function handleAuthSuccess(payload = {}) {
    clearTimeout(connectTimer);
    isAuthenticated = true;
    isSessionActive = true;
    tokenRetryUsed = false;
    refusedAttempts = 0;
    relayReuseMs = RELAY_REUSE_START_MS;
    reconnectDelay = RECONNECT_MIN_MS;
    streamToken = payload.stream_token || '';

    connDot.className = 'dot green';
    connText.textContent = '연결됨';
    authError.classList.add('hidden');
    authScreen.classList.add('hidden');
    controllerScreen.classList.remove('hidden');
    startPingInterval();

    applyControllerOrientation();

    startScreenStream();
    sendPayload('screen_quality', { preset: currentQuality });
    // Some hosts subscribe every phone to audio, others forget it after a reconnect
    sendPayload('audio_enable', { enabled: isAudioEnabled && !isPageHidden });
    setTimeout(hideTouchpadHint, 2500);

    const { host, proto } = getServerAddress();
    storageSet('phonepc_last_host', host);
    storageSet('phonepc_last_proto', proto);
    if (!currentAuthToken) storageSet('phonepc_last_id', currentId);
    hostAddresses = payload.addresses || null;
    syncSavedPcRecord(payload, host, proto);

    checkAppVersion();
    vibrate(40);

    // Update PC Save button appearance in top bar
    updateSavePcButtonUI();

    // Auto-save PC if requested and not already authenticated by token
    if (checkAutoSavePc && checkAutoSavePc.checked && !currentAuthToken) {
      // Ask once only, not again after every reconnect
      checkAutoSavePc.checked = false;
      setTimeout(requestSavePc, 700);
    }
  }

  // Leaves the controller and drops everything that belongs to this login
  function endSession() {
    if (isAudioEnabled) toggleAudio(false);
    closeSocket();
    isSessionActive = false;
    currentPin = '';
    currentAuthToken = '';
    hostAddresses = null;
    sessionRecordToken = '';
    forgetSessionLogin();
    stopScreenStream();
    closeSettings();
    controllerScreen.classList.add('hidden');
    authScreen.classList.remove('hidden');
    lockPortrait();
    renderSavedPcs();
  }

  function handleAuthFail(errMsg) {
    endSession();
    showAuthError(errMsg);
    vibrate([40, 60, 40]);
  }

  let pingTimer = null;
  let lastPingTickTime = 0;
  let pingPendingSince = 0;   // oldest ping without any message after it
  let lastPongPingTime = 0;   // send time of the last ping the PC answered

  function sendPing() {
    const now = Date.now();
    if (!pingPendingSince) pingPendingSince = now;
    sendPayload('ping', { time: now });
    return now;
  }

  function startPingInterval() {
    stopPingInterval();
    lastPingTickTime = Date.now();
    pingTimer = setInterval(() => {
      const now = Date.now();
      // Time in which this page was frozen (sleep, alert window) does not count as silence of the PC
      const wasFrozen = now - lastPingTickTime > 6000;
      lastPingTickTime = now;
      if (wasFrozen || isSavePcModalOpen()) pingPendingSince = 0;

      if (pingPendingSince && now - pingPendingSince > 12000) {
        console.warn('[Ping] No message received from PC in 12s. Half-open socket detected, reconnecting...');
        connectWebSocket();
        return;
      }
      sendPing();
    }, 2500);
  }

  function stopPingInterval() {
    if (pingTimer) clearInterval(pingTimer);
    pingTimer = null;
    pingPendingSince = 0;
  }

  // Returns false when the message could not be sent
  function sendPayload(type, payload = {}) {
    if (!isAuthenticated || !ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify({ type, payload }));
    return true;
  }

  // --------------------------------------------------------------------------
  // Auth Form & Disconnect
  // --------------------------------------------------------------------------
  authForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const id = inputPartnerId.value;
    const pin = inputPin.value;
    const typedHost = inputServerHost ? inputServerHost.value.trim() : '';
    const host = typedHost.replace(/^https?:\/\//i, '').replace(/[/?#].*$/, '');

    if (!host && !location.host) {
      showAuthError('PC 주소를 입력하거나, 위의 [📷 PC 화면의 QR 코드 스캔]을 눌러 연결하세요.');
      return;
    }
    if (host && !HOST_PATTERN.test(host)) {
      showAuthError('PC 주소 형식이 올바르지 않습니다. 예: 192.168.0.2:8080 또는 xxx.trycloudflare.com');
      return;
    }

    if (!id || !pin) {
      showAuthError('파트너 ID와 비밀번호를 모두 입력해 주세요.');
      return;
    }
    const target = makeConnectTarget(id, pin);
    if (!target) {
      showAuthError('파트너 ID는 숫자 9자리, 비밀번호는 숫자 4~8자리로 입력해 주세요.');
      return;
    }

    if (host) {
      const typedProto = cleanProto(typedHost.split('//')[0]);
      setServer(host, typedProto || (host === serverHost && serverProtocol) || guessProto(host));
    } else {
      setServer('', '');
    }
    startLogin({ id: target.id, pin: target.pin });
  });

  inputPartnerId.addEventListener('input', (e) => {
    let val = e.target.value.replace(/\D/g, '');
    if (val.length > 9) val = val.slice(0, 9);
    if (val.length > 6) {
      val = `${val.slice(0, 3)} ${val.slice(3, 6)} ${val.slice(6)}`;
    } else if (val.length > 3) {
      val = `${val.slice(0, 3)} ${val.slice(3)}`;
    }
    e.target.value = val;
  });

  btnDisconnect.addEventListener('click', () => {
    if (confirm('원격 제어를 종료하고 연결을 해제하시겠습니까?')) {
      try {
        sessionStorage.setItem('phonepc_manual_disconnect', '1');
      } catch (e) {}
      endSession();
    }
  });

  // --------------------------------------------------------------------------
  // Camera QR Code Scanner (Live Video + Photo Fallback)
  // --------------------------------------------------------------------------
  const qrFileInput = document.getElementById('qr-file-input');
  const btnCameraFallback = document.getElementById('btn-camera-fallback');
  const scannerStatusText = document.getElementById('scanner-status-text');
  const btnToggleCameraFit = document.getElementById('btn-toggle-camera-fit');
  let isCameraContain = false;
  let scanSession = 0;   // changes whenever the scanner opens or closes

  // The Android app can only offer existing photos here, a browser opens the camera app
  const photoButtonName = isNativeApp ? '사진에서 QR 선택' : '카메라 앱으로 직접 촬영';
  if (isNativeApp && btnCameraFallback) {
    btnCameraFallback.textContent = `🖼️ ${photoButtonName}`;
  }

  if (btnToggleCameraFit) {
    btnToggleCameraFit.addEventListener('click', () => {
      isCameraContain = !isCameraContain;
      if (isCameraContain) {
        qrVideo.style.objectFit = 'contain';
        btnToggleCameraFit.textContent = '🔍 확대';
      } else {
        qrVideo.style.objectFit = 'cover';
        btnToggleCameraFit.textContent = '📐 비율';
      }
      vibrate(15);
    });
  }

  async function startCameraScanner() {
    stopCameraScanner();
    const session = ++scanSession;
    cameraModal.classList.remove('hidden');
    isScanningQr = true;
    if (scannerStatusText) scannerStatusText.textContent = '카메라를 준비하고 있습니다...';

    // 1. In Android native app: request camera permission if not yet granted
    if (window.AndroidBridge && window.AndroidBridge.requestCameraPermission) {
      if (window.AndroidBridge.hasCameraPermission && !window.AndroidBridge.hasCameraPermission()) {
        window.onCameraPermissionGranted = startCameraScanner;
        window.onCameraPermissionDenied = handleCameraDenied;
        window.AndroidBridge.requestCameraPermission();
        return;
      }
    }

    // 2. Check if getUserMedia is supported
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (scannerStatusText) {
        scannerStatusText.textContent = `웹 브라우저 보안 정책으로 실시간 카메라가 지원되지 않습니다. 아래 [${photoButtonName}] 버튼을 눌러주세요.`;
      }
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          facingMode: { ideal: 'environment' },
          width: { ideal: 1280 },
          height: { ideal: 720 }
        }
      });
      if (session !== scanSession) {
        // Closed while the camera was starting
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      cameraStream = stream;
      qrVideo.srcObject = cameraStream;
      qrVideo.style.objectFit = isCameraContain ? 'contain' : 'cover';
      qrVideo.setAttribute('playsinline', 'true');
      qrVideo.setAttribute('autoplay', 'true');
      qrVideo.setAttribute('muted', 'true');
      await qrVideo.play();
      if (session !== scanSession) return;
      if (scannerStatusText) scannerStatusText.textContent = 'QR 코드가 사각형 안에 들어오면 자동으로 인식됩니다.';
      scanQrFrame(session);
    } catch (err) {
      if (session !== scanSession) return;
      console.warn('getUserMedia error:', err);
      if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
        handleCameraDenied();
      } else {
        if (scannerStatusText) {
          scannerStatusText.textContent = `카메라 실행 실패. 아래 [${photoButtonName}] 버튼을 눌러주세요.`;
        }
      }
    }
  }

  function handleCameraDenied() {
    if (scannerStatusText) {
      scannerStatusText.textContent = `카메라 접근 권한이 필요합니다. 아래 [${photoButtonName}]을 이용하시거나 설정에서 권한을 허용해 주세요.`;
    }
    if (window.AndroidBridge && window.AndroidBridge.openAppSettings) {
      if (confirm('카메라 권한이 거부되었습니다. 앱 설정으로 이동하여 카메라 권한을 켜시겠습니까?')) {
        // Nothing restarts the scanner after the settings screen, so do not leave it open
        stopCameraScanner();
        window.AndroidBridge.openAppSettings();
      }
    }
  }

  function stopCameraScanner() {
    isScanningQr = false;
    scanSession++;
    window.onCameraPermissionGranted = null;
    window.onCameraPermissionDenied = null;
    if (cameraStream) {
      cameraStream.getTracks().forEach((track) => track.stop());
      cameraStream = null;
    }
    if (qrVideo) {
      qrVideo.srcObject = null;
    }
    cameraModal.classList.add('hidden');
  }

  // Decoding time grows with the pixel count, so shrink the picture first
  function decodeQr(source, width, height, maxSide, inversionAttempts) {
    if (!window.jsQR || !width || !height) return '';
    const scale = Math.min(1, maxSide / Math.max(width, height));
    const canvas = qrCanvas;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
    const imageData = ctx.getImageData(0, 0, canvas.width, canvas.height);
    const code = window.jsQR(imageData.data, imageData.width, imageData.height, { inversionAttempts });
    return (code && code.data) || '';
  }

  function scanQrFrame(session) {
    if (session !== scanSession) return;

    if (qrVideo.readyState === qrVideo.HAVE_ENOUGH_DATA) {
      const data = decodeQr(qrVideo, qrVideo.videoWidth, qrVideo.videoHeight, 640, 'dontInvert');
      if (data) {
        vibrate(40);
        stopCameraScanner();
        handleScannedData(data);
        return;
      }
    }

    setTimeout(() => scanQrFrame(session), 120);
  }

  function handleQrFileSelected(e) {
    const file = e.target.files && e.target.files[0];
    if (!file) return;

    if (scannerStatusText) scannerStatusText.textContent = '사진에서 QR 코드를 분석 중...';
    const showNotFound = () => {
      if (scannerStatusText) {
        scannerStatusText.textContent = 'QR 코드를 찾지 못했습니다. 다시 촬영해 주세요.';
      }
      alert('QR 코드를 인식하지 못했습니다. QR 코드가 선명하게 나오도록 다시 촬영해 주세요.');
    };
    const reader = new FileReader();
    reader.onload = function (evt) {
      const img = new Image();
      img.onload = function () {
        const data = decodeQr(img, img.width, img.height, 1200, 'attemptBoth');
        if (data) {
          vibrate(40);
          stopCameraScanner();
          handleScannedData(data);
          return;
        }
        showNotFound();
      };
      img.onerror = showNotFound;
      img.src = evt.target.result;
    };
    reader.onerror = showNotFound;
    reader.readAsDataURL(file);
    e.target.value = '';
  }

  // The user scanned this code inside the app, so an unknown host needs no extra question
  function handleScannedData(dataStr) {
    const target = parseConnectText(dataStr);
    if (target) {
      startLogin(target);
    } else {
      alert('올바른 PhonePC Remote QR 코드가 아닙니다: ' + dataStr);
    }
  }

  btnOpenScanner.addEventListener('click', startCameraScanner);
  btnCloseScanner.addEventListener('click', stopCameraScanner);
  if (btnCameraFallback && qrFileInput) {
    btnCameraFallback.addEventListener('click', () => qrFileInput.click());
    qrFileInput.addEventListener('change', handleQrFileSelected);
  }

  // --------------------------------------------------------------------------
  // Auto-Connect from URL parameters or LocalStorage & App Deep Linking
  // --------------------------------------------------------------------------
  const SESSION_LOGIN_KEY = 'phonepc_session_login';

  function forgetSessionLogin() {
    try { sessionStorage.removeItem(SESSION_LOGIN_KEY); } catch (e) {}
  }

  function readSessionLogin() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(SESSION_LOGIN_KEY)) || {};
      return makeConnectTarget(saved.id, saved.pin, saved.host, saved.proto);
    } catch (e) {
      return null;
    }
  }

  function loginFromUrl(target) {
    startLogin(target);
    // The PIN is removed from the address bar below, this copy lets a page reload connect again
    try { sessionStorage.setItem(SESSION_LOGIN_KEY, JSON.stringify(target)); } catch (e) {}
  }

  function checkUrlAutoConnect() {
    const params = new URLSearchParams(window.location.search);
    const isWebPage = /^https?:$/.test(location.protocol);
    const linkTarget = makeConnectTarget(params.get('id'), params.get('pin'), params.get('host'), params.get('proto'));
    // The QR code of a PC opens that PC's own page and names no host
    if (linkTarget && !linkTarget.host && isWebPage) {
      linkTarget.host = location.host;
      linkTarget.proto = location.protocol;
    }

    // Configure open-in-app banner and deep link intent for mobile browsers
    setupAppLauncher(linkTarget);

    // Keep the PIN out of the browser history
    if (isWebPage && (params.has('id') || params.has('pin'))) {
      history.replaceState(null, '', location.pathname);
    }

    const savedPcs = getSavedPcs().filter((p) => p.token);
    const onlySavedPc = savedPcs.length === 1 ? savedPcs[0] : null;

    // Android opened the app again with an old link, whose address and PIN may be out of date
    if (params.get('restored') === '1') {
      const savedPc = savedPcs.find((p) => linkTarget && isHostOfPc(p, linkTarget.host)) || onlySavedPc;
      if (savedPc) {
        connectWithSavedPc(savedPc);
        return;
      }
    }

    if (linkTarget && confirmTarget(linkTarget)) {
      loginFromUrl(linkTarget);
      return;
    }

    const sessionLogin = isWebPage ? readSessionLogin() : null;
    if (sessionLogin) {
      loginFromUrl(sessionLogin);
      return;
    }

    // Check if user explicitly clicked disconnect in this session
    let isManualDisconnect = false;
    try {
      isManualDisconnect = sessionStorage.getItem('phonepc_manual_disconnect') === '1';
    } catch (e) {}

    if (!isManualDisconnect) {
      // A web page connects by itself only to the PC that serves it, the app to its only saved PC
      const matched = isWebPage ? savedPcs.find((p) => !p.host || p.host === location.host) : onlySavedPc;
      if (matched) {
        console.log('[AutoConnect] 등록된 컴퓨터 발견! 토큰으로 즉시 자동 연결합니다...');
        connectWithSavedPc(matched);
        return;
      }
    }

    const lastId = storageGet('phonepc_last_id');
    if (lastId && inputPartnerId) {
      inputPartnerId.value = formatPartnerId(lastId.replace(/\D/g, ''));
    }
    // Note: Do NOT prefill inputPin with stale expired PIN
  }

  // --------------------------------------------------------------------------
  // Mobile Browser to Native App Launcher & Intent Dispatcher
  // --------------------------------------------------------------------------
  function setupAppLauncher(linkTarget) {
    if (isNativeApp) {
      if (openInAppBanner) openInAppBanner.classList.add('hidden');
      return;
    }

    const isAndroid = /Android/i.test(navigator.userAgent);
    if (!isAndroid || !openInAppBanner) {
      return;
    }

    const targetHost = (linkTarget && linkTarget.host) || location.host || serverHost;
    const targetProto = ((linkTarget && linkTarget.proto) || location.protocol).replace(':', '');
    const cleanId = linkTarget ? linkTarget.id : '';
    const cleanPin = linkTarget ? linkTarget.pin : '';

    // Construct Android Chrome Intent URL
    // When clicked or navigated, Chrome automatically hands off to com.phonepc.remote if installed
    const buildIntentUrl = (extras) => `intent://connect?id=${encodeURIComponent(cleanId)}&pin=${encodeURIComponent(cleanPin)}&host=${encodeURIComponent(targetHost)}&proto=${encodeURIComponent(targetProto)}#Intent;scheme=phonepc;package=com.phonepc.remote;${extras}end`;
    const intentUrl = buildIntentUrl('');

    if (btnOpenInApp) {
      // Only for a real tap: on the automatic attempt below Chrome would start the APK download by itself
      const apkUrl = `${location.origin}/download/apk`;
      btnOpenInApp.href = buildIntentUrl(`S.browser_fallback_url=${encodeURIComponent(apkUrl)};`);
    }

    // Show the banner so the user can easily tap to open in app or download APK
    openInAppBanner.classList.remove('hidden');

    // If opened via QR scan with valid ID & PIN, automatically trigger intent to launch the native app!
    if (cleanId && cleanPin) {
      try {
        const attemptKey = `phonepc_intent_attempt_${cleanId}_${cleanPin}`;
        if (!sessionStorage.getItem(attemptKey)) {
          sessionStorage.setItem(attemptKey, '1');
          console.log('[AppLauncher] Auto-dispatching intent to open native app');
          setTimeout(() => {
            window.location.href = intentUrl;
          }, 150);
        }
      } catch (e) {
        console.warn('[AppLauncher] Auto intent trigger error:', e);
      }
    }
  }

  // --------------------------------------------------------------------------
  // Deep Link handler exposed to Android Native Bridge
  // --------------------------------------------------------------------------
  // Always returns true: a link that is not usable is ignored and must not reload the page
  window.handleDeepLinkConnect = function(id, pin, host, proto) {
    const target = makeConnectTarget(id, pin, host, proto);
    if (target) {
      // confirm() blocks, so answer the native side first
      setTimeout(() => {
        if (confirmTarget(target)) startLogin(target);
      }, 0);
    }
    return true;
  };

  // Android Back button. Returns true when the page handled it.
  window.handleNativeBack = function() {
    if (!cameraModal.classList.contains('hidden')) {
      stopCameraScanner();
    } else if (isSavePcModalOpen()) {
      cancelSavePc();
    } else if (!isSessionActive) {
      return false;
    } else if (!settingsModal.classList.contains('hidden')) {
      closeSettings();
    } else if (isRadialOpen) {
      toggleRadialMenu(false);
    } else if (isKbOpen) {
      toggleKeyboard(false);
    } else if (isScrollOpen) {
      toggleScrollPanel(false);
    } else {
      setTimeout(() => btnDisconnect.click(), 0);
    }
    return true;
  };

  // --------------------------------------------------------------------------
  // Saved PCs & Passwordless Instant Connection
  // --------------------------------------------------------------------------
  let deviceId = storageGet('phonepc_device_id');
  function getOrCreateDeviceId() {
    if (!deviceId) {
      deviceId = 'dev_' + Math.random().toString(36).substring(2, 10) + Date.now().toString(36);
      storageSet('phonepc_device_id', deviceId);
    }
    return deviceId;
  }

  function getSavedPcs() {
    try {
      const list = JSON.parse(storageGet('phonepc_saved_pcs'));
      return Array.isArray(list) ? list.filter(Boolean) : [];
    } catch (e) {
      return [];
    }
  }

  function savePcRecord(pcRecord) {
    const list = getSavedPcs().filter((p) => p.token !== pcRecord.token && p.id !== pcRecord.id);
    list.unshift(pcRecord);
    storageSet('phonepc_saved_pcs', JSON.stringify(list));
    renderSavedPcs();
  }

  // Older versions stored 'file:' as protocol
  function getSavedPcProto(pc) {
    return cleanProto(pc.proto) || guessProto(pc.host);
  }

  function isHostOfPc(pc, host) {
    return !!host && (pc.host === host || pc.tunnel === host || pc.lan === host);
  }

  // Stores where the PC says it can be reached: its address on the Wi-Fi and its internet address.
  // One of them usually still works after the other has changed. An empty value (tunnel restarting,
  // no network for a moment) keeps the old address: trying a dead one costs nothing.
  function setPcAddresses(pc, addresses) {
    if (!addresses || typeof addresses !== 'object') return;
    ['lan', 'tunnel'].forEach((kind) => {
      const value = addresses[kind];
      if (value && typeof value === 'string' && HOST_PATTERN.test(value)) pc[kind] = value;
    });
  }

  // Moves a saved PC to the address of this session. Only for a PC that proved that it knows the token.
  function movePcRecord(token, payload, host, proto) {
    const list = getSavedPcs();
    const pc = list.find((p) => p.token === token);
    if (!pc) return;
    pc.host = host;
    pc.proto = proto;
    pc.proven = true;
    pc.id = payload.pc_id || currentId || pc.id;
    if (payload.pc_name) pc.name = payload.pc_name;
    setPcAddresses(pc, hostAddresses);
    sessionRecordToken = token;
    storageSet('phonepc_saved_pcs', JSON.stringify(list));
  }

  // Called after every login. Neither the ID (printed in every QR code) nor anything else the PC
  // merely says shows which PC answered: only its proof that it knows a saved token does.
  function syncSavedPcRecord(payload, host, proto) {
    sessionRecordToken = '';
    if (currentAuthToken) {
      if (isHostProven) movePcRecord(currentAuthToken, payload, host, proto);
      return;
    }
    // Login with PIN or QR code: this is how the user repairs a saved PC whose addresses are all gone.
    // The proof is asked for on sockets of their own, because a refusal would end this login.
    const sock = ws;
    getSavedPcs().filter((p) => p.token).forEach((pc) => {
      checkHostKnowsToken({ host, proto }, pc.token, () => {
        if (sock !== ws || !isAuthenticated) return;
        movePcRecord(pc.token, payload, host, proto);
        updateSavePcButtonUI();
      });
    });
  }

  // The PC got a new address while this phone is connected
  function handleHostAddresses(addresses) {
    hostAddresses = addresses || null;
    if (!sessionRecordToken) return;
    const list = getSavedPcs();
    const pc = list.find((p) => p.token === sessionRecordToken);
    if (!pc) return;
    setPcAddresses(pc, addresses);
    storageSet('phonepc_saved_pcs', JSON.stringify(list));
  }

  function deleteSavedPc(pc) {
    if (confirm('저장된 컴퓨터를 목록에서 삭제하시겠습니까?')) {
      const list = getSavedPcs().filter((p) => (pc.token ? p.token !== pc.token : p.id !== pc.id));
      storageSet('phonepc_saved_pcs', JSON.stringify(list));
      renderSavedPcs();
      if (pc.token && pc.token === currentAuthToken) endSession(); // a connect attempt may be running
      forgetPcOnHost(pc);
    }
  }

  // Best effort: also cancel the registration on the PC, over sockets of its own
  function forgetPcOnHost(pc) {
    if (!pc.token) return;
    const key = makeTokenKey(pc.token);
    const isSecure = getSavedPcProto(pc) === 'https:' || location.protocol === 'https:';
    const first = { host: pc.host || location.host, proto: isSecure ? 'https:' : 'http:' };
    const socks = getPcTargets(pc, first).map(openSocket).filter(Boolean);
    let openCount = socks.length;
    let wasRefused = false;   // a PC answered that it does not know this phone (any more)
    let isFinished = false;

    const finish = (isDone) => {
      if (isFinished) return;
      isFinished = true;
      clearTimeout(timer);
      socks.forEach(detachSocket);
      if (!isDone) showNotice('PC에 연결하지 못해 PC 쪽의 기기 등록은 그대로 남아 있습니다.');
    };
    const timer = setTimeout(() => finish(wasRefused), CONNECT_TIMEOUT_MS);
    if (!openCount) finish(false);

    socks.forEach((sock) => {
      const nonce = makeNonce();
      let isLoginSent = false;   // this socket showed that it is the PC, and got our login
      const drop = () => {
        detachSocket(sock);
        openCount -= 1;
        if (!openCount) finish(wasRefused);
      };
      sock.onopen = () => sendJson(sock, 'auth_token_start', { key_id: getTokenKeyId(key), nonce });
      sock.onclose = drop;
      sock.onmessage = (event) => {
        let msg = {};
        try { msg = JSON.parse(event.data) || {}; } catch (e) {}
        if (isLoginSent && msg.type === 'auth_success') {
          sendJson(sock, 'forget_pc');
          finish(true);
        } else if (!isLoginSent && answerTokenLogin(sock, key, nonce, pc, msg)) {
          isLoginSent = true;
        } else {
          wasRefused = wasRefused || msg.type === 'auth_fail';
          drop();
        }
      };
    });
  }

  function escapeHtml(str) {
    return String(str || '').replace(/[&<>"']/g, function (m) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m];
    });
  }

  function renderSavedPcs() {
    if (!savedPcsContainer || !savedPcsList) return;

    const saved = getSavedPcs();
    savedPcsContainer.classList.remove('hidden');
    savedPcsList.innerHTML = '';

    if (saved.length === 0) {
      savedPcsList.innerHTML = `
        <div class="saved-pcs-empty">
          <div class="empty-icon">💡</div>
          <div class="empty-title">등록된 컴퓨터가 없습니다</div>
          <div class="empty-sub">PC에 연결된 후 상단바의 <strong>[💾 PC 저장]</strong> 버튼을 누르면, 다음부터 비밀번호나 QR 없이 즉시 연결할 수 있습니다.</div>
        </div>
      `;
      return;
    }

    saved.forEach((pc) => {
      const item = document.createElement('div');
      item.className = 'saved-pc-item';

      const formattedId = pc.id && pc.id.length === 9
        ? `${pc.id.slice(0, 3)} ${pc.id.slice(3, 6)} ${pc.id.slice(6)}`
        : (pc.id || '');

      item.innerHTML = `
        <div class="saved-pc-info">
          <div class="saved-pc-name">🖥️ ${escapeHtml(pc.name || '내 컴퓨터')}</div>
          <div class="saved-pc-id">
            <span class="badge-pw-free">⚡ 비번/QR 불필요</span>
            ${pc.host ? '<span class="pc-host-tag">' + escapeHtml(pc.host) + '</span>' : ''}
          </div>
        </div>
        <div class="saved-pc-actions">
          <button type="button" class="btn-saved-connect" title="비밀번호 없이 즉시 연결">🚀 즉시 연결</button>
          <button type="button" class="btn-saved-delete" title="저장 삭제">🗑️</button>
        </div>
      `;

      item.querySelector('.btn-saved-connect').addEventListener('click', () => {
        vibrate(20);
        connectWithSavedPc(pc);
      });

      item.querySelector('.btn-saved-delete').addEventListener('click', (e) => {
        e.stopPropagation();
        deleteSavedPc(pc);
      });

      savedPcsList.appendChild(item);
    });
  }

  function connectWithSavedPc(pc) {
    try {
      if (sessionStorage) sessionStorage.removeItem('phonepc_manual_disconnect');
    } catch (e) {}

    // Every address this PC was seen at is tried (connectWebSocket). If all are gone, a PIN login repairs it (syncSavedPcRecord).
    startLogin({
      id: pc.id || '',
      token: pc.token || '',
      host: pc.host || location.host,
      proto: pc.host ? getSavedPcProto(pc) : location.protocol
    });
  }

  function updateSavePcButtonUI() {
    const savedList = getSavedPcs();
    // A record with the same ID but an old address cannot connect any more, so it does not count as saved
    const { host } = getServerAddress();
    const isAlreadySaved = !!(currentAuthToken || savedList.some((p) => p.token && p.id === currentId && p.host === host));
    if (btnSavePc) {
      if (isAlreadySaved) {
        btnSavePc.classList.remove('btn-save-highlight');
        btnSavePc.classList.add('active');
        const label = btnSavePc.querySelector('.toggle-label');
        if (label) label.textContent = '저장됨';
        const icon = btnSavePc.querySelector('.icon');
        if (icon) icon.textContent = '✅';
        btnSavePc.title = '이 PC는 이미 등록되어 있습니다 (비밀번호 없이 즉시 연결)';
      } else {
        btnSavePc.classList.add('btn-save-highlight');
        btnSavePc.classList.remove('active');
        const label = btnSavePc.querySelector('.toggle-label');
        if (label) label.textContent = 'PC 저장';
        const icon = btnSavePc.querySelector('.icon');
        if (icon) icon.textContent = '💾';
        btnSavePc.title = '이 컴퓨터를 등록 (다음부터 비번/QR 없이 원클릭 즉시 연결)';
      }
    }
  }

  let savePcTimeoutTimer = null;
  let pendingSaveSocket = null;   // socket that sent request_save_pc and still waits for the answer

  function isSavePcModalOpen() {
    return !!savePcModal && !savePcModal.classList.contains('hidden');
  }

  function closeSavePcModal() {
    clearTimeout(savePcTimeoutTimer);
    pendingSaveSocket = null;
    if (savePcModal) {
      savePcModal.classList.add('hidden');
    }
  }

  function requestSavePc() {
    if (!isAuthenticated || isSavePcModalOpen()) return;

    if (currentAuthToken) {
      alert('이미 이 컴퓨터가 "저장된 컴퓨터"로 등록되어 있습니다.\n\n다음 접속부터 비밀번호나 QR 없이 즉시 연결됩니다.');
      return;
    }

    let devName = '내 스마트폰';
    if (navigator.userAgent.includes('Android')) devName = '안드로이드폰';
    else if (navigator.userAgent.includes('iPhone')) devName = '아이폰';

    const isSent = sendPayload('request_save_pc', {
      device_id: getOrCreateDeviceId(),
      device_name: devName
    });
    if (!isSent) return;
    pendingSaveSocket = ws;

    // 1. Temporarily pause mirroring/sharing
    stopScreenStream();

    // 2. Open confirmation modal on phone
    if (savePcModal) {
      savePcModal.classList.remove('hidden');
    }

    // Close settings modal if open
    closeSettings();

    savePcTimeoutTimer = setTimeout(() => {
      cancelSavePc();
      alert('PC에서 본인 확인 응답 시간이 초과되었습니다.\nPC 화면에 확인 창이 나타나지 않은 경우 PC 호스트를 확인해 주세요.');
    }, 65000);

    vibrate(30);
  }

  function cancelSavePc() {
    // Closes the confirmation window on the PC, or it would keep blocking input
    if (pendingSaveSocket) sendPayload('cancel_save_pc');
    closeSavePcModal();
    // Resume screen mirroring
    restartScreenStream();
  }

  function handleSavePcSuccess(payload) {
    if (!payload.token) {
      handleSavePcRejected();
      return;
    }
    closeSavePcModal();

    // Resume screen streaming
    restartScreenStream();

    const pcName = payload.pc_name || '내 컴퓨터';
    const { host, proto } = getServerAddress();

    currentAuthToken = payload.token;

    savePcRecord({
      id: payload.pc_id || currentId,
      name: pcName,
      token: payload.token,
      host,
      proto,
      lan: '',
      tunnel: '',
      proven: !!streamToken,   // registered by a PC program that has the login without sending the token
      savedAt: Date.now()
    });
    sessionRecordToken = payload.token;
    handleHostAddresses(hostAddresses);

    updateSavePcButtonUI();
    vibrate([50, 100, 50]);
    alert(`🎉 '${pcName}' 등록이 완료되었습니다!\n\n이제 앱 첫 화면의 [저장된 컴퓨터] 목록에서 비밀번호나 QR 없이 원클릭으로 즉시 연결할 수 있습니다.`);
  }

  function handleSavePcRejected(reason) {
    closeSavePcModal();

    // Resume screen streaming
    restartScreenStream();

    vibrate([40, 80, 40]);
    alert(reason || 'PC에서 컴퓨터 등록 승인이 거부되었습니다.');
  }

  if (btnSavePc) btnSavePc.addEventListener('click', requestSavePc);
  if (btnSettingsSavePc) btnSettingsSavePc.addEventListener('click', requestSavePc);
  if (btnCancelSavePc) btnCancelSavePc.addEventListener('click', cancelSavePc);

  // --------------------------------------------------------------------------
  // Click & Drag Mode Management
  // --------------------------------------------------------------------------
  function setClickMode(mode) {
    clickMode = mode;
    if (mode === 'left') {
      btnToggleLClick.classList.add('active');
      btnToggleRClick.classList.remove('active');
    } else {
      btnToggleLClick.classList.remove('active');
      btnToggleRClick.classList.add('active');
    }
    vibrate(15);
  }

  function toggleDragMode(forceState) {
    if (typeof forceState === 'boolean') {
      dragMode = forceState;
    } else {
      dragMode = !dragMode;
    }

    if (dragMode) {
      btnToggleDrag.classList.add('active');
      radialBtnDrag.classList.add('active');
      dragStatusBadge.textContent = 'ON';
      vibrate([20, 40, 20]);
    } else {
      btnToggleDrag.classList.remove('active');
      radialBtnDrag.classList.remove('active');
      dragStatusBadge.textContent = 'OFF';
      releaseDragButton();
      vibrate(15);
    }
  }

  function releaseDragButton() {
    if (!isDraggingNow) return;
    sendPayload('mouse_click', { button: dragButton, action: 'up' });
    isDraggingNow = false;
  }

  // The phone is about to lose the touches or the connection: nothing may stay pressed on the PC
  function releaseAllInputs() {
    releaseDragButton();
    gesture.isCancelled = true;
    isKbDragging = false;
    releaseAllKeyboardKeys();
  }

  btnToggleLClick.addEventListener('click', () => setClickMode('left'));
  btnToggleRClick.addEventListener('click', () => setClickMode('right'));
  btnToggleDrag.addEventListener('click', () => toggleDragMode());

  // Screen stream & Touch mode toggles
  if (toggleScreenStream) {
    toggleScreenStream.addEventListener('click', () => {
      isScreenMirrorOn = !isScreenMirrorOn;
      if (isScreenMirrorOn) {
        toggleScreenStream.classList.add('active');
        screenViewport.classList.remove('hidden');
        hideTouchpadHint();
        startScreenStream();
      } else {
        toggleScreenStream.classList.remove('active');
        screenViewport.classList.add('hidden');
        stopScreenStream();
        if (touchpadHint) {
          touchpadHint.innerHTML = '<div class="hint-icon">🖥️</div><p class="hint-main">화면 공유 꺼짐</p><p class="hint-sub">상단의 [🖥️ 화면] 버튼을 누르면 다시 켜집니다</p>';
          touchpadHint.style.display = 'block';
          touchpadHint.style.opacity = '1';
          touchpadHint.style.pointerEvents = 'none';
        }
      }
      vibrate(15);
    });
  }

  if (toggleTouchMode) {
    toggleTouchMode.addEventListener('click', () => {
      touchMode = touchMode === 'direct' ? 'trackpad' : 'direct';
      const label = toggleTouchMode.querySelector('.toggle-label') || toggleTouchMode;
      const icon = toggleTouchMode.querySelector('.icon');
      if (touchMode === 'direct') {
        toggleTouchMode.classList.add('active');
        if (label) label.textContent = '직접터치';
        if (icon) icon.textContent = '🎯';
      } else {
        toggleTouchMode.classList.remove('active');
        if (label) label.textContent = '트랙패드';
        if (icon) icon.textContent = '🖱️';
      }
      vibrate(15);
    });
  }

  // --------------------------------------------------------------------------
  // Zoom Tool (Persistent Zoom: Stays zoomed when tool is OFF)
  // --------------------------------------------------------------------------
  function toggleZoom(forceState) {
    isZoomMode = typeof forceState === 'boolean' ? forceState : !isZoomMode;
    if (isZoomMode) {
      toggleZoomBtn.classList.add('active');
      // Release any active mouse drag immediately so it doesn't get stuck down on the PC
      releaseDragButton();
    } else {
      toggleZoomBtn.classList.remove('active');
    }
    isPanning = false;
    applyZoomTransform();
    vibrate(15);
  }

  function resetZoom() {
    zoomLevel = 1.0;
    zoomPanX = 0;
    zoomPanY = 0;
    applyZoomTransform();
    vibrate(20);
  }

  function applyZoomTransform() {
    if (zoomWrapper) {
      if (zoomLevel <= 1.01) {
        zoomWrapper.style.transform = 'none';
        zoomWrapper.style.transformOrigin = 'center center';
      } else {
        // translate() is applied before scale(), so its percentage grows with the zoom level
        const maxPanX = 50 * (zoomLevel - 1) / zoomLevel;
        const maxPanY = maxPanX;
        zoomPanX = Math.max(-maxPanX, Math.min(maxPanX, zoomPanX));
        zoomPanY = Math.max(-maxPanY, Math.min(maxPanY, zoomPanY));
        zoomWrapper.style.transformOrigin = '50% 50%';
        zoomWrapper.style.transform = `scale(${zoomLevel}) translate(${-zoomPanX}%, ${-zoomPanY}%)`;
      }
    }
    showZoomIndicator();
  }

  function showZoomIndicator() {
    let indicator = document.getElementById('zoom-indicator');
    if (!indicator) {
      indicator = document.createElement('div');
      indicator.id = 'zoom-indicator';
      indicator.title = '탭하여 1x 원래 크기로 리셋';
      indicator.addEventListener('click', (e) => {
        e.stopPropagation();
        resetZoom();
      });
      // A tap on the badge must not click on the PC as well
      ['touchstart', 'touchmove', 'touchend', 'touchcancel'].forEach((evt) => {
        indicator.addEventListener(evt, (e) => e.stopPropagation(), { passive: true });
      });
      touchpad.appendChild(indicator);
    }
    if (isZoomMode) {
      if (zoomLevel > 1.01) {
        indicator.innerHTML = `<span>🔍 확대 ${zoomLevel.toFixed(1)}x (마우스 차단됨)</span> <span style="opacity:0.8;font-size:9px">| 탭: 1x 리셋</span>`;
      } else {
        indicator.innerHTML = `<span>🔍 확대 모드 ON (마우스 차단됨)</span> <span style="opacity:0.8;font-size:9px">| 두 손가락 핀치/더블탭</span>`;
      }
      indicator.classList.add('visible');
    } else {
      if (zoomLevel > 1.01) {
        indicator.innerHTML = `<span>🔍 ${zoomLevel.toFixed(1)}x (마우스 조작 모드)</span> <span style="opacity:0.8;font-size:9px">| 탭: 1x 리셋</span>`;
        indicator.classList.add('visible');
      } else {
        indicator.classList.remove('visible');
      }
    }
  }

  function getPinchDistance(touches) {
    const dx = touches[0].clientX - touches[1].clientX;
    const dy = touches[0].clientY - touches[1].clientY;
    return Math.hypot(dx, dy);
  }

  if (toggleZoomBtn) {
    toggleZoomBtn.addEventListener('click', () => toggleZoom());
  }

  // --------------------------------------------------------------------------
  // Touchpad Mouse Controller (Direct Touch + Trackpad + Configurable Sensitivity)
  // --------------------------------------------------------------------------
  function getNormalizedCoords(clientX, clientY) {
    // Until the first frame arrives the image is an empty 1x1 picture
    if (!liveScreenImg || liveScreenImg.clientWidth === 0 || liveScreenImg.naturalWidth <= 1) return null;
    const rect = liveScreenImg.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return null;

    let rx = (clientX - rect.left) / rect.width;
    let ry = (clientY - rect.top) / rect.height;
    rx = Math.max(0, Math.min(1, rx));
    ry = Math.max(0, Math.min(1, ry));
    return { rx, ry };
  }

  // The black bars beside the picture belong to no point on the PC screen
  function isOnPicture(clientX, clientY) {
    const margin = 20; // keeps the screen edges easy to reach
    const rect = liveScreenImg.getBoundingClientRect();
    return clientX >= rect.left - margin && clientX <= rect.right + margin
      && clientY >= rect.top - margin && clientY <= rect.bottom + margin;
  }

  function showRipple(x, y) {
    const rect = touchpad.getBoundingClientRect();
    touchRipple.style.left = `${x - rect.left}px`;
    touchRipple.style.top = `${y - rect.top}px`;
    touchRipple.classList.remove('hidden');
    touchRipple.classList.add('animate');
    setTimeout(() => {
      touchRipple.classList.remove('animate');
      touchRipple.classList.add('hidden');
    }, 250);
  }

  function findTouchById(touchList, id) {
    if (id === null || id === undefined || !touchList) return null;
    for (let i = 0; i < touchList.length; i++) {
      if (touchList[i].identifier === id) return touchList[i];
    }
    return null;
  }

  function getTouchpadTouches(e) {
    const list = [];
    if (!e || !e.touches) return list;
    for (let i = 0; i < e.touches.length; i++) {
      const t = e.touches[i];
      if (touchpad && touchpad.contains(t.target)) {
        list.push(t);
      }
    }
    return list;
  }

  let activeTouchpadId = null;
  let touchpadTouchCount = 0;

  const TAP_MOVE_LIMIT = 12;      // px a finger may drift during a tap
  const DOUBLE_TAP_GAP_MS = 300;
  const DOUBLE_TAP_DISTANCE = 30; // px

  function createGesture() {
    return {
      startTime: Date.now(),
      starts: new Map(),    // touch id -> position where the finger landed
      maxTouches: 0,
      hasMoved: false,
      isCancelled: false,
      isIgnored: false,     // started outside the PC picture
      isSecondTap: false,
      hasPressed: false     // already sent a button down (drag or R mode)
    };
  }

  function trackGestureStart(e, screenTouches) {
    const isNew = screenTouches.every((t) => findTouchById(e.changedTouches, t.identifier));
    if (isNew) gesture = createGesture();
    for (let i = 0; i < e.changedTouches.length; i++) {
      const t = e.changedTouches[i];
      gesture.starts.set(t.identifier, { x: t.clientX, y: t.clientY });
    }
    gesture.maxTouches = Math.max(gesture.maxTouches, screenTouches.length);
    return isNew;
  }

  function trackGestureMove(screenTouches) {
    if (gesture.hasMoved) return;
    gesture.hasMoved = screenTouches.some((t) => {
      const start = gesture.starts.get(t.identifier);
      return start && (Math.abs(t.clientX - start.x) > TAP_MOVE_LIMIT || Math.abs(t.clientY - start.y) > TAP_MOVE_LIMIT);
    });
    if (gesture.hasMoved) hideTouchpadHint();
  }

  // Number of fingers of a finished tap, 0 when it was no tap
  function getTapFingers() {
    const limit = gesture.maxTouches === 1 ? 280 : 500; // several fingers never land and lift together
    const isTap = !gesture.hasMoved && !gesture.isCancelled && Date.now() - gesture.startTime < limit;
    return isTap ? gesture.maxTouches : 0;
  }

  touchpad.addEventListener('touchstart', (e) => {
    hideTouchpadHint();
    const screenTouches = getTouchpadTouches(e);
    touchpadTouchCount = screenTouches.length;
    const isNewGesture = trackGestureStart(e, screenTouches);

    // =========================================================================
    // 1. ZOOM MODE (화면 확대 켜짐): 마우스 조작(이동, 클릭, 드래그) 100% 완전 차단
    // =========================================================================
    if (isZoomMode) {
      // 2 fingers in Zoom Mode: Pinch to Zoom
      if (touchpadTouchCount === 2) {
        lastPinchDist = getPinchDistance(screenTouches);
        isPanning = false;
        return;
      }

      // 1 finger in Zoom Mode: drag to pan view (double-tap zoom is handled when the finger lifts)
      if (touchpadTouchCount === 1) {
        const touch = screenTouches[0];
        activeTouchpadId = touch.identifier;

        // Start 1-finger panning (view navigation)
        isPanning = true;
        panStartX = touch.clientX;
        panStartY = touch.clientY;
        panStartZoomX = zoomPanX;
        panStartZoomY = zoomPanY;
        return;
      }

      // In Zoom Mode, all other touches are strictly ignored (NO mouse action!)
      return;
    }

    // =========================================================================
    // 2. NORMAL MODE: 마우스 조작 (확대 모드가 꺼져있을 때만 동작)
    // =========================================================================
    // Further fingers: a 2-finger tap (right click) or 3-finger tap (middle click) is decided when they lift
    if (!isNewGesture || touchpadTouchCount === 0) return;

    // First finger on touchpad (completely independent of keyboard touches!)
    const touch = screenTouches[0];
    activeTouchpadId = touch.identifier;
    lastTouchX = touch.clientX;
    lastTouchY = touch.clientY;
    moveRemainderX = 0;
    moveRemainderY = 0;

    const isDirect = touchMode === 'direct' && isScreenMirrorOn;
    gesture.isSecondTap = Date.now() - lastTapTime < DOUBLE_TAP_GAP_MS
      && (!isDirect || Math.hypot(touch.clientX - lastTapX, touch.clientY - lastTapY) < DOUBLE_TAP_DISTANCE);

    // Direct touch mode: move cursor immediately to touched position
    if (isDirect) {
      const coords = getNormalizedCoords(touch.clientX, touch.clientY);
      const isValid = !!coords && isOnPicture(touch.clientX, touch.clientY);
      // R mode moves the mouse relatively, so its drags may start anywhere
      if (!isValid && clickMode !== 'right') {
        gesture.isIgnored = true;
        return;
      }
      // The second tap of a double click stays on the spot of the first one
      if (isValid && !gesture.isSecondTap) {
        sendPayload('mouse_move_abs', coords);
      }
    }

    // RIGHT-CLICK DRAG or DRAG MODE:
    // If Right-Click is active (clickMode === 'right') OR dragMode is ON:
    // Immediately press down the active button so dragging rotates 3D camera or drags!
    if (touchpadTouchCount === 1 && (clickMode === 'right' || dragMode)) {
      dragButton = clickMode;
      sendPayload('mouse_click', { button: dragButton, action: 'down' });
      isDraggingNow = true;
      gesture.hasPressed = true;
      vibrate(20);
    }

    showRipple(touch.clientX, touch.clientY);
  }, { passive: false });

  touchpad.addEventListener('touchmove', (e) => {
    const screenTouches = getTouchpadTouches(e);
    touchpadTouchCount = screenTouches.length;
    trackGestureMove(screenTouches);

    // =========================================================================
    // 1. ZOOM MODE: 마우스 이동 완전 차단 (핀치 줌 및 화면 이동만)
    // =========================================================================
    if (isZoomMode) {
      e.preventDefault();
      // 2 fingers: Pinch to zoom
      if (touchpadTouchCount === 2) {
        const newDist = getPinchDistance(screenTouches);
        if (lastPinchDist > 0) {
          const scale = newDist / lastPinchDist;
          zoomLevel = Math.max(1.0, Math.min(5.0, zoomLevel * scale));
          applyZoomTransform();
        }
        lastPinchDist = newDist;
        return;
      }

      // 1 finger: Pan the magnified screen
      if (touchpadTouchCount === 1 && isPanning) {
        let touch = findTouchById(screenTouches, activeTouchpadId) || screenTouches[0];
        if (zoomLevel > 1.01) {
          const dx = touch.clientX - panStartX;
          const dy = touch.clientY - panStartY;
          const vpRect = screenViewport.getBoundingClientRect();
          zoomPanX = panStartZoomX - (dx / vpRect.width) * 100 / zoomLevel;
          zoomPanY = panStartZoomY - (dy / vpRect.height) * 100 / zoomLevel;
          applyZoomTransform();
        }
        return;
      }

      return; // DO NOT SEND MOUSE MOVES IN ZOOM MODE!
    }

    // =========================================================================
    // 2. NORMAL MODE: 마우스 이동
    // =========================================================================
    e.preventDefault();
    if (gesture.isIgnored) return;
    // After a second finger only a drag that is already running goes on
    if (gesture.maxTouches > 1 && !isDraggingNow) return;

    const touch = findTouchById(screenTouches, activeTouchpadId);
    if (!touch) return;

    const dx = touch.clientX - lastTouchX;
    const dy = touch.clientY - lastTouchY;
    lastTouchX = touch.clientX;
    lastTouchY = touch.clientY;

    // Finger jitter must not move the cursor between the two clicks of a double tap
    if (gesture.isSecondTap && !gesture.hasMoved) return;

    // In Right-Click mode (e.g. 3D camera rotation) or Trackpad mode, and when no picture is shown:
    // ALWAYS send relative mouse_move { dx, dy } with sensitivity!
    if (clickMode === 'right' || touchMode !== 'direct' || !isScreenMirrorOn) {
      const dist = Math.hypot(dx, dy);
      let accel = 1.0;
      if (dist > 8) {
        accel = Math.min(2.4, 1.0 + (dist - 8) * 0.04);
      }
      // The PC moves by whole pixels, so carry the fraction over to the next event
      moveRemainderX += dx * accel * trackpadSensitivity;
      moveRemainderY += dy * accel * trackpadSensitivity;
      const moveX = Math.trunc(moveRemainderX);
      const moveY = Math.trunc(moveRemainderY);
      if (moveX || moveY) {
        sendPayload('mouse_move', { dx: moveX, dy: moveY });
        moveRemainderX -= moveX;
        moveRemainderY -= moveY;
      }
    } else {
      // Pure direct touch mode with left click
      const coords = getNormalizedCoords(touch.clientX, touch.clientY);
      if (coords) {
        sendPayload('mouse_move_abs', coords);
      }
    }
  }, { passive: false });

  function handleTouchpadTouchEnd(e) {
    const screenTouches = getTouchpadTouches(e);
    touchpadTouchCount = screenTouches.length;
    if (e.type === 'touchcancel') gesture.isCancelled = true;

    // =========================================================================
    // 1. ZOOM MODE: 마우스 클릭 완전 차단
    // =========================================================================
    if (isZoomMode) {
      isPanning = false;
      lastPinchDist = 0;
      if (screenTouches.length === 0) {
        activeTouchpadId = null;
        handleZoomTap(e.changedTouches[0]);
      }
      return; // DO NOT SEND ANY MOUSE CLICKS IN ZOOM MODE!
    }

    // =========================================================================
    // 2. NORMAL MODE: 마우스 클릭 / 드래그 해제
    // =========================================================================
    // Release mouse button if dragging was active (Right-click drag or dragMode)
    if (gesture.isCancelled || screenTouches.length === 0 || findTouchById(e.changedTouches, activeTouchpadId)) {
      releaseDragButton();
    }
    if (screenTouches.length > 0) return;
    activeTouchpadId = null;

    const isSecondTap = gesture.isSecondTap;
    lastTapTime = 0;
    if (gesture.isIgnored || gesture.hasPressed) return;

    const fingers = getTapFingers();
    if (fingers === 1) {
      // Windows turns the second click into a double click
      sendPayload('mouse_click', { button: 'left', action: 'click' });
      if (isSecondTap) {
        vibrate([20, 40, 20]);
      } else {
        vibrate(20);
        const start = [...gesture.starts.values()][0];
        lastTapTime = Date.now();
        lastTapX = start.x;
        lastTapY = start.y;
      }
    } else if (fingers === 2) {
      sendPayload('mouse_click', { button: 'right', action: 'click' });
      vibrate(25);
    } else if (fingers === 3) {
      sendPayload('mouse_click', { button: 'middle', action: 'click' });
      vibrate(25);
    }
  }

  // Double-tap in Zoom Mode: 2x at the tapped point, or back to 1x
  function handleZoomTap(touch) {
    const now = Date.now();
    if (getTapFingers() !== 1) {
      lastZoomTapTime = 0;
      return;
    }
    if (now - lastZoomTapTime >= DOUBLE_TAP_GAP_MS) {
      lastZoomTapTime = now;
      return;
    }
    lastZoomTapTime = 0;
    if (zoomLevel <= 1.01) {
      zoomLevel = 2.0;
      const vpRect = screenViewport.getBoundingClientRect();
      zoomPanX = ((touch.clientX - vpRect.left) / vpRect.width - 0.5) * 50;
      zoomPanY = ((touch.clientY - vpRect.top) / vpRect.height - 0.5) * 50;
      applyZoomTransform();
    } else {
      resetZoom();
    }
  }

  touchpad.addEventListener('touchend', handleTouchpadTouchEnd, { passive: false });
  touchpad.addEventListener('touchcancel', handleTouchpadTouchEnd, { passive: false });

  // --------------------------------------------------------------------------
  // Virtual Scroll Wheel Panel
  // --------------------------------------------------------------------------
  function toggleScrollPanel(forceState) {
    isScrollOpen = typeof forceState === 'boolean' ? forceState : !isScrollOpen;
    if (isScrollOpen) {
      scrollPanel.classList.remove('hidden');
      radialBtnScroll.classList.add('active');
    } else {
      scrollPanel.classList.add('hidden');
      radialBtnScroll.classList.remove('active');
    }
    vibrate(15);
  }

  closeScrollBtn.addEventListener('click', () => toggleScrollPanel(false));

  scrollPanel.addEventListener('touchstart', (e) => e.stopPropagation(), { passive: true });

  wheelTrack.addEventListener('touchstart', (e) => {
    e.stopPropagation();
    if (e.targetTouches.length !== 1) return;
    lastWheelY = e.targetTouches[0].clientY;
  }, { passive: true });

  wheelTrack.addEventListener('touchmove', (e) => {
    e.stopPropagation();
    if (e.targetTouches.length !== 1) return;
    e.preventDefault();

    const currentY = e.targetTouches[0].clientY;
    const dy = currentY - lastWheelY;

    if (Math.abs(dy) >= 6) {
      const amount = -Math.sign(dy) * (Math.abs(dy) / 8);
      sendPayload('mouse_scroll', { amount });
      lastWheelY = currentY;
      vibrate(6);
    }
  }, { passive: false });

  // --------------------------------------------------------------------------
  // Floating Keyboard (Drag, Scale, Opacity)
  // --------------------------------------------------------------------------
  function toggleKeyboard(forceState) {
    isKbOpen = typeof forceState === 'boolean' ? forceState : !isKbOpen;
    if (isKbOpen) {
      floatingKb.classList.remove('hidden');
      radialBtnKb.classList.add('active');
    } else {
      floatingKb.classList.add('hidden');
      radialBtnKb.classList.remove('active');
      if (document.activeElement === pcTextInput) pcTextInput.blur();
      releaseAllKeyboardKeys();
    }
    vibrate(15);
  }

  function releaseAllKeyboardKeys() {
    activeKeyTouches.forEach((entry) => {
      stopKeyRepeat(entry);
      if (entry.isMouseBtn) sendPayload('mouse_click', { button: entry.mouseBtn, action: 'up' });
    });
    activeKeyTouches.clear();
    latchedKeys.clear();
    isShiftHolding = false;
    isShiftActive = false;
    if (shiftHoldTimer) clearTimeout(shiftHoldTimer);
    sendPayload('release_all_keys');
    document.querySelectorAll('.key-btn').forEach((b) => {
      b.classList.remove('pressed', 'latched', 'active');
    });
    updateQwertyLabels();
  }

  closeKbBtn.addEventListener('click', () => toggleKeyboard(false));

  // Scale slider
  function setKeyboardScale(scale) {
    const val = Math.max(0.5, Math.min(1.6, parseFloat(scale) || 1.0));
    document.documentElement.style.setProperty('--kb-scale', val);
    if (kbScaleSlider) kbScaleSlider.value = val;
    if (settingsKbScale) settingsKbScale.value = val;
    if (settingsKbScaleVal) settingsKbScaleVal.textContent = `${Math.round(val * 100)}%`;
    try { localStorage.setItem('phonepc_kb_scale', val); } catch (err) {}
  }

  if (kbScaleSlider) {
    kbScaleSlider.addEventListener('input', (e) => setKeyboardScale(e.target.value));
  }
  if (settingsKbScale) {
    settingsKbScale.addEventListener('input', (e) => setKeyboardScale(e.target.value));
  }

  // Width ratio slider
  function setKeyboardWidthRatio(ratio) {
    const val = Math.max(0.6, Math.min(1.6, parseFloat(ratio) || 1.0));
    document.documentElement.style.setProperty('--kb-width-ratio', val);
    if (kbRatioSlider) kbRatioSlider.value = val;
    if (settingsKbRatio) settingsKbRatio.value = val;
    if (settingsKbRatioVal) settingsKbRatioVal.textContent = `${Math.round(val * 100)}%`;
    try { localStorage.setItem('phonepc_kb_ratio', val); } catch (err) {}
  }

  if (kbRatioSlider) {
    kbRatioSlider.addEventListener('input', (e) => setKeyboardWidthRatio(e.target.value));
  }
  if (settingsKbRatio) {
    settingsKbRatio.addEventListener('input', (e) => setKeyboardWidthRatio(e.target.value));
  }

  // Height ratio slider
  function setKeyboardHeightRatio(ratio) {
    const val = Math.max(0.6, Math.min(1.8, parseFloat(ratio) || 1.0));
    document.documentElement.style.setProperty('--kb-height-ratio', val);
    if (kbHeightSlider) kbHeightSlider.value = val;
    if (settingsKbHeight) settingsKbHeight.value = val;
    if (settingsKbHeightVal) settingsKbHeightVal.textContent = `${Math.round(val * 100)}%`;
    try { localStorage.setItem('phonepc_kb_height', val); } catch (err) {}
  }

  if (kbHeightSlider) {
    kbHeightSlider.addEventListener('input', (e) => setKeyboardHeightRatio(e.target.value));
  }
  if (settingsKbHeight) {
    settingsKbHeight.addEventListener('input', (e) => setKeyboardHeightRatio(e.target.value));
  }

  // Opacity slider
  function setKeyboardOpacity(opacity) {
    keyboardOpacity = Math.max(0.25, Math.min(1.0, parseFloat(opacity) || 0.95));
    document.documentElement.style.setProperty('--kb-opacity', keyboardOpacity);
    if (kbOpacitySlider) kbOpacitySlider.value = keyboardOpacity;
    if (settingsKbOpacity) settingsKbOpacity.value = keyboardOpacity;
    if (kbOpacityVal) kbOpacityVal.textContent = `${Math.round(keyboardOpacity * 100)}%`;
    try { localStorage.setItem('phonepc_kb_opacity', keyboardOpacity); } catch (err) {}
  }

  if (kbOpacitySlider) {
    kbOpacitySlider.addEventListener('input', (e) => setKeyboardOpacity(e.target.value));
  }
  if (settingsKbOpacity) {
    settingsKbOpacity.addEventListener('input', (e) => setKeyboardOpacity(e.target.value));
  }

  // Keyboard window dragging
  let activeKbDragTouchId = null;

  kbDragHandle.addEventListener('touchstart', (e) => {
    e.stopPropagation();
    if (e.targetTouches.length !== 1) return;
    isKbDragging = true;
    const touch = e.targetTouches[0];
    activeKbDragTouchId = touch.identifier;
    const rect = floatingKb.getBoundingClientRect();
    kbOffsetLeft = touch.clientX - rect.left;
    kbOffsetTop = touch.clientY - rect.top;
  }, { passive: true });

  window.addEventListener('touchmove', (e) => {
    if (!isKbDragging) return;
    const touch = findTouchById(e.touches, activeKbDragTouchId);
    if (!touch) return;
    const newLeft = touch.clientX - kbOffsetLeft;
    const newTop = touch.clientY - kbOffsetTop;

    const maxLeft = window.innerWidth - 60;
    const maxTop = window.innerHeight - 60;

    floatingKb.style.left = `${Math.max(0, Math.min(newLeft, maxLeft))}px`;
    floatingKb.style.top = `${Math.max(40, Math.min(newTop, maxTop))}px`;
    floatingKb.style.right = 'auto';
    floatingKb.style.margin = '0';
  }, { passive: true });

  // On the handle itself, because the keyboard window stops these events from reaching window
  ['touchend', 'touchcancel'].forEach((evt) => {
    kbDragHandle.addEventListener(evt, (e) => {
      if (findTouchById(e.changedTouches, activeKbDragTouchId)) {
        isKbDragging = false;
        activeKbDragTouchId = null;
      }
    }, { passive: true });
  });

  ['touchstart', 'touchend', 'touchcancel'].forEach((evt) => {
    floatingKb.addEventListener(evt, (e) => {
      if (e.target === pcTextInput || e.target === kbScaleSlider || e.target === kbOpacitySlider) return;
      e.stopPropagation();
    }, { passive: false });
  });

  function submitTextInput() {
    const text = pcTextInput.value;
    if (!text) return;
    if (sendPayload('text_input', { text })) {
      pcTextInput.value = '';
      vibrate(20);
    } else {
      showNotice('PC와 다시 연결 중이라 전송하지 못했습니다. 잠시 후 [전송]을 다시 눌러주세요.');
    }
  }

  btnSendText.addEventListener('click', submitTextInput);
  pcTextInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') submitTextInput();
  });

  // --------------------------------------------------------------------------
  // Smart Shift Key (Short tap = Toggle, Long press = Hold) & Multi-Touch Keys
  // --------------------------------------------------------------------------
  function getKeyFromBtn(btn) {
    if (btn.dataset.hotkey) return { type: 'hotkey', val: btn.dataset.hotkey };
    if (btn.dataset.key) return { type: 'key', val: btn.dataset.key };
    if (btn.dataset.qkey) {
      const qk = btn.dataset.qkey;
      const finalKey = isShiftActive ? qk.toUpperCase() : qk;
      return { type: 'qkey', val: finalKey };
    }
    return null;
  }

  function isModifierKey(k) {
    return ['ctrl', 'alt', 'shift', 'win'].includes(k.toLowerCase());
  }

  // The PC does not repeat injected keys by itself, so holding ⌫ or an arrow key repeats from here
  const KEY_REPEAT_DELAY_MS = 400;
  const KEY_REPEAT_INTERVAL_MS = 40;

  function startKeyRepeat(entry) {
    if (isModifierKey(entry.key) || entry.key === 'volumemute') return;
    entry.repeatTimer = setTimeout(() => {
      entry.repeatTimer = setInterval(() => sendPayload('key_down', { key: entry.key }), KEY_REPEAT_INTERVAL_MS);
    }, KEY_REPEAT_DELAY_MS);
  }

  function stopKeyRepeat(entry) {
    clearTimeout(entry.repeatTimer);
    clearInterval(entry.repeatTimer);
  }

  function handleShiftTouchStart(btn) {
    shiftTouchStartTime = Date.now();
    isShiftHolding = false;
    btn.classList.add('pressed');

    if (shiftHoldTimer) clearTimeout(shiftHoldTimer);

    // If held for more than 280ms, switch to HOLD mode
    shiftHoldTimer = setTimeout(() => {
      isShiftHolding = true;
      isShiftActive = true;
      btn.classList.add('active');
      sendPayload('key_down', { key: 'shift' });
      updateQwertyLabels();
      vibrate(25);
    }, 280);
  }

  function handleShiftTouchEnd(btn, isCancelled) {
    if (shiftHoldTimer) clearTimeout(shiftHoldTimer);
    const duration = Date.now() - shiftTouchStartTime;

    if (isShiftHolding) {
      // Long press HOLD finished: release Shift
      isShiftHolding = false;
      isShiftActive = false;
      btn.classList.remove('active', 'pressed');
      sendPayload('key_up', { key: 'shift' });
      updateQwertyLabels();
      vibrate(15);
    } else if (duration < 280 && !isCancelled) {
      // Short press: TOGGLE Shift!
      isShiftActive = !isShiftActive;
      if (isShiftActive) {
        btn.classList.add('active');
        btn.classList.remove('pressed');
        sendPayload('key_down', { key: 'shift' });
        updateQwertyLabels();
      } else {
        btn.classList.remove('active', 'pressed');
        sendPayload('key_up', { key: 'shift' });
        updateQwertyLabels();
      }
      vibrate(15);
    } else {
      btn.classList.remove('pressed');
    }
  }

  function handleKeyTouchStart(e, btn) {
    e.preventDefault();
    e.stopPropagation();
    // Two keys pressed in the same moment arrive as one event per key, each listing both fingers
    const touch = e.changedTouches ? Array.from(e.changedTouches).find((t) => btn.contains(t.target)) || e.changedTouches[0] : e;
    const touchId = touch.identifier !== undefined ? touch.identifier : 'mouse';

    // Dedicated mouse action key on game keyboard (L-Click / R-Click)
    if (btn.dataset.mouse) {
      const mouseBtn = btn.dataset.mouse;
      btn.classList.add('pressed');
      sendPayload('mouse_click', { button: mouseBtn, action: 'down' });
      activeKeyTouches.set(touchId, { mouseBtn, btn, isMouseBtn: true });
      vibrate(20);
      return;
    }

    // Special Shift handling (Short tap = Toggle, Long press = Hold)
    if (btn.id === 'qwerty-shift-btn') {
      handleShiftTouchStart(btn);
      activeKeyTouches.set(touchId, { key: 'shift', btn, isShiftBtn: true });
      return;
    }

    const keyInfo = getKeyFromBtn(btn);
    if (!keyInfo) return;

    vibrate(15);

    // Pre-made Hotkey combination button (e.g. Ctrl+C, Alt+Tab, Win+D)
    if (keyInfo.type === 'hotkey') {
      const parts = keyInfo.val.split('+');
      const modifiers = parts.slice(0, parts.length - 1);
      const targetKey = parts[parts.length - 1];
      sendPayload('key_press', { key: targetKey, modifiers });
      btn.classList.add('pressed');
      setTimeout(() => btn.classList.remove('pressed'), 180);
      return;
    }

    const key = keyInfo.val;
    const isMod = isModifierKey(key);

    // Modifier double-tap to LATCH (sticky lock for 1-hand usage)
    const now = Date.now();
    if (isMod && (now - (lastModifierTapTimes[key] || 0) < 320)) {
      if (latchedKeys.has(key)) {
        latchedKeys.delete(key);
        btn.classList.remove('latched', 'pressed');
        sendPayload('key_up', { key });
      } else {
        latchedKeys.add(key);
        btn.classList.add('latched');
        sendPayload('key_down', { key });
      }
      lastModifierTapTimes[key] = 0;
      return;
    }
    if (isMod) {
      lastModifierTapTimes[key] = now;
    }

    if (latchedKeys.has(key)) {
      latchedKeys.delete(key);
      btn.classList.remove('latched', 'pressed');
      sendPayload('key_up', { key });
      return;
    }

    // Normal multi-touch press: send key_down and register finger
    btn.classList.add('pressed');
    sendPayload('key_down', { key });
    const entry = { key, btn };
    activeKeyTouches.set(touchId, entry);
    startKeyRepeat(entry);

    // Auto-release Shift toggle after typing a letter if NOT holding Shift
    if (keyInfo.type === 'qkey' && isShiftActive && !isShiftHolding) {
      isShiftActive = false;
      qwertyShiftBtn?.classList.remove('active');
      sendPayload('key_up', { key: 'shift' });
      updateQwertyLabels();
    }
  }

  function handleKeyTouchEnd(e) {
    e.preventDefault();
    e.stopPropagation();
    // When Android cancels a multi-finger touch, one event lists all fingers
    const touchIds = e.changedTouches ? Array.from(e.changedTouches, (t) => t.identifier) : ['mouse'];

    touchIds.forEach((touchId) => {
      const entry = activeKeyTouches.get(touchId);
      if (!entry) return;
      activeKeyTouches.delete(touchId);
      stopKeyRepeat(entry);

      if (entry.isMouseBtn) {
        sendPayload('mouse_click', { button: entry.mouseBtn, action: 'up' });
        entry.btn.classList.remove('pressed');
      } else if (entry.isShiftBtn) {
        handleShiftTouchEnd(entry.btn, e.type === 'touchcancel');
      } else if (!latchedKeys.has(entry.key)) {
        sendPayload('key_up', { key: entry.key });
        entry.btn.classList.remove('pressed');
      }
    });
  }

  function setupKeyMultiTouch(btn) {
    btn.addEventListener('touchstart', (e) => handleKeyTouchStart(e, btn), { passive: false });
    btn.addEventListener('touchmove', (e) => { e.preventDefault(); e.stopPropagation(); }, { passive: false });
    btn.addEventListener('touchend', handleKeyTouchEnd, { passive: false });
    btn.addEventListener('touchcancel', handleKeyTouchEnd, { passive: false });

    // Pointer/Mouse support
    btn.addEventListener('mousedown', (e) => {
      if ('ontouchstart' in window) return;
      handleKeyTouchStart(e, btn);
    });
    btn.addEventListener('mouseup', (e) => {
      if ('ontouchstart' in window) return;
      handleKeyTouchEnd(e);
    });
    btn.addEventListener('mouseleave', (e) => {
      if ('ontouchstart' in window) return;
      handleKeyTouchEnd(e);
    });
  }

  function bindAllKeyButtons() {
    document.querySelectorAll('.key-btn').forEach((btn) => {
      setupKeyMultiTouch(btn);
    });
  }

  function updateQwertyLabels() {
    kbLayoutQwerty.querySelectorAll('.qwerty-key[data-qkey]').forEach((btn) => {
      const qk = btn.dataset.qkey;
      if (qk && qk.match(/^[a-z]$/i)) {
        btn.textContent = isShiftActive ? qk.toUpperCase() : qk.toLowerCase();
      }
    });
  }

  // Keyboard layout tab switching
  document.querySelectorAll('.kb-tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const mode = tab.dataset.kbMode;
      switchKbMode(mode);
    });
  });

  function switchKbMode(mode) {
    releaseAllKeyboardKeys(); // a key of the hidden layout could not be released any more
    kbMode = mode || 'game';
    document.querySelectorAll('.kb-tab').forEach((t) => t.classList.remove('active'));
    document.querySelector(`.kb-tab[data-kb-mode="${kbMode}"]`)?.classList.add('active');

    kbLayoutGame?.classList.add('hidden');
    kbLayoutShortcuts?.classList.add('hidden');
    kbLayoutQwerty?.classList.add('hidden');

    if (kbMode === 'game') {
      kbLayoutGame?.classList.remove('hidden');
    } else if (kbMode === 'shortcuts') {
      kbLayoutShortcuts?.classList.remove('hidden');
    } else {
      kbLayoutQwerty?.classList.remove('hidden');
    }

    try { localStorage.setItem('phonepc_kb_mode', kbMode); } catch (err) {}
  }

  // --------------------------------------------------------------------------
  // Settings Panel & Shortcut Editor
  // --------------------------------------------------------------------------
  function openSettings() {
    settingsModal.classList.remove('hidden');
    if (settingsKbLayout) settingsKbLayout.value = kbMode;
    if (settingsOrientation) settingsOrientation.value = storageGet('phonepc_orientation') === 'portrait' ? 'portrait' : 'landscape';
    if (settingsKbScale && kbScaleSlider) {
      settingsKbScale.value = kbScaleSlider.value;
      if (settingsKbScaleVal) settingsKbScaleVal.textContent = `${Math.round(kbScaleSlider.value * 100)}%`;
    }
    if (settingsKbRatio && kbRatioSlider) {
      settingsKbRatio.value = kbRatioSlider.value;
      if (settingsKbRatioVal) settingsKbRatioVal.textContent = `${Math.round(kbRatioSlider.value * 100)}%`;
    }
    if (settingsKbHeight && kbHeightSlider) {
      settingsKbHeight.value = kbHeightSlider.value;
      if (settingsKbHeightVal) settingsKbHeightVal.textContent = `${Math.round(kbHeightSlider.value * 100)}%`;
    }
    if (settingsSensitivity) settingsSensitivity.value = trackpadSensitivity;
    if (sensitivityValue) sensitivityValue.textContent = `${trackpadSensitivity.toFixed(1)}x`;
    if (settingsKbOpacity) settingsKbOpacity.value = keyboardOpacity;
    if (kbOpacityVal) kbOpacityVal.textContent = `${Math.round(keyboardOpacity * 100)}%`;

    editedShortcuts = customShortcuts.map((sc) => ({ ...sc }));
    renderShortcutEditor();
    checkAppVersion();
  }

  function closeSettings() {
    settingsModal.classList.add('hidden');
  }

  if (settingsSensitivity) {
    settingsSensitivity.addEventListener('input', (e) => {
      trackpadSensitivity = parseFloat(e.target.value) || 1.0;
      if (sensitivityValue) sensitivityValue.textContent = `${trackpadSensitivity.toFixed(1)}x`;
      try { localStorage.setItem('phonepc_sensitivity', trackpadSensitivity); } catch (err) {}
    });
  }

  // Copy that the settings panel works on until [설정 저장]
  let editedShortcuts = [];

  function renderShortcutEditor() {
    shortcutEditorList.innerHTML = '';
    editedShortcuts.forEach((sc, idx) => {
      const item = document.createElement('div');
      item.className = 'shortcut-edit-item';

      const labelInput = document.createElement('input');
      labelInput.type = 'text';
      labelInput.value = sc.label;
      labelInput.placeholder = '표시 이름';
      labelInput.dataset.idx = idx;
      labelInput.addEventListener('input', () => { sc.label = labelInput.value; });

      const hotkeyInput = document.createElement('input');
      hotkeyInput.type = 'text';
      hotkeyInput.value = sc.hotkey;
      hotkeyInput.placeholder = '예: ctrl+c';
      hotkeyInput.dataset.idx = idx;
      hotkeyInput.addEventListener('input', () => { sc.hotkey = hotkeyInput.value; });

      const removeBtn = document.createElement('button');
      removeBtn.className = 'btn-remove-shortcut';
      removeBtn.textContent = '✕';
      removeBtn.addEventListener('click', () => {
        editedShortcuts.splice(idx, 1);
        renderShortcutEditor();
      });

      item.appendChild(labelInput);
      item.appendChild(hotkeyInput);
      item.appendChild(removeBtn);
      shortcutEditorList.appendChild(item);
    });
  }

  function saveSettings() {
    const items = shortcutEditorList.querySelectorAll('.shortcut-edit-item');
    const newShortcuts = [];
    items.forEach((item) => {
      const inputs = item.querySelectorAll('input');
      const label = inputs[0].value.trim();
      const hotkey = inputs[1].value.trim();
      if (label && hotkey) {
        newShortcuts.push({ label, hotkey });
      }
    });
    customShortcuts = newShortcuts;

    try {
      localStorage.setItem('phonepc_custom_shortcuts', JSON.stringify(customShortcuts));
      localStorage.setItem('phonepc_kb_layout', settingsKbLayout.value);
      localStorage.setItem('phonepc_kb_mode', settingsKbLayout.value);
      localStorage.setItem('phonepc_sensitivity', trackpadSensitivity);
    } catch (e) {}

    const settingsScreenQuality = document.getElementById('settings-screen-quality');
    if (settingsScreenQuality) {
      setQualityPreset(settingsScreenQuality.value, true);
    }

    switchKbMode(settingsKbLayout.value);

    storageSet('phonepc_orientation', settingsOrientation.value);
    applyControllerOrientation();

    rebuildCustomShortcuts();
    closeSettings();
    vibrate(20);
  }

  function rebuildCustomShortcuts() {
    const row = document.getElementById('custom-shortcuts-row');
    if (!row) return;
    row.innerHTML = '';
    customShortcuts.forEach((sc) => {
      const btn = document.createElement('button');
      btn.className = 'key-btn shortcut-btn';
      btn.dataset.hotkey = sc.hotkey;
      btn.textContent = sc.label;
      setupKeyMultiTouch(btn);
      row.appendChild(btn);
    });
  }

  function loadSettings() {
    try {
      const saved = localStorage.getItem('phonepc_custom_shortcuts');
      if (saved) {
        customShortcuts = JSON.parse(saved);
        rebuildCustomShortcuts();
      }
      const savedLayout = localStorage.getItem('phonepc_kb_layout') || localStorage.getItem('phonepc_kb_mode') || 'game';
      switchKbMode(savedLayout);

      const savedSens = localStorage.getItem('phonepc_sensitivity');
      if (savedSens) {
        trackpadSensitivity = parseFloat(savedSens) || 1.0;
        if (settingsSensitivity) settingsSensitivity.value = trackpadSensitivity;
        if (sensitivityValue) sensitivityValue.textContent = `${trackpadSensitivity.toFixed(1)}x`;
      }
      const savedOpacity = localStorage.getItem('phonepc_kb_opacity');
      if (savedOpacity) {
        setKeyboardOpacity(savedOpacity);
      }
      const savedScale = localStorage.getItem('phonepc_kb_scale');
      if (savedScale) {
        setKeyboardScale(savedScale);
      }
      const savedRatio = localStorage.getItem('phonepc_kb_ratio');
      if (savedRatio) {
        setKeyboardWidthRatio(savedRatio);
      }
      const savedHeight = localStorage.getItem('phonepc_kb_height');
      if (savedHeight) {
        setKeyboardHeightRatio(savedHeight);
      }
      const savedQuality = localStorage.getItem('phonepc_screen_quality') || 'high';
      setQualityPreset(savedQuality, false);
    } catch (e) {}
  }

  if (toggleQualityBtn) {
    toggleQualityBtn.addEventListener('click', () => {
      let next = 'high';
      if (currentQuality === 'high') next = 'ultra';
      else if (currentQuality === 'ultra') next = 'normal';
      else next = 'high';
      setQualityPreset(next, true);
      vibrate(20);
    });
  }

  const settingsScreenQualityEl = document.getElementById('settings-screen-quality');
  if (settingsScreenQualityEl) {
    settingsScreenQualityEl.addEventListener('change', (e) => {
      setQualityPreset(e.target.value, true);
    });
  }

  closeSettingsBtn.addEventListener('click', closeSettings);
  document.querySelector('.settings-overlay')?.addEventListener('click', closeSettings);
  btnAddShortcut.addEventListener('click', () => {
    editedShortcuts.push({ label: '', hotkey: '' });
    renderShortcutEditor();
  });
  btnSaveSettings.addEventListener('click', saveSettings);

  // --------------------------------------------------------------------------
  // Rotatable Radial Orbital Menu (Drag to rotate 360° smoothly!)
  // --------------------------------------------------------------------------
  const RADIAL_RADIUS = 96; // px distance from center FAB
  // 5 orbital items on an arc that stays above the bottom edge of a landscape screen
  const radialBaseAngles = [-104, -75, -46, -17, 12]; // degrees
  const radialItemButtons = [
    radialBtnDrag,
    radialBtnScroll,
    radialBtnKb,
    radialBtnSavePc,
    radialBtnSettings
  ];

  function updateRadialItemPositions(isDragging) {
    if (isDragging) {
      radialItems.classList.add('dragging');
    } else {
      radialItems.classList.remove('dragging');
    }

    radialItemButtons.forEach((btn, idx) => {
      if (!btn) return;
      if (!isRadialOpen) {
        btn.style.transform = 'translate(0px, 0px) scale(0.4)';
        return;
      }
      const deg = radialBaseAngles[idx] + radialAngleOffset;
      const rad = deg * Math.PI / 180;
      const x = Math.round(RADIAL_RADIUS * Math.cos(rad));
      const y = Math.round(RADIAL_RADIUS * Math.sin(rad));
      btn.style.transform = `translate(${x}px, ${y}px) scale(1)`;
    });
  }

  function toggleRadialMenu(forceState) {
    isRadialOpen = typeof forceState === 'boolean' ? forceState : !isRadialOpen;

    if (isRadialOpen) {
      radialItems.classList.remove('collapsed');
      radialItems.classList.add('open');
      radialBackdrop.classList.remove('hidden');
      mainMenuFab.classList.add('open');
      document.getElementById('fab-icon').textContent = '✖';
      updateRadialItemPositions(false);
    } else {
      radialItems.classList.remove('open');
      radialItems.classList.add('collapsed');
      radialBackdrop.classList.add('hidden');
      mainMenuFab.classList.remove('open');
      document.getElementById('fab-icon').textContent = '☰';
      updateRadialItemPositions(false);
    }
    vibrate(15);
  }

  // Circular drag-to-rotate handling
  let activeRotTouchId = null;

  function onRadialTouchStart(e) {
    if (!isRadialOpen) return;
    const touch = e.changedTouches ? e.changedTouches[0] : (e.touches ? e.touches[0] : e);
    activeRotTouchId = touch.identifier !== undefined ? touch.identifier : null;
    const fabRect = mainMenuFab.getBoundingClientRect();
    const cx = fabRect.left + fabRect.width / 2;
    const cy = fabRect.top + fabRect.height / 2;

    rotTouchStartX = touch.clientX;
    rotTouchStartY = touch.clientY;
    rotStartTouchAngle = Math.atan2(touch.clientY - cy, touch.clientX - cx) * 180 / Math.PI;
    rotInitialOffset = radialAngleOffset;
    rotHasMoved = false;
    isRotatingRadial = true;
  }

  function onRadialTouchMove(e) {
    if (!isRotatingRadial || !isRadialOpen) return;
    let touch = null;
    if (activeRotTouchId !== null && e.touches) {
      touch = findTouchById(e.touches, activeRotTouchId);
    }
    if (!touch) touch = e.touches ? e.touches[0] : e;
    const fabRect = mainMenuFab.getBoundingClientRect();
    const cx = fabRect.left + fabRect.width / 2;
    const cy = fabRect.top + fabRect.height / 2;

    const moveDist = Math.hypot(touch.clientX - rotTouchStartX, touch.clientY - rotTouchStartY);
    const curAngle = Math.atan2(touch.clientY - cy, touch.clientX - cx) * 180 / Math.PI;
    let delta = curAngle - rotStartTouchAngle;

    if (moveDist > 6 || Math.abs(delta) > 2.5 || rotHasMoved) {
      rotHasMoved = true;
      radialAngleOffset = rotInitialOffset + delta;
      updateRadialItemPositions(true); // immediate transform without CSS delay
      if (e.cancelable) e.preventDefault();
    }
  }

  function onRadialTouchEnd(e) {
    if (!isRotatingRadial) return;
    if (activeRotTouchId !== null && e.changedTouches) {
      let ended = false;
      for (let i = 0; i < e.changedTouches.length; i++) {
        if (e.changedTouches[i].identifier === activeRotTouchId) {
          ended = true;
          break;
        }
      }
      if (!ended) return;
    }
    isRotatingRadial = false;
    activeRotTouchId = null;
    radialItems.classList.remove('dragging');

    if (rotHasMoved) {
      // Suppress any accidental click that fires right after rotation drag
      rotSuppressedUntil = Date.now() + 250;
    }
  }

  // Listen for rotation gestures on both backdrop and menu container
  [radialBackdrop, radialMenuContainer].forEach((el) => {
    el.addEventListener('touchstart', onRadialTouchStart, { passive: false });
  });

  window.addEventListener('touchmove', onRadialTouchMove, { passive: false });
  window.addEventListener('touchend', onRadialTouchEnd, { passive: true });
  window.addEventListener('touchcancel', onRadialTouchEnd, { passive: true });

  // Mouse fallback for rotation
  radialBackdrop.addEventListener('mousedown', onRadialTouchStart);
  window.addEventListener('mousemove', onRadialTouchMove);
  window.addEventListener('mouseup', onRadialTouchEnd);

  // FAB button click (toggle open/close)
  mainMenuFab.addEventListener('click', (e) => {
    e.stopPropagation();
    if (Date.now() < rotSuppressedUntil) return;
    toggleRadialMenu();
  });

  // Backdrop tap (close menu if user tapped without dragging)
  radialBackdrop.addEventListener('click', (e) => {
    if (Date.now() < rotSuppressedUntil || rotHasMoved) return;
    toggleRadialMenu(false);
  });

  // Bind clicks for all 6 radial items
  function bindRadialItemClick(btn, action) {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (Date.now() < rotSuppressedUntil || rotHasMoved) return;
      action();
      toggleRadialMenu(false);
    });
  }

  bindRadialItemClick(radialBtnDrag, () => toggleDragMode());
  bindRadialItemClick(radialBtnScroll, () => toggleScrollPanel());
  bindRadialItemClick(radialBtnKb, () => toggleKeyboard());
  bindRadialItemClick(radialBtnSavePc, () => requestSavePc());
  bindRadialItemClick(radialBtnSettings, () => openSettings());

  // --------------------------------------------------------------------------
  // App Version & 1-Tap Update System (Android APK & Web PWA)
  // --------------------------------------------------------------------------
  let latestRelease = null;       // { version, apkUrl, checkedAt }
  let dismissedUpdateVersion = '';

  function compareVersions(v1, v2) {
    if (!v1 || !v2) return 0;
    const p1 = String(v1).replace(/^v/, '').split('.').map((x) => parseInt(x, 10) || 0);
    const p2 = String(v2).replace(/^v/, '').split('.').map((x) => parseInt(x, 10) || 0);
    const len = Math.max(p1.length, p2.length);
    for (let i = 0; i < len; i++) {
      const a = p1[i] || 0;
      const b = p2[i] || 0;
      if (a > b) return 1;
      if (a < b) return -1;
    }
    return 0;
  }

  // GitHub allows only 60 anonymous requests per hour, and the version is checked after every login
  async function fetchLatestRelease() {
    if (latestRelease && Date.now() - latestRelease.checkedAt < 10 * 60 * 1000) return latestRelease;
    const res = await fetch('https://api.github.com/repos/TM-TOMATO/PhonePC-Remote/releases/latest', { cache: 'no-store' });
    if (!res.ok) throw new Error(`GitHub API ${res.status}`);
    const data = await res.json();
    const apkAsset = (data.assets || []).find((a) => a.name && a.name.endsWith('.apk'));
    latestRelease = {
      version: (data.tag_name || '').replace(/^v/, ''),
      apkUrl: (apkAsset && apkAsset.browser_download_url) || '',
      checkedAt: Date.now()
    };
    return latestRelease;
  }

  // Returns true when an update can be installed, false when there is none, null when the check failed
  async function checkAppVersion() {
    const currentVer = isNativeApp && window.AndroidBridge.getAppVersionName ? window.AndroidBridge.getAppVersionName() : APP_VERSION;

    // Display current version
    if (authAppVersion) {
      authAppVersion.textContent = `PhonePC Remote v${currentVer}${isNativeApp ? ' (Android App)' : ' (Web)'}`;
    }
    if (appCurrentVersion) {
      appCurrentVersion.textContent = `현재 버전: v${currentVer}${isNativeApp ? ' (Android)' : ''}`;
    }

    let latestVersion = '';
    try {
      if (location.protocol === 'file:') {
        // The app is updated from GitHub only. What a connected PC claims must not decide it.
        const release = await fetchLatestRelease();
        latestVersion = release.apkUrl ? release.version : currentVer;
      } else {
        // A reload can only bring the files of the PC that serves this page
        const res = await fetch(`/api/version?t=${Date.now()}`, { cache: 'no-store' });
        latestVersion = (await res.json()).version;
      }
    } catch (e) {}
    if (!latestVersion) return null;
    if (compareVersions(latestVersion, currentVer) <= 0) return false;

    if (appUpdateBadge) {
      appUpdateBadge.textContent = `v${latestVersion} 업데이트 있음!`;
      appUpdateBadge.style.background = '#0ea5e9';
    }
    if (btnAuthUpdate) {
      btnAuthUpdate.textContent = `⚡ v${latestVersion} 앱 자동 업데이트!`;
      btnAuthUpdate.style.borderColor = 'var(--accent-cyan)';
      btnAuthUpdate.style.background = 'rgba(6, 182, 212, 0.28)';
      btnAuthUpdate.style.color = '#ffffff';
    }
    if (updateToast && dismissedUpdateVersion !== latestVersion) {
      const toastText = updateToast.querySelector('.update-toast-text');
      if (toastText) toastText.textContent = `⚡ 최신 버전(v${latestVersion})이 있습니다!`;
      updateToast.dataset.version = latestVersion;
      updateToast.classList.remove('hidden');
    }
    return true;
  }

  function setUpdateButtonText(text) {
    if (btnAuthUpdate) btnAuthUpdate.textContent = text;
    if (btnCheckUpdate) btnCheckUpdate.textContent = text;
  }

  async function performAppUpdate() {
    vibrate([40, 60, 40]);

    // 1. If running inside native Android App -> Trigger native in-app APK download & system install!
    if (isNativeApp) {
      setUpdateButtonText('⏳ 업데이트 확인 중...');
      const hasUpdate = await checkAppVersion();
      if (hasUpdate === false) {
        setUpdateButtonText('✅ 최신 버전입니다');
        return;
      }
      // Without a known APK the native side opens the release page in the browser
      window.AndroidBridge.downloadAndInstallApk(hasUpdate ? latestRelease.apkUrl : RELEASES_PAGE);
      setUpdateButtonText(hasUpdate ? '📥 다운로드 완료 대기...' : '🔄 앱 업데이트');
      return;
    }

    setUpdateButtonText('⏳ 업데이트 진행 중...');
    if (btnToastUpdate) btnToastUpdate.textContent = '⏳ 업데이트 중...';

    // 2. If running in web browser / PWA:
    // Clear CacheStorage
    if ('caches' in window) {
      try {
        const cacheNames = await caches.keys();
        await Promise.all(cacheNames.map((name) => caches.delete(name)));
      } catch (e) {}
    }

    // Unregister Service Workers
    if ('serviceWorker' in navigator) {
      try {
        const registrations = await navigator.serviceWorker.getRegistrations();
        for (let reg of registrations) {
          await reg.unregister();
        }
      } catch (e) {}
    }

    // Force hard reload with unique timestamp
    setTimeout(() => {
      const bustUrl = window.location.origin + window.location.pathname + '?update=' + Date.now();
      window.location.replace(bustUrl);
    }, 250);
  }

  if (btnAuthUpdate) {
    btnAuthUpdate.addEventListener('click', performAppUpdate);
  }

  if (btnCheckUpdate) {
    btnCheckUpdate.addEventListener('click', performAppUpdate);
  }

  if (btnToastUpdate) {
    btnToastUpdate.addEventListener('click', performAppUpdate);
  }

  if (btnToastClose) {
    btnToastClose.addEventListener('click', () => {
      dismissedUpdateVersion = updateToast.dataset.version || '';
      updateToast.classList.add('hidden');
    });
  }

  const btnAuthApk = document.getElementById('btn-auth-apk');
  if (btnAuthApk) {
    btnAuthApk.addEventListener('click', (e) => {
      if (isNativeApp) {
        e.preventDefault();
        vibrate(20);
        performAppUpdate();
      } else if (location.protocol === 'file:') {
        e.preventDefault();
        window.open(RELEASES_PAGE, '_blank');
      }
    });
  }

  // --------------------------------------------------------------------------
  // Initialization
  // --------------------------------------------------------------------------
  bindAllKeyButtons();
  setClickMode('left');
  loadSettings();
  lockPortrait(); // Lock to portrait mode on auth/connection hub
  renderSavedPcs();
  checkUrlAutoConnect();
  checkAppVersion();

})();
