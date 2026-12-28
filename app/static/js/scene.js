/* Lazily imported Three.js stage: cinematic hero + real-data dashboard cockpit. */
import * as THREE from './vendor/three.module.min.js';
import { RoundedBoxGeometry } from './vendor/RoundedBoxGeometry.js';
import { RoomEnvironment } from './vendor/RoomEnvironment.js';

const TAU = Math.PI * 2;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const lerp = (from, to, amount) => from + (to - from) * amount;
const easeOutCubic = value => 1 - Math.pow(1 - value, 3);
const CURRENCY_SYMBOLS = { INR: '₹', USD: '$', EUR: '€', GBP: '£' };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function formatMoney(paise, currency = 'INR') {
  if (window.BizNovaCurrency) {
    return window.BizNovaCurrency.formatMoneyPaise(paise, currency);
  }
  const negative = paise < 0;
  let value = Math.abs(Math.trunc(Number(paise) || 0));
  const whole = Math.floor(value / 100);
  const fraction = value % 100;
  let digits = String(whole);
  if (currency === 'INR') {
    if (digits.length > 3) {
      const head = digits.slice(0, -3);
      const tail = digits.slice(-3);
      let rest = head;
      const groups = [];
      while (rest.length > 2) { groups.unshift(rest.slice(-2)); rest = rest.slice(0, -2); }
      if (rest) groups.unshift(rest);
      digits = `${groups.join(',')},${tail}`;
    }
  } else {
    digits = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  return `${negative ? '-' : ''}${CURRENCY_SYMBOLS[currency] || currency + ' '}${digits}.${String(fraction).padStart(2, '0')}`;
}

function formatDate(iso) {
  const parts = String(iso || '').split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return String(iso || '');
  return `${parts[2]} ${MONTHS[parts[1] - 1] || ''} ${parts[0]}`.trim();
}

function roundRect(ctx, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + width, y, x + width, y + height, r);
  ctx.arcTo(x + width, y + height, x, y + height, r);
  ctx.arcTo(x, y + height, x, y, r);
  ctx.arcTo(x, y, x + width, y, r);
  ctx.closePath();
}

function makeTexture(width, height, draw) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  draw(ctx, width, height);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  return texture;
}

/* ------------------------------------------------------------------ */
/* Canvas art used inside the 3D scene                                 */
/* ------------------------------------------------------------------ */
function drawHeroScreen(ctx, w, h) {
  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, 'rgba(9,52,42,.97)');
  bg.addColorStop(.55, 'rgba(5,28,22,.98)');
  bg.addColorStop(1, 'rgba(3,16,13,.99)');
  roundRect(ctx, 6, 6, w - 12, h - 12, 56);
  ctx.fillStyle = bg;
  ctx.fill();
  ctx.lineWidth = 5;
  ctx.strokeStyle = 'rgba(94,234,212,.3)';
  ctx.stroke();
  const sheen = ctx.createLinearGradient(0, 6, w * .75, h * .5);
  sheen.addColorStop(0, 'rgba(255,255,255,.1)');
  sheen.addColorStop(.55, 'rgba(255,255,255,0)');
  roundRect(ctx, 6, 6, w - 12, h - 12, 56);
  ctx.fillStyle = sheen;
  ctx.fill();

  // Header
  ctx.fillStyle = '#5eead4';
  ctx.beginPath();
  ctx.arc(70, 68, 10, 0, TAU);
  ctx.fill();
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'left';
  ctx.fillStyle = 'rgba(236,253,245,.94)';
  ctx.font = '700 24px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('BIZNOVA  /  OVERVIEW', 96, 69);
  ctx.textAlign = 'right';
  ctx.fillStyle = 'rgba(167,243,208,.78)';
  ctx.font = '600 20px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('LIVE LEDGER', w - 58, 69);
  ctx.textAlign = 'left';
  ctx.strokeStyle = 'rgba(255,255,255,.08)';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(52, 108);
  ctx.lineTo(w - 52, 108);
  ctx.stroke();

  // KPI card
  const kx = 52, ky = 146, kw = 350, kh = 250;
  roundRect(ctx, kx, ky, kw, kh, 30);
  ctx.fillStyle = 'rgba(255,255,255,.06)';
  ctx.fill();
  ctx.strokeStyle = 'rgba(255,255,255,.11)';
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.fillStyle = 'rgba(167,243,208,.82)';
  ctx.font = '600 22px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('Sales revenue', kx + 30, ky + 50);
  ctx.fillStyle = '#f0fdf4';
  ctx.font = '800 116px "Sora Variable", "Sora", sans-serif';
  ctx.fillText('₹', kx + 24, ky + 148);
  ctx.fillStyle = 'rgba(110,231,183,.9)';
  ctx.font = '600 20px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('paise-exact ledger', kx + 112, ky + 130);
  ctx.fillStyle = 'rgba(226,247,238,.58)';
  ctx.font = '500 18px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('whole paise, never floats', kx + 112, ky + 160);
  ctx.font = '600 17px "Manrope Variable", "Manrope", sans-serif';
  const pills = ['GST ready', 'UPI matched'];
  let pillX = kx + 28;
  pills.forEach((label, index) => {
    const pillW = ctx.measureText(label).width + 30;
    roundRect(ctx, pillX, ky + 198, pillW, 34, 17);
    ctx.fillStyle = index === 0 ? 'rgba(52,211,153,.24)' : 'rgba(255,255,255,.08)';
    ctx.fill();
    ctx.fillStyle = 'rgba(226,247,238,.86)';
    ctx.fillText(label, pillX + 15, ky + 216);
    pillX += pillW + 10;
  });

  // Chart card
  const cx = 432, cy = 146, cw = w - 484, ch = 250;
  roundRect(ctx, cx, cy, cw, ch, 30);
  ctx.fillStyle = 'rgba(255,255,255,.045)';
  ctx.fill();
  ctx.strokeStyle = 'rgba(255,255,255,.1)';
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.fillStyle = 'rgba(167,243,208,.82)';
  ctx.font = '600 22px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('Revenue trend', cx + 28, cy + 44);
  ctx.strokeStyle = 'rgba(255,255,255,.08)';
  ctx.lineWidth = 2;
  for (let i = 1; i <= 3; i += 1) {
    const gy = cy + 86 + i * 40;
    ctx.setLineDash([6, 10]);
    ctx.beginPath();
    ctx.moveTo(cx + 28, gy);
    ctx.lineTo(cx + cw - 28, gy);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  const values = [0.18, 0.28, 0.24, 0.4, 0.36, 0.52, 0.47, 0.63, 0.58, 0.76, 0.7, 0.9];
  const points = values.map((value, index) => ({
    x: cx + 34 + (cw - 68) * index / (values.length - 1),
    y: cy + ch - 34 - (ch - 110) * value,
  }));
  const area = ctx.createLinearGradient(0, cy + 70, 0, cy + ch - 20);
  area.addColorStop(0, 'rgba(52,211,153,.42)');
  area.addColorStop(1, 'rgba(52,211,153,0)');
  ctx.beginPath();
  ctx.moveTo(points[0].x, cy + ch - 30);
  points.forEach(point => ctx.lineTo(point.x, point.y));
  ctx.lineTo(points[points.length - 1].x, cy + ch - 30);
  ctx.closePath();
  ctx.fillStyle = area;
  ctx.fill();
  ctx.beginPath();
  points.forEach((point, index) => (index ? ctx.lineTo(point.x, point.y) : ctx.moveTo(point.x, point.y)));
  ctx.strokeStyle = '#6ee7b7';
  ctx.lineWidth = 5;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.shadowColor = 'rgba(52,211,153,.8)';
  ctx.shadowBlur = 18;
  ctx.stroke();
  ctx.shadowBlur = 0;
  const lastPoint = points[points.length - 1];
  ctx.fillStyle = '#d9f99d';
  ctx.beginPath();
  ctx.arc(lastPoint.x, lastPoint.y, 9, 0, TAU);
  ctx.fill();

  // Mini tiles
  const labels = ['INVENTORY PULSE', 'CASH FLOW', 'NEXT MOVE'];
  const tileW = (w - 104 - 32) / 3;
  let tx = 52;
  const ty = 428, th = 150;
  labels.forEach((label, index) => {
    roundRect(ctx, tx, ty, tileW, th, 26);
    ctx.fillStyle = 'rgba(255,255,255,.05)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(255,255,255,.085)';
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fillStyle = 'rgba(167,243,208,.75)';
    ctx.font = '700 17px "Manrope Variable", "Manrope", sans-serif';
    ctx.fillText(label, tx + 24, ty + 36);
    if (index === 0) {
      const bars = [0.35, 0.58, 0.45, 0.78, 0.64, 0.9];
      bars.forEach((bar, barIndex) => {
        const bw = 24;
        const bh = 66 * bar;
        roundRect(ctx, tx + 24 + barIndex * 36, ty + th - 24 - bh, bw, bh, 8);
        ctx.fillStyle = barIndex === 5 ? '#bef264' : 'rgba(52,211,153,.78)';
        ctx.fill();
      });
    } else if (index === 1) {
      ctx.strokeStyle = 'rgba(255,255,255,.12)';
      ctx.lineWidth = 10;
      ctx.beginPath();
      ctx.arc(tx + 64, ty + 92, 29, 0, TAU);
      ctx.stroke();
      ctx.strokeStyle = '#34d399';
      ctx.beginPath();
      ctx.arc(tx + 64, ty + 92, 29, -Math.PI / 2, Math.PI * 0.75);
      ctx.stroke();
      ctx.fillStyle = 'rgba(236,253,245,.92)';
      ctx.font = '700 20px "Manrope Variable", "Manrope", sans-serif';
      ctx.fillText('Balanced', tx + 110, ty + 98);
    } else {
      ctx.fillStyle = 'rgba(236,253,245,.9)';
      ctx.font = '600 21px "Manrope Variable", "Manrope", sans-serif';
      ctx.fillText('Reconcile UPI', tx + 24, ty + 84);
      ctx.fillStyle = 'rgba(167,243,208,.65)';
      ctx.font = '500 18px "Manrope Variable", "Manrope", sans-serif';
      ctx.fillText('against bank credit', tx + 24, ty + 116);
    }
    tx += tileW + 16;
  });
}

function drawStockCard(ctx, w, h) {
  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, 'rgba(11,62,50,.95)');
  bg.addColorStop(1, 'rgba(4,22,18,.97)');
  roundRect(ctx, 4, 4, w - 8, h - 8, 34);
  ctx.fillStyle = bg;
  ctx.fill();
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(110,231,183,.42)';
  ctx.stroke();
  ctx.textBaseline = 'alphabetic';
  ctx.textAlign = 'left';
  ctx.fillStyle = 'rgba(110,231,183,.86)';
  ctx.font = '700 18px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('INVENTORY', 30, 44);
  ctx.fillStyle = '#f0fdf4';
  ctx.font = '700 34px "Sora Variable", "Sora", sans-serif';
  ctx.fillText('Stock pulse', 30, 90);
  const rows = [
    ['In stock', 0.82, '#34d399'],
    ['Low stock', 0.32, '#bef264'],
    ['Out of stock', 0.14, '#fbbf24'],
  ];
  rows.forEach(([label, ratio, color], index) => {
    const y = 134 + index * 54;
    ctx.fillStyle = 'rgba(226,247,238,.82)';
    ctx.font = '600 19px "Manrope Variable", "Manrope", sans-serif';
    ctx.fillText(label, 30, y);
    const bx = 174, bw = w - 206;
    roundRect(ctx, bx, y - 10, bw, 16, 8);
    ctx.fillStyle = 'rgba(255,255,255,.1)';
    ctx.fill();
    roundRect(ctx, bx, y - 10, bw * ratio, 16, 8);
    ctx.fillStyle = color;
    ctx.fill();
  });
  ctx.fillStyle = 'rgba(167,243,208,.65)';
  ctx.font = '500 17px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('Whole units · live thresholds', 30, h - 28);
}

function drawComplianceCard(ctx, w, h) {
  ctx.clearRect(0, 0, w, h);
  const bg = ctx.createLinearGradient(0, 0, w, h);
  bg.addColorStop(0, 'rgba(10,52,44,.95)');
  bg.addColorStop(1, 'rgba(4,20,17,.97)');
  roundRect(ctx, 4, 4, w - 8, h - 8, 34);
  ctx.fillStyle = bg;
  ctx.fill();
  ctx.lineWidth = 3;
  ctx.strokeStyle = 'rgba(255,255,255,.2)';
  ctx.stroke();
  ctx.textBaseline = 'alphabetic';
  ctx.textAlign = 'left';
  ctx.fillStyle = 'rgba(190,242,100,.86)';
  ctx.font = '700 18px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('COMPLIANCE', 30, 44);
  ctx.fillStyle = '#f0fdf4';
  ctx.font = '700 34px "Sora Variable", "Sora", sans-serif';
  ctx.fillText('GST & UPI', 30, 90);
  const rows = ['Tax invoices', 'Payment reconciliation', 'Audit trail'];
  rows.forEach((label, index) => {
    const y = 134 + index * 50;
    ctx.beginPath();
    ctx.arc(46, y - 7, 13, 0, TAU);
    ctx.fillStyle = 'rgba(52,211,153,.24)';
    ctx.fill();
    ctx.strokeStyle = '#6ee7b7';
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.moveTo(39, y - 7);
    ctx.lineTo(44, y - 2);
    ctx.lineTo(53, y - 12);
    ctx.stroke();
    ctx.fillStyle = 'rgba(226,247,238,.86)';
    ctx.font = '600 20px "Manrope Variable", "Manrope", sans-serif';
    ctx.fillText(label, 72, y);
  });
  ctx.fillStyle = 'rgba(167,243,208,.65)';
  ctx.font = '500 17px "Manrope Variable", "Manrope", sans-serif';
  ctx.fillText('Working papers, not filings', 30, h - 28);
}

function drawCoinFace(ctx, w, h) {
  const gradient = ctx.createRadialGradient(w * 0.35, h * 0.3, w * 0.05, w * 0.5, h * 0.5, w * 0.58);
  gradient.addColorStop(0, '#fff4c7');
  gradient.addColorStop(0.5, '#f0c36a');
  gradient.addColorStop(1, '#a9762c');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, w, h);
  ctx.strokeStyle = 'rgba(84,52,12,.5)';
  ctx.lineWidth = 18;
  ctx.beginPath();
  ctx.arc(w / 2, h / 2, w * 0.42, 0, TAU);
  ctx.stroke();
  ctx.strokeStyle = 'rgba(255,246,214,.62)';
  ctx.lineWidth = 6;
  ctx.beginPath();
  ctx.arc(w / 2, h / 2, w * 0.36, 0, TAU);
  ctx.stroke();
  for (let i = 0; i < 24; i += 1) {
    const angle = i / 24 * TAU;
    ctx.beginPath();
    ctx.arc(w / 2 + Math.cos(angle) * w * 0.39, h / 2 + Math.sin(angle) * w * 0.39, 7, 0, TAU);
    ctx.fillStyle = 'rgba(255,244,204,.5)';
    ctx.fill();
  }
  ctx.fillStyle = 'rgba(78,46,10,.86)';
  ctx.font = '700 270px Georgia, "Times New Roman", serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText('₹', w / 2, h / 2 + 18);
  ctx.textAlign = 'left';
  ctx.textBaseline = 'alphabetic';
}

function drawGlow(ctx, w, h) {
  const gradient = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w / 2);
  gradient.addColorStop(0, 'rgba(38,206,154,.55)');
  gradient.addColorStop(0.42, 'rgba(12,113,84,.22)');
  gradient.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, w, h);
}

/* ------------------------------------------------------------------ */
/* Materials and reusable 3D props                                     */
/* ------------------------------------------------------------------ */
function createMaterials() {
  const coinFaceTexture = makeTexture(512, 512, drawCoinFace);
  const materials = {
    glass: new THREE.MeshPhysicalMaterial({
      color: 0x7ef5cf, metalness: 0, roughness: 0.07, transmission: 0.94, thickness: 0.6,
      ior: 1.46, attenuationColor: new THREE.Color(0x0d8a66), attenuationDistance: 1.4,
      clearcoat: 1, clearcoatRoughness: 0.06, envMapIntensity: 1.25,
    }),
    frameGlass: new THREE.MeshPhysicalMaterial({
      color: 0x2f9d80, metalness: 0.1, roughness: 0.08, transmission: 0.82, thickness: 0.8,
      ior: 1.48, attenuationColor: new THREE.Color(0x126d55), attenuationDistance: 1.2,
      clearcoat: 1, clearcoatRoughness: 0.05, envMapIntensity: 1.3,
    }),
    darkGlass: new THREE.MeshPhysicalMaterial({
      color: 0x0b3b2f, metalness: 0.28, roughness: 0.12, transmission: 0.4, thickness: 0.9,
      ior: 1.42, clearcoat: 1, clearcoatRoughness: 0.08, envMapIntensity: 1.15,
    }),
    emerald: new THREE.MeshPhysicalMaterial({
      color: 0x0b9e76, metalness: 0.55, roughness: 0.18, clearcoat: 1, clearcoatRoughness: 0.12,
      envMapIntensity: 1.35,
    }),
    mint: new THREE.MeshPhysicalMaterial({
      color: 0x54e3b4, metalness: 0.35, roughness: 0.14, clearcoat: 1, clearcoatRoughness: 0.08,
      emissive: 0x0b5a44, emissiveIntensity: 0.35, envMapIntensity: 1.4,
    }),
    lime: new THREE.MeshPhysicalMaterial({
      color: 0xc3f56a, metalness: 0.25, roughness: 0.2, clearcoat: 1, clearcoatRoughness: 0.1,
      emissive: 0x3f6212, emissiveIntensity: 0.25, envMapIntensity: 1.25,
    }),
    gold: new THREE.MeshStandardMaterial({
      color: 0xe9b85c, metalness: 1, roughness: 0.22, envMapIntensity: 1.45,
    }),
    platform: new THREE.MeshPhysicalMaterial({
      color: 0x07352a, metalness: 0.62, roughness: 0.18, clearcoat: 1, clearcoatRoughness: 0.1,
      envMapIntensity: 1.1,
    }),
    dim: new THREE.MeshPhysicalMaterial({
      color: 0x16493d, metalness: 0.4, roughness: 0.32, transmission: 0.15, transparent: true,
      opacity: 0.62, envMapIntensity: 0.9,
    }),
    coinSide: new THREE.MeshStandardMaterial({
      color: 0xd9a441, metalness: 1, roughness: 0.24, envMapIntensity: 1.5,
    }),
    coinFace: new THREE.MeshStandardMaterial({
      map: coinFaceTexture, color: 0xffffff, metalness: 0.55, roughness: 0.3, envMapIntensity: 1.2,
    }),
    glowCore: new THREE.MeshStandardMaterial({
      color: 0xd9f99d, emissive: 0x86efac, emissiveIntensity: 1.8, roughness: 0.3,
    }),
  };
  return { materials, textures: [coinFaceTexture] };
}

function createCoin(materials, radius, thickness) {
  const group = new THREE.Group();
  const body = new THREE.Mesh(
    new THREE.CylinderGeometry(radius, radius, thickness, 48, 1, false),
    [materials.coinSide, materials.coinFace, materials.coinFace],
  );
  body.rotation.x = Math.PI / 2;
  group.add(body);
  const rim = new THREE.Mesh(
    new THREE.TorusGeometry(radius * 1.005, thickness * 0.34, 10, 48),
    materials.coinSide,
  );
  group.add(rim);
  return group;
}

function createCrystal(material, scaleX, scaleY, scaleZ) {
  const mesh = new THREE.Mesh(new THREE.OctahedronGeometry(0.5, 0), material);
  mesh.scale.set(scaleX, scaleY, scaleZ);
  return mesh;
}

function createTexturedPanel(frameMaterial, texture, width, height, depth = 0.06) {
  const group = new THREE.Group();
  const frame = new THREE.Mesh(new RoundedBoxGeometry(width, height, depth, 3, 0.055), frameMaterial);
  group.add(frame);
  const screen = new THREE.Mesh(
    new THREE.PlaneGeometry(width * 0.935, height * 0.9),
    new THREE.MeshBasicMaterial({
      map: texture, transparent: true, toneMapped: false, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
    }),
  );
  screen.position.z = depth / 2 + 0.004;
  group.add(screen);
  return group;
}

/* ------------------------------------------------------------------ */
/* Renderer + environment                                              */
/* ------------------------------------------------------------------ */
function createRenderer(canvas, quality) {
  const renderer = new THREE.WebGLRenderer({
    canvas, alpha: true, antialias: quality.antialias, powerPreference: 'high-performance',
    stencil: false, depth: true,
  });
  renderer.setClearColor(0x000000, 0);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.06;
  if (quality.shadows) {
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  }
  return renderer;
}

function applyEnvironment(renderer, scene) {
  const pmrem = new THREE.PMREMGenerator(renderer);
  const room = new RoomEnvironment();
  const target = pmrem.fromScene(room, 0.035);
  scene.environment = target.texture;
  scene.environmentIntensity = 1.02;
  if (typeof room.dispose === 'function') room.dispose();
  pmrem.dispose();
  return target;
}

function addStudioLights(scene, options = {}) {
  const hemi = new THREE.HemisphereLight(0xc8ffe8, 0x03110d, options.hemi ?? 1.0);
  scene.add(hemi);
  const key = new THREE.DirectionalLight(0xfff4e0, options.key ?? 2.5);
  key.position.set(4.2, 6.5, 6.0);
  if (options.shadows) {
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    key.shadow.camera.near = 0.5;
    key.shadow.camera.far = 22;
    key.shadow.camera.left = -5;
    key.shadow.camera.right = 5;
    key.shadow.camera.top = 5;
    key.shadow.camera.bottom = -5;
    key.shadow.bias = -0.0006;
    key.shadow.normalBias = 0.02;
  }
  scene.add(key);
  const rim = new THREE.PointLight(0x2ee6a6, 42, 24, 2);
  rim.position.set(-5, 2.6, 3.2);
  scene.add(rim);
  const kicker = new THREE.PointLight(0xd8ff7a, 20, 20, 2);
  kicker.position.set(4.4, 0.4, 2.6);
  scene.add(kicker);
  return { hemi, key, rim, kicker };
}

function createAura(scaleX, scaleY) {
  const texture = makeTexture(512, 512, drawGlow);
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry(scaleX, scaleY),
    new THREE.MeshBasicMaterial({
      map: texture, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0.82,
    }),
  );
  return mesh;
}

/* ------------------------------------------------------------------ */
/* Hero scenario                                                       */
/* ------------------------------------------------------------------ */
function buildHero(stage, renderer, scene, quality) {
  const { materials, textures } = createMaterials();
  const camera = new THREE.PerspectiveCamera(31, 1, 0.1, 60);
  const lookTarget = new THREE.Vector3(0, 0.12, 0);
  let baseZ = 10.2;

  addStudioLights(scene, { shadows: quality.shadows });

  const world = new THREE.Group();
  world.position.set(0, 0.04, 0);
  world.scale.setScalar(0.94);
  scene.add(world);

  const aura = createAura(8.4, 8.4);
  aura.position.set(0, 0.35, -2.7);
  world.add(aura);

  // Floor shadow
  const shadowPlane = new THREE.Mesh(
    new THREE.CircleGeometry(5.2, 64),
    new THREE.ShadowMaterial({ color: 0x000000, opacity: 0.34, transparent: true }),
  );
  shadowPlane.rotation.x = -Math.PI / 2;
  shadowPlane.position.set(0, -1.605, 0.25);
  shadowPlane.receiveShadow = true;
  if (!quality.shadows) shadowPlane.visible = false;
  world.add(shadowPlane);

  // Pedestal
  const pedestal = new THREE.Mesh(new THREE.CylinderGeometry(2.48, 2.62, 0.26, 72), materials.platform);
  pedestal.position.set(0, -1.47, 0.1);
  pedestal.receiveShadow = true;
  world.add(pedestal);
  const pedestalRim = new THREE.Mesh(new THREE.TorusGeometry(2.5, 0.026, 12, 96), materials.gold);
  pedestalRim.rotation.x = Math.PI / 2;
  pedestalRim.position.set(0, -1.338, 0.1);
  world.add(pedestalRim);

  // Back rings
  const ringGold = new THREE.Mesh(new THREE.TorusGeometry(2.02, 0.022, 14, 120), materials.gold);
  ringGold.position.set(0.08, 0.42, -1.45);
  ringGold.rotation.set(0.04, 0, 0.18);
  world.add(ringGold);
  const ringMint = new THREE.Mesh(new THREE.TorusGeometry(2.46, 0.013, 10, 120), materials.mint);
  ringMint.position.set(0, 0.24, -1.75);
  ringMint.rotation.set(0.02, 0, -0.12);
  world.add(ringMint);

  const interactiveRoots = [];
  const hitMap = new Map();
  const phaseSeed = { value: 0 };
  function register(root, tip, options = {}) {
    root.userData.basePos = root.position.clone();
    root.userData.baseRot = root.rotation.clone();
    root.userData.baseScale = root.scale.clone();
    root.userData.hover = 0;
    root.userData.hoverTarget = 0;
    root.userData.tip = tip;
    phaseSeed.value += 0.9;
    root.userData.phase = options.phase ?? phaseSeed.value;
    root.userData.amp = options.amp ?? 0.06;
    root.userData.bobSpeed = options.bobSpeed ?? 0.9;
    root.userData.oscillate = options.oscillate ?? 0.06;
    root.userData.spin = options.spin ?? 0;
    root.userData.hoverScale = options.hoverScale ?? 0.06;
    root.userData.hoverLift = options.hoverLift ?? 0.08;
    interactiveRoots.push(root);
    root.traverse(child => { if (child.isMesh) hitMap.set(child, root); });
    return root;
  }

  // Main glass dashboard panel
  const screenTexture = makeTexture(1024, 640, drawHeroScreen);
  textures.push(screenTexture);
  const slab = new THREE.Group();
  const frame = new THREE.Mesh(new RoundedBoxGeometry(2.76, 1.82, 0.12, 4, 0.08), materials.frameGlass);
  frame.castShadow = quality.shadows;
  slab.add(frame);
  const screen = new THREE.Mesh(
    new THREE.PlaneGeometry(2.5, 1.52),
    new THREE.MeshBasicMaterial({
      map: screenTexture, transparent: true, toneMapped: false, depthWrite: false,
      polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2,
    }),
  );
  screen.position.z = 0.064;
  slab.add(screen);
  slab.position.set(0.02, 0.46, -0.05);
  slab.rotation.set(0.035, -0.2, 0.012);
  world.add(slab);
  register(slab, 'Live ledger — sales, stock and cash flow in one view', { amp: 0.035, oscillate: 0.03, hoverLift: 0.05 });

  // Floating inventory card
  const stockTexture = makeTexture(512, 356, drawStockCard);
  textures.push(stockTexture);
  const stockCard = createTexturedPanel(materials.glass, stockTexture, 1.12, 0.78, 0.06);
  stockCard.position.set(-1.82, 1.05, 0.46);
  stockCard.rotation.set(0.02, 0.34, 0.045);
  world.add(stockCard);
  register(stockCard, 'Inventory — every product, unit and alert level', { amp: 0.07, phase: 1.2, oscillate: 0.05 });

  // Floating compliance card
  const complianceTexture = makeTexture(512, 356, drawComplianceCard);
  textures.push(complianceTexture);
  const complianceCard = createTexturedPanel(materials.glass, complianceTexture, 1.06, 0.74, 0.06);
  complianceCard.position.set(1.74, 0.68, 1.08);
  complianceCard.rotation.set(0.02, -0.34, -0.045);
  world.add(complianceCard);
  register(complianceCard, 'GST & UPI — invoices, matching and audit trail', { amp: 0.065, phase: 2.4, oscillate: 0.055 });

  // 3D revenue bars on the pedestal
  const barGroup = new THREE.Group();
  barGroup.position.set(1.16, -1.335, 0.98);
  barGroup.rotation.y = -0.42;
  world.add(barGroup);
  const barHeights = [0.42, 0.68, 0.54, 0.96, 0.78, 1.24];
  const bars = [];
  barHeights.forEach((height, index) => {
    const width = 0.16;
    const geometry = new RoundedBoxGeometry(width, height, width, 3, 0.035);
    geometry.translate(0, height / 2, 0);
    const material = index === barHeights.length - 1 ? materials.lime.clone() : (index % 2 === 0 ? materials.mint.clone() : materials.emerald.clone());
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(-0.5 + index * 0.2, 0, 0);
    mesh.castShadow = quality.shadows;
    mesh.scale.y = 0.001;
    barGroup.add(mesh);
    bars.push({ mesh, delay: index * 0.045 });
  });
  register(barGroup, 'Revenue bars — daily sales, shaped in three dimensions', { amp: 0, hoverScale: 0.04, hoverLift: 0.02 });

  // Floating gold coins
  const coinSpecs = [
    [-2.04, 0.92, 1.04, 0.3, 0.95, 0.35, 0.22, 0.0],
    [2.04, 1.42, 0.36, 0.25, 0.9, -0.4, -0.2, 1.1],
    [-1.58, -0.4, 1.4, 0.23, 1.12, 0.25, -0.3, 2.2],
    [2.02, -0.28, 1.46, 0.28, 0.9, -0.3, 0.4, 3.1],
  ];
  coinSpecs.forEach(([x, y, z, radius, rx, ry, rz, phase], index) => {
    const coin = createCoin(materials, radius, 0.075);
    coin.position.set(x, y, z);
    coin.rotation.set(rx, ry, rz);
    world.add(coin);
    register(coin, 'Payments — UPI collections, reconciled to the bank', {
      amp: 0.085, phase: phase + 0.6, oscillate: 0.14, spin: index % 2 === 0 ? 0.16 : -0.12, hoverScale: 0.08,
    });
  });

  // A small stack of coins resting on the pedestal
  const coinStack = new THREE.Group();
  coinStack.position.set(-1.12, -1.302, 0.92);
  for (let i = 0; i < 3; i += 1) {
    const coin = createCoin(materials, 0.24, 0.075);
    coin.rotation.x = -Math.PI / 2;
    coin.rotation.z = i * 0.4;
    coin.position.y = i * 0.078;
    coinStack.add(coin);
  }
  world.add(coinStack);
  register(coinStack, 'UPI collections — every credit matched', { amp: 0.012, phase: 0.4, hoverScale: 0.05, hoverLift: 0.04 });

  // Glass clarity orb
  const orb = new THREE.Group();
  const orbShell = new THREE.Mesh(new THREE.SphereGeometry(0.27, 40, 28), materials.glass);
  const orbCore = new THREE.Mesh(new THREE.SphereGeometry(0.095, 24, 18), materials.glowCore);
  orb.add(orbShell, orbCore);
  orb.position.set(-2.1, 1.6, -0.3);
  world.add(orb);
  register(orb, 'Clarity core — your whole business at a glance', { amp: 0.09, phase: 2.8, oscillate: 0.02 });

  // Emerald crystals
  const gemA = createCrystal(materials.mint, 0.68, 0.98, 0.68);
  gemA.position.set(2.2, 0.18, -0.55);
  world.add(gemA);
  register(gemA, 'Growth gem — momentum you can see', { amp: 0.08, phase: 1.7, spin: 0.35, hoverScale: 0.1 });
  const gemB = createCrystal(materials.lime, 0.5, 0.74, 0.5);
  gemB.position.set(-2.24, -0.82, -0.22);
  world.add(gemB);
  register(gemB, 'Emerald growth — built from recorded transactions', { amp: 0.07, phase: 3.4, spin: -0.28, hoverScale: 0.1 });

  // Fine dust particles for depth
  const particleCount = quality.lowPower ? 46 : 84;
  const positions = new Float32Array(particleCount * 3);
  let seed = 19;
  const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  for (let i = 0; i < particleCount; i += 1) {
    positions[i * 3] = (random() - 0.5) * 8.2;
    positions[i * 3 + 1] = (random() - 0.5) * 4.6 + 0.2;
    positions[i * 3 + 2] = (random() - 0.5) * 5.0 + 0.2;
  }
  const particleGeometry = new THREE.BufferGeometry();
  particleGeometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  const particles = new THREE.Points(
    particleGeometry,
    new THREE.PointsMaterial({
      color: 0x9fffe0, size: 0.05, transparent: true, opacity: 0.72, depthWrite: false,
      sizeAttenuation: true, blending: THREE.AdditiveBlending,
    }),
  );
  world.add(particles);

  let hoveredRoot = null;
  let grownAt = null;

  function setHover(root) {
    if (hoveredRoot === root) return;
    if (hoveredRoot) hoveredRoot.userData.hoverTarget = 0;
    hoveredRoot = root;
    if (hoveredRoot) hoveredRoot.userData.hoverTarget = 1;
  }

  return {
    camera,
    lookTarget,
    get baseZ() { return baseZ; },
    setViewport(width, height) {
      const aspect = width / Math.max(1, height);
      baseZ = aspect < 1 ? 10.5 : (aspect < 1.2 ? 10.15 : 9.9);
    },
    pick(raycaster, ndc, rect, tooltip, clientX, clientY) {
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects([...hitMap.keys()], false);
      const root = hits.length ? hitMap.get(hits[0].object) : null;
      setHover(root);
      if (root && tooltip) {
        tooltip.textContent = root.userData.tip;
        tooltip.hidden = false;
        const edge = Math.min(150, rect.width / 2);
        const x = clamp(clientX - rect.left, edge, Math.max(edge, rect.width - edge));
        const y = Math.max(58, clientY - rect.top - 8);
        tooltip.style.left = `${x}px`;
        tooltip.style.top = `${y}px`;
      } else if (tooltip) {
        tooltip.hidden = true;
      }
    },
    clearHover(tooltip) {
      setHover(null);
      if (tooltip) tooltip.hidden = true;
    },
    update(time, dt, pointer, scroll) {
      if (grownAt === null) grownAt = time;
      const elapsed = time - grownAt;

      // Camera parallax + scroll orbit
      const drift = Math.sin(time * 0.22) * 0.12;
      const camX = pointer.x * 0.52 + drift;
      const camY = 1.06 + pointer.y * 0.3 + scroll * 0.55;
      const camZ = baseZ - scroll * 0.28;
      camera.position.set(camX, camY, camZ);
      lookTarget.set(pointer.x * 0.14, 0.12 + pointer.y * 0.08 - scroll * 0.12, 0);
      camera.lookAt(lookTarget);

      world.rotation.y = pointer.x * 0.07 + scroll * 0.1;
      world.rotation.x = pointer.y * -0.025;

      interactiveRoots.forEach(root => {
        const data = root.userData;
        data.hover = lerp(data.hover, data.hoverTarget, 1 - Math.exp(-dt * 9));
        const hover = data.hover;
        const bob = data.amp ? Math.sin(time * data.bobSpeed + data.phase) * data.amp : 0;
        root.position.x = data.basePos.x;
        root.position.y = data.basePos.y + bob + hover * data.hoverLift;
        root.position.z = data.basePos.z;
        root.scale.copy(data.baseScale).multiplyScalar(1 + hover * data.hoverScale);
        if (data.spin) root.rotation.y = data.baseRot.y + time * data.spin + hover * 0.25;
        else if (data.oscillate) root.rotation.y = data.baseRot.y + Math.sin(time * data.bobSpeed * 0.65 + data.phase) * data.oscillate + hover * 0.1;
      });

      bars.forEach(bar => {
        const local = clamp((elapsed - 0.15 - bar.delay) / 0.95, 0, 1);
        bar.mesh.scale.y = Math.max(0.001, easeOutCubic(local));
      });

      particles.rotation.y = time * 0.025;
      particles.position.y = Math.sin(time * 0.35) * 0.08;
      aura.material.opacity = 0.78 + Math.sin(time * 0.6) * 0.06;
    },
  };
}

/* ------------------------------------------------------------------ */
/* Dashboard scenario (real revenue series from server data)          */
/* ------------------------------------------------------------------ */
function buildDashboard(stage, renderer, scene, quality) {
  const { materials, textures } = createMaterials();
  const camera = new THREE.PerspectiveCamera(28, 1, 0.1, 60);
  const lookTarget = new THREE.Vector3(0, 0.2, 0);
  let baseZ = 6.8;
  const currency = stage.dataset.currency || document.body.dataset.currency || 'INR';
  const rawValues = (stage.dataset.series || '').split(',').map(raw => raw.trim()).filter(Boolean).map(raw => {
    const value = Number(raw);
    return Number.isFinite(value) ? value : 0;
  });
  const rawDates = (stage.dataset.dates || '').split(',').map(raw => raw.trim());
  // Long ranges (up to 365 daily points) are merged into at most 16 buckets using
  // exact sums of the real daily values, so every bar stays legible and draw calls stay low.
  const MAX_BUCKETS = 16;
  let values = rawValues;
  let dates = rawDates;
  let bucketTips = null;
  if (rawValues.length > MAX_BUCKETS) {
    const buckets = [];
    for (let bucket = 0; bucket < MAX_BUCKETS; bucket += 1) {
      const start = Math.floor(bucket * rawValues.length / MAX_BUCKETS);
      const end = Math.floor((bucket + 1) * rawValues.length / MAX_BUCKETS);
      let sum = 0;
      for (let i = start; i < end; i += 1) sum += rawValues[i];
      const first = rawDates[start] || '';
      const last = rawDates[end - 1] || first;
      const range = first === last ? formatDate(last) : `${formatDate(first)} – ${formatDate(last)}`;
      buckets.push({ value: sum, date: last, tip: `${range} · ${formatMoney(sum, currency)}` });
    }
    values = buckets.map(bucket => bucket.value);
    dates = buckets.map(bucket => bucket.date);
    bucketTips = buckets.map(bucket => bucket.tip);
  }
  const maxValue = values.reduce((highest, value) => Math.max(highest, value), 0);

  addStudioLights(scene, { shadows: quality.shadows, key: 2.4, hemi: 1.05 });

  const world = new THREE.Group();
  world.position.set(0, 0.05, 0);
  scene.add(world);

  const aura = createAura(8.6, 4.8);
  aura.position.set(0, 0.35, -2.3);
  world.add(aura);

  const shadowPlane = new THREE.Mesh(
    new THREE.CircleGeometry(4.6, 64),
    new THREE.ShadowMaterial({ color: 0x000000, opacity: 0.32, transparent: true }),
  );
  shadowPlane.rotation.x = -Math.PI / 2;
  shadowPlane.position.set(0, -0.3, 0);
  shadowPlane.receiveShadow = true;
  if (!quality.shadows) shadowPlane.visible = false;
  world.add(shadowPlane);

  // Rings behind the chart for depth
  const ringGold = new THREE.Mesh(new THREE.TorusGeometry(2.55, 0.018, 12, 128), materials.gold);
  ringGold.position.set(0, 0.72, -1.85);
  ringGold.rotation.set(0.08, 0, 0.12);
  world.add(ringGold);
  const ringMint = new THREE.Mesh(new THREE.TorusGeometry(3.0, 0.012, 10, 128), materials.mint);
  ringMint.position.set(0.2, 0.62, -2.1);
  ringMint.rotation.set(0.04, 0, -0.1);
  world.add(ringMint);

  // Plinth
  const skirt = new THREE.Mesh(new RoundedBoxGeometry(4.95, 0.06, 1.36, 2, 0.03), materials.gold);
  skirt.position.set(0, -0.27, 0);
  world.add(skirt);
  const plinth = new THREE.Mesh(new RoundedBoxGeometry(4.74, 0.24, 1.16, 4, 0.09), materials.platform);
  plinth.position.set(0, -0.12, 0);
  plinth.receiveShadow = quality.shadows;
  world.add(plinth);
  const plinthGlow = new THREE.Mesh(new RoundedBoxGeometry(4.5, 0.012, 0.94, 2, 0.012), materials.frameGlass);
  plinthGlow.position.set(0, 0.006, 0);
  plinthGlow.receiveShadow = quality.shadows;
  world.add(plinthGlow);

  const chart = new THREE.Group();
  chart.position.set(0, 0.03, 0);
  world.add(chart);

  const bars = [];
  const hitMap = new Map();
  let hoveredBar = null;

  if (maxValue > 0 && values.length) {
    const count = values.length;
    const span = 3.6;
    const spacing = count > 1 ? Math.min(0.33, span / (count - 1)) : 0;
    const maxHeight = 2.15;
    const barWidth = count > 1 ? Math.min(0.36, spacing * 0.68) : 0.42;
    const startX = count > 1 ? -((count - 1) * spacing) / 2 : 0;
    const tallestIndex = values.indexOf(maxValue);
    values.forEach((value, index) => {
      // Zero-revenue buckets stay empty so the plinth shows real gaps honestly.
      if (value <= 0) return;
      const ratio = maxValue > 0 ? value / maxValue : 0;
      const height = Math.max(0.12, ratio * maxHeight + 0.08);
      const geometry = new RoundedBoxGeometry(barWidth, height, barWidth, 3, Math.min(0.05, barWidth * 0.28));
      geometry.translate(0, height / 2, 0);
      const baseMaterial = index === tallestIndex ? materials.lime : (index % 2 === 0 ? materials.mint : materials.emerald);
      const material = baseMaterial.clone();
      const mesh = new THREE.Mesh(geometry, material);
      mesh.position.set(startX + index * spacing, 0, 0);
      mesh.castShadow = quality.shadows;
      mesh.scale.y = 0.001;
      chart.add(mesh);
      const item = {
        mesh, index, value, date: dates[index] || '', zero: false, targetHeight: height,
        tip: bucketTips ? bucketTips[index] : '',
        hover: 0, hoverTarget: 0, delay: index * 0.035,
      };
      mesh.userData.bar = item;
      bars.push(item);
      hitMap.set(mesh, item);
    });
  } else {
    // Real zero state: a calm glass marker instead of invented bars.
    const marker = new THREE.Group();
    const shell = new THREE.Mesh(new THREE.SphereGeometry(0.38, 40, 28), materials.glass);
    const core = new THREE.Mesh(new THREE.SphereGeometry(0.13, 24, 18), materials.glowCore);
    marker.add(shell, core);
    marker.position.set(0, 0.48, 0);
    chart.add(marker);
    const item = { mesh: shell, marker, index: 0, value: 0, date: '', zero: true, targetHeight: 0, hover: 0, hoverTarget: 0, delay: 0, tip: 'No recorded revenue in these days' };
    hitMap.set(shell, item);
    bars.push(item);
  }

  // Floating coins flanking the chart
  const decor = [];
  const leftCoin = createCoin(materials, 0.25, 0.07);
  leftCoin.position.set(-2.42, 0.58, 0.16);
  leftCoin.rotation.set(0.9, 0.4, 0.2);
  world.add(leftCoin);
  decor.push({ group: leftCoin, base: leftCoin.position.clone(), phase: 0.4, amp: 0.07 });
  const rightCoin = createCoin(materials, 0.21, 0.065);
  rightCoin.position.set(2.4, 0.72, -0.08);
  rightCoin.rotation.set(0.95, -0.4, -0.25);
  world.add(rightCoin);
  decor.push({ group: rightCoin, base: rightCoin.position.clone(), phase: 1.9, amp: 0.075 });
  const gemA = createCrystal(materials.mint, 0.6, 0.86, 0.6);
  gemA.position.set(-2.16, 1.15, -1.2);
  world.add(gemA);
  decor.push({ group: gemA, base: gemA.position.clone(), phase: 2.8, amp: 0.05, spin: 0.3 });
  const gemB = createCrystal(materials.lime, 0.46, 0.68, 0.46);
  gemB.position.set(2.18, 1.18, -1.15);
  world.add(gemB);
  decor.push({ group: gemB, base: gemB.position.clone(), phase: 3.6, amp: 0.05, spin: -0.26 });

  let hovered = null;
  let startedAt = null;

  function setHover(item) {
    if (hovered === item) return;
    if (hovered) hovered.hoverTarget = 0;
    hovered = item;
    if (hovered) hovered.hoverTarget = 1;
  }

  return {
    camera,
    lookTarget,
    get baseZ() { return baseZ; },
    setViewport(width, height) {
      const aspect = width / Math.max(1, height);
      baseZ = 5.4 * Math.max(1, 2.2 / Math.max(0.9, aspect));
    },
    pick(raycaster, ndc, rect, tooltip, clientX, clientY) {
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects([...hitMap.keys()], false);
      const item = hits.length ? hitMap.get(hits[0].object) : null;
      setHover(item);
      if (item && tooltip) {
        const label = item.tip || `${formatDate(item.date)} · ${formatMoney(item.value, currency)}`;
        tooltip.textContent = label;
        tooltip.hidden = false;
        const edge = Math.min(150, rect.width / 2);
        const x = clamp(clientX - rect.left, edge, Math.max(edge, rect.width - edge));
        const y = Math.max(46, clientY - rect.top - 8);
        tooltip.style.left = `${x}px`;
        tooltip.style.top = `${y}px`;
      } else if (tooltip) {
        tooltip.hidden = true;
      }
    },
    clearHover(tooltip) {
      setHover(null);
      if (tooltip) tooltip.hidden = true;
    },
    update(time, dt, pointer, scroll) {
      if (startedAt === null) startedAt = time;
      const elapsed = time - startedAt;

      const drift = Math.sin(time * 0.2) * 0.06;
      camera.position.set(pointer.x * 0.34 + drift, 2.1 + pointer.y * 0.16 + scroll * 0.1, baseZ);
      lookTarget.set(pointer.x * 0.08, 0.32, 0);
      camera.lookAt(lookTarget);

      world.rotation.y = pointer.x * 0.07;
      world.rotation.x = pointer.y * -0.015;
      chart.rotation.y = pointer.x * 0.06;

      bars.forEach(item => {
        item.hover = lerp(item.hover, item.hoverTarget, 1 - Math.exp(-dt * 10));
        const grow = clamp((elapsed - 0.12 - item.delay) / 0.85, 0, 1);
        const growEase = easeOutCubic(grow);
        if (item.marker) {
          item.marker.position.y = 0.48 + Math.sin(time * 1.1) * 0.045 + item.hover * 0.06;
          item.marker.scale.setScalar(1 + item.hover * 0.07 + (1 - growEase) * -0.08);
          item.marker.position.y = Math.max(0.38, item.marker.position.y);
          return;
        }
        item.mesh.scale.y = Math.max(0.001, growEase * (1 + item.hover * 0.07));
        const widthScale = 1 + item.hover * 0.22;
        item.mesh.scale.x = widthScale;
        item.mesh.scale.z = widthScale;
        if (item.mesh.material && item.mesh.material.emissiveIntensity !== undefined) {
          item.mesh.material.emissiveIntensity = (item.zero ? 0.1 : 0.28) + item.hover * 0.65;
        }
      });

      decor.forEach(item => {
        item.group.position.y = item.base.y + Math.sin(time * 0.9 + item.phase) * item.amp;
        if (item.spin) item.group.rotation.y = time * item.spin;
        else item.group.rotation.z = Math.sin(time * 0.5 + item.phase) * 0.08;
      });

      particlesUpdate(time);
      aura.material.opacity = 0.78 + Math.sin(time * 0.6) * 0.05;
    },
  };

  function particlesUpdate() { /* particles are intentionally omitted on the compact dashboard stage */ }
}

/* ------------------------------------------------------------------ */
/* Stage lifecycle                                                     */
/* ------------------------------------------------------------------ */
export function createScene(stage, kind = 'hero') {
  const canvas = stage.querySelector('canvas.scene-canvas');
  if (!canvas) throw new Error('Scene canvas missing');
  const tooltip = stage.querySelector('[data-scene-tooltip]');
  const quality = {
    lowPower: (navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 4)
      || (navigator.deviceMemory && navigator.deviceMemory <= 4),
    antialias: true,
    shadows: true,
    maxDpr: 1.8,
  };
  if (quality.lowPower) {
    quality.maxDpr = 1.3;
    quality.antialias = false;
    quality.shadows = false;
  }
  const renderer = createRenderer(canvas, quality);
  const scene = new THREE.Scene();
  const envTarget = applyEnvironment(renderer, scene);
  const built = kind === 'dashboard'
    ? buildDashboard(stage, renderer, scene, quality)
    : buildHero(stage, renderer, scene, quality);
  const { camera } = built;

  let disposed = false;
  let visible = false;
  let running = false;
  let rafId = 0;
  let lastTime = 0;
  let elapsed = 0;
  let scrollValue = 0;
  let scrollTarget = 0;
  let pointerDirty = false;
  let pointerClientX = 0;
  let pointerClientY = 0;
  const pointer = { x: 0, y: 0, tx: 0, ty: 0 };
  const ndc = new THREE.Vector2();
  const raycaster = new THREE.Raycaster();
  let canvasRect = null;

  function measure() {
    canvasRect = canvas.getBoundingClientRect();
    return canvasRect;
  }

  function resize() {
    if (disposed) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const dpr = Math.min(window.devicePixelRatio || 1, quality.maxDpr);
    renderer.setPixelRatio(dpr);
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    built.setViewport?.(width, height);
    measure();
    if (!running) render(performance.now());
  }

  function updatePointerFromEvent(event) {
    measure();
    if (!canvasRect || !canvasRect.width || !canvasRect.height) return;
    pointerClientX = event.clientX;
    pointerClientY = event.clientY;
    pointer.tx = clamp(((event.clientX - canvasRect.left) / canvasRect.width) * 2 - 1, -1, 1);
    pointer.ty = clamp(-(((event.clientY - canvasRect.top) / canvasRect.height) * 2 - 1), -1, 1);
    ndc.set(pointer.tx, pointer.ty);
    pointerDirty = true;
  }

  function onPointerMove(event) { updatePointerFromEvent(event); }
  function onPointerLeave() {
    pointer.tx = 0;
    pointer.ty = 0;
    pointerDirty = false;
    built.clearHover(tooltip);
  }
  function onScroll() {
    scrollTarget = clamp(window.scrollY / Math.max(1, window.innerHeight), 0, 1.6);
    measure();
    pointerDirty = false;
    built.clearHover(tooltip);
  }
  function onVisibility() {
    syncRunning();
  }

  const resizeObserver = 'ResizeObserver' in window ? new ResizeObserver(resize) : null;
  if (resizeObserver) resizeObserver.observe(canvas.parentElement || stage);
  window.addEventListener('resize', resize, { passive: true });
  window.addEventListener('scroll', onScroll, { passive: true });
  document.addEventListener('visibilitychange', onVisibility);
  canvas.addEventListener('pointermove', onPointerMove, { passive: true });
  canvas.addEventListener('pointerleave', onPointerLeave, { passive: true });
  canvas.addEventListener('pointercancel', onPointerLeave, { passive: true });

  const intersectionObserver = 'IntersectionObserver' in window
    ? new IntersectionObserver(entries => {
      visible = entries.some(entry => entry.isIntersecting);
      syncRunning();
    }, { threshold: 0.01 })
    : null;
  if (intersectionObserver) intersectionObserver.observe(canvas);
  else visible = true;

  function syncRunning() {
    const shouldRun = visible && !document.hidden && !disposed;
    if (shouldRun && !running) {
      running = true;
      lastTime = performance.now();
      rafId = window.requestAnimationFrame(frame);
    } else if (!shouldRun && running) {
      running = false;
      window.cancelAnimationFrame(rafId);
    }
  }

  function render(now) {
    const dt = lastTime ? Math.min(0.05, Math.max(0.001, (now - lastTime) / 1000)) : 0.016;
    lastTime = now;
    elapsed += dt;
    pointer.x = lerp(pointer.x, pointer.tx, 1 - Math.exp(-dt * 4.8));
    pointer.y = lerp(pointer.y, pointer.ty, 1 - Math.exp(-dt * 4.8));
    scrollValue = lerp(scrollValue, scrollTarget, 1 - Math.exp(-dt * 3.6));
    built.update(elapsed, dt, pointer, scrollValue);
    renderer.render(scene, camera);
  }

  function frame(now) {
    if (!running) return;
    rafId = window.requestAnimationFrame(frame);
    if (pointerDirty) {
      pointerDirty = false;
      const rect = canvasRect || measure();
      built.pick(raycaster, ndc, rect, tooltip, pointerClientX, pointerClientY);
    }
    render(now);
  }

  function onContextLost(event) {
    event.preventDefault();
    if (disposed) return;
    running = false;
    window.cancelAnimationFrame(rafId);
    stage.classList.remove('scene-live');
    stage.classList.add('scene-failed');
    stage.dataset.sceneState = 'fallback';
    built.clearHover(tooltip);
  }
  canvas.addEventListener('webglcontextlost', onContextLost, false);

  function hideTooltip() {
    built.clearHover(tooltip);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    running = false;
    window.cancelAnimationFrame(rafId);
    window.removeEventListener('resize', resize);
    window.removeEventListener('scroll', onScroll);
    document.removeEventListener('visibilitychange', onVisibility);
    canvas.removeEventListener('pointermove', onPointerMove);
    canvas.removeEventListener('pointerleave', onPointerLeave);
    canvas.removeEventListener('pointercancel', onPointerLeave);
    canvas.removeEventListener('webglcontextlost', onContextLost, false);
    resizeObserver?.disconnect();
    intersectionObserver?.disconnect();
    stage.classList.remove('scene-live');
    built.clearHover(tooltip);
    try {
      const disposedMaterials = new Set();
      const disposedGeometries = new Set();
      scene.traverse(object => {
        if (object.geometry && !disposedGeometries.has(object.geometry)) {
          disposedGeometries.add(object.geometry);
          object.geometry.dispose();
        }
        const materials = Array.isArray(object.material) ? object.material : [object.material];
        materials.forEach(material => {
          if (!material || disposedMaterials.has(material)) return;
          disposedMaterials.add(material);
          ['map', 'alphaMap', 'emissiveMap', 'roughnessMap'].forEach(key => material[key]?.dispose?.());
          material.dispose?.();
        });
      });
      textures.forEach(texture => texture.dispose?.());
      envTarget.dispose?.();
      renderer.dispose();
      renderer.forceContextLoss?.();
    } catch (_) { /* Cleanup is best-effort. */ }
  }

  // First frame, then reveal only once the canvas has something to show.
  scrollTarget = clamp(window.scrollY / Math.max(1, window.innerHeight), 0, 1.6);
  scrollValue = scrollTarget;
  resize();
  try { render(performance.now()); } catch (_) { /* handled by caller */ }
  measure();
  syncRunning();

  return { dispose, hideTooltip, resize };
}
