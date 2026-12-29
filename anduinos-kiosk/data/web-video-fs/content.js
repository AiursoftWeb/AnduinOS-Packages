(() => {
  const CLS = "anduinos-kiosk-fs-video";
  const IDLE_CLS = "anduinos-kiosk-idle-cursor";
  const STYLE_ID = "anduinos-kiosk-fs-style";
  const IDLE_STYLE_ID = "anduinos-kiosk-idle-cursor-style";
  const IDLE_MS = 3000;

  const CSS = `
    html:has(.${CLS}),
    body:has(.${CLS}) {
      overflow: hidden !important;
      background: #000 !important;
    }
    body:has(.${CLS})::before {
      content: "" !important;
      position: fixed !important;
      inset: 0 !important;
      width: 100vw !important;
      height: 100vh !important;
      background: #000 !important;
      z-index: 2147483646 !important;
      pointer-events: none !important;
    }
    *:has(.${CLS}) {
      overflow: visible !important;
      transform: none !important;
      filter: none !important;
      perspective: none !important;
      contain: none !important;
      clip: auto !important;
      clip-path: none !important;
      mask: none !important;
      z-index: auto !important;
    }
    body:has(.${CLS}) > *:not(:has(.${CLS})):not(.${CLS}) {
      visibility: hidden !important;
      opacity: 0 !important;
      pointer-events: none !important;
    }
    video.${CLS} {
      position: fixed !important;
      inset: 0 !important;
      top: 0 !important;
      left: 0 !important;
      right: 0 !important;
      bottom: 0 !important;
      width: 100vw !important;
      height: 100vh !important;
      max-width: 100vw !important;
      max-height: 100vh !important;
      min-width: 100vw !important;
      min-height: 100vh !important;
      margin: 0 !important;
      padding: 0 !important;
      border: 0 !important;
      object-fit: contain !important;
      background: #000 !important;
      z-index: 2147483647 !important;
      visibility: visible !important;
      opacity: 1 !important;
    }
  `;

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = CSS;
    (document.head || document.documentElement).appendChild(style);
  }

  function pickPrimaryVideo() {
    const videos = Array.from(document.querySelectorAll("video"));
    let best = null;
    let bestScore = 0;
    for (const v of videos) {
      if (v.hidden) continue;
      const rect = v.getBoundingClientRect();
      const area = Math.max(rect.width * rect.height, v.videoWidth * v.videoHeight);
      if (area < 20000 && v.readyState < 1) continue;
      const playingBonus = !v.paused && !v.ended ? 1e9 : 0;
      const score = playingBonus + area;
      if (score > bestScore) {
        bestScore = score;
        best = v;
      }
    }
    return best;
  }

  function sync() {
    const best = pickPrimaryVideo();
    if (!best) return;
    ensureStyle();
    for (const prev of document.querySelectorAll(`video.${CLS}`)) {
      if (prev !== best) prev.classList.remove(CLS);
    }
    if (!best.classList.contains(CLS)) {
      best.classList.add(CLS);
    }
  }

  const observer = new MutationObserver(sync);
  observer.observe(document.documentElement, { childList: true, subtree: true });
  setInterval(sync, 1000);
  sync();

  // Auto-hide cursor in-place after 3s of pointer inactivity (zero OSD wake-up)
  if (!document.getElementById(IDLE_STYLE_ID)) {
    const idleStyle = document.createElement("style");
    idleStyle.id = IDLE_STYLE_ID;
    idleStyle.textContent = `
      html.${IDLE_CLS},
      html.${IDLE_CLS} * {
        cursor: none !important;
      }
    `;
    (document.head || document.documentElement).appendChild(idleStyle);
  }
  let idleTimer = null;
  function resetIdleCursor() {
    document.documentElement.classList.remove(IDLE_CLS);
    if (idleTimer !== null) clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      document.documentElement.classList.add(IDLE_CLS);
    }, IDLE_MS);
  }
  for (const ev of ["mousemove", "pointermove", "mousedown", "wheel"]) {
    window.addEventListener(ev, resetIdleCursor, { passive: true, capture: true });
  }
  resetIdleCursor();
})();
