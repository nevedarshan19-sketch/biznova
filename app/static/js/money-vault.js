/* Live 3D Digital Money Vault — real verified online payment bundles in Indian Rupees.
 * - Uses ONLY verified backend payment records from /payments/vault (never trusts client status).
 * - Six separate denomination bays (₹500, ₹200, ₹100, ₹50, ₹20, ₹10), max 100 notes per bundle.
 * - Lazy-imports local Three.js with stylized illustrative currency-note stacks (no counterfeit artwork).
 * - Graceful CSS fallback on mobile, reduced motion, low-end hardware, or WebGL unavailable.
 */
(() => {
  'use strict';

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const mobileQuery = window.matchMedia('(max-width: 767px)');
  const POLL_MS = 12000;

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

  function createNoteFaceTexture(THREE, meta) {
    const canvas = document.createElement('canvas');
    canvas.width = 512;
    canvas.height = 256;
    const ctx = canvas.getContext('2d');
    const grad = ctx.createLinearGradient(0, 0, 512, 256);
    grad.addColorStop(0, meta.accent);
    grad.addColorStop(0.5, meta.color);
    grad.addColorStop(1, meta.color);
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, 512, 256);

    // Subtle geometric illustrative pattern (explicitly NOT counterfeit banknote artwork)
    ctx.strokeStyle = 'rgba(255,255,255,0.22)';
    ctx.lineWidth = 3;
    ctx.strokeRect(14, 14, 484, 228);
    ctx.beginPath();
    ctx.arc(410, 128, 86, 0, Math.PI * 2);
    ctx.stroke();

    // Central emerald vault paper strap
    ctx.fillStyle = 'rgba(6, 40, 32, 0.88)';
    ctx.fillRect(216, 0, 80, 256);
    ctx.fillStyle = '#bef264';
    ctx.font = '800 22px "Sora Variable", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.save();
    ctx.translate(256, 128);
    ctx.rotate(-Math.PI / 2);
    ctx.fillText('BIZNOVA VAULT', 0, 0);
    ctx.restore();

    // Denomination label
    ctx.fillStyle = '#06201a';
    ctx.font = '800 68px "Sora Variable", sans-serif';
    ctx.textAlign = 'left';
    ctx.fillText(meta.label, 38, 122);
    ctx.fillStyle = 'rgba(255,255,255,0.92)';
    ctx.font = '700 20px "Manrope Variable", sans-serif';
    ctx.fillText('ILLUSTRATIVE DIGITAL NOTE', 38, 198);
    ctx.textAlign = 'right';
    ctx.fillText('MAX 100 / BUNDLE', 474, 54);

    const tex = new THREE.CanvasTexture(canvas);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = 4;
    return tex;
  }

  function createPaperEdgeTexture(THREE) {
    const canvas = document.createElement('canvas');
    canvas.width = 64;
    canvas.height = 128;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#e5e7eb';
    ctx.fillRect(0, 0, 64, 128);
    for (let y = 0; y < 128; y += 3) {
      ctx.fillStyle = y % 6 === 0 ? 'rgba(15, 23, 21, 0.28)' : 'rgba(255,255,255,0.45)';
      ctx.fillRect(0, y, 64, 1);
    }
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
    const knownPaymentIds = new Set((state.recent_transactions || []).map(tx => tx.payment_id));

    let selectedDenom = state.denominations.find(d => d.total_notes > 0)?.denomination || 500;
    let sceneController = null;
    let pollingTimer = 0;
    let currentPeriod = state.period?.key || '30d';
    let currentFrom = state.period?.from || '';
    let currentTo = state.period?.to || '';

    function showToast(msg) {
      if (!toast) return;
      toast.textContent = msg;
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
          td.textContent = 'No verified online payments contributed to this denomination in the selected date range.';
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
      setText('[data-vk-txns]', `${state.total_transactions.toLocaleString('en-IN')}`);
      setText('[data-vk-today]', state.today_collections_formatted);
      setText('[data-vk-today-txns]', `${state.today_transactions} verified today`);
      setText('[data-vk-notes]', `${state.total_notes.toLocaleString('en-IN')}`);
      setText('[data-vk-bundles]', `${state.total_bundles} bundle${state.total_bundles === 1 ? '' : 's'} (max 100/bundle)`);
      setText('[data-vk-period-label]', state.period?.label || 'Last 30 days');
      setText('[data-vk-last-updated]', state.last_updated || 'No receipts yet');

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
            const shown = d.bundles.slice(0, 3);
            shown.forEach(b => {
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
        const height = Math.max(220, stage.clientHeight);
        const scene = new THREE.Scene();

        const camera = new THREE.PerspectiveCamera(34, width / height, 0.1, 100);
        let camAngle = 0.08;
        let camPitch = 0.48;
        let camDist = 11.4;

        const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(width, height);
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.shadowMap.enabled = true;
        renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        stage.appendChild(renderer.domElement);

        const pmrem = new THREE.PMREMGenerator(renderer);
        scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

        const keyLight = new THREE.DirectionalLight(0xf0fdf4, 2.1);
        keyLight.position.set(5, 11, 7);
        keyLight.castShadow = true;
        keyLight.shadow.mapSize.set(1024, 1024);
        scene.add(keyLight);
        scene.add(new THREE.AmbientLight(0x86efac, 0.55));
        const rim = new THREE.PointLight(0xbef264, 1.8, 18);
        rim.position.set(-6, 5, -4);
        scene.add(rim);

        // Vault pedestal deck
        const deck = new THREE.Mesh(
          new RoundedBoxGeometry(11.6, 0.34, 4.6, 3, 0.12),
          new THREE.MeshStandardMaterial({ color: 0x052019, metalness: 0.45, roughness: 0.38 })
        );
        deck.position.y = -0.18;
        deck.receiveShadow = true;
        scene.add(deck);

        const paperEdge = createPaperEdgeTexture(THREE);
        const bayGroups = new Map();
        const hitTargets = [];
        const flyingNotes = [];

        const spacing = 1.8;
        const startX = -((state.denominations.length - 1) * spacing) / 2;
        state.denominations.forEach((d, idx) => {
          const group = new THREE.Group();
          group.position.set(startX + idx * spacing, 0, 0);
          group.userData.denom = d.denomination;
          const pad = new THREE.Mesh(
            new RoundedBoxGeometry(1.52, 0.08, 2.4, 2, 0.04),
            new THREE.MeshStandardMaterial({ color: 0x0b3b2f, metalness: 0.3, roughness: 0.45 })
          );
          pad.receiveShadow = true;
          pad.userData.denom = d.denomination;
          group.add(pad);
          hitTargets.push(pad);

          const bundlesGroup = new THREE.Group();
          group.add(bundlesGroup);
          const faceTex = createNoteFaceTexture(THREE, d);
          bayGroups.set(d.denomination, { group, bundlesGroup, faceTex, meta: d });
          scene.add(group);
        });

        function rebuildBundles(denoms, prevCounts) {
          denoms.forEach(d => {
            const bay = bayGroups.get(d.denomination);
            if (!bay) return;
            while (bay.bundlesGroup.children.length) {
              const child = bay.bundlesGroup.children.pop();
              child.geometry?.dispose?.();
            }
            const visibleBundles = d.bundles.slice(0, 6);
            const sideMat = new THREE.MeshStandardMaterial({ map: paperEdge, roughness: 0.78 });
            const topMat = new THREE.MeshStandardMaterial({ map: bay.faceTex, roughness: 0.42, metalness: 0.12 });
            const mats = [sideMat, sideMat, topMat, sideMat, sideMat, sideMat];

            visibleBundles.forEach((b, bIdx) => {
              const h = Math.max(0.08, (b.notes / 100) * 0.72);
              const col = bIdx % 2;
              const tier = Math.floor(bIdx / 2);
              const geom = new THREE.BoxGeometry(1.24, h, 0.72);
              const mesh = new THREE.Mesh(geom, mats);
              mesh.position.set(
                visibleBundles.length === 1 ? 0 : (col === 0 ? -0.04 : 0.04),
                0.04 + h / 2 + tier * 0.82,
                visibleBundles.length === 1 ? 0 : (col === 0 ? -0.44 : 0.44)
              );
              mesh.castShadow = true;
              mesh.receiveShadow = true;
              mesh.userData.denom = d.denomination;
              bay.bundlesGroup.add(mesh);
              hitTargets.push(mesh);
            });

            // Trigger flying-note animation for newly received verified notes
            const prevQty = prevCounts ? (prevCounts[d.denomination] || 0) : 0;
            const added = prevCounts ? d.total_notes - prevQty : 0;
            if (added > 0) {
              const spawnCount = Math.min(4, added);
              for (let i = 0; i < spawnCount; i += 1) {
                const note = new THREE.Mesh(
                  new THREE.BoxGeometry(1.12, 0.025, 0.56),
                  new THREE.MeshStandardMaterial({ map: bay.faceTex, emissive: 0x10b981, emissiveIntensity: 0.25 })
                );
                const startPos = new THREE.Vector3(bay.group.position.x, 4.2 + i * 0.55, 2.2);
                const targetPos = new THREE.Vector3(bay.group.position.x, 0.55 + Math.min(2, d.bundle_count * 0.4), 0);
                note.position.copy(startPos);
                scene.add(note);
                flyingNotes.push({ mesh: note, startPos, targetPos, t: -i * 0.14 });
              }
            }
          });
        }

        function updateCamera() {
          const x = camDist * Math.sin(camAngle) * Math.cos(camPitch);
          const y = camDist * Math.sin(camPitch);
          const z = camDist * Math.cos(camAngle) * Math.cos(camPitch);
          camera.position.set(x, y, z);
          camera.lookAt(0, 0.45, 0);
        }
        updateCamera();
        rebuildBundles(state.denominations, null);
        stage.classList.add('is-live');

        // Pointer orbit + click-to-inspect raycasting
        const raycaster = new THREE.Raycaster();
        const pointer = new THREE.Vector2();
        let dragging = false, moved = false, dragStartX = 0, dragStartY = 0, startA = 0, startP = 0;
        const canvas = renderer.domElement;
        canvas.addEventListener('pointerdown', e => {
          dragging = true; moved = false;
          dragStartX = e.clientX; dragStartY = e.clientY;
          startA = camAngle; startP = camPitch;
          canvas.setPointerCapture?.(e.pointerId);
        });
        canvas.addEventListener('pointermove', e => {
          if (!dragging) return;
          const dx = e.clientX - dragStartX;
          const dy = e.clientY - dragStartY;
          if (Math.abs(dx) + Math.abs(dy) > 4) moved = true;
          camAngle = Math.max(-0.9, Math.min(0.9, startA - dx * 0.005));
          camPitch = Math.max(0.22, Math.min(1.05, startP + dy * 0.004));
          updateCamera();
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
          camDist = Math.max(6.8, Math.min(16, camDist + e.deltaY * 0.006));
          updateCamera();
        }, { passive: false });

        let rafId = 0, lastTime = performance.now(), disposed = false;
        function tick(now) {
          if (disposed) return;
          const dt = Math.min(0.05, (now - lastTime) / 1000);
          lastTime = now;
          for (let i = flyingNotes.length - 1; i >= 0; i -= 1) {
            const fn = flyingNotes[i];
            fn.t += dt * 1.6;
            if (fn.t >= 0) {
              const p = Math.min(1, fn.t);
              const eased = 1 - Math.pow(1 - p, 3);
              fn.mesh.position.lerpVectors(fn.startPos, fn.targetPos, eased);
              fn.mesh.rotation.y = (1 - eased) * 1.8;
              if (p >= 1) {
                scene.remove(fn.mesh);
                fn.mesh.geometry.dispose();
                fn.mesh.material.dispose();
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
          dispose: () => {
            disposed = true;
            cancelAnimationFrame(rafId);
            window.removeEventListener('resize', onResize);
            bayGroups.forEach(b => b.faceTex.dispose());
            paperEdge.dispose();
            pmrem.dispose();
            renderer.dispose();
          },
        };
        window.addEventListener('pagehide', () => sceneController?.dispose(), { once: true });
      } catch (_) {
        // Fallback grid remains visible automatically.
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
        const newlyAdded = (next.recent_transactions || []).filter(tx => !knownPaymentIds.has(tx.payment_id));
        (next.recent_transactions || []).forEach(tx => knownPaymentIds.add(tx.payment_id));

        state = next;
        currentPeriod = next.period.key;
        currentFrom = next.period.from;
        currentTo = next.period.to;
        renderDOM(isPoll ? prevCounts : null);

        if (isPoll && newlyAdded.length) {
          const sum = newlyAdded.reduce((acc, tx) => acc + tx.net_paise, 0);
          showToast(`+${fmtINR(sum)} verified online receipt${newlyAdded.length === 1 ? '' : 's'} added to your Digital Money Vault`);
        }
      } catch (_) {
        // Silent retry on next poll interval.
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
