/* BizNova zero-cost browser voice engine (strict-CSP compliant).
 *
 * Recurring software/API cost: ₹0.
 * - Text-to-speech uses the browser/device SpeechSynthesis API only. Voices are
 *   detected dynamically and never assumed (a Hindi or Marathi male voice may
 *   not exist). No voice is claimed to sound like a specific person.
 * - Speech-to-text uses the browser SpeechRecognition API when supported. Text
 *   input always works as the fallback. Note: some browsers implement speech
 *   recognition with their own online service and may require network access;
 *   that is controlled by the browser, not billed by BizNova.
 * - Optional offline server TTS (Piper) is handled by the backend, never here.
 *
 * Exposes window.BizNovaVoice with provider classes and helper functions so the
 * floating assistant and the voice-settings page share one implementation.
 */
(function () {
  'use strict';

  var LANG_META = {
    'auto': {
      label: 'Auto detect',
      speechLang: 'en-IN',
      sttLang: '',
      sample: 'Namaste! I am BizNova assistant. Bataiye, aaj aapki kaise madad karun?'
    },
    'en-IN': {
      label: 'English (India)',
      speechLang: 'en-IN',
      sttLang: 'en-IN',
      sample: 'Namaste! I am BizNova assistant. How can I help your business today?'
    },
    'hi-IN': {
      label: 'हिन्दी (Hindi)',
      speechLang: 'hi-IN',
      sttLang: 'hi-IN',
      sample: 'नमस्ते! मैं बिज़नोवा असिस्टेंट हूँ। आज आपकी दुकान के लिए कैसे मदद करूँ?'
    },
    'mr-IN': {
      label: 'मराठी (Marathi)',
      speechLang: 'mr-IN',
      sttLang: 'mr-IN',
      sample: 'नमस्कार! मी बिझनोव्हा असिस्टंट आहे. आज तुमच्या दुकानासाठी मी कशी मदत करू?'
    },
    'hi-Latn': {
      label: 'Hinglish',
      speechLang: 'en-IN',
      sttLang: 'en-IN',
      sample: 'Namaste! Main BizNova assistant hoon. Aaj aapke business ke liye kaise madad karun?'
    }
  };

  /* Candidate language prefixes, most preferred first. */
  var VOICE_LANG_CANDIDATES = {
    'en-IN': ['en-IN', 'en-GB', 'en-US', 'en-AU', 'en'],
    'hi-IN': ['hi-IN', 'hi'],
    'mr-IN': ['mr-IN', 'mr', 'hi-IN', 'hi'],
    'hi-Latn': ['en-IN', 'en-GB', 'en-US', 'en', 'hi-IN', 'hi']
  };

  function clamp(value, low, high, fallback) {
    var n = Number(value);
    if (!isFinite(n)) n = fallback;
    if (n < low) n = low;
    if (n > high) n = high;
    return n;
  }

  function normalizeLangTag(raw) {
    var tag = String(raw || '').trim().replace(/_/g, '-');
    if (!tag) return '';
    var low = tag.toLowerCase();
    if (low === 'hi' || low.indexOf('hi-in') === 0) return 'hi-IN';
    if (low === 'mr' || low.indexOf('mr-in') === 0) return 'mr-IN';
    if (low === 'hi-latn') return 'hi-Latn';
    if (low === 'en' || low.indexOf('en-in') === 0) return 'en-IN';
    return tag;
  }

  function baseLang(raw) {
    var tag = normalizeLangTag(raw).toLowerCase();
    if (tag.indexOf('-') === -1) return tag;
    return tag.split('-')[0];
  }

  function metaFor(code) {
    var normalized = normalizeLangTag(code);
    if (LANG_META[code]) return LANG_META[code];
    if (LANG_META[normalized]) return LANG_META[normalized];
    if (normalized && normalized.indexOf('hi-') === 0) return LANG_META['hi-IN'];
    if (normalized && normalized.indexOf('mr-') === 0) return LANG_META['mr-IN'];
    return LANG_META['en-IN'];
  }

  function normalizeVoices(list) {
    var out = [];
    var seen = {};
    var raw = list || [];
    for (var i = 0; i < raw.length; i += 1) {
      var v = raw[i];
      if (!v) continue;
      var uri = String(v.voiceURI || v.name || ('voice-' + i));
      var key = uri + '|' + String(v.lang || '');
      if (seen[key]) continue;
      seen[key] = true;
      out.push({
        id: uri,
        name: String(v.name || uri),
        lang: String(v.lang || ''),
        voiceURI: uri,
        localService: !!v.localService,
        isDefault: !!v.default,
        raw: v
      });
    }
    out.sort(function (a, b) {
      var al = a.lang.toLowerCase();
      var bl = b.lang.toLowerCase();
      if (al !== bl) return al < bl ? -1 : 1;
      return a.name.toLowerCase() < b.name.toLowerCase() ? -1 : (a.name.toLowerCase() > b.name.toLowerCase() ? 1 : 0);
    });
    return out;
  }

  function findById(voices, voiceId) {
    var id = String(voiceId || '').trim();
    if (!id) return null;
    for (var i = 0; i < voices.length; i += 1) {
      var v = voices[i];
      if (v.id === id || v.voiceURI === id || v.name === id) return v;
    }
    var low = id.toLowerCase();
    for (var j = 0; j < voices.length; j += 1) {
      if (voices[j].name.toLowerCase() === low || voices[j].voiceURI.toLowerCase() === low) return voices[j];
    }
    return null;
  }

  function matchCandidate(voices, prefix) {
    var wanted = String(prefix || '').toLowerCase();
    var exact = [];
    var base = [];
    for (var i = 0; i < voices.length; i += 1) {
      var v = voices[i];
      var lang = String(v.lang || '').toLowerCase().replace(/_/g, '-');
      if (lang === wanted) exact.push(v);
      else if (lang.indexOf(wanted + '-') === 0) base.push(v);
    }
    var pool = exact.concat(base);
    if (!pool.length) return null;
    /* Prefer on-device voices (may work offline), then the system default. */
    for (var a = 0; a < pool.length; a += 1) if (pool[a].localService) return pool[a];
    for (var b = 0; b < pool.length; b += 1) if (pool[b].isDefault) return pool[b];
    return pool[0];
  }

  /* Resolve which device voice to use for a language. Never assumes a gender. */
  function pickVoice(voices, opts) {
    var options = opts || {};
    var list = Array.isArray(voices) ? voices : [];
    var code = normalizeLangTag(options.language) || 'en-IN';
    var meta = metaFor(code);
    var requestedId = String(options.voiceId || '').trim();
    var requested = findById(list, requestedId);
    var missingNote = (requestedId && !requested)
      ? ('The previously selected voice is not available on this device. Using the best available voice instead.')
      : '';
    var candidates = VOICE_LANG_CANDIDATES[code] || VOICE_LANG_CANDIDATES['en-IN'];
    var preferredBase = baseLang(candidates[0]);
    if (requested) {
      var requestedBase = baseLang(requested.lang);
      var matches = requestedBase === preferredBase;
      return {
        voice: requested,
        exact: matches,
        fallback: !matches,
        note: matches ? '' : (
          'Selected voice "' + requested.name + '" (' + (requested.lang || 'unknown language') + ') does not match ' +
          meta.label + '. Pronunciation may be inaccurate; choose "Auto" or a matching device voice.'
        )
      };
    }
    if (!list.length) {
      return {
        voice: null,
        exact: false,
        fallback: true,
        note: 'No browser voices are available yet. The browser may still use a default system voice; ' +
          'install a ' + meta.label + ' voice in your device settings for better pronunciation.'
      };
    }
    for (var i = 0; i < candidates.length; i += 1) {
      var found = matchCandidate(list, candidates[i]);
      if (found) {
        var exact = baseLang(found.lang) === preferredBase;
        var note = '';
        if (!exact) {
          var spokenName = (candidates[i].indexOf('mr') === 0) ? 'Marathi (mr-IN)' : meta.label;
          if (candidates[i] === 'hi-IN' || candidates[i] === 'hi') {
            note = 'No ' + spokenName + ' voice is installed on this device. Using "' + found.name +
              '" (' + found.lang + ') as the closest available Devanagari voice. Marathi pronunciation may be imperfect. ' +
              'Install a Marathi voice in device settings or enable local Piper TTS in Voice Settings for better results.';
          } else {
            note = 'No ' + spokenName + ' voice is installed on this device. Using "' + found.name +
              '" (' + found.lang + ') as a fallback. Pronunciation may be imperfect.';
          }
        }
        if (missingNote) {
          note = missingNote + (note ? ' ' + note : '');
          return { voice: found, exact: false, fallback: true, note: note };
        }
        return { voice: found, exact: exact, fallback: !exact, note: note };
      }
    }
    return {
      voice: null,
      exact: false,
      fallback: true,
      note: missingNote + 'No voice matching ' + meta.label + ' was found. The browser will try its default system voice. ' +
        'Install a matching voice in device settings or enable local Piper TTS in Voice Settings.'
    };
  }

  function buildLabel(code) {
    var meta = metaFor(code);
    return meta.label;
  }

  /* ------------------------------------------------------------ browser TTS provider */

  function BrowserSpeechSynthesisProvider() {
    this.id = 'browser';
    this.label = 'Browser SpeechSynthesis (device voices)';
    this.zeroCost = true;
  }

  BrowserSpeechSynthesisProvider.prototype.synth = function () {
    try {
      if (typeof window.speechSynthesis !== 'undefined') return window.speechSynthesis;
    } catch (_) {}
    return null;
  };

  BrowserSpeechSynthesisProvider.prototype.utteranceCtor = function () {
    try {
      if (typeof window.SpeechSynthesisUtterance === 'function') return window.SpeechSynthesisUtterance;
    } catch (_) {}
    return null;
  };

  BrowserSpeechSynthesisProvider.prototype.isSupported = function () {
    return !!(this.synth() && this.utteranceCtor());
  };

  BrowserSpeechSynthesisProvider.prototype.getVoices = function () {
    var s = this.synth();
    if (!s) return [];
    try {
      return normalizeVoices(s.getVoices());
    } catch (_) {
      return [];
    }
  };

  /* Subscribe to async voice loading. Returns an unsubscribe function. */
  BrowserSpeechSynthesisProvider.prototype.onVoicesChanged = function (cb) {
    var s = this.synth();
    if (!s || typeof cb !== 'function') return function () {};
    var handler = function () { cb(); };
    var timers = [];
    try {
      if (typeof s.addEventListener === 'function') s.addEventListener('voiceschanged', handler);
      else s.onvoiceschanged = handler;
    } catch (_) {}
    /* Chromium populates voices asynchronously and sometimes omits the event. */
    var tries = 0;
    var tick = function () {
      tries += 1;
      if (this.getVoices().length > 0 || tries > 10) return;
      cb();
      timers.push(window.setTimeout(tick.bind(this), 250));
    }.bind(this);
    cb();
    timers.push(window.setTimeout(tick, 250));
    return function () {
      try {
        if (typeof s.removeEventListener === 'function') s.removeEventListener('voiceschanged', handler);
        else if (s.onvoiceschanged === handler) s.onvoiceschanged = null;
      } catch (_) {}
      timers.forEach(function (t) { window.clearTimeout(t); });
    };
  };

  BrowserSpeechSynthesisProvider.prototype.languageSupport = function (language) {
    var voices = this.getVoices();
    var code = normalizeLangTag(language) || 'en-IN';
    var preferred = baseLang((VOICE_LANG_CANDIDATES[code] || VOICE_LANG_CANDIDATES['en-IN'])[0]);
    var matching = voices.filter(function (v) { return baseLang(v.lang) === preferred; });
    return {
      language: code,
      supported: matching.length > 0,
      count: matching.length,
      voices: matching,
      note: matching.length ? '' : 'No installed device voice found for ' + metaFor(code).label + '.'
    };
  };

  BrowserSpeechSynthesisProvider.prototype.status = function () {
    var supported = this.isSupported();
    var voices = this.getVoices();
    var langs = {};
    voices.forEach(function (v) { var b = baseLang(v.lang); if (b) langs[b] = (langs[b] || 0) + 1; });
    return {
      id: this.id,
      supported: supported,
      voiceCount: voices.length,
      languages: Object.keys(langs).sort(),
      localVoiceCount: voices.filter(function (v) { return v.localService; }).length,
      note: supported
        ? 'Browser speech synthesis is available. Voice choice, pronunciation and quality depend on voices installed on this device.'
        : 'This browser does not support speech synthesis (speechSynthesis). Text answers remain available.'
    };
  };

  BrowserSpeechSynthesisProvider.prototype.stop = function () {
    var s = this.synth();
    if (!s) return;
    try { s.cancel(); } catch (_) {}
  };

  /* Speak text through the browser. Returns a resolution object describing the voice used. */
  BrowserSpeechSynthesisProvider.prototype.speak = function (opts) {
    var o = opts || {};
    var s = this.synth();
    var Ctor = this.utteranceCtor();
    var text = String(o.text || '').replace(/\s+/g, ' ').trim();
    if (!s || !Ctor) return { ok: false, code: 'tts_unsupported', message: 'Speech synthesis is not supported in this browser. Text answers still work.' };
    if (!text) return { ok: false, code: 'empty_text', message: 'Nothing to speak.' };
    var code = normalizeLangTag(o.language) || 'en-IN';
    if (code === 'auto') code = 'en-IN';
    var meta = metaFor(code);
    var resolved = pickVoice(this.getVoices(), { language: code, voiceId: o.voiceId || '' });
    var utt = new Ctor(text.slice(0, 1400));
    if (resolved.voice && resolved.voice.raw) {
      try { utt.voice = resolved.voice.raw; } catch (_) {}
    }
    utt.lang = resolved.voice && resolved.voice.lang ? resolved.voice.lang : meta.speechLang;
    utt.rate = clamp(o.speed, 0.75, 1.5, 1.0);
    utt.pitch = clamp(o.pitch, 0.5, 1.5, 1.0);
    utt.volume = 1;
    if (typeof o.onStart === 'function') utt.onstart = function () { o.onStart(); };
    if (typeof o.onEnd === 'function') utt.onend = function () { o.onEnd(); };
    if (typeof o.onError === 'function') {
      utt.onerror = function (ev) {
        var err = ev && ev.error ? String(ev.error) : 'tts_error';
        o.onError(err);
      };
    }
    try {
      s.cancel();
      s.speak(utt);
    } catch (_) {
      return { ok: false, code: 'tts_failed', message: 'The browser could not start speech synthesis. Tap "Speak" to try again or continue with text.' };
    }
    return {
      ok: true,
      provider: 'browser',
      voice: resolved.voice,
      fallback: resolved.fallback,
      note: resolved.note,
      language: code,
      utterance: utt
    };
  };

  /* ------------------------------------------------------------ browser STT provider */

  function BrowserSpeechRecognitionProvider() {
    this.id = 'browser';
    this.label = 'Browser SpeechRecognition (Web Speech API)';
    this.zeroCost = true;
    this._recognition = null;
  }

  BrowserSpeechRecognitionProvider.prototype.ctor = function () {
    try {
      return window.SpeechRecognition || window.webkitSpeechRecognition || null;
    } catch (_) {
      return null;
    }
  };

  BrowserSpeechRecognitionProvider.prototype.isSupported = function () {
    return !!this.ctor();
  };

  BrowserSpeechRecognitionProvider.prototype.status = function () {
    var supported = this.isSupported();
    return {
      id: this.id,
      supported: supported,
      note: supported
        ? 'Microphone input uses your browser\'s speech recognition. Some browsers process speech with their own online service; BizNova does not bill you for it and text input always works.'
        : 'Voice input is not supported in this browser. Type your question instead.'
    };
  };

  BrowserSpeechRecognitionProvider.prototype.recognitionLang = function (language) {
    var code = normalizeLangTag(language) || 'auto';
    if (code === 'auto') {
      var nav = '';
      try { nav = normalizeLangTag(navigator.language || ''); } catch (_) {}
      if (nav === 'hi-IN' || nav === 'mr-IN' || nav === 'en-IN') return nav;
      return 'en-IN';
    }
    return metaFor(code).sttLang || 'en-IN';
  };

  BrowserSpeechRecognitionProvider.prototype.start = function (opts) {
    var o = opts || {};
    var Ctor = this.ctor();
    if (!Ctor) {
      if (typeof o.onError === 'function') o.onError('unsupported', 'Voice input is not supported in this browser. Type your question instead.');
      return null;
    }
    this.stop();
    var rec = new Ctor();
    this._recognition = rec;
    rec.lang = this.recognitionLang(o.language);
    rec.continuous = false;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    var finalText = '';
    var finished = false;
    rec.onstart = function () { if (typeof o.onStart === 'function') o.onStart(); };
    rec.onresult = function (event) {
      var interim = '';
      try {
        for (var i = event.resultIndex || 0; i < event.results.length; i += 1) {
          var res = event.results[i];
          var txt = res && res[0] ? String(res[0].transcript || '') : '';
          if (res && res.isFinal) finalText += txt;
          else interim += txt;
        }
      } catch (_) {}
      var combined = (finalText + ' ' + interim).replace(/\s+/g, ' ').trim();
      if (combined && typeof o.onInterim === 'function') o.onInterim(combined);
      if (finalText && typeof o.onResult === 'function') {
        var text = finalText.replace(/\s+/g, ' ').trim();
        finalText = '';
        if (text) o.onResult(text);
      }
    };
    rec.onerror = function (event) {
      var code = event && event.error ? String(event.error) : 'unknown';
      var message;
      if (code === 'not-allowed' || code === 'service-not-allowed') {
        message = 'Microphone permission is blocked. Allow microphone access in your browser site settings, or type your question instead.';
      } else if (code === 'audio-capture') {
        message = 'No microphone was found. Connect a microphone or type your question instead.';
      } else if (code === 'no-speech') {
        message = 'Did not catch any speech. Tap the mic and try again, or type your question.';
      } else if (code === 'network') {
        message = 'Speech recognition is unavailable offline or the browser service could not be reached. Type your question instead.';
      } else if (code === 'aborted') {
        message = 'Voice input stopped.';
      } else {
        message = 'Voice input stopped (' + code + '). Type your question instead.';
      }
      if (typeof o.onError === 'function') o.onError(code, message);
    };
    rec.onend = function () {
      finished = true;
      if (this._recognition === rec) this._recognition = null;
      if (typeof o.onEnd === 'function') o.onEnd(finished ? finalText.replace(/\s+/g, ' ').trim() : '');
    }.bind(this);
    try {
      rec.start();
    } catch (_) {
      if (this._recognition === rec) this._recognition = null;
      if (typeof o.onError === 'function') o.onError('start_failed', 'Voice input could not start. Type your question instead.');
      return null;
    }
    return rec;
  };

  BrowserSpeechRecognitionProvider.prototype.stop = function () {
    var rec = this._recognition;
    this._recognition = null;
    if (!rec) return;
    try { rec.stop(); } catch (_) {}
  };

  BrowserSpeechRecognitionProvider.prototype.abort = function () {
    var rec = this._recognition;
    this._recognition = null;
    if (!rec) return;
    try { rec.abort(); } catch (_) {}
  };

  /* ------------------------------------------------------------ permissions helper */

  function queryMicrophonePermission() {
    return new Promise(function (resolve) {
      try {
        if (!navigator.permissions || typeof navigator.permissions.query !== 'function') {
          resolve('unsupported');
          return;
        }
        navigator.permissions.query({ name: 'microphone' }).then(function (result) {
          resolve(result && result.state ? result.state : 'unknown');
        }).catch(function () { resolve('unsupported'); });
      } catch (_) {
        resolve('unsupported');
      }
    });
  }

  window.BizNovaVoice = {
    LANG_META: LANG_META,
    normalizeLangTag: normalizeLangTag,
    baseLang: baseLang,
    metaFor: metaFor,
    normalizeVoices: normalizeVoices,
    pickVoice: pickVoice,
    labelFor: buildLabel,
    clamp: clamp,
    queryMicrophonePermission: queryMicrophonePermission,
    BrowserSpeechSynthesisProvider: BrowserSpeechSynthesisProvider,
    BrowserSpeechRecognitionProvider: BrowserSpeechRecognitionProvider
  };
})();
