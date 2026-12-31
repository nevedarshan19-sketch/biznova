/* BizNova Universal AI 3.0 — zero-cost multilingual voice assistant.
 *
 * - Deterministic local answers from the tenant-scoped backend engine.
 * - Speech recognition uses browser SpeechRecognition (text input is always a fallback).
 * - Speech synthesis uses browser speechSynthesis via voice-engine.js (voices are
 *   detected dynamically; optional offline local Piper is attempted only when the
 *   user selected it in Voice Settings and it is installed).
 * - No paid TTS/STT API is called. Every voice/answer is inserted with textContent.
 * Strict CSP safe: zero inline scripts, styles, handlers, or HTML parsing.
 */
(function () {
  'use strict';

  var root = document.querySelector("[data-assistant]");
  if (!root) return;

  var panel = root.querySelector("[data-assistant-panel]");
  var launcher = root.querySelector("[data-assistant-launcher]");
  var closeBtn = root.querySelector("[data-assistant-close]");
  var minimizeBtn = root.querySelector("[data-assistant-minimize]");
  var newChatBtn = root.querySelector("[data-assistant-new-chat]");
  var ttsBtn = root.querySelector("[data-assistant-tts]");
  var stopSpeechBtn = root.querySelector("[data-assistant-stop-speech]");
  var langSelect = root.querySelector("[data-assistant-lang]");
  var voiceSelect = root.querySelector("[data-assistant-voice]");
  var previewVoiceBtn = root.querySelector("[data-assistant-preview-voice]");
  var voiceWarning = root.querySelector("[data-assistant-voice-warning]");
  var verifyBadge = root.querySelector("[data-assistant-verify-badge]");
  var configBox = root.querySelector("[data-assistant-config]");
  var subtitle = root.querySelector("[data-assistant-subtitle]");
  var messages = root.querySelector("[data-assistant-messages]");
  var quickBox = root.querySelector("[data-assistant-quick]");
  var form = root.querySelector("[data-assistant-form]");
  var input = root.querySelector("[data-assistant-input]");
  var sendBtn = root.querySelector("[data-assistant-send]");
  var stopBtn = root.querySelector("[data-assistant-stop]");
  var micBtn = root.querySelector("[data-assistant-mic]");
  var voiceStatus = root.querySelector("[data-assistant-voice-status]");
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  if (!panel || !launcher || !form || !input || !messages) return;

  var STATUS_URL = root.getAttribute("data-status-url") || "/assistant/status";
  var CHAT_URL = root.getAttribute("data-chat-url") || "/assistant/chat";
  var STREAM_URL = root.getAttribute("data-stream-url") || "/assistant/chat/stream";
  var TTS_URL = root.getAttribute("data-tts-url") || "/assistant/tts";
  var PREFS_URL = root.getAttribute("data-prefs-url") || "/assistant/preferences";
  var CSRF_TOKEN = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";
  var DEFAULT_QUICK = [
    "Aaj meri kitni sale hui?",
    "Cash summary",
    "Low stock items",
    "Explain GST ITC",
    "Draft a customer payment reminder email",
  ];
  var DEFAULT_FOOTNOTE = "Voice uses your browser/device speech APIs at ₹0. Text chat always works; tap the mic and allow microphone access to speak.";
  var WELCOME_TEXT = "Namaste! I'm BizNova Universal AI. Ask me in English, हिन्दी, मराठी, or Hinglish — business figures from your shop, app guidance, or general questions. I only read your business data and never change records without confirmation.";

  var Voice = window.BizNovaVoice || null;
  var speechProvider = Voice ? new Voice.BrowserSpeechSynthesisProvider() : null;
  var recognitionProvider = Voice ? new Voice.BrowserSpeechRecognitionProvider() : null;
  var activeStream = null;
  var listening = false;
  var busy = false;
  var disabled = false;
  var statusLoaded = false;
  var statusPromise = null;
  var streamingEnabled = true;
  var piperAvailable = false;
  var currentAudio = null;
  var currentAudioUrl = null;
  var activeAbort = null;
  var conversationId = null;
  var lastUserPrompt = "";
  var speakToken = 0;
  var voicesBound = false;
  var prefs = {
    language: "auto",
    voice_gender: "browser",
    voice_id: "",
    voice_provider: "browser",
    personality: "friendly",
    speech_speed: 1.0,
    speech_pitch: 1.0,
    assistant_enabled: true,
    auto_speak: true,
    text_only: false,
  };
  var ttsEnabled = readTtsPreference();

  function readTtsPreference() {
    try {
      var s = window.localStorage.getItem("biznova.assistant.tts");
      if (s === "off") return false;
      if (s === "on") return true;
    } catch (_) {}
    return true;
  }
  function saveTtsPreference(v) {
    try { window.localStorage.setItem("biznova.assistant.tts", v ? "on" : "off"); } catch (_) {}
  }

  function jsonHeaders() {
    var h = { Accept: "application/json", "Content-Type": "application/json" };
    if (CSRF_TOKEN) h["X-CSRFToken"] = CSRF_TOKEN;
    return h;
  }

  function savePreferences(patch) {
    return window.fetch(PREFS_URL, {
      method: "POST", credentials: "same-origin", headers: jsonHeaders(), body: JSON.stringify(patch),
    }).then(function (r) { return r.json().catch(function () { return null; }); }).catch(function () { return null; });
  }

  function setVoiceStatus(text, tone) {
    if (!voiceStatus) return;
    voiceStatus.textContent = text || DEFAULT_FOOTNOTE;
    if (tone === "error") voiceStatus.setAttribute("data-tone", "error");
    else voiceStatus.removeAttribute("data-tone");
  }

  function setVoiceWarning(text) {
    if (!voiceWarning) return;
    if (!text) {
      voiceWarning.hidden = true;
      voiceWarning.textContent = "";
      return;
    }
    voiceWarning.hidden = false;
    voiceWarning.textContent = text;
  }

  function scrollToLatest() {
    messages.scrollTop = messages.scrollHeight;
  }

  function sourceLabel(source, lang) {
    var base = source === "ai" ? "Universal AI" : source === "guide" ? "BizNova guide" : source === "safety" ? "Read-only guard" : source === "unconfigured" ? "Setup needed" : "BizNova data";
    var l = lang === "hi-IN" ? " · हिन्दी" : lang === "mr-IN" ? " · मराठी" : lang === "hi-Latn" ? " · Hinglish" : "";
    return base + l;
  }

  function setVerifyBadge(statusObj) {
    if (!verifyBadge) return;
    if (!statusObj || !statusObj.enrolled) {
      verifyBadge.hidden = true;
      return;
    }
    verifyBadge.hidden = false;
    if (statusObj.verified) {
      verifyBadge.textContent = "OWNER VERIFIED";
      verifyBadge.className = "assistant-verify-badge is-verified";
    } else {
      verifyBadge.textContent = "VOICE NOT RECOGNIZED";
      verifyBadge.className = "assistant-verify-badge is-rejected";
    }
  }

  function appendMessage(role, text, meta, extraClass, promptForRegen) {
    var wrap = document.createElement("div");
    wrap.className = "assistant-message " + (role === "user" ? "assistant-message-user" : "assistant-message-bot") + (extraClass ? " " + extraClass : "");
    var p = document.createElement("p");
    p.textContent = text;
    wrap.appendChild(p);
    wrap._speechText = text;
    wrap._lang = "";

    if (role === "bot") {
      var footer = document.createElement("div");
      footer.className = "assistant-msg-footer";
      var tag = document.createElement("span");
      tag.className = "assistant-meta";
      tag.textContent = meta || "";
      footer.appendChild(tag);

      var actions = document.createElement("span");
      actions.className = "assistant-msg-actions";

      var copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "assistant-msg-btn";
      copyBtn.textContent = "Copy";
      copyBtn.addEventListener("click", function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(p.textContent || "").then(function () {
            copyBtn.textContent = "Copied";
            window.setTimeout(function () { copyBtn.textContent = "Copy"; }, 1400);
          }).catch(function () {});
        }
      });
      actions.appendChild(copyBtn);

      var replayBtn = document.createElement("button");
      replayBtn.type = "button";
      replayBtn.className = "assistant-msg-btn";
      replayBtn.textContent = "Speak";
      replayBtn.addEventListener("click", function () {
        /* A direct click is also a user gesture, which helps browsers with strict autoplay rules. */
        speak(wrap._speechText || p.textContent || "", true, wrap._lang || effectiveLanguage(), wrap._speechText || p.textContent || "");
      });
      actions.appendChild(replayBtn);

      if (promptForRegen) {
        var regenBtn = document.createElement("button");
        regenBtn.type = "button";
        regenBtn.className = "assistant-msg-btn";
        regenBtn.textContent = "Retry";
        regenBtn.addEventListener("click", function () {
          if (!busy) sendMessage(promptForRegen, "");
        });
        actions.appendChild(regenBtn);
      }

      footer.appendChild(actions);
      wrap.appendChild(footer);
      wrap._textEl = p;
      wrap._metaEl = tag;
    }
    messages.appendChild(wrap);
    scrollToLatest();
    return wrap;
  }

  function appendTyping() {
    var wrap = document.createElement("div");
    wrap.className = "assistant-message assistant-message-bot assistant-thinking";
    wrap.setAttribute("role", "status");
    var dots = document.createElement("span");
    dots.className = "assistant-typing";
    dots.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 3; i += 1) dots.appendChild(document.createElement("span"));
    wrap.appendChild(dots);
    messages.appendChild(wrap);
    scrollToLatest();
    return wrap;
  }

  function appendError(message, retryText) {
    var wrap = appendMessage("bot", message || "Something went wrong.", "Error", "assistant-message-error");
    if (retryText) {
      var retry = document.createElement("button");
      retry.type = "button";
      retry.className = "assistant-retry";
      retry.textContent = "Try again";
      retry.addEventListener("click", function () {
        if (busy) return;
        wrap.remove();
        sendMessage(retryText, "");
      });
      wrap.appendChild(retry);
    }
  }

  function renderChips(items) {
    if (!quickBox) return;
    quickBox.textContent = "";
    var list = Array.isArray(items) ? items.slice(0, 5) : DEFAULT_QUICK;
    list.forEach(function (text) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "assistant-chip";
      chip.textContent = text;
      chip.disabled = disabled || busy;
      chip.addEventListener("click", function () {
        if (!busy && !disabled) sendMessage(text, text);
      });
      quickBox.appendChild(chip);
    });
  }

  function setConfigNotice(text, tone) {
    if (!configBox) return;
    if (!text) {
      configBox.hidden = true;
      configBox.textContent = "";
      return;
    }
    configBox.hidden = false;
    configBox.setAttribute("data-tone", tone || "info");
    configBox.textContent = text;
  }

  function applyOpenState() {
    var open = root.getAttribute("data-open") === "true";
    panel.hidden = !open;
    launcher.setAttribute("aria-expanded", open ? "true" : "false");
    if (!open) {
      stopListening(true);
      stopSpeaking();
    }
  }

  function setMinimized(m) {
    root.setAttribute("data-minimized", m ? "true" : "false");
    if (minimizeBtn) minimizeBtn.setAttribute("aria-expanded", m ? "false" : "true");
    if (!m) scrollToLatest();
  }

  function openPanel() {
    if (disabled) return;
    root.setAttribute("data-open", "true");
    setMinimized(false);
    applyOpenState();
    loadStatus();
    window.setTimeout(function () { try { input.focus(); } catch (_) {} }, 40);
  }

  function closePanel() {
    root.setAttribute("data-open", "false");
    applyOpenState();
    setMinimized(false);
    try { launcher.focus(); } catch (_) {}
  }

  /* ------------------------------------------------------------ language / voice selection */

  function effectiveLanguage() {
    if (langSelect && langSelect.value && langSelect.value !== "auto") return langSelect.value;
    if (prefs.language && prefs.language !== "auto") return prefs.language;
    return "en-IN";
  }

  function usingPiper() {
    return prefs.voice_provider === "piper" && piperAvailable;
  }

  function refreshVoiceOptions() {
    if (!voiceSelect || !Voice) return;
    var saved = String(prefs.voice_id || "");
    voiceSelect.textContent = "";
    if (usingPiper()) {
      var pOpt = document.createElement("option");
      pOpt.value = "__piper__";
      pOpt.textContent = "Local Piper voice (offline)";
      voiceSelect.appendChild(pOpt);
      voiceSelect.value = "__piper__";
      voiceSelect.disabled = true;
      return;
    }
    voiceSelect.disabled = false;
    var autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = "Auto voice (best available)";
    voiceSelect.appendChild(autoOpt);
    var voices = speechProvider ? speechProvider.getVoices() : [];
    var targetBase = Voice.baseLang(Voice.metaFor(effectiveLanguage()).speechLang);
    var primary = [];
    var others = [];
    voices.forEach(function (v) {
      if (Voice.baseLang(v.lang) === targetBase) primary.push(v);
      else others.push(v);
    });
    var savedPresent = false;
    function addVoice(v) {
      var opt = document.createElement("option");
      opt.value = v.id;
      if (v.id === saved) savedPresent = true;
      var tag = v.localService ? "on-device" : "browser service";
      opt.textContent = v.name + " — " + (v.lang || "unknown") + " (" + tag + ")";
      voiceSelect.appendChild(opt);
    }
    primary.forEach(addVoice);
    others.forEach(addVoice);
    if (saved && !savedPresent) {
      var missing = document.createElement("option");
      missing.value = saved;
      missing.textContent = "Saved voice (not available on this device)";
      voiceSelect.appendChild(missing);
    }
    if (saved) voiceSelect.value = saved;
    else voiceSelect.value = "";
  }

  function updateVoiceAvailability() {
    if (disabled || prefs.text_only || usingPiper() || !Voice || !speechProvider) {
      if (disabled || prefs.text_only) setVoiceWarning("");
      return;
    }
    if (!speechProvider.isSupported()) {
      setVoiceWarning("This browser does not support speech synthesis. Spoken replies are unavailable; text answers still work.");
      return;
    }
    var target = effectiveLanguage();
    var resolved = Voice.pickVoice(speechProvider.getVoices(), { language: target, voiceId: prefs.voice_id });
    setVoiceWarning(resolved.note || "");
  }

  function previewVoice() {
    if (disabled) return;
    if (prefs.text_only) {
      setVoiceStatus("Text-only mode is on. Turn it off in Voice Settings to play a voice preview.", "error");
      return;
    }
    var lang = effectiveLanguage();
    var meta = Voice ? Voice.metaFor(lang) : { sample: "Namaste! I am BizNova assistant." };
    setVoiceStatus("Playing voice preview…");
    speak(meta.sample, true, lang, meta.sample);
  }

  function loadStatus() {
    if (statusLoaded || statusPromise) return statusPromise;
    statusPromise = window.fetch(STATUS_URL, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.json().catch(function () { return null; }).then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        statusPromise = null;
        var data = res.data;
        if (!res.ok || !data || data.ok !== true) return;
        statusLoaded = true;
        streamingEnabled = data.streaming !== false;
        if (data.speech) {
          piperAvailable = !!(data.speech.piper && data.speech.piper.available);
        }
        if (data.preferences) {
          prefs = Object.assign(prefs, data.preferences);
          if (langSelect && prefs.language) langSelect.value = prefs.language;
          if (prefs.text_only) {
            if (micBtn) micBtn.hidden = true;
            if (ttsBtn) ttsBtn.disabled = true;
            if (previewVoiceBtn) previewVoiceBtn.disabled = true;
            if (voiceSelect) voiceSelect.disabled = true;
          } else if (micBtn) {
            micBtn.hidden = false;
          }
          if (typeof prefs.auto_speak === "boolean") ttsEnabled = prefs.auto_speak && !prefs.text_only;
          updateTtsButton();
        }
        refreshVoiceOptions();
        updateVoiceAvailability();
        if (data.voice_identity) {
          setVerifyBadge({ enrolled: data.voice_identity.enrolled, verified: !!data.voice_verified });
        }
        if (data.enabled === false) {
          disabled = true;
          input.disabled = true;
          sendBtn.disabled = true;
          if (micBtn) micBtn.disabled = true;
          if (ttsBtn) ttsBtn.disabled = true;
          if (voiceSelect) voiceSelect.disabled = true;
          if (previewVoiceBtn) previewVoiceBtn.disabled = true;
          setVoiceWarning("");
          stopSpeaking();
          setConfigNotice(data.message || "Assistant is disabled.", "warn");
          return;
        }
        if (data.configured) {
          setConfigNotice("", "info");
          if (subtitle) subtitle.textContent = "English · हिन्दी · मराठी · Hinglish · ₹0 voice";
        } else {
          setConfigNotice(data.message || "AI language provider is not configured on this server. Local business answers and app guidance still work.", "warn");
          if (subtitle) subtitle.textContent = "Local data & app answers · read-only";
        }
        renderChips(data.quick_questions || DEFAULT_QUICK);
        if (prefs.voice_provider === "piper" && !piperAvailable) {
          setVoiceStatus("Local Piper is selected but not installed on this server; using the browser voice instead.", "error");
        }
      }).catch(function () { statusPromise = null; });
    return statusPromise;
  }

  function setBusy(next) {
    busy = next;
    sendBtn.hidden = next;
    if (stopBtn) stopBtn.hidden = !next;
    sendBtn.disabled = next || disabled;
    Array.prototype.forEach.call(quickBox ? quickBox.querySelectorAll("button") : [], function (c) { c.disabled = next || disabled; });
    if (micBtn) micBtn.disabled = next || disabled || !!prefs.text_only;
  }

  function sendMessage(rawText, echoText) {
    var text = String(rawText || "").replace(/\s+/g, " ").trim().slice(0, 500);
    if (!text || busy || disabled) return;
    lastUserPrompt = text;
    if (echoText !== "") appendMessage("user", echoText || text, null);
    input.value = "";
    setBusy(true);
    if (listening) stopListening(true);
    stopSpeaking();
    var typing = appendTyping();
    var body = JSON.stringify({
      message: text,
      conversation_id: conversationId,
      language: langSelect ? langSelect.value : prefs.language || "auto",
      personality: prefs.personality || "friendly",
    });

    if (typeof AbortController !== "undefined") activeAbort = new AbortController();
    var signal = activeAbort ? activeAbort.signal : undefined;

    if (streamingEnabled && typeof ReadableStream !== "undefined") {
      window.fetch(STREAM_URL, { method: "POST", credentials: "same-origin", headers: jsonHeaders(), body: body, signal: signal })
        .then(function (resp) {
          if (!resp.ok || !resp.body) {
            return resp.json().catch(function () { return null; }).then(function (err) {
              if (typing.parentNode) typing.remove();
              appendError((err && err.error) || "The assistant couldn't answer right now.", text);
              setBusy(false);
            });
          }
          if (typing.parentNode) typing.remove();
          var bubble = appendMessage("bot", "", "Thinking…", "", text);
          var reader = resp.body.getReader();
          var decoder = new TextDecoder("utf-8");
          var buf = "";
          var full = "";
          var finalMeta = { source: "ai", language: "en-IN", speech_text: "" };
          function read() {
            return reader.read().then(function (chunk) {
              if (chunk.done) {
                bubble._metaEl.textContent = sourceLabel(finalMeta.source, finalMeta.language);
                bubble._lang = finalMeta.language || "";
                bubble._speechText = finalMeta.speech_text || full;
                setBusy(false);
                activeAbort = null;
                speak(full, false, finalMeta.language, finalMeta.speech_text || full);
                return;
              }
              buf += decoder.decode(chunk.value, { stream: true });
              var parts = buf.split("\n\n");
              buf = parts.pop() || "";
              parts.forEach(function (part) {
                if (part.indexOf("data: ") !== 0) return;
                try {
                  var evt = JSON.parse(part.slice(6));
                  if (evt.type === "meta") {
                    finalMeta = evt;
                    if (evt.conversation_id) conversationId = evt.conversation_id;
                    if (evt.speech_text) bubble._speechText = evt.speech_text;
                    bubble._lang = evt.language || "";
                    bubble._metaEl.textContent = sourceLabel(evt.source, evt.language);
                  } else if (evt.type === "delta" && evt.text) {
                    full += evt.text;
                    bubble._textEl.textContent = full;
                    scrollToLatest();
                  } else if (evt.type === "done" && Array.isArray(evt.suggestions)) {
                    renderChips(evt.suggestions);
                  }
                } catch (_) {}
              });
              return read();
            });
          }
          return read();
        })
        .catch(function (err) {
          if (typing.parentNode) typing.remove();
          activeAbort = null;
          setBusy(false);
          if (err && err.name === "AbortError") return;
          appendError("I couldn't reach the assistant. Check your connection and try again.", text);
        });
      return;
    }

    window.fetch(CHAT_URL, { method: "POST", credentials: "same-origin", headers: jsonHeaders(), body: body, signal: signal })
      .then(function (r) { return r.json().catch(function () { return null; }).then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        if (typing.parentNode) typing.remove();
        activeAbort = null;
        if (!res.ok || !res.data || res.data.ok !== true) {
          appendError((res.data && res.data.error) || "The assistant couldn't answer right now.", text);
          setBusy(false);
          return;
        }
        if (res.data.conversation_id) conversationId = res.data.conversation_id;
        var answer = String(res.data.answer || "").trim();
        var bubble = appendMessage("bot", answer, sourceLabel(res.data.source, res.data.language), "", text);
        bubble._lang = res.data.language || "";
        bubble._speechText = res.data.speech_text || answer;
        if (Array.isArray(res.data.suggestions)) renderChips(res.data.suggestions);
        setBusy(false);
        speak(answer, false, res.data.language, res.data.speech_text || answer);
      })
      .catch(function (err) {
        if (typing.parentNode) typing.remove();
        activeAbort = null;
        setBusy(false);
        if (err && err.name === "AbortError") return;
        appendError("Connection lost. Please try again.", text);
      });
  }

  /* ------------------------------------------------------------ speech input (browser only; text fallback) */

  function setListening(next) {
    listening = next;
    if (micBtn) {
      micBtn.setAttribute("aria-pressed", next ? "true" : "false");
      micBtn.classList.toggle("is-listening", next);
    }
    panel.setAttribute("data-listening", next ? "true" : "false");
  }

  function stopListening(silent) {
    if (recognitionProvider) {
      try { recognitionProvider.abort(); } catch (_) {}
    }
    setListening(false);
    if (!silent) setVoiceStatus("Stopped listening. Tap the mic to speak again.");
  }

  function startListening() {
    if (disabled || busy || prefs.text_only) return;
    stopSpeaking();
    if (!recognitionProvider || !recognitionProvider.isSupported()) {
      setVoiceStatus("Voice input isn't supported in this browser. Type your question instead.", "error");
      return;
    }
    var lang = langSelect ? langSelect.value : (prefs.language || "auto");
    if (recognitionProvider._recognition) {
      /* Tapping the mic again while listening stops it. */
      stopListening(false);
      return;
    }
    recognitionProvider.start({
      language: lang,
      onStart: function () {
        setListening(true);
        setVoiceStatus("Listening… speak naturally. Tap the mic again to stop.");
      },
      onInterim: function (text) {
        setVoiceStatus("Listening: “" + text + "”");
      },
      onResult: function (transcript) {
        setListening(false);
        if (!transcript) return;
        setVoiceStatus("Heard: “" + transcript + "”");
        sendMessage(transcript, transcript);
      },
      onError: function (code, message) {
        setListening(false);
        setVoiceStatus(message || "Voice input stopped. Type your question instead.", "error");
      },
      onEnd: function () {
        setListening(false);
      },
    });
  }

  /* ------------------------------------------------------------ TTS output (browser first; optional local Piper) */

  function ttsSupported() {
    return !!(speechProvider && speechProvider.isSupported()) || piperAvailable;
  }

  function updateTtsButton() {
    if (!ttsBtn) return;
    ttsBtn.setAttribute("aria-pressed", ttsEnabled ? "true" : "false");
    ttsBtn.setAttribute("title", ttsEnabled ? "Spoken answers on" : "Spoken answers off");
  }

  function setSpeaking(next) {
    panel.setAttribute("data-speaking", next ? "true" : "false");
    if (stopSpeechBtn) stopSpeechBtn.hidden = !next;
  }

  function stopSpeaking() {
    speakToken += 1;
    if (speechProvider) {
      try { speechProvider.stop(); } catch (_) {}
    }
    try { if (window.speechSynthesis) window.speechSynthesis.cancel(); } catch (_) {}
    if (currentAudio) {
      try { currentAudio.pause(); } catch (_) {}
      currentAudio = null;
    }
    if (currentAudioUrl) {
      try { URL.revokeObjectURL(currentAudioUrl); } catch (_) {}
      currentAudioUrl = null;
    }
    setSpeaking(false);
  }

  function browserSpeak(text, lang, token, onDone) {
    if (!speechProvider) {
      setSpeaking(false);
      setVoiceStatus("Speech synthesis is not supported in this browser. Text answers still work.", "error");
      return;
    }
    var res = speechProvider.speak({
      text: text,
      language: lang,
      voiceId: prefs.voice_id || "",
      speed: prefs.speech_speed || 1.0,
      pitch: prefs.speech_pitch || 1.0,
      onStart: function () {
        if (token === speakToken) setSpeaking(true);
      },
      onEnd: function () {
        if (token === speakToken) {
          setSpeaking(false);
          if (onDone) onDone();
        }
      },
      onError: function (code) {
        if (token !== speakToken) return;
        setSpeaking(false);
        if (code === "not-allowed" || code === "audio-busy") {
          setVoiceStatus("The browser blocked audio playback. Tap the Speak button on the message to play it.", "error");
        } else {
          setVoiceStatus("Speech playback stopped (" + code + "). Tap Speak to retry or continue reading.", "error");
        }
        if (onDone) onDone();
      },
    });
    if (!res || !res.ok) {
      setSpeaking(false);
      setVoiceStatus((res && res.message) || "Speech synthesis is unavailable. Text answers still work.", "error");
      return;
    }
    setSpeaking(true);
    if (res.note) setVoiceWarning(res.note);
  }

  function speak(text, force, lang, speechText) {
    if ((!ttsEnabled && !force) || prefs.text_only || !text || disabled) return;
    stopSpeaking();
    var token = speakToken;
    var targetLang = lang || effectiveLanguage();
    if (Voice) targetLang = Voice.normalizeLangTag(targetLang);
    if (!targetLang || targetLang === "auto") targetLang = effectiveLanguage();
    var spoken = String(speechText || text || "").replace(/\s+/g, " ").trim().slice(0, 1400);
    if (!spoken) return;

    if (usingPiper()) {
      setSpeaking(true);
      window.fetch(TTS_URL, {
        method: "POST",
        credentials: "same-origin",
        headers: jsonHeaders(),
        body: JSON.stringify({
          text: spoken.slice(0, 880),
          language: targetLang,
          provider: "piper",
          voice_provider: "piper",
          voice_id: prefs.voice_id || "",
          speed: prefs.speech_speed || 1.0,
          pitch: prefs.speech_pitch || 1.0,
        }),
      }).then(function (r) {
        if (!r.ok) throw new Error("piper_unavailable");
        return r.blob();
      }).then(function (blob) {
        if (token !== speakToken) return;
        currentAudioUrl = URL.createObjectURL(blob);
        currentAudio = new Audio(currentAudioUrl);
        currentAudio.onended = function () {
          if (token === speakToken) {
            currentAudio = null;
            if (currentAudioUrl) { try { URL.revokeObjectURL(currentAudioUrl); } catch (_) {} currentAudioUrl = null; }
            setSpeaking(false);
          }
        };
        currentAudio.onerror = function () {
          if (token === speakToken) {
            setSpeaking(false);
            setVoiceWarning("Local Piper audio could not play; falling back to the browser voice.");
            browserSpeak(spoken, targetLang, token);
          }
        };
        return currentAudio.play();
      }).catch(function () {
        if (token !== speakToken) return;
        setSpeaking(false);
        setVoiceWarning("Local Piper is unavailable right now; using the browser voice instead.");
        browserSpeak(spoken, targetLang, token);
      });
      return;
    }
    browserSpeak(spoken, targetLang, token);
  }

  /* ------------------------------------------------------------ events */

  launcher.addEventListener("click", openPanel);
  if (closeBtn) closeBtn.addEventListener("click", closePanel);
  if (minimizeBtn) minimizeBtn.addEventListener("click", function () { setMinimized(root.getAttribute("data-minimized") !== "true"); });
  if (newChatBtn) {
    newChatBtn.addEventListener("click", function () {
      conversationId = null;
      stopSpeaking();
      stopListening(true);
      messages.textContent = "";
      appendMessage("bot", WELCOME_TEXT, "BizNova Universal AI");
    });
  }
  if (langSelect) {
    langSelect.addEventListener("change", function () {
      prefs.language = langSelect.value;
      savePreferences({ language: prefs.language });
      refreshVoiceOptions();
      updateVoiceAvailability();
      if (!disabled && !prefs.text_only) {
        var meta = Voice ? Voice.metaFor(effectiveLanguage()) : null;
        if (meta) setVoiceStatus("Language set to " + meta.label + ". Tap Preview to hear a sample.");
      }
    });
  }
  if (voiceSelect) {
    voiceSelect.addEventListener("change", function () {
      if (voiceSelect.value === "__piper__") return;
      prefs.voice_id = voiceSelect.value;
      prefs.voice_provider = "browser";
      savePreferences({ voice_id: prefs.voice_id, voice_provider: "browser" });
      updateVoiceAvailability();
      if (!prefs.voice_id) setVoiceStatus("Using the best available device voice for each language.");
      else setVoiceStatus("Device voice selected. Tap Preview to hear it.");
    });
  }
  if (previewVoiceBtn) previewVoiceBtn.addEventListener("click", previewVoice);
  if (stopBtn) stopBtn.addEventListener("click", function () { if (activeAbort) activeAbort.abort(); });
  if (stopSpeechBtn) stopSpeechBtn.addEventListener("click", function () { stopSpeaking(); setVoiceStatus("Voice stopped."); });
  if (ttsBtn) {
    ttsBtn.addEventListener("click", function () {
      if (prefs.text_only) return;
      ttsEnabled = !ttsEnabled;
      saveTtsPreference(ttsEnabled);
      savePreferences({ auto_speak: ttsEnabled });
      if (!ttsEnabled) stopSpeaking();
      updateTtsButton();
    });
  }
  if (micBtn) {
    micBtn.addEventListener("click", function () {
      if (listening) stopListening(false);
      else startListening();
    });
  }
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    if (busy || disabled) return;
    var text = input.value.replace(/\s+/g, " ").trim();
    if (!text) return;
    if (listening) stopListening(true);
    sendMessage(text, text);
  });
  panel.addEventListener("keydown", function (e) {
    if (e.key === "Escape") { e.stopPropagation(); closePanel(); }
  });
  document.addEventListener("visibilitychange", function () { if (document.hidden) stopSpeaking(); });
  window.addEventListener("pagehide", function () { stopSpeaking(); stopListening(true); });

  if (speechProvider && !voicesBound) {
    voicesBound = true;
    speechProvider.onVoicesChanged(function () {
      refreshVoiceOptions();
      if (statusLoaded) updateVoiceAvailability();
    });
  }

  applyOpenState();
  renderChips(DEFAULT_QUICK);
  updateTtsButton();
  refreshVoiceOptions();
  if (prefs.voice_provider === "piper" && !piperAvailable) updateVoiceAvailability();
  setVoiceStatus(DEFAULT_FOOTNOTE);
})();
