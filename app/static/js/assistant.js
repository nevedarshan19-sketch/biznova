/* BizNova AI Assistant — floating read-only chat & voice panel.
   Strict CSP: no inline scripts, styles or handlers. All responses are
   rendered with textContent only, never through HTML parsing APIs. */
(function () {
  "use strict";

  var root = document.querySelector("[data-assistant]");
  if (!root) return;

  var panel = root.querySelector("[data-assistant-panel]");
  var launcher = root.querySelector("[data-assistant-launcher]");
  var closeBtn = root.querySelector("[data-assistant-close]");
  var minimizeBtn = root.querySelector("[data-assistant-minimize]");
  var ttsBtn = root.querySelector("[data-assistant-tts]");
  var configBox = root.querySelector("[data-assistant-config]");
  var subtitle = root.querySelector("[data-assistant-subtitle]");
  var messages = root.querySelector("[data-assistant-messages]");
  var quickBox = root.querySelector("[data-assistant-quick]");
  var form = root.querySelector("[data-assistant-form]");
  var input = root.querySelector("[data-assistant-input]");
  var sendBtn = root.querySelector("[data-assistant-send]");
  var micBtn = root.querySelector("[data-assistant-mic]");
  var voiceStatus = root.querySelector("[data-assistant-voice-status]");
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  if (!panel || !launcher || !form || !input || !messages) return;

  var STATUS_URL = root.getAttribute("data-status-url") || "/assistant/status";
  var CHAT_URL = root.getAttribute("data-chat-url") || "/assistant/chat";
  var CSRF_TOKEN = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";
  var DEFAULT_VOICE_HINT = "Voice input uses your browser microphone; text chat always works.";
  var DEFAULT_QUICK = ["Sales today", "Cash summary", "Low stock items", "Outstanding invoices", "How do I record a cash payment?"];

  var SpeechRecognitionCtor = window.SpeechRecognition || window.webkitSpeechRecognition || null;
  var recognition = null;
  var listening = false;
  var busy = false;
  var disabled = false;
  var statusLoaded = false;
  var statusPromise = null;
  var ttsEnabled = readTtsPreference();
  var lastFailed = null;

  function readTtsPreference() {
    try {
      var saved = window.localStorage.getItem("biznova.assistant.tts");
      if (saved === "off") return false;
      if (saved === "on") return true;
    } catch (err) { /* storage unavailable */ }
    return true;
  }

  function saveTtsPreference(value) {
    try { window.localStorage.setItem("biznova.assistant.tts", value ? "on" : "off"); } catch (err) { /* ignore */ }
  }

  function prefersReducedMotion() {
    try { return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch (err) { return false; }
  }

  function setVoiceStatus(text, tone) {
    if (!voiceStatus) return;
    voiceStatus.textContent = text || DEFAULT_VOICE_HINT;
    if (tone === "error") voiceStatus.setAttribute("data-tone", "error");
    else voiceStatus.removeAttribute("data-tone");
  }

  function scrollToLatest() {
    messages.scrollTop = messages.scrollHeight;
  }

  function sourceLabel(source) {
    switch (source) {
      case "ai": return "AI answer";
      case "guide": return "BizNova guide";
      case "safety": return "Read-only helper";
      case "unconfigured": return "Setup needed";
      default: return "BizNova data";
    }
  }

  /* ------------------------------------------------------------ message rendering */

  function appendMessage(role, text, meta, extraClass) {
    var wrap = document.createElement("div");
    wrap.className = "assistant-message " +
      (role === "user" ? "assistant-message-user" : "assistant-message-bot") +
      (extraClass ? " " + extraClass : "");
    var p = document.createElement("p");
    p.textContent = text;
    wrap.appendChild(p);
    if (meta) {
      var tag = document.createElement("span");
      tag.className = "assistant-meta";
      tag.textContent = meta;
      wrap.appendChild(tag);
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
    var sr = document.createElement("span");
    sr.className = "sr-only";
    sr.textContent = "Checking your BizNova data…";
    wrap.appendChild(dots);
    wrap.appendChild(sr);
    messages.appendChild(wrap);
    scrollToLatest();
    return wrap;
  }

  function appendError(message, retryText) {
    var wrap = appendMessage("bot", message || "Something went wrong. Please try again.", null, "assistant-message-error");
    if (retryText) {
      var retry = document.createElement("button");
      retry.type = "button";
      retry.className = "assistant-retry";
      retry.textContent = "Try again";
      retry.addEventListener("click", function () {
        if (busy) return;
        wrap.remove();
        lastFailed = null;
        sendMessage(retryText, "");
      });
      wrap.appendChild(retry);
    }
    return wrap;
  }

  function renderChips(items) {
    if (!quickBox) return;
    while (quickBox.firstChild) quickBox.removeChild(quickBox.firstChild);
    var list = Array.isArray(items) ? items.filter(function (item) { return typeof item === "string" && item.trim(); }).slice(0, 6) : [];
    list.forEach(function (text) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "assistant-chip";
      chip.textContent = text;
      chip.disabled = disabled;
      chip.addEventListener("click", function () {
        if (busy || disabled) return;
        sendMessage(text, text);
      });
      quickBox.appendChild(chip);
    });
  }

  function setConfigNotice(text, tone) {
    if (!configBox) return;
    if (!text) {
      configBox.hidden = true;
      configBox.textContent = "";
      configBox.removeAttribute("data-tone");
      return;
    }
    configBox.hidden = false;
    configBox.setAttribute("data-tone", tone || "info");
    configBox.textContent = text;
  }

  /* ------------------------------------------------------------ panel open/minimize/close */

  function applyOpenState() {
    var open = root.getAttribute("data-open") === "true";
    panel.hidden = !open;
    launcher.setAttribute("aria-expanded", open ? "true" : "false");
    if (!open) {
      stopListening(true);
      stopSpeaking();
    }
  }

  function setMinimized(minimized) {
    root.setAttribute("data-minimized", minimized ? "true" : "false");
    if (minimizeBtn) {
      minimizeBtn.setAttribute("aria-expanded", minimized ? "false" : "true");
      minimizeBtn.setAttribute("aria-label", minimized ? "Expand assistant" : "Minimize assistant");
      minimizeBtn.setAttribute("title", minimized ? "Expand" : "Minimize");
    }
    if (!minimized) scrollToLatest();
  }

  function openPanel() {
    if (disabled) return;
    root.setAttribute("data-open", "true");
    setMinimized(false);
    applyOpenState();
    loadStatus();
    window.setTimeout(function () {
      try { input.focus(); } catch (err) { /* ignore */ }
    }, 40);
  }

  function closePanel() {
    root.setAttribute("data-open", "false");
    applyOpenState();
    setMinimized(false);
    try { launcher.focus(); } catch (err) { /* ignore */ }
  }

  /* ------------------------------------------------------------ status / configuration notice */

  function loadStatus() {
    if (statusLoaded || statusPromise) return statusPromise;
    if (typeof window.fetch !== "function") {
      setConfigNotice("This browser can't reach the assistant. Please use a current browser.", "error");
      return null;
    }
    statusPromise = window.fetch(STATUS_URL, {
      method: "GET",
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (data) {
        return { response: response, data: data };
      });
    }).then(function (result) {
      statusPromise = null;
      var data = result.data;
      if (!result.response.ok || !data || data.ok !== true) {
        setConfigNotice("The assistant status couldn't be checked. You can still try asking a question.", "warn");
        return;
      }
      statusLoaded = true;
      if (data.enabled === false) {
        disabled = true;
        input.disabled = true;
        sendBtn.disabled = true;
        if (micBtn) micBtn.disabled = true;
        setConfigNotice(data.message || "The assistant is disabled on this server.", "warn");
        if (subtitle) subtitle.textContent = "Disabled on this server";
        renderChips(DEFAULT_QUICK);
        return;
      }
      if (data.configured) {
        setConfigNotice("", "info");
        if (subtitle) subtitle.textContent = data.model ? "AI: " + data.model + " · read-only" : "Read-only business helper";
      } else {
        setConfigNotice(data.message || "AI language provider is not configured on this server. Business data answers and app guidance still work.", "warn");
        if (subtitle) subtitle.textContent = "Data & app answers · read-only";
      }
      var chips = Array.isArray(data.quick_questions) && data.quick_questions.length ? data.quick_questions : DEFAULT_QUICK;
      renderChips(chips);
    }).catch(function () {
      statusPromise = null;
      setConfigNotice("The assistant status couldn't be checked. You can still try asking a question.", "warn");
    });
    return statusPromise;
  }

  /* ------------------------------------------------------------ chat request */

  function setBusy(next) {
    busy = next;
    sendBtn.disabled = next || disabled;
    Array.prototype.forEach.call(quickBox ? quickBox.querySelectorAll("button") : [], function (chip) {
      chip.disabled = next || disabled;
    });
    if (micBtn) micBtn.disabled = next || disabled || !SpeechRecognitionCtor;
  }

  function sendMessage(rawText, echoText) {
    var text = String(rawText || "").replace(/\s+/g, " ").trim().slice(0, 500);
    if (!text || busy || disabled) return;
    if (echoText !== "") appendMessage("user", echoText || text, null);
    lastFailed = null;
    input.value = "";
    setBusy(true);
    var typing = appendTyping();
    var headers = { "Accept": "application/json", "Content-Type": "application/json" };
    if (CSRF_TOKEN) headers["X-CSRFToken"] = CSRF_TOKEN;

    window.fetch(CHAT_URL, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify({ message: text })
    }).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (data) {
        return { ok: response.ok, status: response.status, data: data };
      });
    }).then(function (result) {
      if (typing && typing.parentNode) typing.remove();
      var data = result.data;
      if (!result.ok || !data || data.ok !== true) {
        var errorText = data && typeof data.error === "string" && data.error
          ? data.error
          : "The assistant couldn't answer that right now. Please try again.";
        lastFailed = text;
        appendError(errorText, text);
        if (result.status === 401) {
          setConfigNotice("Your session has expired. Sign in again to use the assistant.", "error");
        }
        setBusy(false);
        return;
      }
      var answer = typeof data.answer === "string" && data.answer.trim() ? data.answer.trim() : "I don't have an answer for that yet.";
      appendMessage("bot", answer, sourceLabel(data.source));
      if (Array.isArray(data.suggestions) && data.suggestions.length) renderChips(data.suggestions);
      else if (Array.isArray(data.quick_questions) && data.quick_questions.length) renderChips(data.quick_questions);
      if (data.configured === false && subtitle) subtitle.textContent = "Data & app answers · read-only";
      setBusy(false);
      speak(answer);
    }).catch(function () {
      if (typing && typing.parentNode) typing.remove();
      lastFailed = text;
      appendError("I couldn't reach the assistant. Check your connection and try again.", text);
      setBusy(false);
    });
  }

  /* ------------------------------------------------------------ voice input (speech-to-text) */

  function setListening(next) {
    listening = next;
    if (!micBtn) return;
    micBtn.setAttribute("aria-pressed", next ? "true" : "false");
    micBtn.setAttribute("aria-label", next ? "Stop voice input" : "Start voice input");
    micBtn.setAttribute("title", next ? "Stop listening" : "Ask by voice");
    micBtn.classList.toggle("is-listening", next);
    panel.setAttribute("data-listening", next ? "true" : "false");
  }

  function stopListening(silent) {
    var wasListening = listening;
    if (recognition) {
      try { recognition.stop(); } catch (err) { /* already stopped */ }
    }
    setListening(false);
    if (wasListening && !silent) setVoiceStatus("Stopped listening. Tap the mic to speak again, or type your question.");
  }

  function startListening() {
    if (disabled || busy) return;
    if (!SpeechRecognitionCtor) {
      setVoiceStatus("Voice input isn't supported in this browser. Type your question instead — text chat always works.", "error");
      return;
    }
    stopSpeaking();
    setVoiceStatus("Starting the microphone…");
    var rec;
    try {
      rec = new SpeechRecognitionCtor();
    } catch (err) {
      setVoiceStatus("Voice input couldn't start in this browser. Type your question instead.", "error");
      return;
    }
    recognition = rec;
    try {
      rec.lang = "en-IN";
      rec.interimResults = false;
      rec.maxAlternatives = 1;
      rec.continuous = false;
    } catch (err) { /* optional properties */ }

    rec.onstart = function () {
      setListening(true);
      setVoiceStatus("Listening… speak now. Pause or tap the mic again to stop.");
    };
    rec.onresult = function (event) {
      var transcript = "";
      try {
        transcript = event.results && event.results[0] && event.results[0][0]
          ? String(event.results[0][0].transcript || "")
          : "";
      } catch (err) { transcript = ""; }
      transcript = transcript.replace(/\s+/g, " ").trim();
      if (!transcript) return;
      setVoiceStatus("Heard: “" + transcript + "”");
      input.value = transcript;
      setListening(false);
      sendMessage(transcript, transcript);
    };
    rec.onerror = function (event) {
      var code = event && event.error ? String(event.error) : "unknown";
      var message;
      if (code === "not-allowed" || code === "service-not-allowed") {
        message = "Microphone permission is blocked. Allow microphone access for this site in your browser settings, then tap the mic again — or just type your question.";
      } else if (code === "no-speech") {
        message = "I didn't hear anything. Tap the mic and try again, or type your question.";
      } else if (code === "audio-capture") {
        message = "No microphone was found. Check your device microphone or type your question.";
      } else if (code === "network") {
        message = "Voice recognition needs a network connection right now. Type your question instead.";
      } else if (code === "aborted") {
        message = "Voice input stopped.";
      } else {
        message = "Voice input ran into a problem. Tap the mic to try again, or type your question.";
      }
      setListening(false);
      setVoiceStatus(message, code === "aborted" ? "info" : "error");
    };
    rec.onend = function () {
      var wasListening = listening;
      setListening(false);
      if (wasListening && voiceStatus && /^Listening/.test(voiceStatus.textContent || "")) {
        setVoiceStatus("Voice input stopped. Tap the mic to speak again, or type your question.");
      }
    };

    try {
      rec.start();
    } catch (err) {
      setListening(false);
      setVoiceStatus("Voice input is busy or blocked. Wait a moment, then tap the mic again.", "error");
    }
  }

  function updateMicAvailability() {
    if (!micBtn) return;
    if (!SpeechRecognitionCtor) {
      micBtn.disabled = true;
      micBtn.setAttribute("aria-label", "Voice input not supported in this browser");
      micBtn.setAttribute("title", "Voice input isn't supported in this browser — type instead");
      setVoiceStatus("Voice input isn't supported in this browser. Text chat works as usual.");
    } else {
      setVoiceStatus(DEFAULT_VOICE_HINT);
    }
  }

  /* ------------------------------------------------------------ spoken responses (text-to-speech) */

  function ttsSupported() {
    return typeof window.speechSynthesis !== "undefined" &&
      typeof window.SpeechSynthesisUtterance === "function";
  }

  function updateTtsButton() {
    if (!ttsBtn) return;
    if (!ttsSupported()) {
      ttsBtn.disabled = true;
      ttsBtn.setAttribute("aria-pressed", "false");
      ttsBtn.setAttribute("aria-label", "Spoken answers aren't supported in this browser");
      ttsBtn.setAttribute("title", "Spoken answers aren't supported in this browser");
      return;
    }
    ttsBtn.disabled = false;
    ttsBtn.setAttribute("aria-pressed", ttsEnabled ? "true" : "false");
    ttsBtn.setAttribute("aria-label", ttsEnabled ? "Turn spoken answers off" : "Turn spoken answers on");
    ttsBtn.setAttribute("title", ttsEnabled ? "Spoken answers on" : "Spoken answers off");
  }

  function speechFriendly(text) {
    return String(text || "")
      .replace(/[•·]/g, ". ")
      .replace(/[—–]/g, ", ")
      .replace(/₹\s*/g, "INR ")
      .replace(/[“”"]/g, "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 700);
  }

  function stopSpeaking() {
    try {
      if (ttsSupported()) window.speechSynthesis.cancel();
    } catch (err) { /* ignore */ }
  }

  function speak(text) {
    if (!ttsEnabled || !ttsSupported() || !text) return;
    try {
      window.speechSynthesis.cancel();
      var utterance = new window.SpeechSynthesisUtterance(speechFriendly(text));
      utterance.lang = "en-IN";
      utterance.rate = 1;
      utterance.pitch = 1;
      var voices = typeof window.speechSynthesis.getVoices === "function" ? window.speechSynthesis.getVoices() : [];
      if (voices && voices.length) {
        var indian = null;
        var english = null;
        for (var i = 0; i < voices.length; i += 1) {
          var lang = String(voices[i].lang || "").toLowerCase();
          if (!indian && lang.indexOf("en-in") === 0) indian = voices[i];
          if (!english && lang.indexOf("en") === 0) english = voices[i];
        }
        if (indian || english) utterance.voice = indian || english;
      }
      window.speechSynthesis.speak(utterance);
    } catch (err) { /* spoken answers are optional */ }
  }

  /* ------------------------------------------------------------ events */

  launcher.addEventListener("click", openPanel);
  if (closeBtn) closeBtn.addEventListener("click", closePanel);
  if (minimizeBtn) {
    minimizeBtn.addEventListener("click", function () {
      var minimized = root.getAttribute("data-minimized") === "true";
      setMinimized(!minimized);
      if (minimized) {
        try { input.focus(); } catch (err) { /* ignore */ }
      }
    });
  }
  if (ttsBtn) {
    ttsBtn.addEventListener("click", function () {
      if (!ttsSupported()) return;
      ttsEnabled = !ttsEnabled;
      saveTtsPreference(ttsEnabled);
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
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (busy || disabled) return;
    var text = input.value.replace(/\s+/g, " ").trim();
    if (!text) {
      setVoiceStatus("Type a question or tap the mic to ask by voice.");
      try { input.focus(); } catch (err) { /* ignore */ }
      return;
    }
    if (listening) stopListening(true);
    sendMessage(text, text);
  });
  input.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey) {
      // The form submit handler sends the message.
      return;
    }
  });
  panel.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      event.stopPropagation();
      closePanel();
    }
  });
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) stopSpeaking();
  });
  window.addEventListener("pagehide", function () {
    stopSpeaking();
    stopListening(true);
  });

  // Initial paint (CSS also hides the panel while data-open is false).
  applyOpenState();
  renderChips(DEFAULT_QUICK);
  updateMicAvailability();
  updateTtsButton();
  if (prefersReducedMotion()) { /* CSS disables animations; nothing else to change */ }
})();
