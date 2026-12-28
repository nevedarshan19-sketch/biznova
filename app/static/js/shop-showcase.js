/* Personalized Digital Shop Showcase + Genuine 360° Equirectangular Viewer.
 * - Ordinary photos: interactive gallery with smooth transitions, 3D parallax, hotspots, zoom & fullscreen.
 * - Genuine panoramic photos (server-verified aspect ≥ 1.8:1 & width ≥ 1000px): real drag-to-rotate 360°
 *   WebGL viewer (with touch drag + wheel/pinch zoom + fullscreen) and smooth horizontal-pan fallback.
 * - Never labels an ordinary photo as 360°.
 */
(() => {
  'use strict';

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)').matches;

  let threePromise = null;
  function loadThree() {
    if (!threePromise) threePromise = import('./vendor/three.module.min.js');
    return threePromise;
  }

  function canWebGL() {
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

  function mountShowcase(root) {
    const rawViews = root.dataset.shopViews || '';
    if (!rawViews) return;
    let payload;
    try { payload = JSON.parse(rawViews); } catch (_) { return; }
    const views = [
      ...(payload.gallery || []).map(v => ({ ...v, is360: false })),
      ...(payload.panoramas || []).filter(v => v.is_genuine_panorama).map(v => ({ ...v, is360: true })),
    ];
    if (!views.length) return;

    const viewport = $('[data-stage-viewport]', root);
    const layer = $('[data-stage-layer]', root);
    const hotspotsBox = $('[data-stage-hotspots]', root);
    const badge = $('[data-stage-badge]', root);
    const titleEl = $('[data-stage-title]', root);
    const captionEl = $('[data-stage-caption]', root);
    const zoomBtn = $('[data-stage-zoom]', root);
    const fullBtn = $('[data-stage-fullscreen]', root);
    const prevBtn = $('[data-stage-prev]', root);
    const nextBtn = $('[data-stage-next]', root);
    const thumbs = $$('[data-stage-thumb]', root);

    let activeIdx = 0;
    let zoomed = false;
    let panoCleanup = null;

    function destroyPano() {
      if (panoCleanup) { panoCleanup(); panoCleanup = null; }
      $$('.shop-pano-canvas, .shop-pano-fallback-strip', viewport).forEach(el => el.remove());
    }

    function renderHotspots(view) {
      if (!hotspotsBox) return;
      hotspotsBox.textContent = '';
      if (view.is360) return;
      (view.hotspots || []).forEach(hs => {
        const a = document.createElement('a');
        a.className = 'shop-hotspot';
        a.href = hs.link || '/products';
        a.style.left = `${Math.max(5, Math.min(95, Number(hs.x) || 50))}%`;
        a.style.top = `${Math.max(8, Math.min(92, Number(hs.y) || 50))}%`;
        const dot = document.createElement('span');
        dot.className = 'shop-hotspot-dot';
        dot.setAttribute('aria-hidden', 'true');
        a.append(dot, document.createTextNode(String(hs.label || 'Open')));
        hotspotsBox.appendChild(a);
      });
    }

    function mountPanoFallback(view) {
      const strip = document.createElement('div');
      strip.className = 'shop-pano-fallback-strip';
      strip.setAttribute('aria-label', 'Scrollable panoramic shop view');
      const img = document.createElement('img');
      img.src = view.urls.medium;
      img.alt = view.title || 'Panoramic shop view';
      strip.appendChild(img);
      viewport.appendChild(strip);
      let dragging = false;
      let startX = 0;
      let startScroll = 0;
      strip.addEventListener('pointerdown', e => {
        dragging = true; startX = e.clientX; startScroll = strip.scrollLeft;
        strip.setPointerCapture?.(e.pointerId);
      });
      strip.addEventListener('pointermove', e => {
        if (!dragging) return;
        strip.scrollLeft = startScroll - (e.clientX - startX);
      });
      const stop = () => { dragging = false; };
      strip.addEventListener('pointerup', stop);
      strip.addEventListener('pointercancel', stop);
    }

    async function mountPanoViewer(view) {
      destroyPano();
      if (reducedMotion || !canWebGL()) {
        mountPanoFallback(view);
        return;
      }
      try {
        const THREE = await loadThree();
        if (views[activeIdx]?.id !== view.id) return;
        const width = Math.max(300, viewport.clientWidth);
        const height = Math.max(220, viewport.clientHeight);
        const scene = new THREE.Scene();
        const camera = new THREE.PerspectiveCamera(72, width / height, 0.1, 100);
        camera.position.set(0, 0, 0.01);

        const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'low-power' });
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setSize(width, height);
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        const canvas = renderer.domElement;
        canvas.className = 'shop-pano-canvas';
        viewport.appendChild(canvas);

        const geometry = new THREE.SphereGeometry(40, 48, 32);
        geometry.scale(-1, 1, 1);
        const loader = new THREE.TextureLoader();
        loader.setCrossOrigin('same-origin');
        const texture = await new Promise((resolve, reject) => {
          loader.load(view.urls.full, resolve, undefined, reject);
        });
        if (views[activeIdx]?.id !== view.id) {
          texture.dispose(); geometry.dispose(); renderer.dispose(); return;
        }
        texture.colorSpace = THREE.SRGBColorSpace;
        const material = new THREE.MeshBasicMaterial({ map: texture });
        const mesh = new THREE.Mesh(geometry, material);
        scene.add(mesh);

        let lon = 0, lat = 0, fov = 72;
        let dragging = false, startX = 0, startY = 0, startLon = 0, startLat = 0;
        let rafId = 0, disposed = false;

        function renderFrame() {
          if (disposed) return;
          lat = Math.max(-75, Math.min(75, lat));
          const phi = THREE.MathUtils.degToRad(90 - lat);
          const theta = THREE.MathUtils.degToRad(lon);
          camera.lookAt(
            40 * Math.sin(phi) * Math.cos(theta),
            40 * Math.cos(phi),
            40 * Math.sin(phi) * Math.sin(theta)
          );
          camera.fov = fov;
          camera.updateProjectionMatrix();
          renderer.render(scene, camera);
        }
        renderFrame();

        const onDown = e => {
          dragging = true;
          startX = e.clientX; startY = e.clientY;
          startLon = lon; startLat = lat;
          canvas.setPointerCapture?.(e.pointerId);
        };
        const onMove = e => {
          if (!dragging) return;
          lon = (startX - e.clientX) * 0.16 + startLon;
          lat = (e.clientY - startY) * 0.16 + startLat;
          if (!rafId) rafId = requestAnimationFrame(() => { rafId = 0; renderFrame(); });
        };
        const onUp = () => { dragging = false; };
        const onWheel = e => {
          e.preventDefault();
          fov = Math.max(38, Math.min(92, fov + e.deltaY * 0.04));
          renderFrame();
        };
        const onResize = () => {
          const w = Math.max(300, viewport.clientWidth);
          const h = Math.max(220, viewport.clientHeight);
          camera.aspect = w / h;
          camera.updateProjectionMatrix();
          renderer.setSize(w, h);
          renderFrame();
        };
        canvas.addEventListener('pointerdown', onDown);
        canvas.addEventListener('pointermove', onMove);
        canvas.addEventListener('pointerup', onUp);
        canvas.addEventListener('pointercancel', onUp);
        canvas.addEventListener('wheel', onWheel, { passive: false });
        window.addEventListener('resize', onResize);

        panoCleanup = () => {
          disposed = true;
          if (rafId) cancelAnimationFrame(rafId);
          window.removeEventListener('resize', onResize);
          canvas.removeEventListener('pointerdown', onDown);
          canvas.removeEventListener('pointermove', onMove);
          canvas.removeEventListener('pointerup', onUp);
          canvas.removeEventListener('pointercancel', onUp);
          canvas.removeEventListener('wheel', onWheel);
          texture.dispose();
          material.dispose();
          geometry.dispose();
          renderer.dispose();
        };
      } catch (_) {
        mountPanoFallback(view);
      }
    }

    function show(index) {
      activeIdx = ((index % views.length) + views.length) % views.length;
      const view = views[activeIdx];
      zoomed = false;
      viewport.classList.remove('is-zoomed');
      if (zoomBtn) zoomBtn.setAttribute('aria-pressed', 'false');
      destroyPano();

      thumbs.forEach((btn, i) => {
        btn.classList.toggle('is-active', i === activeIdx);
        btn.setAttribute('aria-selected', String(i === activeIdx));
      });
      if (titleEl) titleEl.textContent = view.title || (view.is360 ? '360° Shop Panorama' : payload.business_name || 'Your shop');
      if (captionEl) captionEl.textContent = view.caption || (view.is360 ? 'Drag to look around · scroll to zoom' : 'Your shop at a glance.');
      if (badge) {
        badge.classList.toggle('is-pano', Boolean(view.is360));
        badge.textContent = view.is360 ? '360° Panorama · Drag to rotate' : `${view.kind.charAt(0).toUpperCase() + view.kind.slice(1)} photo`;
      }
      if (zoomBtn) zoomBtn.hidden = Boolean(view.is360);

      let img = $('img', layer);
      if (!img) {
        img = document.createElement('img');
        layer.appendChild(img);
      }
      img.src = view.urls.medium;
      img.alt = view.title || `${payload.business_name || 'Shop'} ${view.kind} photo`;
      img.style.objectPosition = `${view.crop_x ?? 50}% ${view.crop_y ?? 50}%`;
      const baseScale = Math.max(1, Math.min(2, Number(view.zoom_pct || 100) / 100));
      img.style.transform = `scale(${baseScale})`;
      layer.style.opacity = view.is360 ? '0.15' : '1';
      renderHotspots(view);

      if (view.is360) mountPanoViewer(view);
    }

    // Subtle 3D parallax depth on ordinary photographs only
    if (!reducedMotion && finePointer) {
      viewport.addEventListener('pointermove', e => {
        if (views[activeIdx]?.is360 || zoomed) return;
        const rect = viewport.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const nx = (e.clientX - rect.left) / rect.width - 0.5;
        const ny = (e.clientY - rect.top) / rect.height - 0.5;
        layer.style.transform = `translate3d(${(-nx * 14).toFixed(1)}px, ${(-ny * 10).toFixed(1)}px, 0) rotateY(${(nx * 2.4).toFixed(2)}deg) rotateX(${(-ny * 2).toFixed(2)}deg)`;
      });
      viewport.addEventListener('pointerleave', () => {
        layer.style.transform = 'translate3d(0,0,0)';
      });
    }

    thumbs.forEach((btn, i) => btn.addEventListener('click', () => show(i)));
    prevBtn?.addEventListener('click', () => show(activeIdx - 1));
    nextBtn?.addEventListener('click', () => show(activeIdx + 1));
    zoomBtn?.addEventListener('click', () => {
      if (views[activeIdx]?.is360) return;
      zoomed = !zoomed;
      viewport.classList.toggle('is-zoomed', zoomed);
      zoomBtn.setAttribute('aria-pressed', String(zoomed));
      zoomBtn.textContent = zoomed ? 'Reset zoom' : 'Zoom';
    });
    fullBtn?.addEventListener('click', () => {
      if (document.fullscreenElement === root) document.exitFullscreen?.();
      else root.requestFullscreen?.();
    });

    window.addEventListener('pagehide', destroyPano, { once: true });
    show(0);
  }

  function init() {
    $$('[data-shop-showcase]').forEach(mountShowcase);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
