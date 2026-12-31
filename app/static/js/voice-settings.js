/* BizNova AI & Voice Settings controller (strict-CSP compliant, ₹0 voice tools).
 *
 * Browser voices are detected dynamically and never assumed. The page shows
 * compatibility diagnostics, warns when a language voice is unavailable, and
 * previews speech through browser SpeechSynthesis first (optional local Piper
 * only when explicitly selected and installed on the server).
 * No HTML parsing APIs, inline handlers or inline styles are used anywhere.
 */
(() => {
  'use strict';

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const CSRF = csrfMeta ? csrfMeta.getAttribute('content') || '' : '';
  const root = document.querySelector('[data-voice-settings]');
  const statusEl = document.querySelector('[data-vs-status]');
  const saveBtn = document.querySelector('[data-vs-save]');
  const previewBtn = document.querySelector('[data-vs-test-voice]');
  const stopPreviewBtn = document.querySelector('[data-vs-stop-voice]');
  const previewWarningEl = document.querySelector('[data-vs-preview-warning]');
  const compatWarningEl = document.querySelector('[data-vs-compat-warning]');
  const errorEl = document.querySelector('[data-vs-error]');
  const providerSelect = document.querySelector('[data-vs-provider]');
  const deviceVoiceBlock = document.querySelector('[data-vs-device-voice-block]');
  const deviceVoiceSelect = document.querySelector('[data-vs-device-voice]');
  const piperBlock = document.querySelector('[data-vs-piper-block]');
  const piperVoiceSelect = document.querySelector('[data-vs-piper-voice]');
  const languageSelect = document.querySelector('#vs-language');
  const speedSelect = document.querySelector('#vs-speed');
  const pitchSelect = document.querySelector('#vs-pitch');
  const detectedSelect = document.querySelector('[data-vs-detected-voices]');
  const challengeBtn = document.querySelector('[data-vi-get-challenge]');
  const recordBtn = document.querySelector('[data-vi-record]');
  const deleteBtn = document.querySelector('[data-vi-delete]');
  const challengeEl = document.querySelector('[data-vi-challenge]');
  const stateEl = document.querySelector('[data-vi-state]');

  const Voice = window.BizNovaVoice || null;
  const speechProvider = Voice ? new Voice.BrowserSpeechSynthesisProvider() : null;
  const recognitionProvider = Voice ? new Voice.BrowserSpeechRecognitionProvider() : null;
  const piperAvailable = !!root && root.getAttribute('data-piper-available') === 'true';
  let savedVoiceId = root ? root.getAttribute('data-saved-voice-id') || '' : '';
  let preferredDeviceVoiceId = providerSelect && providerSelect.value === 'piper' ? '' : savedVoiceId;
  let currentChallenge = null;
  let currentAudio = null;
  let currentAudioUrl = null;
  let previewToken = 0;
  let voicesBound = false;

  function jsonHeaders() {
    const h = { Accept: 'application/json', 'Content-Type': 'application/json' };
    if (CSRF) h['X-CSRFToken'] = CSRF;
    return h;
  }

  function setStatus(msg) {
    if (statusEl) statusEl.textContent = msg;
  }

  function setText(selector, msg) {
    const el = document.querySelector(selector);
    if (el) el.textContent = msg;
  }

  function setError(msg) {
    if (!errorEl) return;
    if (!msg) {
      errorEl.hidden = true;
      errorEl.textContent = '';
      return;
    }
    errorEl.hidden = false;
    errorEl.textContent = 'Last error: ' + msg;
  }

  function setCompatWarning(msg) {
    if (!compatWarningEl) return;
    if (!msg) {
      compatWarningEl.hidden = true;
      compatWarningEl.textContent = '';
      return;
    }
    compatWarningEl.hidden = false;
    compatWarningEl.textContent = msg;
  }

  function setPreviewWarning(msg) {
    if (!previewWarningEl) return;
    if (!msg) {
      previewWarningEl.hidden = true;
      previewWarningEl.textContent = '';
      return;
    }
    previewWarningEl.hidden = false;
    previewWarningEl.textContent = msg;
  }

  function selectedLanguage() {
    return languageSelect ? languageSelect.value : 'auto';
  }

  /* Preview uses a representative language when the preference is Auto. */
  function previewLanguage() {
    const lang = selectedLanguage();
    return lang === 'auto' ? 'hi-Latn' : lang;
  }

  function browserProviderActive() {
    return !(providerSelect && providerSelect.value === 'piper' && piperAvailable);
  }

  function syncProviderVisibility() {
    if (!providerSelect) return;
    if (providerSelect.value === 'piper' && !piperAvailable) {
      /* Saved Piper preference but Piper is no longer installed: stay on browser fallback. */
      providerSelect.value = 'browser';
    }
    const piperSelected = providerSelect.value === 'piper' && piperAvailable;
    if (piperBlock) piperBlock.hidden = !piperSelected;
    if (deviceVoiceBlock) deviceVoiceBlock.hidden = piperSelected;
  }

  function matchVoices(list, language, voiceId) {
    if (!Voice) return [];
    return Voice.pickVoice(list, { language: language, voiceId: voiceId });
  }

  function populateDeviceVoices() {
    if (!deviceVoiceSelect) return;
    if (!Voice || !speechProvider) {
      deviceVoiceSelect.textContent = '';
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'Speech synthesis unavailable in this browser';
      deviceVoiceSelect.appendChild(opt);
      return;
    }
    const voices = speechProvider.getVoices();
    const target = previewLanguage();
    const targetBase = Voice.baseLang(Voice.metaFor(target).speechLang);
    const primary = voices.filter(v => Voice.baseLang(v.lang) === targetBase);
    const others = voices.filter(v => Voice.baseLang(v.lang) !== targetBase);
    deviceVoiceSelect.textContent = '';
    const auto = document.createElement('option');
    auto.value = '';
    auto.textContent = 'Auto (best available for the conversation language)';
    deviceVoiceSelect.appendChild(auto);
    let foundPreferred = false;
    const add = (v) => {
      const opt = document.createElement('option');
      opt.value = v.id;
      if (v.id === preferredDeviceVoiceId) foundPreferred = true;
      opt.textContent = v.name + ' — ' + (v.lang || 'unknown') + ' (' + (v.localService ? 'on-device' : 'browser service') + ')';
      deviceVoiceSelect.appendChild(opt);
    };
    primary.forEach(add);
    others.forEach(add);
    if (preferredDeviceVoiceId && !foundPreferred) {
      const missing = document.createElement('option');
      missing.value = preferredDeviceVoiceId;
      missing.textContent = 'Saved voice (not available on this device)';
      deviceVoiceSelect.appendChild(missing);
    }
    deviceVoiceSelect.value = preferredDeviceVoiceId || '';

    if (detectedSelect) {
      detectedSelect.textContent = '';
      const matching = voices.filter(v => Voice.baseLang(v.lang) === targetBase);
      if (!matching.length) {
        const none = document.createElement('option');
        none.value = '';
        none.textContent = 'No installed voice for ' + Voice.metaFor(target).label + ' — ' + (resolvedSummary() || 'fallback unavailable');
        detectedSelect.appendChild(none);
      } else {
        matching.forEach(v => {
          const opt = document.createElement('option');
          opt.value = v.id;
          opt.textContent = v.name + ' — ' + (v.lang || 'unknown') + ' (' + (v.localService ? 'on-device' : 'browser service') + ')';
          detectedSelect.appendChild(opt);
        });
      }
    }
  }

  function resolvedSummary() {
    if (!Voice || !speechProvider) return '';
    const voices = speechProvider.getVoices();
    const res = matchVoices(voices, previewLanguage(), deviceVoiceSelect ? deviceVoiceSelect.value : '');
    if (res.voice) return 'closest available: ' + res.voice.name + ' (' + res.voice.lang + ')';
    return '';
  }

  function renderCompat() {
    if (!Voice || !speechProvider) {
      setText('[data-vs-compat="tts"]', 'Unavailable');
      setText('[data-vs-compat="voices"]', '0 found');
      setText('[data-vs-compat="lang-voice"]', 'Unsupported browser');
      setText('[data-vs-compat="marathi"]', 'Unsupported browser');
      setText('[data-vs-compat="stt"]', 'Unsupported browser');
      setText('[data-vs-compat="mic"]', 'Not available');
      setCompatWarning('Browser speech APIs are unavailable in this browser. Text chat and text reports still work.');
      return;
    }
    const supported = speechProvider.isSupported();
    const voices = speechProvider.getVoices();
    const localCount = voices.filter(v => v.localService).length;
    const target = previewLanguage();
    const meta = Voice.metaFor(target);
    setText('[data-vs-compat="tts"]', supported ? 'Supported' : 'Not supported');
    setText('[data-vs-compat="voices"]', voices.length + ' found (' + localCount + ' on-device)');
    const sttSupported = !!(recognitionProvider && recognitionProvider.isSupported());
    setText('[data-vs-compat="stt"]', sttSupported ? 'Supported' : 'Not supported');
    const mr = speechProvider.languageSupport('mr-IN');
    setText('[data-vs-compat="marathi"]', mr.supported ? 'Available (' + mr.count + ')' : 'Not installed');

    if (!browserProviderActive()) {
      setText('[data-vs-compat="lang-voice"]', 'Local Piper selected');
      setCompatWarning('Local Piper runs offline on your server. Browser SpeechSynthesis remains the automatic fallback if Piper fails.');
      populateDeviceVoices();
      return;
    }
    const res = matchVoices(voices, target, deviceVoiceSelect ? deviceVoiceSelect.value : '');
    if (!supported) {
      setText('[data-vs-compat="lang-voice"]', 'Speech synthesis unsupported');
    } else if (res.voice) {
      setText('[data-vs-compat="lang-voice"]', (res.exact ? 'Auto/selected: ' : 'Fallback: ') + res.voice.name + ' (' + res.voice.lang + ')');
    } else {
      setText('[data-vs-compat="lang-voice"]', 'Browser default (unverified)');
    }
    const warnings = [];
    if (!supported) warnings.push('This browser does not support speech synthesis. Spoken replies are unavailable; text answers still work.');
    if (!selectedLanguage() || selectedLanguage() === 'auto') {
      warnings.push('Auto language: the browser voice is matched to each reply language after it is detected. The preview uses a Hinglish sample.');
    }
    if (res.note) warnings.push(res.note);
    setCompatWarning(warnings.join(' '));
    populateDeviceVoices();
  }

  function refreshMicPermission() {
    if (!Voice || typeof Voice.queryMicrophonePermission !== 'function') {
      setText('[data-vs-compat="mic"]', 'Not queryable');
      return;
    }
    Voice.queryMicrophonePermission().then(state => {
      const map = {
        granted: 'Allowed',
        denied: 'Blocked — allow in site settings or type instead',
        prompt: 'Will ask when you tap the mic',
        unsupported: 'Not queryable in this browser',
      };
      setText('[data-vs-compat="mic"]', map[state] || 'Unknown');
    });
  }

  function stopPreview(silent) {
    previewToken += 1;
    if (speechProvider) {
      try { speechProvider.stop(); } catch (_) {}
    }
    if (currentAudio) {
      try { currentAudio.pause(); } catch (_) {}
      currentAudio = null;
    }
    if (currentAudioUrl) {
      try { URL.revokeObjectURL(currentAudioUrl); } catch (_) {}
      currentAudioUrl = null;
    }
    if (stopPreviewBtn) stopPreviewBtn.hidden = true;
    if (!silent) setStatus('Preview stopped.');
  }

  function browserPreview(sample, lang, speed, pitch) {
    if (!speechProvider || !speechProvider.isSupported()) {
      setError('Browser speech synthesis is not supported here. Text answers still work.');
      setStatus('');
      return;
    }
    const res = speechProvider.speak({
      text: sample,
      language: lang,
      voiceId: deviceVoiceSelect ? deviceVoiceSelect.value : '',
      speed: speed,
      pitch: pitch,
      onStart: () => { if (stopPreviewBtn) stopPreviewBtn.hidden = false; },
      onEnd: () => { if (stopPreviewBtn) stopPreviewBtn.hidden = true; },
      onError: (code) => {
        if (stopPreviewBtn) stopPreviewBtn.hidden = true;
        setError('Browser speech playback failed (' + code + '). Tap Preview again or check that audio is allowed for this site.');
      },
    });
    if (!res || !res.ok) {
      setError((res && res.message) || 'Speech synthesis could not start.');
      setStatus('');
      return;
    }
    if (stopPreviewBtn) stopPreviewBtn.hidden = false;
    setStatus('Playing browser voice preview — voice quality depends on the device voice.');
    setPreviewWarning(res.note || '');
  }

  async function previewVoice() {
    setError('');
    setPreviewWarning('');
    stopPreview(true);
    const token = previewToken + 1;
    previewToken = token;
    const lang = previewLanguage();
    const meta = Voice ? Voice.metaFor(lang) : { sample: 'Namaste! Main BizNova assistant hoon.' };
    const sample = meta.sample;
    const speed = Voice ? Voice.clamp(Number(speedSelect ? speedSelect.value : 1), 0.75, 1.5, 1.0) : 1.0;
    const pitch = Voice ? Voice.clamp(Number(pitchSelect ? pitchSelect.value : 1), 0.5, 1.5, 1.0) : 1.0;
    const provider = providerSelect && providerSelect.value === 'piper' && piperAvailable ? 'piper' : 'browser';
    if (provider === 'piper') {
      setStatus('Playing local Piper preview…');
      try {
        const res = await fetch('/assistant/tts', {
          method: 'POST',
          credentials: 'same-origin',
          headers: jsonHeaders(),
          body: JSON.stringify({
            text: sample,
            language: lang,
            provider: 'piper',
            voice_provider: 'piper',
            voice_id: piperVoiceSelect ? piperVoiceSelect.value : '',
            speed: speed,
            pitch: pitch,
          }),
        });
        if (token !== previewToken) return;
        if (res.ok) {
          const blob = await res.blob();
          if (token !== previewToken) return;
          currentAudioUrl = URL.createObjectURL(blob);
          currentAudio = new Audio(currentAudioUrl);
          if (stopPreviewBtn) stopPreviewBtn.hidden = false;
          currentAudio.onended = () => {
            if (token !== previewToken) return;
            currentAudio = null;
            if (currentAudioUrl) { try { URL.revokeObjectURL(currentAudioUrl); } catch (_) {} currentAudioUrl = null; }
            if (stopPreviewBtn) stopPreviewBtn.hidden = true;
            setStatus('Finished local Piper preview.');
          };
          currentAudio.onerror = () => {
            if (token !== previewToken) return;
            setError('Local Piper audio could not play; falling back to the browser voice.');
            browserPreview(sample, lang, speed, pitch);
          };
          await currentAudio.play();
          return;
        }
        let msg = 'Local Piper is unavailable; falling back to the browser voice.';
        try {
          const data = await res.json();
          if (data && data.error) msg = data.error + ' Falling back to the browser voice.';
        } catch (_) {}
        if (token !== previewToken) return;
        setError(msg);
        setPreviewWarning(msg);
      } catch (_) {
        if (token !== previewToken) return;
        setError('Local Piper request failed; falling back to the browser voice.');
      }
    }
    if (token !== previewToken) return;
    browserPreview(sample, lang, speed, pitch);
  }

  saveBtn?.addEventListener('click', async () => {
    const body = {};
    document.querySelectorAll('[data-vs-field]').forEach(el => {
      const k = el.getAttribute('data-vs-field');
      body[k] = el.type === 'checkbox' ? el.checked : el.value;
    });
    const piperSelected = !!(providerSelect && providerSelect.value === 'piper' && piperAvailable);
    body.voice_provider = piperSelected ? 'piper' : 'browser';
    body.voice_id = piperSelected
      ? (piperVoiceSelect ? piperVoiceSelect.value || '' : '')
      : (deviceVoiceSelect ? deviceVoiceSelect.value || '' : '');
    setStatus('Saving…');
    try {
      const res = await fetch('/assistant/preferences', {
        method: 'POST', credentials: 'same-origin', headers: jsonHeaders(), body: JSON.stringify(body),
      });
      const data = await res.json();
      if (res.ok && data.ok) {
        savedVoiceId = body.voice_id;
        if (!piperSelected) preferredDeviceVoiceId = body.voice_id;
        setStatus('Preferences saved.');
        setError('');
        syncProviderVisibility();
        renderCompat();
      } else {
        setStatus(data.error || 'Could not save preferences.');
        setError(data.error || 'Could not save preferences.');
      }
    } catch (_) {
      setStatus('Network error while saving preferences.');
      setError('Network error while saving preferences.');
    }
  });

  previewBtn?.addEventListener('click', previewVoice);
  stopPreviewBtn?.addEventListener('click', () => stopPreview(false));

  providerSelect?.addEventListener('change', () => {
    syncProviderVisibility();
    setError('');
    setPreviewWarning('');
    renderCompat();
  });
  deviceVoiceSelect?.addEventListener('change', () => {
    preferredDeviceVoiceId = deviceVoiceSelect.value || '';
    renderCompat();
  });
  languageSelect?.addEventListener('change', () => {
    /* Selecting a different conversation language re-evaluates voice availability. */
    populateDeviceVoices();
    renderCompat();
  });
  piperVoiceSelect?.addEventListener('change', () => { setPreviewWarning(''); });

  if (speechProvider && !voicesBound) {
    voicesBound = true;
    speechProvider.onVoicesChanged(() => {
      populateDeviceVoices();
      renderCompat();
    });
  }

  if (statusEl) statusEl.textContent = '';

  /* ------------------------------------------------------------ owner voice identity (existing feature) */

  challengeBtn?.addEventListener('click', async () => {
    try {
      const res = await fetch('/assistant/voice/challenge', {
        method: 'POST', credentials: 'same-origin', headers: jsonHeaders(), body: JSON.stringify({ purpose: 'enroll' }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        if (challengeEl) challengeEl.textContent = data.error || 'Could not issue challenge.';
        return;
      }
      currentChallenge = data;
      if (challengeEl) challengeEl.textContent = 'Read aloud: "' + data.phrase + '" (valid for ' + data.expires_in_seconds + 's)';
    } catch (_) {
      if (challengeEl) challengeEl.textContent = 'Could not reach server.';
    }
  });

  recordBtn?.addEventListener('click', async () => {
    if (!currentChallenge) {
      if (challengeEl) challengeEl.textContent = 'Click "Get spoken challenge" first.';
      return;
    }
    const pw = document.querySelector('#vs-password')?.value || '';
    const mfa = document.querySelector('#vs-mfa')?.value || '';
    if (!pw && !mfa) {
      if (challengeEl) challengeEl.textContent = 'Enter your password or MFA code first.';
      return;
    }
    if (!navigator.mediaDevices || typeof MediaRecorder === 'undefined') {
      if (challengeEl) challengeEl.textContent = 'Audio recording is not supported in this browser.';
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const fd = new FormData();
      fd.append('challenge_token', currentChallenge.challenge_token);
      fd.append('password', pw);
      fd.append('mfa_code', mfa);
      for (let i = 1; i <= 3; i += 1) {
        if (challengeEl) challengeEl.textContent = 'Recording sample ' + i + '/3… speak: "' + currentChallenge.phrase + '"';
        const blob = await new Promise(resolve => {
          const rec = new MediaRecorder(stream);
          const chunks = [];
          rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
          rec.onstop = () => resolve(new Blob(chunks, { type: rec.mimeType || 'audio/webm' }));
          rec.start();
          window.setTimeout(() => rec.stop(), 3200);
        });
        fd.append('samples', blob, 'sample-' + i + '.webm');
      }
      stream.getTracks().forEach(t => t.stop());
      if (challengeEl) challengeEl.textContent = 'Encrypting and enrolling voice identity…';
      const h = {};
      if (CSRF) h['X-CSRFToken'] = CSRF;
      const res = await fetch('/assistant/voice/enroll', { method: 'POST', credentials: 'same-origin', headers: h, body: fd });
      const data = await res.json();
      if (res.ok && data.ok) {
        if (stateEl) stateEl.textContent = 'Enrolled (' + data.identity.sample_count + ' samples)';
        if (challengeEl) challengeEl.textContent = 'Owner voice identity enrolled and encrypted.';
      } else {
        if (challengeEl) challengeEl.textContent = data.error || 'Enrollment failed.';
      }
    } catch (_) {
      if (challengeEl) challengeEl.textContent = 'Microphone permission denied or recording failed. Allow microphone access and try again.';
    }
  });

  deleteBtn?.addEventListener('click', async () => {
    const pw = document.querySelector('#vs-password')?.value || '';
    const mfa = document.querySelector('#vs-mfa')?.value || '';
    if (!pw && !mfa) {
      if (challengeEl) challengeEl.textContent = 'Confirm your password or MFA code to delete your voice identity.';
      return;
    }
    try {
      const res = await fetch('/assistant/voice/identity', {
        method: 'DELETE', credentials: 'same-origin', headers: jsonHeaders(),
        body: JSON.stringify({ password: pw, mfa_code: mfa }),
      });
      const data = await res.json();
      if (res.ok && data.ok) {
        if (stateEl) stateEl.textContent = 'Not enrolled';
        if (challengeEl) challengeEl.textContent = 'Voice identity permanently deleted.';
      } else {
        if (challengeEl) challengeEl.textContent = data.error || 'Could not delete voice identity.';
      }
    } catch (_) {
      if (challengeEl) challengeEl.textContent = 'Could not reach server.';
    }
  });

  window.addEventListener('pagehide', () => stopPreview(true));

  syncProviderVisibility();
  populateDeviceVoices();
  renderCompat();
  refreshMicPermission();
})();
