/* Progressive catalogue enhancements: graceful image fallbacks and detail gallery.
   Uses external assets only so the strict Content-Security-Policy stays intact. */
(() => {
  'use strict';
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => [...scope.querySelectorAll(selector)];

  function markBroken(img) {
    if (!img || img.dataset.fallbackApplied === 'true') return;
    img.dataset.fallbackApplied = 'true';
    img.hidden = true;
    const frame = img.closest('[data-image-frame]');
    if (frame) frame.classList.add('is-image-broken');
  }

  function setupImageFallbacks() {
    $$('[data-catalog-image]').forEach(img => {
      img.addEventListener('error', () => markBroken(img));
      if (img.complete && img.naturalWidth === 0) markBroken(img);
    });
  }

  function setupGallery() {
    const gallery = $('[data-gallery]');
    if (!gallery) return;
    const main = $('[data-gallery-main]', gallery);
    const thumbs = $$('[data-gallery-thumb]', gallery);
    if (!main || !thumbs.length) return;
    const links = $$('[data-gallery-link]', gallery);
    const caption = $('[data-gallery-caption]', gallery);

    function select(thumb) {
      const thumbUrl = thumb.dataset.thumb;
      const fullUrl = thumb.dataset.full;
      if (!thumbUrl || !fullUrl) return;
      const frame = main.closest('[data-image-frame]');
      if (frame) frame.classList.remove('is-image-broken');
      delete main.dataset.fallbackApplied;
      main.hidden = false;
      main.src = thumbUrl;
      main.alt = thumb.dataset.alt || main.alt;
      links.forEach(link => { link.href = fullUrl; });
      thumbs.forEach(button => {
        const active = button === thumb;
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
      if (caption) {
        caption.textContent = `Viewing image ${thumbs.indexOf(thumb) + 1} of ${thumbs.length} · use the full-size link for the original upload`;
      }
    }

    thumbs.forEach((thumb, index) => {
      thumb.addEventListener('click', () => select(thumb));
      thumb.addEventListener('keydown', event => {
        if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
        event.preventDefault();
        const step = event.key === 'ArrowRight' ? 1 : -1;
        const next = thumbs[(index + step + thumbs.length) % thumbs.length];
        next.focus();
        select(next);
      });
    });
  }

  function init() {
    setupImageFallbacks();
    setupGallery();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
