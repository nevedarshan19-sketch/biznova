/* Progressive, CSP-safe experience layer: scroll story, exact counters, tilt and lazy 3D stages. */
const root = document.documentElement;
const $ = (selector, scope = document) => scope.querySelector(selector);
const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];
const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)');
const mobileQuery = window.matchMedia('(max-width: 767px)');
const compactQuery = window.matchMedia('(max-width: 900px)');
const motionAllowed = () => !motionQuery.matches;
let hideSceneTooltips = null;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const easeOutCubic = value => 1 - Math.pow(1 - value, 3);

const CURRENCY_SYMBOLS = { INR: '₹', USD: '$', EUR: '€', GBP: '£' };

function formatMoneyExact(paise, currency) {
  if (window.BizNovaCurrency) {
    return window.BizNovaCurrency.formatMoneyPaise(paise, currency || 'INR');
  }
  const negative = paise < 0n;
  let value = negative ? -paise : paise;
  const whole = value / 100n;
  const fraction = value % 100n;
  let digits = whole.toString();
  if (currency === 'INR') {
    if (digits.length > 3) {
      const head = digits.slice(0, -3);
      const tail = digits.slice(-3);
      let rest = head;
      const groups = [];
      while (rest.length > 2) {
        groups.unshift(rest.slice(-2));
        rest = rest.slice(0, -2);
      }
      if (rest) groups.unshift(rest);
      digits = `${groups.join(',')},${tail}`;
    }
  } else {
    digits = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  return `${negative ? '-' : ''}${CURRENCY_SYMBOLS[currency] || ''}${digits}.${fraction.toString().padStart(2, '0')}`;
}

/* ------------------------------------------------------------------ */
/* Scroll story: progress rail, section state, reveals, flow chapters  */
/* ------------------------------------------------------------------ */
function setupStory() {
  const storyRoot = $('[data-story-root]');
  if (!storyRoot) return;
  const sections = $$('[data-story]', storyRoot);
  const links = $$('[data-story-link]');
  const flowSteps = $$('[data-flow-step]', storyRoot);
  const flowPanels = $$('[data-flow-panel]', storyRoot);
  let lastActive = -1;
  let activeFlow = -1;

  function setFlow(index) {
    if (!flowSteps.length || index === activeFlow) return;
    activeFlow = index;
    flowSteps.forEach((step, i) => {
      step.classList.toggle('is-active', i === index);
      const trigger = $('[data-flow-trigger]', step);
      if (trigger) {
        if (i === index) trigger.setAttribute('aria-current', 'step');
        else trigger.removeAttribute('aria-current');
      }
    });
    flowPanels.forEach((panel, i) => panel.classList.toggle('is-active', i === index));
  }

  flowSteps.forEach((step, index) => {
    const trigger = $('[data-flow-trigger]', step);
    trigger?.addEventListener('click', () => setFlow(index));
  });
  if (flowSteps.length && flowPanels.length) {
    // Panels are only collapsed once scripting is confirmed; without JS all remain readable.
    storyRoot.classList.add('flow-ready');
    setFlow(0);
  }

  if (motionAllowed() && 'IntersectionObserver' in window) {
    const revealTargets = $$('.reveal, .reveal-item', storyRoot);
    if (revealTargets.length) {
      storyRoot.classList.add('story-ready');
      const revealObserver = new IntersectionObserver(entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          entry.target.classList.add('is-visible');
          revealObserver.unobserve(entry.target);
        });
      }, { threshold: 0.12, rootMargin: '0px 0px -6% 0px' });
      revealTargets.forEach(target => revealObserver.observe(target));
    }
  }

  let ticking = false;

  function update() {
    ticking = false;
    const doc = document.documentElement;
    const scrollable = Math.max(1, doc.scrollHeight - window.innerHeight);
    const progress = clamp(window.scrollY / scrollable, 0, 1);
    storyRoot.style.setProperty('--story-progress', progress.toFixed(4));

    const focusLine = window.innerHeight * 0.42;
    let active = 0;
    sections.forEach((section, index) => {
      const rect = section.getBoundingClientRect();
      if (rect.top <= focusLine) active = index;
    });
    if (active !== lastActive) {
      lastActive = active;
      storyRoot.dataset.storyActive = String(active);
      links.forEach((link, index) => {
        const isActive = index === active;
        link.classList.toggle('is-active', isActive);
        if (isActive) link.setAttribute('aria-current', 'true');
        else link.removeAttribute('aria-current');
      });
      sections.forEach((section, index) => section.classList.toggle('is-current', index === active));
    }

    if (flowSteps.length && !compactQuery.matches) {
      const flowRoot = flowSteps[0].closest('[data-flow-root]') || flowSteps[0].parentElement;
      const rootRect = flowRoot.getBoundingClientRect();
      if (rootRect.top < window.innerHeight * 0.7 && rootRect.bottom > window.innerHeight * 0.3) {
        const targetY = window.innerHeight * 0.52;
        let nearest = activeFlow < 0 ? 0 : activeFlow;
        let best = Infinity;
        flowSteps.forEach((step, index) => {
          const rect = step.getBoundingClientRect();
          const distance = Math.abs(rect.top + rect.height / 2 - targetY);
          if (distance < best) {
            best = distance;
            nearest = index;
          }
        });
        setFlow(nearest);
      }
    }
    if (typeof hideSceneTooltips === 'function') hideSceneTooltips();
  }

  function onScroll() {
    if (ticking) return;
    ticking = true;
    window.requestAnimationFrame(update);
  }
  window.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll, { passive: true });
  update();
}

/* ------------------------------------------------------------------ */
/* Exact-value counters (server-rendered final values as fallback)     */
/* ------------------------------------------------------------------ */
function setupCounters() {
  if (!motionAllowed()) return;
  const elements = $$('[data-count-paise], [data-count-int], [data-count-to]');
  if (!elements.length || !('IntersectionObserver' in window)) return;
  const currency = document.body.dataset.currency || 'INR';

  function animate(element) {
    const original = element.textContent;
    const duration = Number(element.dataset.countDuration || 900);
    const started = performance.now();
    if (element.dataset.countPaise !== undefined) {
      let target;
      try { target = BigInt(element.dataset.countPaise); }
      catch (_) { return; }
      function frame(now) {
        if (!motionAllowed()) { element.textContent = original; return; }
        const progress = clamp((now - started) / duration, 0, 1);
        if (progress >= 1) { element.textContent = original; return; }
        const scaled = BigInt(Math.round(easeOutCubic(progress) * 1000));
        element.textContent = formatMoneyExact((target * scaled) / 1000n, element.dataset.countCurrency || currency);
        window.requestAnimationFrame(frame);
      }
      window.requestAnimationFrame(frame);
      return;
    }
    const target = Number(element.dataset.countInt ?? element.dataset.countTo);
    if (!Number.isFinite(target)) return;
    const prefix = element.dataset.countPrefix || '';
    const suffix = element.dataset.countSuffix || '';
    function frameInt(now) {
      if (!motionAllowed()) { element.textContent = original; return; }
      const progress = clamp((now - started) / duration, 0, 1);
      if (progress >= 1) { element.textContent = original; return; }
      const value = Math.round(target * easeOutCubic(progress));
      element.textContent = `${prefix}${value}${suffix}`;
      window.requestAnimationFrame(frameInt);
    }
    window.requestAnimationFrame(frameInt);
  }

  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      observer.unobserve(entry.target);
      animate(entry.target);
    });
  }, { threshold: 0.35 });
  elements.forEach(element => observer.observe(element));
}

/* ------------------------------------------------------------------ */
/* SVG trend line reveal                                               */
/* ------------------------------------------------------------------ */
function setupChartLines() {
  if (!motionAllowed() || !('IntersectionObserver' in window)) return;
  const charts = $$('.trend-chart');
  if (!charts.length) return;
  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      observer.unobserve(entry.target);
      $$('.chart-line', entry.target).forEach(line => {
        if (typeof line.getTotalLength !== 'function') return;
        try {
          const length = line.getTotalLength();
          if (!length) return;
          line.style.strokeDasharray = `${length}`;
          line.style.strokeDashoffset = `${length}`;
          line.style.transition = 'stroke-dashoffset 1.15s cubic-bezier(.2,.8,.2,1)';
          window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
            line.style.strokeDashoffset = '0';
          }));
          window.setTimeout(() => {
            line.style.strokeDasharray = '';
            line.style.strokeDashoffset = '';
            line.style.transition = '';
          }, 1400);
        } catch (_) { /* Decorative only. */ }
      });
    });
  }, { threshold: 0.3 });
  charts.forEach(chart => observer.observe(chart));
}

/* ------------------------------------------------------------------ */
/* Pointer depth: card tilt and metric spotlight                       */
/* ------------------------------------------------------------------ */
function setupPointerDepth() {
  if (!motionAllowed() || !finePointer.matches) return;
  $$('[data-tilt]').forEach(card => {
    const strength = Number(card.dataset.tiltStrength);
    const factor = Number.isFinite(strength) && strength > 0 ? Math.min(2, strength) : 1;
    card.addEventListener('pointerenter', () => card.classList.add('is-tilting'));
    card.addEventListener('pointermove', event => {
      const rect = card.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = (event.clientX - rect.left) / rect.width;
      const y = (event.clientY - rect.top) / rect.height;
      card.style.setProperty('--ry', `${((x - 0.5) * 7 * factor).toFixed(2)}deg`);
      card.style.setProperty('--rx', `${((0.5 - y) * 6 * factor).toFixed(2)}deg`);
      card.style.setProperty('--mx', `${(x * 100).toFixed(1)}%`);
      card.style.setProperty('--my', `${(y * 100).toFixed(1)}%`);
    });
    const reset = () => {
      card.classList.remove('is-tilting');
      card.style.setProperty('--rx', '0deg');
      card.style.setProperty('--ry', '0deg');
    };
    card.addEventListener('pointerleave', reset);
    card.addEventListener('pointercancel', reset);
  });

  $$('.metric-card').forEach(card => {
    card.addEventListener('pointermove', event => {
      const rect = card.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      card.style.setProperty('--mx', `${(((event.clientX - rect.left) / rect.width) * 100).toFixed(1)}%`);
      card.style.setProperty('--my', `${(((event.clientY - rect.top) / rect.height) * 100).toFixed(1)}%`);
    });
  });
}

/* ------------------------------------------------------------------ */
/* Lazy, quality-gated WebGL scenes                                    */
/* ------------------------------------------------------------------ */
let webglSupport = null;
function supportsWebGL2() {
  if (webglSupport !== null) return webglSupport;
  try {
    const probe = document.createElement('canvas');
    const gl = probe.getContext('webgl2');
    if (!gl) { webglSupport = false; return webglSupport; }
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    webglSupport = true;
  } catch (_) {
    webglSupport = false;
  }
  return webglSupport;
}

function sceneAllowed() {
  if (!motionAllowed()) return false;
  if (mobileQuery.matches) return false;
  if (window.matchMedia('(prefers-reduced-data: reduce)').matches) return false;
  const connection = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  if (connection && (connection.saveData || /(^|-)2g$/.test(connection.effectiveType || ''))) return false;
  if (typeof navigator.deviceMemory === 'number' && navigator.deviceMemory <= 2) return false;
  if (typeof navigator.hardwareConcurrency === 'number' && navigator.hardwareConcurrency <= 2) return false;
  return supportsWebGL2();
}

function setupScenes() {
  const stages = $$('[data-scene]');
  if (!stages.length) return;
  const controllers = new Map();
  let modulePromise = null;
  const loadSceneModule = () => {
    if (!modulePromise) modulePromise = import('./scene.js');
    return modulePromise;
  };
  hideSceneTooltips = () => {
    controllers.forEach(controller => controller.hideTooltip?.());
  };

  if (!sceneAllowed()) {
    stages.forEach(stage => { stage.dataset.sceneState = 'fallback'; });
    return;
  }

  const idle = callback => {
    if ('requestIdleCallback' in window) window.requestIdleCallback(callback, { timeout: 1100 });
    else window.setTimeout(callback, 180);
  };

  function mount(stage) {
    if (stage.dataset.sceneMounted === 'true' || stage.dataset.sceneState === 'live') return;
    stage.dataset.sceneMounted = 'true';
    idle(() => {
      if (!stage.isConnected || !sceneAllowed()) {
        stage.dataset.sceneState = 'fallback';
        delete stage.dataset.sceneMounted;
        return;
      }
      // Wait for self-hosted Manrope/Sora so canvas textures draw with the real brand fonts.
      const fontsReady = document.fonts && document.fonts.ready ? document.fonts.ready : Promise.resolve();
      fontsReady.catch(() => {}).then(() => loadSceneModule()).then(module => {
        if (!stage.isConnected) return;
        // The viewport may have changed while the vendor module was downloading.
        if (!sceneAllowed()) { stage.dataset.sceneState = 'fallback'; return; }
        try {
          const controller = module.createScene(stage, stage.dataset.scene || 'hero');
          controllers.set(stage, controller);
          stage.classList.add('scene-live');
          stage.dataset.sceneState = 'live';
          stage.classList.remove('scene-failed');
        } catch (_) {
          stage.classList.remove('scene-live');
          stage.dataset.sceneState = 'fallback';
          delete stage.dataset.sceneMounted;
        }
      }).catch(() => {
        stage.classList.remove('scene-live');
        stage.dataset.sceneState = 'fallback';
        delete stage.dataset.sceneMounted;
      });
    });
  }

  const stageObserver = 'IntersectionObserver' in window
    ? new IntersectionObserver(entries => {
      entries.forEach(entry => {
        if (!entry.isIntersecting) return;
        stageObserver.unobserve(entry.target);
        mount(entry.target);
      });
    }, { rootMargin: '260px 0px' })
    : null;
  stages.forEach(stage => {
    stage.dataset.sceneState = 'pending';
    if (stageObserver) stageObserver.observe(stage);
    else mount(stage);
  });

  const cleanup = () => {
    stageObserver?.disconnect();
    controllers.forEach(controller => controller.dispose());
    controllers.clear();
  };
  window.addEventListener('pagehide', cleanup, { once: true });
}

function init() {
  if (root.dataset.experienceReady === 'true') return;
  root.dataset.experienceReady = 'true';
  setupStory();
  setupCounters();
  setupChartLines();
  setupPointerDepth();
  setupScenes();
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
else init();
