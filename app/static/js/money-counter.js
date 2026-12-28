/* 3D Indian Rupee Money Counter widget.
 * Denominations: ₹500, ₹200, ₹100, ₹50, ₹20, ₹10.
 * Exact integer calculations displayed with BizNovaCurrency.formatINR (en-IN grouping).
 * Stylized note colors are illustrative only — never counterfeit-printable artwork.
 */
(() => {
  'use strict';

  const DENOMS = [500, 200, 100, 50, 20, 10];
  const STORAGE_KEY = 'biznova.inrCounter.v1';
  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];

  function fmtINR(amount) {
    if (window.BizNovaCurrency) return window.BizNovaCurrency.formatINR(amount, { maximumFractionDigits: 0 });
    return new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(amount);
  }

  function fmtUnits(amount) {
    if (window.BizNovaCurrency) return window.BizNovaCurrency.formatIndianUnits(amount);
    return fmtINR(amount);
  }

  function loadCounts() {
    try {
      const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
      return raw && typeof raw === 'object' ? raw : {};
    } catch (_) {
      return {};
    }
  }

  function saveCounts(counts) {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(counts)); } catch (_) {}
  }

  function initWidget(root) {
    const machine = $('[data-mc-machine]', root);
    const totalEl = $('[data-mc-total]', root);
    const notesEl = $('[data-mc-notes]', root);
    const unitsEl = $('[data-mc-units]', root);
    const countBtn = $('[data-mc-count]', root);
    const resetBtn = $('[data-mc-reset]', root);
    const saveBtn = $('[data-mc-save-cash]', root);
    const saveStatus = $('[data-mc-save-status]', root);
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const saved = loadCounts();
    let lastTotal = 0;

    function currentCounts() {
      const map = {};
      DENOMS.forEach(d => {
        const input = $(`[data-mc-input="${d}"]`, root);
        const val = Math.max(0, Math.min(100000, Math.trunc(Number(input?.value) || 0)));
        if (input && String(val) !== input.value && input.value !== '') input.value = String(val);
        map[d] = val;
      });
      return map;
    }

    function updateUI(animate = false) {
      const counts = currentCounts();
      let grand = 0;
      let totalNotes = 0;
      let maxCount = 1;
      DENOMS.forEach(d => {
        if (counts[d] > maxCount) maxCount = counts[d];
      });
      DENOMS.forEach(d => {
        const subtotal = d * counts[d];
        grand += subtotal;
        totalNotes += counts[d];
        const subEl = $(`[data-mc-sub="${d}"]`, root);
        if (subEl) subEl.textContent = `${counts[d]} × ₹${d} = ${fmtINR(subtotal)}`;
        const stack = $(`[data-mc-stack="${d}"]`, root);
        if (stack) {
          const height = counts[d] <= 0 ? 6 : Math.min(76, Math.max(12, Math.round((counts[d] / Math.max(10, maxCount)) * 74)));
          stack.style.height = `${height}px`;
        }
      });
      if (notesEl) notesEl.textContent = `${totalNotes.toLocaleString('en-IN')} ${totalNotes === 1 ? 'note' : 'notes'}`;
      if (unitsEl) unitsEl.textContent = grand >= 100000 ? `(${fmtUnits(grand)})` : '';
      saveCounts(counts);

      if (animate && !reducedMotion && totalEl && grand !== lastTotal) {
        machine?.classList.remove('is-counting');
        void machine?.offsetWidth;
        machine?.classList.add('is-counting');
        const start = lastTotal;
        const t0 = performance.now();
        const duration = 520;
        const step = now => {
          const p = Math.min(1, (now - t0) / duration);
          const eased = 1 - Math.pow(1 - p, 3);
          const val = Math.round(start + (grand - start) * eased);
          totalEl.textContent = fmtINR(val);
          if (p < 1) requestAnimationFrame(step);
          else totalEl.textContent = fmtINR(grand);
        };
        requestAnimationFrame(step);
      } else if (totalEl) {
        totalEl.textContent = fmtINR(grand);
      }
      lastTotal = grand;
      return grand;
    }

    // Restore saved note counts without forcing non-zero defaults
    DENOMS.forEach(d => {
      const input = $(`[data-mc-input="${d}"]`, root);
      if (input && saved[d] !== undefined && Number(saved[d]) > 0) {
        input.value = String(Math.trunc(Number(saved[d])));
      }
      input?.addEventListener('input', () => updateUI(false));
    });

    $$('[data-mc-bump]', root).forEach(btn => {
      btn.addEventListener('click', () => {
        const d = btn.dataset.mcDenom;
        const delta = Number(btn.dataset.mcBump) || 1;
        const input = $(`[data-mc-input="${d}"]`, root);
        if (!input) return;
        input.value = String(Math.max(0, Math.trunc(Number(input.value) || 0) + delta));
        updateUI(true);
      });
    });

    countBtn?.addEventListener('click', () => {
      machine?.classList.remove('is-counting');
      void machine?.offsetWidth;
      machine?.classList.add('is-counting');
      const prev = lastTotal;
      lastTotal = 0;
      updateUI(true);
      if (prev === lastTotal) {
        window.setTimeout(() => machine?.classList.remove('is-counting'), 850);
      }
    });

    resetBtn?.addEventListener('click', () => {
      DENOMS.forEach(d => {
        const input = $(`[data-mc-input="${d}"]`, root);
        if (input) input.value = '0';
      });
      if (saveStatus) saveStatus.textContent = '';
      updateUI(false);
    });

    saveBtn?.addEventListener('click', async () => {
      const total = updateUI(false);
      const url = saveBtn.dataset.mcSaveCash;
      const csrf = saveBtn.dataset.csrf;
      if (!url) return;
      saveBtn.disabled = true;
      if (saveStatus) saveStatus.textContent = 'Saving…';
      try {
        const fd = new FormData();
        fd.append('csrf_token', csrf || '');
        fd.append('cash_balance', total.toFixed(2));
        fd.append('business_name', saveBtn.dataset.businessName || '');
        const res = await fetch(url, {
          method: 'POST', body: fd,
          headers: { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' },
          credentials: 'same-origin',
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.ok) {
          if (saveStatus) saveStatus.textContent = `Saved ${fmtINR(total)} as Cash in hand`;
          const liveCash = document.querySelector('[data-cash-balance-display]');
          if (liveCash) liveCash.textContent = window.BizNovaCurrency ? window.BizNovaCurrency.formatMoneyPaise(total * 100, 'INR') : fmtINR(total);
        } else {
          if (saveStatus) saveStatus.textContent = data.message || 'Could not save cash balance.';
        }
      } catch (_) {
        if (saveStatus) saveStatus.textContent = 'Network error. Please retry.';
      } finally {
        saveBtn.disabled = false;
      }
    });

    updateUI(false);
  }

  function init() {
    $$('[data-money-counter]').forEach(initWidget);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
