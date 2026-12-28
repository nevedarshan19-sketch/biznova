/* Progressive-enhancement uploader for Shop Onboarding & Shop Studio.
 * Drag-and-drop, live preview, focal crop/zoom, XHR upload progress, replace & remove.
 * Standard HTML forms remain functional when JS is unavailable.
 */
(() => {
  'use strict';

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];
  const MAX_BYTES = 7 * 1024 * 1024;
  const ALLOWED_EXT = /\.(jpe?g|png|webp)$/i;

  function setupWizard() {
    const wizard = $('[data-onboarding-wizard]');
    if (!wizard) return;
    const steps = $$('[data-wizard-step]', wizard);
    const panels = $$('[data-wizard-panel]', wizard);
    let current = 0;

    function show(index) {
      current = Math.max(0, Math.min(panels.length - 1, index));
      steps.forEach((btn, i) => {
        btn.classList.toggle('is-active', i === current);
        if (i === current) btn.setAttribute('aria-current', 'step');
        else btn.removeAttribute('aria-current');
      });
      panels.forEach((panel, i) => {
        panel.hidden = i !== current;
      });
    }

    steps.forEach((btn, idx) => btn.addEventListener('click', () => show(idx)));
    $$('[data-wizard-next]', wizard).forEach(btn => btn.addEventListener('click', () => show(current + 1)));
    $$('[data-wizard-prev]', wizard).forEach(btn => btn.addEventListener('click', () => show(current - 1)));
    show(0);
  }

  function applyPreviewCrop(img, x, y, zoom) {
    if (!img) return;
    img.style.objectPosition = `${x}% ${y}%`;
    img.style.transform = `scale(${Math.max(1, Math.min(2, Number(zoom || 100) / 100))})`;
  }

  function setupDropCard(card) {
    const form = $('form', card);
    if (!form) return;
    const input = $('input[type="file"]', form);
    const preview = $('[data-drop-preview]', card);
    const status = $('[data-drop-status]', card);
    const progressWrap = $('[data-drop-progress]', card);
    const progressBar = progressWrap ? $('span', progressWrap) : null;
    const cropX = $('[name="crop_x"]', form);
    const cropY = $('[name="crop_y"]', form);
    const zoom = $('[name="zoom_pct"]', form);
    const submitBtn = $('button[type="submit"]', form);
    const kind = form.dataset.kind || '';

    function setStatus(message, isError = false, isOk = false) {
      if (!status) return;
      status.textContent = message;
      status.classList.toggle('is-error', isError);
      status.classList.toggle('is-ok', isOk);
    }

    function showLocalPreview(file) {
      if (!file || !preview) return;
      if (!ALLOWED_EXT.test(file.name)) {
        setStatus('Upload a .jpg, .png or .webp image.', true);
        return;
      }
      if (file.size > MAX_BYTES) {
        setStatus('Image must be 7 MB or smaller.', true);
        return;
      }
      const reader = new FileReader();
      reader.onload = e => {
        let img = $('img', preview);
        if (!img) {
          preview.textContent = '';
          img = document.createElement('img');
          img.alt = 'Live upload preview';
          preview.appendChild(img);
        }
        img.src = e.target.result;
        img.onload = () => {
          if (kind === 'panorama' && (img.naturalWidth < 1000 || img.naturalWidth / Math.max(1, img.naturalHeight) < 1.8)) {
            setStatus(
              `Detected ${img.naturalWidth}×${img.naturalHeight}. Genuine 360° panoramas need width ≥ 1000px and ratio ≥ 1.8:1 (2:1 ideal). Upload ordinary photos under Interior or Display.`,
              true
            );
          } else {
            applyPreviewCrop(img, cropX?.value || 50, cropY?.value || 50, zoom?.value || 100);
            setStatus(`Ready to upload (${Math.round(file.size / 1024)} KB · ${img.naturalWidth}×${img.naturalHeight})`, false, false);
          }
        };
      };
      reader.readAsDataURL(file);
    }

    [cropX, cropY, zoom].forEach(ctrl => {
      ctrl?.addEventListener('input', () => {
        applyPreviewCrop($('img', preview), cropX?.value || 50, cropY?.value || 50, zoom?.value || 100);
      });
    });

    input?.addEventListener('change', () => {
      if (input.files && input.files[0]) showLocalPreview(input.files[0]);
    });

    ['dragenter', 'dragover'].forEach(ev => {
      card.addEventListener(ev, event => {
        event.preventDefault();
        card.classList.add('is-dragover');
      });
    });
    ['dragleave', 'drop'].forEach(ev => {
      card.addEventListener(ev, event => {
        event.preventDefault();
        card.classList.remove('is-dragover');
      });
    });
    card.addEventListener('drop', event => {
      const files = event.dataTransfer?.files;
      if (!files || !files.length || !input) return;
      const dt = new DataTransfer();
      dt.items.add(files[0]);
      input.files = dt.files;
      showLocalPreview(files[0]);
    });

    form.addEventListener('submit', event => {
      if (!window.XMLHttpRequest || !input?.files?.length) return;
      event.preventDefault();
      const fd = new FormData(form);
      const xhr = new XMLHttpRequest();
      xhr.open('POST', form.action, true);
      xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
      xhr.setRequestHeader('Accept', 'application/json');
      if (progressWrap) progressWrap.hidden = false;
      if (progressBar) progressBar.style.width = '5%';
      if (submitBtn) submitBtn.disabled = true;
      setStatus('Uploading…');

      xhr.upload.onprogress = e => {
        if (e.lengthComputable && progressBar) {
          progressBar.style.width = `${Math.max(8, Math.round((e.loaded / e.total) * 100))}%`;
        }
      };
      xhr.onload = () => {
        if (submitBtn) submitBtn.disabled = false;
        let data = null;
        try { data = JSON.parse(xhr.responseText || '{}'); } catch (_) {}
        if (xhr.status >= 200 && xhr.status < 300 && data?.ok) {
          if (progressBar) progressBar.style.width = '100%';
          setStatus('Saved to your shop! Refreshing preview…', false, true);
          if (data.media?.urls?.medium && preview) {
            let img = $('img', preview);
            if (!img) {
              preview.textContent = '';
              img = document.createElement('img');
              img.alt = 'Uploaded shop image';
              preview.appendChild(img);
            }
            img.src = `${data.media.urls.medium}?v=${Date.now()}`;
            applyPreviewCrop(img, data.media.crop_x, data.media.crop_y, data.media.zoom_pct);
          }
          if (card.dataset.reloadOnUpload === 'true') {
            window.setTimeout(() => window.location.reload(), 450);
          }
        } else {
          if (progressBar) progressBar.style.width = '0%';
          setStatus(data?.message || 'Upload failed. Please try another image.', true);
        }
      };
      xhr.onerror = () => {
        if (submitBtn) submitBtn.disabled = false;
        setStatus('Network error during upload. Please retry.', true);
      };
      xhr.send(fd);
    });
  }

  function setupMediaEditors() {
    $$('[data-media-editor]').forEach(card => {
      const img = $('.studio-media-thumb img', card);
      const cropX = $('[name="crop_x"]', card);
      const cropY = $('[name="crop_y"]', card);
      const zoom = $('[name="zoom_pct"]', card);
      if (img) {
        applyPreviewCrop(img, cropX?.value || 50, cropY?.value || 50, zoom?.value || 100);
        [cropX, cropY, zoom].forEach(ctrl => {
          ctrl?.addEventListener('input', () => {
            applyPreviewCrop(img, cropX?.value || 50, cropY?.value || 50, zoom?.value || 100);
          });
        });
      }
    });
    $$('img[data-crop-x]').forEach(img => {
      applyPreviewCrop(img, img.dataset.cropX || 50, img.dataset.cropY || 50, img.dataset.zoomPct || 100);
    });
  }

  function setupProfileAjax() {
    $$('form[data-shop-profile-form]').forEach(form => {
      form.addEventListener('submit', async event => {
        if (!window.fetch || form.dataset.ajax !== 'true') return;
        event.preventDefault();
        const status = $('[data-profile-status]', form);
        const btn = $('button[type="submit"]', form);
        if (btn) btn.disabled = true;
        if (status) { status.textContent = 'Saving…'; status.className = 'drop-status'; }
        try {
          const res = await fetch(form.action, {
            method: 'POST',
            body: new FormData(form),
            headers: { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' },
            credentials: 'same-origin',
          });
          const data = await res.json().catch(() => ({}));
          if (res.ok && data.ok) {
            if (status) { status.textContent = 'Saved!'; status.className = 'drop-status is-ok'; }
            if (form.dataset.advanceOnSave === 'true') {
              const nextBtn = form.closest('[data-wizard-panel]')?.querySelector('[data-wizard-next]');
              if (nextBtn) window.setTimeout(() => nextBtn.click(), 300);
            }
          } else {
            if (status) { status.textContent = data.message || 'Could not save profile.'; status.className = 'drop-status is-error'; }
          }
        } catch (_) {
          if (status) { status.textContent = 'Network error. Please retry.'; status.className = 'drop-status is-error'; }
        } finally {
          if (btn) btn.disabled = false;
        }
      });
    });
  }

  function init() {
    setupWizard();
    $$('[data-drop-card]').forEach(setupDropCard);
    setupMediaEditors();
    setupProfileAjax();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
