/* BizNova Photorealistic 3D Indian Money Vault — Layered Individual Paper Notes.
 * - Uses ONLY verified backend ledger records from /payments/vault.
 * - Renders individual thin, gently curved cotton-paper sheets via THREE.InstancedMesh
 *   (6 draw calls total — smooth 60fps on MacBook, Windows laptops & tablets).
 * - Original fictional currency-inspired artwork ONLY (no legal portraits/serials/seals).
 * - Max 100 individual sheets per bundle; overflow starts separate adjacent bundles of the same denomination.
 * - Live incoming fly-in AND outgoing fly-out curved note animations.
 * - Tracks physical cash, bank transfers and online receipts strictly separately.
 */
(() => {
  'use strict';

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const mobileQuery = window.matchMedia('(max-width: 767px)');
  const POLL_MS = 12000;
  const NOTE_W = 1.56;
  const NOTE_H = 0.78;
  const SHEET_PITCH = 0.0115;

  // Deterministic pseudo-random helper so stacks look organically fanned yet identical across refreshes.
  function hashNoise(seed) {
    const x = Math.sin(seed * 127.1 + 311.7) * 43758.5453123;
    return x - Math.floor(x);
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
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(rupees);
  }

  /* ---------------------------------------------------------------- */
  /* Procedural photorealistic fictional paper note textures           */
  /* ---------------------------------------------------------------- */
  function createFeltTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = 256;
    const ctx = canvas.getContext('2d');
    const bg = ctx.createRadialGradient(256, 128, 20, 256, 128, 300);
    bg.addColorStop(0, '#0f3d31');
    bg.addColorStop(0.6, '#08271f');
    bg.addColorStop(1, '#041712');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, 512, 256);

    // Fine baize felt weave grain
    for (let i = 0; i < 6500; i += 1) {
      const x = hashNoise(i * 1.13) * 512;
      const y = hashNoise(i * 2.71) * 256;
      const a = 0.025 + hashNoise(i * 3.19) * 0.04;
      ctx.fillStyle = i % 2 === 0 ? `rgba(190, 242, 100, ${a * 0.45})` : `rgba(0, 0, 0, ${a * 1.4})`;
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
    // Horizontal & vertical cotton-rag fibers
    for (let i = 0; i < 2400; i += 1) {
      const x = hashNoise(i * 1.37) * 256;
      const y = hashNoise(i * 4.11) * 128;
      const v = Math.floor(105 + hashNoise(i * 5.23) * 52);
      ctx.fillStyle = `rgb(${v},${v},${v})`;
      ctx.fillRect(x, y, 1 + (i % 3), 1);
    }
    // Subtle center fold crease line
    const fold = ctx.createLinearGradient(118, 0, 138, 0);
    fold.addColorStop(0, 'rgba(128,128,128,0)');
    fold.addColorStop(0.5, 'rgba(65,65,65,0.45)');
    fold.addColorStop(1, 'rgba(128,128,128,0)');
    ctx.fillStyle = fold;
    ctx.fillRect(118, 0, 20, 128);
    const tex = new THREE.CanvasTexture(canvas);
    return tex;
  }

  function createNoteFaceTexture(THREE, meta) {
    const w = 1024;
    const h = 512;
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');

    const base = meta.color || '#8f948e';
    const light = meta.accent || '#dad6ca';
    const deep = meta.deep || '#4d524c';

    // Warm cotton-paper base gradient
    const bg = ctx.createLinearGradient(0, 0, w, h);
    bg.addColorStop(0, light);
    bg.addColorStop(0.28, '#f7f4ec');
    bg.addColorStop(0.52, light);
    bg.addColorStop(0.84, base);
    bg.addColorStop(1, deep);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    // Subtle paper fiber noise & ink undertone
    for (let i = 0; i < 4200; i += 1) {
      const x = hashNoise(i * 1.9 + meta.denomination) * w;
      const y = hashNoise(i * 3.1 + meta.denomination) * h;
      const a = 0.02 + hashNoise(i * 7.3) * 0.045;
      ctx.fillStyle = i % 3 === 0 ? `rgba(255,255,255,${a})` : `rgba(30,26,20,${a * 0.85})`;
      ctx.fillRect(x, y, 2 + (i % 4), 1);
    }

    // Soft side bands evocative of fine printed currency paper
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.22;
    ctx.fillRect(0, 0, 48, h);
    ctx.fillRect(w - 48, 0, 48, h);
    ctx.globalAlpha = 1;

    // Fine diagonal ornamental security-style micro lines (fictional)
    ctx.save();
    ctx.strokeStyle = deep;
    ctx.globalAlpha = 0.1;
    ctx.lineWidth = 1.5;
    for (let i = -h; i < w + h; i += 16) {
      ctx.beginPath();
      ctx.moveTo(i, 0);
      ctx.lineTo(i - h * 0.65, h);
      ctx.stroke();
    }
    ctx.restore();

    // Guilloché-inspired rosette medallion (purely geometric, fictional)
    ctx.save();
    ctx.translate(w * 0.52, h * 0.5);
    for (let r = 0; r < 3; r += 1) {
      const radius = 152 - r * 30;
      ctx.strokeStyle = r === 1 ? '#ffffff' : deep;
      ctx.globalAlpha = r === 1 ? 0.42 : 0.22;
      ctx.lineWidth = r === 0 ? 2.6 : 1.6;
      ctx.beginPath();
      for (let a = 0; a <= Math.PI * 2 + 0.05; a += 0.05) {
        const wave = Math.sin(a * (18 + r * 6)) * (9 - r * 2);
        const px = Math.cos(a) * (radius + wave);
        const py = Math.sin(a) * (radius + wave);
        if (a === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.stroke();
    }
    // Lotus-inspired fictional center star
    ctx.globalAlpha = 0.3;
    ctx.fillStyle = base;
    for (let p = 0; p < 12; p += 1) {
      ctx.save();
      ctx.rotate((p * Math.PI) / 6);
      ctx.beginPath();
      ctx.moveTo(0, -18);
      ctx.quadraticCurveTo(22, -62, 0, -96);
      ctx.quadraticCurveTo(-22, -62, 0, -18);
      ctx.fill();
      ctx.restore();
    }
    ctx.restore();

    // Double ornamental border frame
    ctx.strokeStyle = deep;
    ctx.lineWidth = 5;
    ctx.globalAlpha = 0.58;
    ctx.strokeRect(22, 22, w - 44, h - 44);
    ctx.lineWidth = 2;
    ctx.globalAlpha = 0.42;
    ctx.strokeRect(36, 36, w - 72, h - 72);
    ctx.globalAlpha = 1;

    // Corner bleed bars
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.55;
    for (let b = 0; b < 5; b += 1) {
      ctx.fillRect(0, 74 + b * 22, 18, 9);
      ctx.fillRect(w - 18, 74 + b * 22, 18, 9);
    }
    ctx.globalAlpha = 1;

    // Subtle paper-window band on left (clean light area, NO human portrait)
    const winGrad = ctx.createRadialGradient(205, 256, 20, 205, 256, 130);
    winGrad.addColorStop(0, 'rgba(255,255,255,0.68)');
    winGrad.addColorStop(1, 'rgba(255,255,255,0.0)');
    ctx.fillStyle = winGrad;
    ctx.beginPath();
    ctx.ellipse(205, 256, 118, 152, 0, 0, Math.PI * 2);
    ctx.fill();

    // Delicate fictional watermark emblem inside left window
    ctx.save();
    ctx.translate(205, 256);
    ctx.strokeStyle = deep;
    ctx.globalAlpha = 0.28;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(0, 0, 56, 0, Math.PI * 2);
    ctx.stroke();
    ctx.font = '800 54px "Sora Variable", sans-serif';
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.34;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('₹', 0, 4);
    ctx.restore();

    // Subtle vertical woven line (fictional)
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.32;
    ctx.fillRect(368, 22, 5, h - 44);
    ctx.globalAlpha = 1;

    // Prominent crisp denomination numerals & ₹ symbol
    const drawNum = (text, x, y, size, align = 'left', color = deep, alpha = 0.94) => {
      ctx.save();
      ctx.font = `800 ${size}px "Sora Variable", sans-serif`;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      ctx.fillStyle = 'rgba(255,255,255,0.55)';
      ctx.fillText(text, x + 2, y + 2);
      ctx.globalAlpha = alpha;
      ctx.fillStyle = color;
      ctx.fillText(text, x, y);
      ctx.restore();
    };

    drawNum(meta.label, 68, 102, 74, 'left', deep, 0.95);
    drawNum(meta.label, w - 68, 110, 104, 'right', deep, 0.95);
    drawNum(meta.label, 68, h - 98, 72, 'left', deep, 0.9);
    drawNum(meta.label, w * 0.54, h * 0.5, 138, 'center', deep, 0.88);
    drawNum('₹', w - 92, h - 98, 86, 'right', deep, 0.85);

    // Original fictional header / footer lettering
    ctx.fillStyle = deep;
    ctx.globalAlpha = 0.72;
    ctx.font = '700 22px "Manrope Variable", sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('BIZNOVA DIGITAL LEDGER · ILLUSTRATIVE TOKEN', w * 0.52, 62);
    ctx.font = '700 17px "Manrope Variable", sans-serif';
    ctx.globalAlpha = 0.58;
    ctx.fillText('NOT LEGAL TENDER · DIGITAL REPRESENTATION ONLY', w * 0.52, h - 54);
    ctx.globalAlpha = 1;

    // Realistic center fold crease shading & subtle edge wear vignette
    const crease = ctx.createLinearGradient(w * 0.47, 0, w * 0.53, 0);
    crease.addColorStop(0, 'rgba(0,0,0,0)');
    crease.addColorStop(0.45, 'rgba(0,0,0,0.09)');
    crease.addColorStop(0.5, 'rgba(255,255,255,0.16)');
    crease.addColorStop(0.56, 'rgba(0,0,0,0.06)');
    crease.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = crease;
    ctx.fillRect(w * 0.47, 0, w * 0.06, h);

    const vignette = ctx.createRadialGradient(w / 2, h / 2, h * 0.35, w / 2, h / 2, w * 0.62);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(28, 22, 16, 0.22)');
    ctx.fillStyle = vignette;
    ctx.fillRect(0, 0, w, h);

    // Slightly darker paper-cut rim border
    ctx.strokeStyle = 'rgba(42, 34, 24, 0.35)';
    ctx.lineWidth = 4;
    ctx.strokeRect(2, 2, w - 4, h - 4);

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = 8;
    return tex;
  }

  /* ---------------------------------------------------------------- */
  /* Slightly curved, ruffled organic paper-sheet BufferGeometry       */
  /* ---------------------------------------------------------------- */
  function createNoteSheetGeometry(THREE) {
    const geom = new THREE.PlaneGeometry(NOTE_W, NOTE_H, 16, 5);
    geom.rotateX(-Math.PI / 2);
    const pos = geom.attributes.position;
    for (let i = 0; i < pos.count; i += 1) {
      const x = pos.getX(i);
      const z = pos.getZ(i);
      const nx = x / (NOTE_W / 2);
      const nz = z / (NOTE_H / 2);
      // Gentle natural paper wave & slight upward corner curl
      const curl = (nx * nx * 0.0085) + (nz * nz * 0.004) + Math.sin(nx * 2.4) * 0.0035;
      const ripple = Math.sin(nx * 6.5 + nz * 2.2) * 0.0012;
      pos.setY(i, curl + ripple);
    }
    geom.computeVertexNormals();
    return geom;
  }

  function createContactShadowTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 128;
    canvas.height = 64;
    const ctx = canvas.getContext('2d');
    const g = ctx.createRadialGradient(64, 32, 8, 64, 32, 58);
    g.addColorStop(0, 'rgba(0,0,0,0.62)');
    g.addColorStop(0.55, 'rgba(0,0,0,0.28)');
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
    ctx.fillStyle = 'rgba(4, 24, 19, 0.92)';
    ctx.fillRect(0, 0, 256, 64);
    ctx.strokeStyle = 'rgba(212, 185, 118, 0.7)';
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

  function mountVault(root) {
    let state = null;
    try { state = JSON.parse(root.dataset.vaultState || '{}'); } catch (_) { return; }
    if (!state || !Array.isArray(state.denominations)) return;

    const stage = $('[data-vault-stage]', root);
    const toast = $('[data-vault-toast]', root);
    const inspector = $('[data-vault-inspector]', root);
    const periodBtns = $$('[data-vault-period]', root);
    const customForm = $('[data-vault-custom]', root);
    const fullBtn = $('[data-vault-fullscreen]', root);
    const refreshBtn = $('[data-vault-refresh]', root);
    const resetCamBtn = $('[data-vault-reset-cam]', root);
    const knownInIds = new Set((state.recent_transactions || []).map(tx => tx.payment_id));
    const knownOutKeys = new Set((state.recent_outgoing || []).map(tx => `${tx.kind}:${tx.id}`));

    let selectedDenom = state.denominations.find(d => d.total_notes > 0)?.denomination || 500;
    let sceneController = null;
    let pollingTimer = 0;
    let currentPeriod = state.period?.key || '30d';
    let currentFrom = state.period?.from || '';
    let currentTo = state.period?.to || '';

    function showToast(msg, isOutgoing = false) {
      if (!toast) return;
      toast.textContent = msg;
      toast.classList.toggle('is-outgoing', isOutgoing);
      toast.hidden = false;
      window.setTimeout(() => { toast.hidden = true; }, 5500);
    }

    function renderInspector() {
      if (!inspector) return;
      const denom = state.denominations.find(d => d.denomination === selectedDenom) || state.denominations[0];
      if (!denom) return;
      const title = $('[data-vi-title]', inspector);
      const summary = $('[data-vi-summary]', inspector);
      const bundlesBox = $('[data-vi-bundles]', inspector);
      const tbody = $('[data-vi-contribs]', inspector);
      if (title) title.textContent = `${denom.label} Vault · ${denom.name}`;
      if (summary) {
        const noteWord = denom.total_notes === 1 ? 'note' : 'notes';
        summary.textContent = `${denom.bundle_count} bundle${denom.bundle_count === 1 ? '' : 's'} · ${denom.total_notes.toLocaleString('en-IN')} ${noteWord} · ${denom.value_formatted}` +
          (denom.last_updated ? ` · Updated ${denom.last_updated}` : ' · No verified notes in range');
      }
      if (bundlesBox) {
        bundlesBox.textContent = '';
        if (!denom.bundles.length) {
          const empty = document.createElement('span');
          empty.className = 'vault-bundle-pill';
          empty.textContent = '0 notes in this period';
          bundlesBox.appendChild(empty);
        } else {
          denom.bundles.forEach(b => {
            const pill = document.createElement('span');
            pill.className = `vault-bundle-pill${b.full ? ' is-full' : ''}`;
            pill.textContent = `Bundle ${b.bundle_no}: ${b.notes}/${b.capacity} notes${b.full ? ' · FULL' : ''}`;
            bundlesBox.appendChild(pill);
          });
        }
      }
      if (tbody) {
        tbody.textContent = '';
        if (!denom.contributions.length) {
          const tr = document.createElement('tr');
          const td = document.createElement('td');
          td.colSpan = 5;
          td.textContent = 'No verified incoming payments contributed to this denomination in the selected date range.';
          tr.appendChild(td);
          tbody.appendChild(tr);
        } else {
          denom.contributions.forEach(c => {
            const tr = document.createElement('tr');
            const tdInv = document.createElement('td');
            const a = document.createElement('a');
            a.href = c.url;
            a.textContent = c.invoice_no;
            tdInv.appendChild(a);
            const tdCust = document.createElement('td');
            tdCust.textContent = `${c.customer_name} (${c.method})`;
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
      const setText = (sel, text) => { const el = $(sel, root); if (el) el.textContent = text; };
      setText('[data-vk-total]', state.total_received_formatted);
      setText('[data-vk-available]', state.available_balance_formatted || state.total_received_formatted);
      setText('[data-vk-paid]', state.total_paid_formatted || '₹0.00');
      setText('[data-vk-out-txns]', `${(state.total_outgoing_transactions || 0).toLocaleString('en-IN')} outgoing`);
      setText('[data-vk-txns]', `${state.total_transactions.toLocaleString('en-IN')} incoming`);
      setText('[data-vk-today]', state.today_collections_formatted);
      setText('[data-vk-today-txns]', `${state.today_transactions} received today`);
      setText('[data-vk-today-paid]', state.today_paid_formatted || '₹0.00');
      setText('[data-vk-today-out-txns]', `${state.today_outgoing_transactions || 0} paid today`);
      setText('[data-vk-notes]', `${state.total_notes.toLocaleString('en-IN')}`);
      setText('[data-vk-bundles]', `${state.total_bundles} bundle${state.total_bundles === 1 ? '' : 's'} (max 100/bundle)`);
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
        remWrap.hidden = !state.remainder_paise;
        remVal.textContent = state.remainder_formatted;
      }
      const lastTxEl = $('[data-vk-last-tx]', root);
      if (lastTxEl) {
        lastTxEl.textContent = state.last_transaction
          ? `${state.last_transaction.net_formatted} · ${state.last_transaction.invoice_no} (${state.last_transaction.paid_at_label})`
          : 'No verified online payments in this range yet';
      }

      const grid = $('[data-vault-denom-grid]', root);
      if (grid) {
        state.denominations.forEach(d => {
          const card = $(`[data-vault-denom="${d.denomination}"]`, grid);
          if (!card) return;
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
          const fb = $(`[data-vfb="${d.denomination}"]`, root);
          if (fb) fb.textContent = `${d.total_notes}`;
        });
      }

      periodBtns.forEach(btn => {
        btn.classList.toggle('is-active', btn.dataset.vaultPeriod === currentPeriod);
      });
      renderInspector();
      if (sceneController) {
        sceneController.update(state.denominations, prevCounts);
      }
    }

    async function init3D() {
      if (!stage || reducedMotion || mobileQuery.matches || !supportsWebGL()) return;
      try {
        const { THREE, RoundedBoxGeometry, RoomEnvironment } = await loadThree();
        if (!stage.isConnected) return;

        const width = Math.max(320, stage.clientWidth);
        const height = Math.max(280, stage.clientHeight);
        const scene = new THREE.Scene();

        const camera = new THREE.PerspectiveCamera(32, width / height, 0.1, 100);
        let targetAngle = 0.04;
        let targetPitch = 0.62;
        let targetDist = 10.6;
        let camAngle = targetAngle;
        let camPitch = targetPitch;
        let camDist = targetDist;

        const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(width, height);
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.06;
        renderer.shadowMap.enabled = true;
        renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        stage.appendChild(renderer.domElement);

        const pmrem = new THREE.PMREMGenerator(renderer);
        scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

        // Warm realistic money-counting desk lighting
        const keyLight = new THREE.DirectionalLight(0xfff6e5, 2.2);
        keyLight.position.set(4.5, 11.5, 6.2);
        keyLight.castShadow = true;
        keyLight.shadow.mapSize.set(1024, 1024);
        keyLight.shadow.bias = -0.0005;
        keyLight.shadow.camera.left = -8;
        keyLight.shadow.camera.right = 8;
        keyLight.shadow.camera.top = 5;
        keyLight.shadow.camera.bottom = -5;
        scene.add(keyLight);

        const fillLight = new THREE.HemisphereLight(0xe6fff5, 0x062019, 0.72);
        scene.add(fillLight);

        const rimLight = new THREE.PointLight(0xd9f99d, 1.5, 20);
        rimLight.position.set(-7, 5, -5);
        scene.add(rimLight);

        // Premium dark emerald baize money-counting desk with brass bezel trim
        const feltTex = createFeltTexture(THREE);
        const deskFrame = new THREE.Mesh(
          new RoundedBoxGeometry(12.2, 0.36, 4.9, 4, 0.14),
          new THREE.MeshStandardMaterial({ color: 0x0b1f1a, metalness: 0.62, roughness: 0.32 })
        );
        deskFrame.position.y = -0.22;
        deskFrame.receiveShadow = true;
        scene.add(deskFrame);

        const feltTop = new THREE.Mesh(
          new THREE.PlaneGeometry(11.75, 4.45),
          new THREE.MeshStandardMaterial({ map: feltTex, roughness: 0.92, metalness: 0.04 })
        );
        feltTop.rotation.x = -Math.PI / 2;
        feltTop.position.y = -0.035;
        feltTop.receiveShadow = true;
        scene.add(feltTop);

        const brassMat = new THREE.MeshStandardMaterial({ color: 0xd4b976, metalness: 0.85, roughness: 0.28 });
        const noteGeom = createNoteSheetGeometry(THREE);
        const bumpTex = createPaperBumpTexture(THREE);
        const shadowTex = createContactShadowTexture(THREE);
        const strapGeom = new THREE.BoxGeometry(0.18, 1.0, NOTE_H + 0.035);
        const strapMat = new THREE.MeshStandardMaterial({
          color: 0xf4ecd8,
          roughness: 0.85,
          metalness: 0.02,
          bumpMap: bumpTex,
          bumpScale: 0.004,
        });

        const bayMap = new Map();
        const hitTargets = [];
        const flyingNotes = [];
        const dummy = new THREE.Object3D();

        const spacing = 1.9;
        const startX = -((state.denominations.length - 1) * spacing) / 2;

        state.denominations.forEach((d, idx) => {
          const group = new THREE.Group();
          group.position.set(startX + idx * spacing, 0, 0);
          group.userData.denom = d.denomination;

          // Recessed felt tray slot
          const slot = new THREE.Mesh(
            new RoundedBoxGeometry(1.74, 0.03, 3.85, 2, 0.015),
            new THREE.MeshStandardMaterial({ color: 0x05241c, roughness: 0.9, metalness: 0.08 })
          );
          slot.position.y = -0.02;
          slot.receiveShadow = true;
          slot.userData.denom = d.denomination;
          group.add(slot);
          hitTargets.push(slot);

          // Brushed brass divider rail
          if (idx < state.denominations.length - 1) {
            const divider = new THREE.Mesh(new THREE.BoxGeometry(0.022, 0.035, 3.9), brassMat);
            divider.position.set(spacing / 2, 0.0, 0);
            group.add(divider);
          }

          // Brass denomination tray placard at front edge
          const labelTex = createTrayLabelTexture(THREE, d);
          const placard = new THREE.Mesh(
            new THREE.PlaneGeometry(1.12, 0.28),
            new THREE.MeshStandardMaterial({ map: labelTex, roughness: 0.45, metalness: 0.25 })
          );
          placard.rotation.x = -Math.PI / 2 + 0.14;
          placard.position.set(0, 0.015, 1.98);
          placard.userData.denom = d.denomination;
          group.add(placard);
          hitTargets.push(placard);

          const faceTex = createNoteFaceTexture(THREE, d);
          const noteMat = new THREE.MeshStandardMaterial({
            map: faceTex,
            bumpMap: bumpTex,
            bumpScale: 0.008,
            roughness: 0.78,
            metalness: 0.03,
            side: THREE.DoubleSide,
          });

          // Up to 400 individual paper sheets rendered in a single GPU draw call per denomination!
          const maxInstances = 400;
          const instanced = new THREE.InstancedMesh(noteGeom, noteMat, maxInstances);
          instanced.count = 0;
          instanced.castShadow = true;
          instanced.receiveShadow = true;
          instanced.userData.denom = d.denomination;
          group.add(instanced);
          hitTargets.push(instanced);

          const extrasGroup = new THREE.Group();
          group.add(extrasGroup);

          bayMap.set(d.denomination, {
            group, instanced, extrasGroup, noteMat, faceTex, labelTex, meta: d,
          });
          scene.add(group);
        });

        function rebuildBundles(denoms, prevCounts) {
          denoms.forEach(d => {
            const bay = bayMap.get(d.denomination);
            if (!bay) return;

            while (bay.extrasGroup.children.length) {
              const child = bay.extrasGroup.children.pop();
              if (child.userData.disposableGeom) child.geometry?.dispose?.();
              if (child.userData.disposableMat) child.material?.dispose?.();
            }

            const visibleBundles = d.bundles.slice(0, 4);
            let instanceIdx = 0;

            visibleBundles.forEach((b, bIdx) => {
              const count = Math.min(100, b.notes);
              // Arrange bundles neatly along the depth of the bay (overlapping stepped look)
              const slotOffsets = visibleBundles.length === 1
                ? [{ x: 0, z: -0.05 }]
                : [
                    { x: -0.06, z: -0.92 },
                    { x: 0.06, z: -0.08 },
                    { x: -0.04, z: 0.76 },
                    { x: 0.05, z: -1.48 },
                  ];
              const basePos = slotOffsets[bIdx] || { x: 0, z: -0.1 };
              const stackY0 = bIdx >= 3 ? 0.35 : 0.0;

              // Ambient contact shadow underneath each bundle
              const shadow = new THREE.Mesh(
                new THREE.PlaneGeometry(NOTE_W + 0.32, NOTE_H + 0.32),
                new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, opacity: 0.85, depthWrite: false })
              );
              shadow.rotation.x = -Math.PI / 2;
              shadow.position.set(basePos.x, stackY0 + 0.002, basePos.z + 0.03);
              shadow.userData.disposableGeom = true;
              shadow.userData.disposableMat = true;
              bay.extrasGroup.add(shadow);

              // Place EVERY individual thin paper sheet (up to 100 per bundle!)
              for (let s = 0; s < count && instanceIdx < bay.instanced.instanceMatrix.count; s += 1) {
                const seed = d.denomination * 97 + bIdx * 1009 + s * 13;
                const jx = (hashNoise(seed) - 0.5) * 0.032;
                const jz = (hashNoise(seed + 1) - 0.5) * 0.028;
                const jrot = (hashNoise(seed + 2) - 0.5) * 0.065;
                // Slightly fan top-most note for realistic desk appeal
                const topFan = (s === count - 1 && visibleBundles.length === 1) ? 0.08 : 0;
                dummy.position.set(
                  basePos.x + jx,
                  stackY0 + 0.006 + s * SHEET_PITCH,
                  basePos.z + jz + (topFan * 0.3)
                );
                dummy.rotation.set(0, jrot + topFan, 0);
                dummy.scale.set(1, 1, 1);
                dummy.updateMatrix();
                bay.instanced.setMatrixAt(instanceIdx, dummy.matrix);
                instanceIdx += 1;
              }

              // Paper currency strap band around bundles with >= 25 notes
              if (count >= 25) {
                const bundleHeight = count * SHEET_PITCH + 0.018;
                const strap = new THREE.Mesh(strapGeom, strapMat);
                strap.scale.set(1, bundleHeight, 1);
                strap.position.set(basePos.x, stackY0 + bundleHeight / 2, basePos.z);
                strap.castShadow = true;
                strap.receiveShadow = true;
                strap.userData.denom = d.denomination;
                bay.extrasGroup.add(strap);
                hitTargets.push(strap);
              }
            });

            bay.instanced.count = instanceIdx;
            bay.instanced.instanceMatrix.needsUpdate = true;

            // Animate incoming OR outgoing curved paper notes on live polling updates
            if (prevCounts) {
              const prevQty = prevCounts[d.denomination] || 0;
              const delta = d.total_notes - prevQty;
              if (delta !== 0) {
                const isIncoming = delta > 0;
                const spawnCount = Math.min(6, Math.abs(delta));
                for (let i = 0; i < spawnCount; i += 1) {
                  const flying = new THREE.Mesh(noteGeom, bay.noteMat);
                  const bx = bay.group.position.x;
                  const topY = 0.25 + Math.min(1.6, (d.bundles[0]?.notes || 10) * SHEET_PITCH);
                  const startPos = isIncoming
                    ? new THREE.Vector3(bx + (i - 2) * 0.25, 3.8 + i * 0.35, 1.9)
                    : new THREE.Vector3(bx, topY, 0);
                  const targetPos = isIncoming
                    ? new THREE.Vector3(bx, topY, 0)
                    : new THREE.Vector3(bx + (i - 2) * 0.4, 4.4 + i * 0.3, -2.1);
                  flying.position.copy(startPos);
                  flying.castShadow = true;
                  scene.add(flying);
                  flyingNotes.push({
                    mesh: flying,
                    startPos,
                    targetPos,
                    isIncoming,
                    t: -i * 0.12,
                  });
                }
              }
            }
          });
        }

        function updateCamera() {
          const x = camDist * Math.sin(camAngle) * Math.cos(camPitch);
          const y = camDist * Math.sin(camPitch);
          const z = camDist * Math.cos(camAngle) * Math.cos(camPitch);
          camera.position.set(x, y, z);
          camera.lookAt(0, 0.28, 0.08);
        }
        updateCamera();
        rebuildBundles(state.denominations, null);
        stage.classList.add('is-live');

        // Smooth pointer orbit + click-to-inspect raycasting
        const raycaster = new THREE.Raycaster();
        const pointer = new THREE.Vector2();
        let dragging = false, moved = false, dragStartX = 0, dragStartY = 0, startA = 0, startP = 0;
        const canvas = renderer.domElement;
        canvas.addEventListener('pointerdown', e => {
          dragging = true; moved = false;
          dragStartX = e.clientX; dragStartY = e.clientY;
          startA = targetAngle; startP = targetPitch;
          canvas.setPointerCapture?.(e.pointerId);
        });
        canvas.addEventListener('pointermove', e => {
          if (!dragging) return;
          const dx = e.clientX - dragStartX;
          const dy = e.clientY - dragStartY;
          if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
          targetAngle = Math.max(-1.1, Math.min(1.1, startA - dx * 0.0052));
          targetPitch = Math.max(0.24, Math.min(1.22, startP + dy * 0.0044));
        });
        canvas.addEventListener('pointerup', e => {
          dragging = false;
          if (!moved) {
            const rect = canvas.getBoundingClientRect();
            pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
            pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
            raycaster.setFromCamera(pointer, camera);
            const hits = raycaster.intersectObjects(hitTargets, false);
            if (hits.length && hits[0].object.userData.denom) {
              selectedDenom = hits[0].object.userData.denom;
              renderInspector();
            }
          }
        });
        canvas.addEventListener('wheel', e => {
          e.preventDefault();
          targetDist = Math.max(5.8, Math.min(16.5, targetDist + e.deltaY * 0.006));
        }, { passive: false });

        let rafId = 0, lastTime = performance.now(), disposed = false;
        function tick(now) {
          if (disposed) return;
          const dt = Math.min(0.05, (now - lastTime) / 1000);
          lastTime = now;

          // Smooth damped camera
          camAngle += (targetAngle - camAngle) * Math.min(1, dt * 8);
          camPitch += (targetPitch - camPitch) * Math.min(1, dt * 8);
          camDist += (targetDist - camDist) * Math.min(1, dt * 8);
          updateCamera();

          // Flying curved paper note animations (in & out)
          for (let i = flyingNotes.length - 1; i >= 0; i -= 1) {
            const fn = flyingNotes[i];
            fn.t += dt * 1.4;
            if (fn.t >= 0) {
              const p = Math.min(1, fn.t);
              const eased = fn.isIncoming ? (1 - Math.pow(1 - p, 3)) : (p * p * p);
              fn.mesh.position.lerpVectors(fn.startPos, fn.targetPos, eased);
              fn.mesh.position.y += Math.sin(p * Math.PI) * 0.65;
              fn.mesh.rotation.set(
                Math.sin(p * Math.PI) * 0.35,
                (fn.isIncoming ? (1 - eased) : eased) * 1.6,
                Math.sin(p * Math.PI * 2) * 0.12
              );
              if (p >= 1) {
                scene.remove(fn.mesh);
                flyingNotes.splice(i, 1);
              }
            }
          }

          renderer.render(scene, camera);
          rafId = requestAnimationFrame(tick);
        }
        rafId = requestAnimationFrame(tick);

        const onResize = () => {
          if (!stage.clientWidth || !stage.clientHeight) return;
          camera.aspect = stage.clientWidth / stage.clientHeight;
          camera.updateProjectionMatrix();
          renderer.setSize(stage.clientWidth, stage.clientHeight);
        };
        window.addEventListener('resize', onResize);

        sceneController = {
          update: (denoms, prev) => rebuildBundles(denoms, prev),
          resetView: () => { targetAngle = 0.04; targetPitch = 0.62; targetDist = 10.6; },
          dispose: () => {
            disposed = true;
            cancelAnimationFrame(rafId);
            window.removeEventListener('resize', onResize);
            bayMap.forEach(b => {
              b.faceTex.dispose();
              b.labelTex.dispose();
              b.noteMat.dispose();
            });
            noteGeom.dispose();
            strapGeom.dispose();
            strapMat.dispose();
            bumpTex.dispose();
            feltTex.dispose();
            shadowTex.dispose();
            pmrem.dispose();
            renderer.dispose();
          },
        };
        window.addEventListener('pagehide', () => sceneController?.dispose(), { once: true });
      } catch (_) {
        // CSS layered fallback remains visible automatically.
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
        state.denominations.forEach(d => { prevCounts[d.denomination] = d.total_notes; });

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
          showToast(`+${fmtINR(sum)} verified online receipt${addedIn.length === 1 ? '' : 's'} entered the vault`, false);
        } else if (isPoll && addedOut.length) {
          const sum = addedOut.reduce((acc, tx) => acc + tx.amount_paise, 0);
          showToast(`−${fmtINR(sum)} outgoing payout recorded`, true);
        }
      } catch (_) {
        // Retry silently on next poll cycle.
      }
    }

    // Interactions
    $$('[data-vault-denom]', root).forEach(card => {
      card.addEventListener('click', () => {
        selectedDenom = Number(card.dataset.vaultDenom);
        renderInspector();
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
    init3D();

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
