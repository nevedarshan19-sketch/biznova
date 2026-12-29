/* BizNova Photorealistic 3D Indian Money Vault — Stacked Layered Note Bundles.
 * - Visualizes ONLY verified backend ledger records from /payments/vault (`visual_denominations`).
 * - Individual curved cotton-paper sheets with real thin edges rendered via THREE.InstancedMesh
 *   (shared geometry, textures & demand-based rendering for low GPU usage on Safari Apple Silicon).
 * - Denomination-specific real INR proportions, natural paper fiber & crease textures,
 *   colored elastic rubber bands wrapped around bundles, and organic imperfect stacking.
 * - Stylized illustrative currency-inspired artwork ONLY (no portraits, serial numbers,
 *   security threads, watermarks, or counterfeit-ready features).
 * - Permanent label: "DIGITAL RECEIPTS – ILLUSTRATIVE".
 * - Max 100 sheets per bundle; overflow automatically creates another bundle of the same denomination.
 * - Click any bundle (in 3D or inspector pills) to inspect exact note count, value & transaction history.
 * - Strict CSP safe: zero inline scripts, inline styles, or HTML string injection.
 */
(() => {
  'use strict';

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const mobileQuery = window.matchMedia('(max-width: 767px)');
  const lowMemory = Boolean(navigator.deviceMemory && navigator.deviceMemory <= 2);
  const POLL_MS = 12000;
  const SHEET_THICKNESS = 0.0046;
  const SHEET_PITCH = 0.0096;
  const MAX_VISIBLE_BUNDLES = 6;

  // Real Indian Rupee note aspect ratios scaled cleanly to scene units + distinct latex rubber band colors.
  const DENOM_SPECS = {
    500: { w: 1.600, h: 0.704, band: '#8f2d38', bandDark: '#5d1921', name: 'Warm Stone Grey' },    // 150 × 66 mm
    200: { w: 1.557, h: 0.704, band: '#1f6f4a', bandDark: '#12462e', name: 'Golden Yellow' },      // 146 × 66 mm
    100: { w: 1.515, h: 0.704, band: '#b97d1d', bandDark: '#7a500d', name: 'Lavender Purple' },    // 142 × 66 mm
    50:  { w: 1.440, h: 0.704, band: '#b64b34', bandDark: '#772c1c', name: 'Turquoise Blue' },     // 135 × 66 mm
    20:  { w: 1.376, h: 0.672, band: '#6d3464', bandDark: '#451d3f', name: 'Yellow-Green' },       // 129 × 63 mm
    10:  { w: 1.312, h: 0.672, band: '#1d6f78', bandDark: '#11454b', name: 'Warm Brown Orange' },  // 123 × 63 mm
  };

  // Deterministic pseudo-random helper so organic bundle irregularity stays identical across refreshes.
  function hashNoise(seed) {
    const x = Math.sin(seed * 127.1 + 311.7) * 43758.5453123;
    return x - Math.floor(x);
  }

  function getVisualDenoms(s) {
    if (Array.isArray(s?.visual_denominations)) return s.visual_denominations;
    return Array.isArray(s?.denominations) ? s.denominations : [];
  }

  let threePromise = null;
  function loadThree() {
    if (!threePromise) {
      threePromise = Promise.all([
        import('./vendor/three.module.min.js'),
        import('./vendor/RoundedBoxGeometry.js'),
        import('./vendor/RoomEnvironment.js'),
      ]).then(([THREE, rb, re]) => ({
        THREE,
        RoundedBoxGeometry: rb.RoundedBoxGeometry,
        RoomEnvironment: re.RoomEnvironment,
      }));
    }
    return threePromise;
  }

  function supportsWebGL() {
    try {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      if (!gl) return false;
      gl.getExtension('WEBGL_lose_context')?.loseContext();
      return true;
    } catch (_) {
      return false;
    }
  }

  function fmtINR(paise) {
    if (window.BizNovaCurrency) {
      return window.BizNovaCurrency.formatMoneyPaise(paise, 'INR');
    }
    const rupees = (Number(paise) || 0) / 100;
    return new Intl.NumberFormat('en-IN', {
      style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2,
    }).format(rupees);
  }

  /* ---------------------------------------------------------------- */
  /* Procedural photorealistic textures (shared / cached where safe)   */
  /* ---------------------------------------------------------------- */
  function createFeltTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = 256;
    const ctx = canvas.getContext('2d');
    const bg = ctx.createRadialGradient(256, 128, 24, 256, 128, 310);
    bg.addColorStop(0, '#0f4134');
    bg.addColorStop(0.58, '#082920');
    bg.addColorStop(1, '#041611');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, 512, 256);

    for (let i = 0; i < 6000; i += 1) {
      const x = hashNoise(i * 1.13) * 512;
      const y = hashNoise(i * 2.71) * 256;
      const a = 0.02 + hashNoise(i * 3.19) * 0.04;
      ctx.fillStyle = i % 2 === 0
        ? `rgba(190, 242, 100, ${a * 0.42})`
        : `rgba(0, 0, 0, ${a * 1.5})`;
      ctx.fillRect(x, y, 2, 1);
    }
    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.wrapS = THREE.RepeatWrapping;
    tex.wrapT = THREE.RepeatWrapping;
    tex.repeat.set(2, 1);
    return tex;
  }

  function createPaperBumpTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 256;
    canvas.height = 128;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#808080';
    ctx.fillRect(0, 0, 256, 128);

    // Cotton-rag paper fibers & micro tooth
    for (let i = 0; i < 2800; i += 1) {
      const x = hashNoise(i * 1.37) * 256;
      const y = hashNoise(i * 4.11) * 128;
      const v = Math.floor(96 + hashNoise(i * 5.23) * 64);
      ctx.fillStyle = `rgb(${v},${v},${v})`;
      ctx.fillRect(x, y, 1 + (i % 3), 1);
    }
    // Gentle handling creases (center fold + slight diagonal corner crease)
    const fold = ctx.createLinearGradient(116, 0, 140, 0);
    fold.addColorStop(0, 'rgba(128,128,128,0)');
    fold.addColorStop(0.46, 'rgba(54,54,54,0.5)');
    fold.addColorStop(0.54, 'rgba(190,190,190,0.28)');
    fold.addColorStop(1, 'rgba(128,128,128,0)');
    ctx.fillStyle = fold;
    ctx.fillRect(116, 0, 24, 128);

    ctx.strokeStyle = 'rgba(72,72,72,0.28)';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(20, 0);
    ctx.lineTo(0, 28);
    ctx.moveTo(234, 128);
    ctx.lineTo(256, 98);
    ctx.stroke();

    return new THREE.CanvasTexture(canvas);
  }

  function createPaperEdgeTexture(THREE, meta) {
    const canvas = document.createElement('canvas');
    canvas.width = 256;
    canvas.height = 16;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#efe9dc';
    ctx.fillRect(0, 0, 256, 16);
    // Subtle dyed ink bleed on note cut edges evocative of real cotton paper sheets
    ctx.fillStyle = meta.deep || '#5b564e';
    ctx.globalAlpha = 0.24;
    ctx.fillRect(0, 0, 256, 3);
    ctx.fillRect(0, 13, 256, 3);
    for (let i = 0; i < 420; i += 1) {
      const x = hashNoise(i * 2.1 + meta.denomination) * 256;
      const y = hashNoise(i * 3.7) * 16;
      ctx.fillStyle = i % 2 === 0 ? 'rgba(60,50,38,0.18)' : 'rgba(255,255,255,0.28)';
      ctx.fillRect(x, y, 2, 1);
    }
    ctx.globalAlpha = 1;
    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    return tex;
  }

  function createNoteFaceTexture(THREE, meta, maxAniso) {
    const w = 1024;
    const h = 480;
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');

    const base = meta.color || '#8a8f91';
    const light = meta.accent || '#e4e0dc';
    const deep = meta.deep || '#41464b';

    // Rich cotton-paper base gradient preserving unmistakable denomination hue across the entire note
    const bg = ctx.createLinearGradient(0, 0, w, h);
    bg.addColorStop(0, base);
    bg.addColorStop(0.22, light);
    bg.addColorStop(0.46, base);
    bg.addColorStop(0.8, base);
    bg.addColorStop(1, deep);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // Organic cotton fibers and subtle ink stipple
    for (let i = 0; i < 4600; i += 1) {
      const x = hashNoise(i * 1.9 + meta.denomination) * w;
      const y = hashNoise(i * 3.1 + meta.denomination) * h;
      const a = 0.018 + hashNoise(i * 7.3) * 0.044;
      ctx.fillStyle = i % 3 === 0 ? `rgba(255,255,255,${a})` : `rgba(28,24,18,${a * 0.85})`;
      ctx.fillRect(x, y, 2 + (i % 4), 1);
    }

    // Soft tinted edge panels (illustrative styling only)
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.2;
    ctx.fillRect(0, 0, 52, h);
    ctx.fillRect(w - 52, 0, 52, h);
    ctx.globalAlpha = 1;

    // Fine diagonal ornamental line background (purely decorative)
    ctx.save();
    ctx.strokeStyle = deep;
    ctx.globalAlpha = 0.09;
    ctx.lineWidth = 1.4;
    for (let i = -h; i < w + h; i += 18) {
      ctx.beginPath();
      ctx.moveTo(i, 0);
      ctx.lineTo(i - h * 0.62, h);
      ctx.stroke();
    }
    ctx.restore();

    // Stylized geometric rosette medallion (no national emblems or portraits)
    ctx.save();
    ctx.translate(w * 0.54, h * 0.5);
    for (let r = 0; r < 3; r += 1) {
      const radius = 138 - r * 28;
      ctx.strokeStyle = r === 1 ? '#ffffff' : deep;
      ctx.globalAlpha = r === 1 ? 0.46 : 0.22;
      ctx.lineWidth = r === 0 ? 2.6 : 1.6;
      ctx.beginPath();
      for (let a = 0; a <= Math.PI * 2 + 0.05; a += 0.05) {
        const wave = Math.sin(a * (16 + r * 6)) * (8 - r * 2);
        const px = Math.cos(a) * (radius + wave);
        const py = Math.sin(a) * (radius + wave);
        if (a === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.stroke();
    }
    ctx.globalAlpha = 0.28;
    ctx.fillStyle = base;
    for (let p = 0; p < 12; p += 1) {
      ctx.save();
      ctx.rotate((p * Math.PI) / 6);
      ctx.beginPath();
      ctx.moveTo(0, -16);
      ctx.quadraticCurveTo(20, -56, 0, -86);
      ctx.quadraticCurveTo(-20, -56, 0, -16);
      ctx.fill();
      ctx.restore();
    }
    ctx.restore();

    // Clean framed double border (fictional)
    ctx.strokeStyle = deep;
    ctx.lineWidth = 5;
    ctx.globalAlpha = 0.54;
    ctx.strokeRect(22, 22, w - 44, h - 44);
    ctx.lineWidth = 2;
    ctx.globalAlpha = 0.36;
    ctx.strokeRect(36, 36, w - 72, h - 72);
    ctx.globalAlpha = 1;

    // Stylized illustrative diamond motif in left margin (explicitly fictional — no portrait, no watermark)
    ctx.save();
    ctx.translate(198, h * 0.5);
    ctx.fillStyle = 'rgba(255,255,255,0.22)';
    ctx.beginPath();
    ctx.ellipse(0, 0, 96, 122, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = deep;
    ctx.globalAlpha = 0.34;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.moveTo(0, -56);
    ctx.lineTo(50, 0);
    ctx.lineTo(0, 56);
    ctx.lineTo(-50, 0);
    ctx.closePath();
    ctx.stroke();
    ctx.font = '800 58px "Sora Variable", sans-serif';
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.48;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('₹', 0, 4);
    ctx.restore();

    // Bold denomination numerals & ₹ symbol
    const drawNum = (text, x, y, size, align = 'left', color = deep, alpha = 0.94) => {
      ctx.save();
      ctx.font = `800 ${size}px "Sora Variable", sans-serif`;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      ctx.fillStyle = 'rgba(255,255,255,0.52)';
      ctx.fillText(text, x + 2, y + 2);
      ctx.globalAlpha = alpha;
      ctx.fillStyle = color;
      ctx.fillText(text, x, y);
      ctx.restore();
    };

    drawNum(meta.label, 68, 92, 68, 'left', deep, 0.95);
    drawNum(meta.label, w - 68, 98, 96, 'right', deep, 0.95);
    drawNum(meta.label, 68, h - 88, 66, 'left', deep, 0.9);
    drawNum(meta.label, w * 0.54, h * 0.5, 130, 'center', deep, 0.88);
    drawNum('₹', w - 90, h - 88, 78, 'right', deep, 0.84);

    // Clear illustrative lettering (zero legal bank wording, zero serial numbers)
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.72;
    ctx.font = '700 20px "Manrope Variable", sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('BIZNOVA DIGITAL LEDGER · ILLUSTRATIVE TOKEN', w * 0.54, 58);
    ctx.font = '700 16px "Manrope Variable", sans-serif';
    ctx.globalAlpha = 0.58;
    ctx.fillText('NOT LEGAL TENDER · DIGITAL RECEIPTS – ILLUSTRATIVE', w * 0.54, h - 50);
    ctx.globalAlpha = 1;

    // Subtle fold crease shadow & natural edge vignette
    const crease = ctx.createLinearGradient(w * 0.46, 0, w * 0.54, 0);
    crease.addColorStop(0, 'rgba(0,0,0,0)');
    crease.addColorStop(0.45, 'rgba(0,0,0,0.08)');
    crease.addColorStop(0.5, 'rgba(255,255,255,0.16)');
    crease.addColorStop(0.56, 'rgba(0,0,0,0.06)');
    crease.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = crease;
    ctx.fillRect(w * 0.46, 0, w * 0.08, h);

    const vignette = ctx.createRadialGradient(w / 2, h / 2, h * 0.34, w / 2, h / 2, w * 0.62);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(28, 22, 16, 0.22)');
    ctx.fillStyle = vignette;
    ctx.fillRect(0, 0, w, h);

    // Soft cotton cut-edge hairline
    ctx.strokeStyle = 'rgba(42, 34, 24, 0.32)';
    ctx.lineWidth = 4;
    ctx.strokeRect(2, 2, w - 4, h - 4);

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = Math.min(4, maxAniso || 1);
    return tex;
  }

  /* ---------------------------------------------------------------- */
  /* Genuine thin curved 3D banknote sheet geometry (with edge rims!)  */
  /* ---------------------------------------------------------------- */
  function createThickNoteSheetGeometry(THREE, w, h) {
    // BoxGeometry with slight longitudinal paper wave & corner curl so side edges
    // catch real directional light from every angle (never disappearing edge-on).
    // Material group 0 = edges (0,1,4,5), group 1 = top/bottom printed faces (2,3).
    const geom = new THREE.BoxGeometry(w, SHEET_THICKNESS, h, 8, 1, 2);
    const pos = geom.attributes.position;
    for (let i = 0; i < pos.count; i += 1) {
      const x = pos.getX(i);
      const y = pos.getY(i);
      const z = pos.getZ(i);
      const nx = x / (w / 2);
      const nz = z / (h / 2);
      // Organic slight paper curl + gentle crease wave
      const curl = (nx * nx * 0.007) + (nz * nz * 0.0032) + Math.sin(nx * 2.5) * 0.0028;
      const cornerLift = Math.max(0, Math.abs(nx) * Math.abs(nz) - 0.55) * 0.006;
      const ripple = Math.sin(nx * 6.0 + nz * 2.4) * 0.0009;
      pos.setY(i, y + curl + cornerLift + ripple);
    }
    geom.computeVertexNormals();
    return geom;
  }

  /* ---------------------------------------------------------------- */
  /* Wrapped elastic colored rubber-band loop around a real bundle     */
  /* ---------------------------------------------------------------- */
  function createRubberBandGeometry(THREE, bundleDepth, bundleHeight, bandRadius = 0.014) {
    const hw = bundleDepth / 2 + 0.014;
    const hh = Math.max(0.032, bundleHeight / 2 + 0.009);
    const r = Math.min(0.028, hh * 0.58);
    // Build a smooth closed loop wrapping around the Y-Z plane (across top, edges & bottom of bundle).
    const pts = [
      new THREE.Vector3(0,  hh, -hw + r),
      new THREE.Vector3(0,  hh,  0),
      new THREE.Vector3(0,  hh,  hw - r),
      new THREE.Vector3(0,  hh * 0.55,  hw + 0.005),
      new THREE.Vector3(0, -hh * 0.55,  hw + 0.005),
      new THREE.Vector3(0, -hh,  hw - r),
      new THREE.Vector3(0, -hh,  0),
      new THREE.Vector3(0, -hh, -hw + r),
      new THREE.Vector3(0, -hh * 0.55, -hw - 0.005),
      new THREE.Vector3(0,  hh * 0.55, -hw - 0.005),
    ];
    const curve = new THREE.CatmullRomCurve3(pts, true, 'centripetal', 0.45);
    return new THREE.TubeGeometry(curve, 36, bandRadius, 7, true);
  }

  function createCrossBandGeometry(THREE, bundleWidth, bundleHeight, bandRadius = 0.0125) {
    const hw = bundleWidth / 2 + 0.016;
    const hh = Math.max(0.032, bundleHeight / 2 + 0.016);
    const r = Math.min(0.028, hh * 0.55);
    const pts = [
      new THREE.Vector3(-hw + r,  hh, 0),
      new THREE.Vector3( 0,       hh, 0),
      new THREE.Vector3( hw - r,  hh, 0),
      new THREE.Vector3( hw + 0.005,  hh * 0.52, 0),
      new THREE.Vector3( hw + 0.005, -hh * 0.52, 0),
      new THREE.Vector3( hw - r, -hh, 0),
      new THREE.Vector3( 0,      -hh, 0),
      new THREE.Vector3(-hw + r, -hh, 0),
      new THREE.Vector3(-hw - 0.005, -hh * 0.52, 0),
      new THREE.Vector3(-hw - 0.005,  hh * 0.52, 0),
    ];
    const curve = new THREE.CatmullRomCurve3(pts, true, 'centripetal', 0.45);
    return new THREE.TubeGeometry(curve, 40, bandRadius, 7, true);
  }

  function createContactShadowTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 128;
    canvas.height = 64;
    const ctx = canvas.getContext('2d');
    const g = ctx.createRadialGradient(64, 32, 8, 64, 32, 58);
    g.addColorStop(0, 'rgba(0,0,0,0.68)');
    g.addColorStop(0.55, 'rgba(0,0,0,0.32)');
    g.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 128, 64);
    return new THREE.CanvasTexture(canvas);
  }

  function createTrayLabelTexture(THREE, meta) {
    const canvas = document.createElement('canvas');
    canvas.width = 256;
    canvas.height = 64;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = 'rgba(4, 24, 19, 0.94)';
    ctx.fillRect(0, 0, 256, 64);
    ctx.strokeStyle = 'rgba(212, 185, 118, 0.72)';
    ctx.lineWidth = 3;
    ctx.strokeRect(4, 4, 248, 56);
    ctx.fillStyle = meta.accent || '#bef264';
    ctx.font = '800 32px "Sora Variable", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(meta.label, 128, 34);
    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    return tex;
  }

  /* ---------------------------------------------------------------- */
  /* Organic multi-bundle desk layout per denomination bay             */
  /* ---------------------------------------------------------------- */
  function bundlePlacement(bIdx, count, totalVisible) {
    const h = count * SHEET_PITCH + 0.012;
    if (totalVisible === 1) {
      return { x: 0, y0: 0, z: -0.02, rotY: 0.028, h };
    }
    if (totalVisible === 2) {
      const two = [
        { x: -0.06, y0: 0.0, z: -0.92, rotY: -0.055 },
        { x:  0.07, y0: 0.0, z:  0.54, rotY:  0.048 },
      ];
      return { ...two[bIdx], h };
    }
    // Natural slightly rotated, gently overlapping stepped desk stack of cash bundles
    const presets = [
      { x: -0.05, y0: 0.0,  z: -1.16, rotY: -0.055 },
      { x:  0.07, y0: 0.0,  z: -0.06, rotY:  0.048 },
      { x: -0.04, y0: 0.0,  z:  1.04, rotY: -0.038 },
      { x:  0.04, y0: 1.00, z: -0.58, rotY:  0.075 },
      { x: -0.05, y0: 1.00, z:  0.52, rotY: -0.068 },
      { x:  0.02, y0: 1.98, z: -0.02, rotY:  0.095 },
    ];
    const p = presets[bIdx] || { x: 0, y0: 0, z: 0, rotY: 0 };
    return { x: p.x, y0: p.y0, z: p.z, rotY: p.rotY, h };
  }

  function mountVault(root) {
    let state = null;
    try { state = JSON.parse(root.dataset.vaultState || '{}'); } catch (_) { return; }
    let visDenoms = getVisualDenoms(state);
    if (!state || !visDenoms.length) return;

    const stage = $('[data-vault-stage]', root);
    const modeBadge = $('[data-vault-mode]', root);
    const toast = $('[data-vault-toast]', root);
    const inspector = $('[data-vault-inspector]', root);
    const periodBtns = $$('[data-vault-period]', root);
    const customForm = $('[data-vault-custom]', root);
    const fullBtn = $('[data-vault-fullscreen]', root);
    const refreshBtn = $('[data-vault-refresh]', root);
    const resetCamBtn = $('[data-vault-reset-cam]', root);
    const knownInIds = new Set((state.recent_transactions || []).map(tx => tx.payment_id));
    const knownOutKeys = new Set((state.recent_outgoing || []).map(tx => `${tx.kind}:${tx.id}`));

    let selectedDenom = visDenoms.find(d => d.total_notes > 0)?.denomination || 500;
    let selectedBundleNo = null; // null = all bundles of selected denomination
    let sceneController = null;
    let pollingTimer = 0;
    let initStarted = false;
    let currentPeriod = state.period?.key || '30d';
    let currentFrom = state.period?.from || '';
    let currentTo = state.period?.to || '';

    function setModeBadge(text) {
      if (!modeBadge) return;
      if (text) {
        modeBadge.textContent = text;
        modeBadge.hidden = false;
      } else {
        modeBadge.hidden = true;
      }
    }

    function showToast(msg, isOutgoing = false) {
      if (!toast) return;
      toast.textContent = msg;
      toast.classList.toggle('is-outgoing', isOutgoing);
      toast.hidden = false;
      window.setTimeout(() => { toast.hidden = true; }, 5500);
    }

    function renderInspector() {
      if (!inspector) return;
      const denom = visDenoms.find(d => d.denomination === selectedDenom) || visDenoms[0];
      if (!denom) return;
      if (selectedBundleNo !== null && !denom.bundles.some(b => b.bundle_no === selectedBundleNo)) {
        selectedBundleNo = null;
      }
      const activeBundle = selectedBundleNo !== null
        ? denom.bundles.find(b => b.bundle_no === selectedBundleNo)
        : null;

      const title = $('[data-vi-title]', inspector);
      const summary = $('[data-vi-summary]', inspector);
      const metaEl = $('[data-vi-bundle-meta]', inspector);
      const bundlesBox = $('[data-vi-bundles]', inspector);
      const tbody = $('[data-vi-contribs]', inspector);

      if (title) {
        title.textContent = activeBundle
          ? `${denom.label} Vault · Bundle ${activeBundle.bundle_no}`
          : `${denom.label} Vault · ${denom.name}`;
      }
      if (summary) {
        if (activeBundle) {
          const nw = activeBundle.notes === 1 ? 'note' : 'notes';
          const bVal = activeBundle.value_formatted || fmtINR(activeBundle.notes * denom.denomination * 100);
          summary.textContent = `${activeBundle.notes}/${activeBundle.capacity} ${nw} · ${bVal}${activeBundle.full ? ' · FULL BUNDLE' : ''}`;
        } else {
          const nw = denom.total_notes === 1 ? 'note' : 'notes';
          summary.textContent = `${denom.bundle_count} bundle${denom.bundle_count === 1 ? '' : 's'} · ${denom.total_notes.toLocaleString('en-IN')} ${nw} · ${denom.value_formatted}` +
            (denom.last_updated ? ` · Updated ${denom.last_updated}` : ' · No available notes in range');
        }
      }
      if (metaEl) {
        metaEl.textContent = activeBundle
          ? `Showing transactions inside Bundle ${activeBundle.bundle_no} (click "All bundles" to view the whole stack).`
          : 'Click any 3D bundle or pill below to inspect its exact notes and history.';
      }

      if (bundlesBox) {
        bundlesBox.textContent = '';
        if (!denom.bundles.length) {
          const empty = document.createElement('span');
          empty.className = 'vault-bundle-pill';
          empty.textContent = '0 notes in this period';
          bundlesBox.appendChild(empty);
        } else {
          if (denom.bundles.length > 1) {
            const allBtn = document.createElement('button');
            allBtn.type = 'button';
            allBtn.className = `vault-bundle-pill${selectedBundleNo === null ? ' is-active' : ''}`;
            allBtn.textContent = `All ${denom.bundles.length} bundles`;
            allBtn.addEventListener('click', () => {
              selectedBundleNo = null;
              renderInspector();
              sceneController?.highlight(selectedDenom, null);
            });
            bundlesBox.appendChild(allBtn);
          }
          denom.bundles.forEach(b => {
            const pill = document.createElement('button');
            pill.type = 'button';
            pill.className = `vault-bundle-pill${b.full ? ' is-full' : ''}${selectedBundleNo === b.bundle_no ? ' is-active' : ''}`;
            pill.textContent = `Bundle ${b.bundle_no}: ${b.notes}/${b.capacity}${b.full ? ' · FULL' : ''}`;
            pill.addEventListener('click', () => {
              selectedBundleNo = b.bundle_no;
              renderInspector();
              sceneController?.highlight(selectedDenom, b.bundle_no);
            });
            bundlesBox.appendChild(pill);
          });
        }
      }

      const rows = activeBundle && Array.isArray(activeBundle.contributions)
        ? activeBundle.contributions
        : (denom.contributions || []);

      if (tbody) {
        tbody.textContent = '';
        if (!rows.length) {
          const tr = document.createElement('tr');
          const td = document.createElement('td');
          td.colSpan = 5;
          td.textContent = 'No verified incoming payments contributed to this selection in the chosen date range.';
          tr.appendChild(td);
          tbody.appendChild(tr);
        } else {
          rows.forEach(c => {
            const tr = document.createElement('tr');
            const tdInv = document.createElement('td');
            if (c.url) {
              const a = document.createElement('a');
              a.href = c.url;
              a.textContent = c.invoice_no;
              tdInv.appendChild(a);
            } else {
              tdInv.textContent = c.invoice_no || (c.kind === 'change' ? 'Change returned' : '—');
            }
            const tdCust = document.createElement('td');
            tdCust.textContent = c.kind === 'change'
              ? c.customer_name || 'Change from verified payouts'
              : `${c.customer_name} (${c.method})`;
            const tdNotes = document.createElement('td');
            tdNotes.textContent = `${c.notes} × ${denom.label}`;
            const tdVal = document.createElement('td');
            tdVal.textContent = c.value_formatted;
            const tdTime = document.createElement('td');
            tdTime.textContent = c.paid_at_label || '—';
            tr.append(tdInv, tdCust, tdNotes, tdVal, tdTime);
            tbody.appendChild(tr);
          });
        }
      }

      $$('[data-vault-denom]', root).forEach(card => {
        card.classList.toggle('is-selected', Number(card.dataset.vaultDenom) === selectedDenom);
      });
    }

    function renderDOM(prevCounts = null) {
      visDenoms = getVisualDenoms(state);
      const setText = (sel, text) => { const el = $(sel, root); if (el) el.textContent = text; };

      const visualNotes = Number.isFinite(state.visual_total_notes) ? state.visual_total_notes : state.total_notes;
      const visualBundles = Number.isFinite(state.visual_total_bundles) ? state.visual_total_bundles : state.total_bundles;
      const visualRemainder = Number.isFinite(state.visual_remainder_paise) ? state.visual_remainder_paise : state.remainder_paise;
      const visualRemainderFmt = state.visual_remainder_formatted || state.remainder_formatted || '₹0.00';
      const shortfallPaise = Number(state.shortfall_paise || 0);
      const isReconciled = typeof state.visual_reconciled === 'boolean' ? state.visual_reconciled : state.reconciled;

      setText('[data-vk-total]', state.total_received_formatted);
      setText('[data-vk-available]', state.available_balance_formatted || state.total_received_formatted);
      setText('[data-vk-paid]', state.total_paid_formatted || '₹0.00');
      setText('[data-vk-out-txns]', `${(state.total_outgoing_transactions || 0).toLocaleString('en-IN')} outgoing`);
      setText('[data-vk-txns]', `${state.total_transactions.toLocaleString('en-IN')} incoming`);
      setText('[data-vk-today]', state.today_collections_formatted);
      setText('[data-vk-today-txns]', `${state.today_transactions} received today`);
      setText('[data-vk-today-paid]', state.today_paid_formatted || '₹0.00');
      setText('[data-vk-today-out-txns]', `${state.today_outgoing_transactions || 0} paid today`);
      setText('[data-vk-notes]', `${(visualNotes || 0).toLocaleString('en-IN')}`);
      setText('[data-vk-bundles]', `${visualBundles} bundle${visualBundles === 1 ? '' : 's'} (max 100/bundle)`);
      setText('[data-vk-period-label]', state.period?.label || 'Last 30 days');
      setText('[data-vk-last-updated]', state.last_updated || 'No receipts yet');

      if (state.source_breakdown) {
        setText('[data-vs-online]', state.source_breakdown.online?.formatted || '₹0.00');
        setText('[data-vs-bank]', state.source_breakdown.bank?.formatted || '₹0.00');
        setText('[data-vs-cash]', state.source_breakdown.cash?.formatted || '₹0.00');
      }

      const remWrap = $('[data-vk-remainder-wrap]', root);
      const remVal = $('[data-vk-remainder]', root);
      if (remWrap && remVal) {
        remWrap.hidden = !visualRemainder;
        remVal.textContent = visualRemainderFmt;
      }

      const sfWrap = $('[data-vk-shortfall-wrap]', root);
      const sfVal = $('[data-vk-shortfall]', root);
      if (sfWrap && sfVal) {
        sfWrap.hidden = !shortfallPaise;
        sfVal.textContent = state.shortfall_formatted || fmtINR(shortfallPaise);
      }

      const recEl = $('[data-vk-reconciled]', root);
      if (recEl) {
        recEl.textContent = isReconciled ? '✓ Reconciled to exact paise' : 'Check totals';
      }

      const lastTxEl = $('[data-vk-last-tx]', root);
      if (lastTxEl) {
        lastTxEl.textContent = state.last_transaction
          ? `${state.last_transaction.net_formatted} · ${state.last_transaction.invoice_no} (${state.last_transaction.paid_at_label})`
          : 'No verified receipts in this range yet';
      }

      const grid = $('[data-vault-denom-grid]', root);
      if (grid) {
        visDenoms.forEach(d => {
          const card = $(`[data-vault-denom="${d.denomination}"]`, grid);
          if (card) {
            const bCount = $('[data-vd-bundles]', card);
            const val = $('[data-vd-value]', card);
            const notes = $('[data-vd-notes]', card);
            const mini = $('[data-vd-mini]', card);
            if (bCount) bCount.textContent = `${d.bundle_count} bundle${d.bundle_count === 1 ? '' : 's'}`;
            if (val) val.textContent = d.value_formatted;
            if (notes) notes.textContent = `${d.total_notes.toLocaleString('en-IN')} note${d.total_notes === 1 ? '' : 's'}`;
            if (mini) {
              mini.textContent = '';
              d.bundles.slice(0, 3).forEach(b => {
                const span = document.createElement('span');
                span.textContent = `Bundle ${b.bundle_no}: ${b.notes} note${b.notes === 1 ? '' : 's'}`;
                mini.appendChild(span);
              });
              if (d.bundles.length > 3) {
                const more = document.createElement('span');
                more.textContent = `+${d.bundles.length - 3} more bundle${d.bundles.length - 3 === 1 ? '' : 's'}`;
                mini.appendChild(more);
              }
            }
          }
          const fb = $(`[data-vfb="${d.denomination}"]`, root);
          if (fb) fb.textContent = `${d.total_notes}`;
          const fbStack = $(`[data-vfb-stack="${d.denomination}"]`, root);
          if (fbStack) {
            const layers = d.total_notes === 0 ? 0 : Math.min(8, Math.max(1, Math.ceil(d.total_notes / 16)));
            fbStack.dataset.layers = String(layers);
          }
        });
      }

      periodBtns.forEach(btn => {
        btn.classList.toggle('is-active', btn.dataset.vaultPeriod === currentPeriod);
      });
      renderInspector();
      if (sceneController) {
        sceneController.update(visDenoms, prevCounts);
        sceneController.highlight(selectedDenom, selectedBundleNo);
      }
    }

    async function init3D() {
      if (!stage || initStarted) return;
      initStarted = true;
      if (reducedMotion || mobileQuery.matches || lowMemory || !supportsWebGL()) {
        setModeBadge(
          reducedMotion ? 'Reduced motion · static view'
            : lowMemory ? 'Lightweight view'
              : mobileQuery.matches ? 'Mobile layered view'
                : '2D layered view'
        );
        return;
      }
      try {
        const { THREE, RoundedBoxGeometry, RoomEnvironment } = await loadThree();
        if (!stage.isConnected) return;

        const width = Math.max(320, stage.clientWidth);
        const height = Math.max(300, stage.clientHeight);
        const scene = new THREE.Scene();

        const camera = new THREE.PerspectiveCamera(31, width / height, 0.1, 100);
        let targetAngle = 0.08;
        let targetPitch = 0.56;
        let targetDist = 10.1;
        let camAngle = targetAngle;
        let camPitch = targetPitch;
        let camDist = targetDist;

        const renderer = new THREE.WebGLRenderer({
          antialias: true,
          alpha: true,
          powerPreference: 'default',
        });
        const maxAniso = renderer.capabilities.getMaxAnisotropy?.() || 1;
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(width, height);
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 0.94;
        renderer.shadowMap.enabled = true;
        renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        stage.appendChild(renderer.domElement);

        const pmrem = new THREE.PMREMGenerator(renderer);
        const envTarget = pmrem.fromScene(new RoomEnvironment(), 0.04);
        scene.environment = envTarget.texture;

        // Balanced warm key light (preserves rich denomination color & crisp edge shadows without washing white)
        const keyLight = new THREE.DirectionalLight(0xfff4dd, 1.88);
        keyLight.position.set(5.2, 10.6, 6.2);
        keyLight.castShadow = true;
        keyLight.shadow.mapSize.set(1024, 1024);
        keyLight.shadow.bias = -0.0005;
        keyLight.shadow.camera.left = -8.5;
        keyLight.shadow.camera.right = 8.5;
        keyLight.shadow.camera.top = 5.5;
        keyLight.shadow.camera.bottom = -5.5;
        scene.add(keyLight);

        scene.add(new THREE.HemisphereLight(0xd9fff0, 0x052118, 0.58));

        const rimLight = new THREE.PointLight(0xd9f99d, 1.4, 22);
        rimLight.position.set(-7.2, 4.6, -5.2);
        scene.add(rimLight);

        // Dark emerald baize counting desk with brushed metal bezel
        const feltTex = createFeltTexture(THREE);
        const deskFrame = new THREE.Mesh(
          new RoundedBoxGeometry(12.3, 0.36, 5.05, 4, 0.14),
          new THREE.MeshStandardMaterial({ color: 0x0a1e19, metalness: 0.62, roughness: 0.34 })
        );
        deskFrame.position.y = -0.22;
        deskFrame.receiveShadow = true;
        scene.add(deskFrame);

        const feltTop = new THREE.Mesh(
          new THREE.PlaneGeometry(11.82, 4.58),
          new THREE.MeshStandardMaterial({ map: feltTex, roughness: 0.92, metalness: 0.04 })
        );
        feltTop.rotation.x = -Math.PI / 2;
        feltTop.position.y = -0.035;
        feltTop.receiveShadow = true;
        scene.add(feltTop);

        const brassMat = new THREE.MeshStandardMaterial({ color: 0xd4b976, metalness: 0.85, roughness: 0.28 });
        const bumpTex = createPaperBumpTexture(THREE);
        const shadowTex = createContactShadowTexture(THREE);
        const slotGeom = new RoundedBoxGeometry(1.76, 0.03, 3.92, 2, 0.015);
        const slotMat = new THREE.MeshStandardMaterial({ color: 0x05241c, roughness: 0.92, metalness: 0.06 });
        const dividerGeom = new THREE.BoxGeometry(0.022, 0.036, 3.96);
        const placardGeom = new THREE.PlaneGeometry(1.14, 0.285);
        const hitMat = new THREE.MeshBasicMaterial({ visible: false });
        const ringGeom = new THREE.RingGeometry(0.92, 0.99, 48);
        ringGeom.rotateX(-Math.PI / 2);
        const ringMat = new THREE.MeshBasicMaterial({
          color: 0xbef264, transparent: true, opacity: 0.78, side: THREE.DoubleSide,
        });
        const activeRing = new THREE.Mesh(ringGeom, ringMat);
        activeRing.visible = false;
        scene.add(activeRing);

        const bayMap = new Map();
        const bundleAnchors = new Map(); // `${denom}:${bundleNo}` -> world {x,y,z,scale}
        let hitTargets = [];
        const flyingNotes = [];
        const pulseAnims = []; // gentle bounce settle when bundle created/updated
        const dummy = new THREE.Object3D();
        const tint = new THREE.Color();

        const spacing = 1.9;
        const startX = -((visDenoms.length - 1) * spacing) / 2;

        visDenoms.forEach((d, idx) => {
          const spec = DENOM_SPECS[d.denomination] || { w: 1.5, h: 0.7, band: '#8f2d38', bandDark: '#5d1921' };
          const group = new THREE.Group();
          group.position.set(startX + idx * spacing, 0, 0);
          group.userData.denom = d.denomination;

          const slot = new THREE.Mesh(slotGeom, slotMat);
          slot.position.y = -0.02;
          slot.receiveShadow = true;
          slot.userData = { denom: d.denomination, bundleNo: null };
          group.add(slot);

          if (idx < visDenoms.length - 1) {
            const divider = new THREE.Mesh(dividerGeom, brassMat);
            divider.position.set(spacing / 2, 0.0, 0);
            group.add(divider);
          }

          const labelTex = createTrayLabelTexture(THREE, d);
          const placard = new THREE.Mesh(
            placardGeom,
            new THREE.MeshStandardMaterial({ map: labelTex, roughness: 0.44, metalness: 0.25 })
          );
          placard.rotation.x = -Math.PI / 2 + 0.14;
          placard.position.set(0, 0.015, 2.02);
          placard.userData = { denom: d.denomination, bundleNo: null };
          group.add(placard);

          // Real denomination-specific note dimensions with thin 4-sided edge skirts
          const noteGeom = createThickNoteSheetGeometry(THREE, spec.w, spec.h);
          const faceTex = createNoteFaceTexture(THREE, d, maxAniso);
          const edgeTex = createPaperEdgeTexture(THREE, d);

          const edgeMat = new THREE.MeshStandardMaterial({
            map: edgeTex,
            bumpMap: bumpTex,
            bumpScale: 0.005,
            roughness: 0.88,
            metalness: 0.01,
          });
          const faceMat = new THREE.MeshStandardMaterial({
            map: faceTex,
            bumpMap: bumpTex,
            bumpScale: 0.009,
            roughness: 0.78,
            metalness: 0.02,
          });
          // BoxGeometry face order: +x, -x, +y (top), -y (bottom), +z, -z
          const multiMat = [edgeMat, edgeMat, faceMat, faceMat, edgeMat, edgeMat];

          // Up to 600 individual thick curved sheets in ONE InstancedMesh draw call per denomination
          const maxInstances = 600;
          const instanced = new THREE.InstancedMesh(noteGeom, multiMat, maxInstances);
          instanced.count = 0;
          instanced.castShadow = true;
          instanced.receiveShadow = true;
          group.add(instanced);

          // Realistic colored latex rubber-band material per denomination
          const bandMat = new THREE.MeshStandardMaterial({
            color: spec.band,
            emissive: spec.bandDark,
            emissiveIntensity: 0.12,
            roughness: 0.48,
            metalness: 0.05,
          });

          const extrasGroup = new THREE.Group();
          group.add(extrasGroup);

          bayMap.set(d.denomination, {
            group, slot, placard, instanced, extrasGroup, noteGeom,
            faceMat, edgeMat, bandMat, faceTex, edgeTex, labelTex, spec, meta: d,
          });
          scene.add(group);
        });

        let rafId = 0;
        let lastTime = performance.now();
        let disposed = false;
        let needsRender = true;
        let dirtySince = 0;

        function wake() {
          needsRender = true;
          dirtySince = performance.now();
          if (!rafId && !disposed) {
            lastTime = performance.now();
            rafId = requestAnimationFrame(tick);
          }
        }

        function updateHighlight(denom, bundleNo) {
          const key = bundleNo !== null ? `${denom}:${bundleNo}` : null;
          const anchor = (key && bundleAnchors.get(key)) || bundleAnchors.get(`${denom}:1`);
          if (!anchor) {
            activeRing.visible = false;
            wake();
            return;
          }
          activeRing.position.set(anchor.x, anchor.y + 0.012, anchor.z);
          activeRing.scale.set(anchor.sx, 1, anchor.sz);
          activeRing.visible = true;
          wake();
        }

        function disposeExtras(group) {
          while (group.children.length) {
            const child = group.children.pop();
            if (child.userData.disposableGeom) child.geometry?.dispose?.();
            if (child.userData.disposableMat) child.material?.dispose?.();
          }
        }

        function rebuildBundles(denoms, prevCounts) {
          bundleAnchors.clear();
          hitTargets = [];
          bayMap.forEach(bay => {
            hitTargets.push(bay.slot, bay.placard);
            disposeExtras(bay.extrasGroup);
          });

          denoms.forEach(d => {
            const bay = bayMap.get(d.denomination);
            if (!bay) return;

            const visibleBundles = d.bundles.slice(0, MAX_VISIBLE_BUNDLES);
            let instanceIdx = 0;
            const prevQty = prevCounts ? (prevCounts[d.denomination] || 0) : d.total_notes;
            const delta = prevCounts ? (d.total_notes - prevQty) : 0;

            visibleBundles.forEach((b, bIdx) => {
              const count = Math.min(100, b.notes);
              const pl = bundlePlacement(bIdx, count, visibleBundles.length);
              const bandX = (hashNoise(d.denomination * 31 + bIdx * 17) - 0.5) * 0.14;

              // Ambient contact shadow under each bundle
              const shadow = new THREE.Mesh(
                new THREE.PlaneGeometry(bay.spec.w + 0.34, bay.spec.h + 0.34),
                new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, opacity: 0.88, depthWrite: false })
              );
              shadow.rotation.x = -Math.PI / 2;
              shadow.position.set(pl.x, pl.y0 + 0.002, pl.z + 0.025);
              shadow.rotation.z = pl.rotY;
              shadow.userData.disposableGeom = true;
              shadow.userData.disposableMat = true;
              bay.extrasGroup.add(shadow);

              // Individually placed thick curved banknotes (max 100 per bundle)
              for (let s = 0; s < count && instanceIdx < bay.instanced.instanceMatrix.count; s += 1) {
                const seed = d.denomination * 97 + bIdx * 1009 + s * 13;
                const jx = (hashNoise(seed) - 0.5) * 0.036;
                const jz = (hashNoise(seed + 1) - 0.5) * 0.028;
                const jrot = (hashNoise(seed + 2) - 0.5) * 0.055;
                const topFan = (s === count - 1 && count > 5) ? 0.048 : 0;
                const slightTiltX = (hashNoise(seed + 3) - 0.5) * 0.012;
                const slightTiltZ = (hashNoise(seed + 4) - 0.5) * 0.008;

                dummy.position.set(
                  pl.x + jx,
                  pl.y0 + 0.005 + s * SHEET_PITCH,
                  pl.z + jz + (topFan * 0.25)
                );
                dummy.rotation.set(slightTiltX, pl.rotY + jrot + topFan, slightTiltZ);
                dummy.scale.set(1, 1, 1);
                dummy.updateMatrix();
                bay.instanced.setMatrixAt(instanceIdx, dummy.matrix);

                // Subtle per-sheet warm cotton-paper tone variation so layers visually separate cleanly
                const shade = 0.91 + hashNoise(seed + 7) * 0.13;
                tint.setRGB(shade, shade * 0.992, shade * 0.975);
                bay.instanced.setColorAt(instanceIdx, tint);
                instanceIdx += 1;
              }

              // Colored elastic rubber band wrapped snugly around the bundle (count >= 8)
              if (count >= 8) {
                const bundleHeight = count * SHEET_PITCH + 0.006;
                const bandGeom = createRubberBandGeometry(THREE, bay.spec.h, bundleHeight, count >= 75 ? 0.016 : 0.013);
                const band = new THREE.Mesh(bandGeom, bay.bandMat);
                band.position.set(pl.x + bandX, pl.y0 + bundleHeight / 2 + 0.003, pl.z);
                band.rotation.y = pl.rotY + (hashNoise(d.denomination + bIdx * 19) - 0.5) * 0.05;
                band.castShadow = true;
                band.receiveShadow = true;
                band.userData = { disposableGeom: true, denom: d.denomination, bundleNo: b.bundle_no };
                bay.extrasGroup.add(band);

                // Full 100-note bundles receive a realistic second perpendicular rubber band
                if (b.full) {
                  const crossGeom = createCrossBandGeometry(THREE, bay.spec.w, bundleHeight, 0.014);
                  const crossBand = new THREE.Mesh(crossGeom, bay.bandMat);
                  crossBand.position.set(pl.x, pl.y0 + bundleHeight / 2 + 0.003, pl.z);
                  crossBand.rotation.y = pl.rotY + 0.03;
                  crossBand.castShadow = true;
                  crossBand.receiveShadow = true;
                  crossBand.userData = { disposableGeom: true, denom: d.denomination, bundleNo: b.bundle_no };
                  bay.extrasGroup.add(crossBand);
                  pulseAnims.push({ mesh: crossBand, t: 0 });
                }
              }

              // Invisible raycast hit sleeve matching this exact bundle for crisp click-to-inspect
              const sleeveH = Math.max(0.08, count * SHEET_PITCH + 0.02);
              const sleeve = new THREE.Mesh(
                new THREE.BoxGeometry(bay.spec.w + 0.08, sleeveH, bay.spec.h + 0.08),
                hitMat
              );
              sleeve.position.set(pl.x, pl.y0 + sleeveH / 2, pl.z);
              sleeve.rotation.y = pl.rotY;
              sleeve.userData = { disposableGeom: true, denom: d.denomination, bundleNo: b.bundle_no };
              bay.extrasGroup.add(sleeve);
              hitTargets.push(sleeve);

              bundleAnchors.set(`${d.denomination}:${b.bundle_no}`, {
                x: bay.group.position.x + pl.x,
                y: pl.y0,
                z: pl.z,
                sx: bay.spec.w * 0.62,
                sz: bay.spec.h * 0.76,
              });
            });

            bay.instanced.count = instanceIdx;
            bay.instanced.instanceMatrix.needsUpdate = true;
            if (bay.instanced.instanceColor) bay.instanced.instanceColor.needsUpdate = true;

            // Live curved paper note fly-in / fly-out animation when ledger updates
            if (delta !== 0) {
              const isIncoming = delta > 0;
              const spawnCount = Math.min(6, Math.abs(delta));
              for (let i = 0; i < spawnCount; i += 1) {
                const flying = new THREE.Mesh(bay.noteGeom, [bay.edgeMat, bay.edgeMat, bay.faceMat, bay.faceMat, bay.edgeMat, bay.edgeMat]);
                const bx = bay.group.position.x;
                const topY = 0.24 + Math.min(1.8, (d.bundles[0]?.notes || 8) * SHEET_PITCH);
                const startPos = isIncoming
                  ? new THREE.Vector3(bx + (i - 2) * 0.22, 3.6 + i * 0.3, 1.85)
                  : new THREE.Vector3(bx, topY, 0);
                const targetPos = isIncoming
                  ? new THREE.Vector3(bx, topY, 0)
                  : new THREE.Vector3(bx + (i - 2) * 0.34, 4.1 + i * 0.28, -2.0);
                flying.position.copy(startPos);
                flying.castShadow = true;
                scene.add(flying);
                flyingNotes.push({ mesh: flying, startPos, targetPos, isIncoming, t: -i * 0.12 });
              }
            }
          });

          updateHighlight(selectedDenom, selectedBundleNo);
          wake();
        }

        function updateCamera() {
          const x = camDist * Math.sin(camAngle) * Math.cos(camPitch);
          const y = camDist * Math.sin(camPitch);
          const z = camDist * Math.cos(camAngle) * Math.cos(camPitch);
          camera.position.set(x, y, z);
          camera.lookAt(0, 0.32, 0.05);
        }

        updateCamera();
        rebuildBundles(visDenoms, null);
        stage.classList.add('is-live');

        // Smooth pointer orbit, wheel/pinch zoom & bundle raycasting
        const raycaster = new THREE.Raycaster();
        const pointer = new THREE.Vector2();
        const activePointers = new Map();
        let dragging = false, moved = false, dragStartX = 0, dragStartY = 0, startA = 0, startP = 0, pinchStartDist = 0, pinchStartZoom = targetDist;
        const canvas = renderer.domElement;

        canvas.addEventListener('pointerdown', e => {
          activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
          if (activePointers.size === 2) {
            const [a, b] = [...activePointers.values()];
            pinchStartDist = Math.hypot(a.x - b.x, a.y - b.y);
            pinchStartZoom = targetDist;
            dragging = false;
            return;
          }
          dragging = true; moved = false;
          dragStartX = e.clientX; dragStartY = e.clientY;
          startA = targetAngle; startP = targetPitch;
          canvas.setPointerCapture?.(e.pointerId);
        });
        canvas.addEventListener('pointermove', e => {
          if (activePointers.has(e.pointerId)) {
            activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
          }
          if (activePointers.size === 2) {
            const [a, b] = [...activePointers.values()];
            const d = Math.hypot(a.x - b.x, a.y - b.y);
            if (pinchStartDist > 0) {
              targetDist = Math.max(4.8, Math.min(16.5, pinchStartZoom * (pinchStartDist / Math.max(10, d))));
              wake();
            }
            return;
          }
          if (!dragging) return;
          const dx = e.clientX - dragStartX;
          const dy = e.clientY - dragStartY;
          if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
          targetAngle = Math.max(-1.25, Math.min(1.25, startA - dx * 0.0054));
          targetPitch = Math.max(0.22, Math.min(1.26, startP + dy * 0.0044));
          wake();
        });
        const endPointer = e => {
          const wasSingle = activePointers.size === 1;
          activePointers.delete(e.pointerId);
          if (!wasSingle) { dragging = false; return; }
          dragging = false;
          if (!moved) {
            const rect = canvas.getBoundingClientRect();
            pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
            pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
            raycaster.setFromCamera(pointer, camera);
            const hits = raycaster.intersectObjects(hitTargets, false);
            if (hits.length && hits[0].object.userData.denom) {
              selectedDenom = hits[0].object.userData.denom;
              selectedBundleNo = hits[0].object.userData.bundleNo ?? null;
              renderInspector();
              updateHighlight(selectedDenom, selectedBundleNo);
            }
          }
        };
        canvas.addEventListener('pointerup', endPointer);
        canvas.addEventListener('pointercancel', endPointer);
        canvas.addEventListener('wheel', e => {
          e.preventDefault();
          targetDist = Math.max(4.8, Math.min(16.5, targetDist + e.deltaY * 0.006));
          wake();
        }, { passive: false });

        canvas.addEventListener('webglcontextlost', e => {
          e.preventDefault();
          stage.classList.remove('is-live');
          setModeBadge('2D fallback active');
        });
        canvas.addEventListener('webglcontextrestored', () => {
          stage.classList.add('is-live');
          setModeBadge('');
          wake();
        });

        function tick(now) {
          if (disposed) return;
          rafId = 0;
          const dt = Math.min(0.05, (now - lastTime) / 1000);
          lastTime = now;

          const camDelta = Math.abs(targetAngle - camAngle) + Math.abs(targetPitch - camPitch) + Math.abs(targetDist - camDist);
          camAngle += (targetAngle - camAngle) * Math.min(1, dt * 8.5);
          camPitch += (targetPitch - camPitch) * Math.min(1, dt * 8.5);
          camDist += (targetDist - camDist) * Math.min(1, dt * 8.5);
          updateCamera();

          for (let i = flyingNotes.length - 1; i >= 0; i -= 1) {
            const fn = flyingNotes[i];
            fn.t += dt * 1.45;
            if (fn.t >= 0) {
              const p = Math.min(1, fn.t);
              const eased = fn.isIncoming ? (1 - Math.pow(1 - p, 3)) : (p * p * p);
              fn.mesh.position.lerpVectors(fn.startPos, fn.targetPos, eased);
              fn.mesh.position.y += Math.sin(p * Math.PI) * 0.62;
              fn.mesh.rotation.set(
                Math.sin(p * Math.PI) * 0.32,
                (fn.isIncoming ? (1 - eased) : eased) * 1.5,
                Math.sin(p * Math.PI * 2) * 0.1
              );
              if (p >= 1) {
                scene.remove(fn.mesh);
                flyingNotes.splice(i, 1);
              }
            }
          }

          for (let i = pulseAnims.length - 1; i >= 0; i -= 1) {
            const pa = pulseAnims[i];
            pa.t += dt * 2.4;
            const s = 1 + Math.sin(Math.min(Math.PI, pa.t * Math.PI)) * 0.04;
            pa.mesh.scale.set(s, s, s);
            if (pa.t >= 1) {
              pa.mesh.scale.set(1, 1, 1);
              pulseAnims.splice(i, 1);
            }
          }

          renderer.render(scene, camera);

          const stillAnimating = camDelta > 0.0012 || flyingNotes.length > 0 || pulseAnims.length > 0 || needsRender || (now - dirtySince < 240);
          needsRender = false;
          if (stillAnimating) {
            rafId = requestAnimationFrame(tick);
          }
        }

        const onResize = () => {
          if (!stage.clientWidth || !stage.clientHeight) return;
          camera.aspect = stage.clientWidth / stage.clientHeight;
          camera.updateProjectionMatrix();
          renderer.setSize(stage.clientWidth, stage.clientHeight);
          wake();
        };
        window.addEventListener('resize', onResize);

        sceneController = {
          update: (denoms, prev) => rebuildBundles(denoms, prev),
          highlight: (denom, bNo) => updateHighlight(denom, bNo),
          resetView: () => { targetAngle = 0.08; targetPitch = 0.56; targetDist = 10.1; wake(); },
          dispose: () => {
            disposed = true;
            if (rafId) cancelAnimationFrame(rafId);
            window.removeEventListener('resize', onResize);
            bayMap.forEach(b => {
              disposeExtras(b.extrasGroup);
              b.noteGeom.dispose();
              b.faceTex.dispose();
              b.edgeTex.dispose();
              b.labelTex.dispose();
              b.faceMat.dispose();
              b.edgeMat.dispose();
              b.bandMat.dispose();
            });
            slotGeom.dispose();
            slotMat.dispose();
            dividerGeom.dispose();
            placardGeom.dispose();
            brassMat.dispose();
            hitMat.dispose();
            ringGeom.dispose();
            ringMat.dispose();
            bumpTex.dispose();
            feltTex.dispose();
            shadowTex.dispose();
            envTarget.dispose();
            pmrem.dispose();
            renderer.dispose();
          },
        };
        window.addEventListener('pagehide', () => sceneController?.dispose(), { once: true });
        wake();
      } catch (_) {
        stage.classList.remove('is-live');
        setModeBadge('2D layered view');
      }
    }

    async function fetchVault(period, dFrom = '', dTo = '', isPoll = false) {
      const qs = new URLSearchParams({ period });
      if (period === 'custom' && dFrom && dTo) {
        qs.set('from', dFrom);
        qs.set('to', dTo);
      }
      try {
        const res = await fetch(`/payments/vault?${qs.toString()}`, {
          headers: { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
          credentials: 'same-origin',
        });
        if (!res.ok) return;
        const next = await res.json();
        if (!next.ok) return;
        if (isPoll && next.signature === state.signature) return;

        const prevCounts = {};
        getVisualDenoms(state).forEach(d => { prevCounts[d.denomination] = d.total_notes; });

        const addedIn = (next.recent_transactions || []).filter(tx => !knownInIds.has(tx.payment_id));
        const addedOut = (next.recent_outgoing || []).filter(tx => !knownOutKeys.has(`${tx.kind}:${tx.id}`));
        (next.recent_transactions || []).forEach(tx => knownInIds.add(tx.payment_id));
        (next.recent_outgoing || []).forEach(tx => knownOutKeys.add(`${tx.kind}:${tx.id}`));

        state = next;
        currentPeriod = next.period.key;
        currentFrom = next.period.from;
        currentTo = next.period.to;
        renderDOM(isPoll ? prevCounts : null);

        if (isPoll && addedIn.length) {
          const sum = addedIn.reduce((acc, tx) => acc + tx.net_paise, 0);
          showToast(`+${fmtINR(sum)} verified receipt${addedIn.length === 1 ? '' : 's'} added to the vault`, false);
        } else if (isPoll && addedOut.length) {
          const sum = addedOut.reduce((acc, tx) => acc + tx.amount_paise, 0);
          showToast(`−${fmtINR(sum)} verified outgoing payout deducted`, true);
        }
      } catch (_) {
        // Retry silently on next poll cycle.
      }
    }

    // Interactions
    $$('[data-vault-denom]', root).forEach(card => {
      card.addEventListener('click', () => {
        selectedDenom = Number(card.dataset.vaultDenom);
        selectedBundleNo = null;
        renderInspector();
        sceneController?.highlight(selectedDenom, null);
      });
    });

    periodBtns.forEach(btn => {
      btn.addEventListener('click', () => {
        const key = btn.dataset.vaultPeriod;
        if (key === 'custom') {
          if (customForm) customForm.hidden = false;
          periodBtns.forEach(b => b.classList.toggle('is-active', b.dataset.vaultPeriod === 'custom'));
          return;
        }
        if (customForm) customForm.hidden = true;
        fetchVault(key, '', '', false);
      });
    });

    customForm?.addEventListener('submit', e => {
      e.preventDefault();
      const fd = new FormData(customForm);
      fetchVault('custom', String(fd.get('from') || ''), String(fd.get('to') || ''), false);
    });

    resetCamBtn?.addEventListener('click', () => sceneController?.resetView?.());
    refreshBtn?.addEventListener('click', () => fetchVault(currentPeriod, currentFrom, currentTo, true));
    fullBtn?.addEventListener('click', () => {
      if (document.fullscreenElement === root) document.exitFullscreen?.();
      else root.requestFullscreen?.();
    });

    renderDOM(null);

    // Lazy-load Three.js scene when the Money Vault nears the viewport
    if ('IntersectionObserver' in window && stage) {
      const io = new IntersectionObserver(entries => {
        if (entries.some(en => en.isIntersecting)) {
          io.disconnect();
          init3D();
        }
      }, { rootMargin: '240px 0px' });
      io.observe(stage);
    } else {
      init3D();
    }

    pollingTimer = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        fetchVault(currentPeriod, currentFrom, currentTo, true);
      }
    }, POLL_MS);
    window.addEventListener('pagehide', () => clearInterval(pollingTimer), { once: true });
  }

  function init() {
    $$('[data-money-vault]').forEach(mountVault);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
