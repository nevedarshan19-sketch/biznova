/* Commercial 1.0 progressive enhancement only; all billing decisions are server-side. */
(() => {
  'use strict';
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];
  const menus = $$('.notif-menu');
  menus.forEach(menu => {
    document.addEventListener('click', event => {
      if (!menu.open) return;
      if (!menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && menu.open) { menu.open = false; menu.querySelector('summary')?.focus(); }
    });
  });
  // Copy webhook URL button for the billing page (external JS, no inline handler).
  $$('[data-copy-target]').forEach(button => {
    button.addEventListener('click', async () => {
      const target = document.getElementById(button.dataset.copyTarget);
      if (!target) return;
      const text = target.textContent.trim();
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = 'Copied';
      } catch (_) {
        const range = document.createRange();
        range.selectNodeContents(target);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = 'Select and copy';
      }
    });
  });
  // Checkout form: reveal the verification fields only when the user is ready.
  const reveal = $('[data-reveal-verification]');
  if (reveal) {
    reveal.addEventListener('click', () => {
      const panel = $('[data-verification-panel]');
      if (!panel) return;
      panel.hidden = false;
      reveal.hidden = true;
      $('input', panel)?.focus();
    });
  }
})();
