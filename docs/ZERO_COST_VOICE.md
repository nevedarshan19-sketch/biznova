# Zero-Cost Multilingual Voice Assistant (₹0 recurring)

BizNova's AI voice layer is built to cost **₹0 in recurring software or API fees**.
No paid TTS/STT vendor is required, no credit card is needed, and no API call
that could incur a charge is made. Text and data answers work with or without
any speech support.

## What runs where

| Layer | Technology | Cost |
| --- | --- | --- |
| Spoken answers (TTS) | Browser `speechSynthesis` with dynamically detected device voices; **always the first fallback** | ₹0 |
| Voice input (STT) | Browser `SpeechRecognition` / `webkitSpeechRecognition` where supported; typed input always available | ₹0 from BizNova |
| Optional server TTS | Locally installed Piper binary + locally downloaded voice models, run as an offline subprocess | ₹0 (owner-installed) |
| Server STT | Disabled | — |
| Paid speech providers | Not implemented; deliberately ignored | — |

### Paid providers are hard-disabled

`app/services/speech.py` exposes only `BrowserSpeechSynthesisProvider`,
`BrowserSpeechRecognitionProvider` and optional `LocalPiperProvider` behind the
`TextToSpeechProvider` / `SpeechRecognitionProvider` interfaces.

- Old environment values such as `TTS_PROVIDER=sarvam`, `TTS_API_KEY`, `STT_API_KEY`,
  `TTS_VOICE_*` or `TTS_REGION` are **ignored**. They cannot trigger a billable call.
- `GET /assistant/status` reports `speech.mode = "zero-cost"`, `zero_cost = true`,
  `paid_tts_enabled = false`, `paid_stt_enabled = false`, `stt_server_enabled = false`.
- `POST /assistant/stt` always returns `503` with `code = "use_browser_stt"` and
  `fallback = "browser"`. No audio upload is processed by the server.
- `POST /assistant/tts` works only when a local Piper binary **and** at least one
  local voice model are installed. Otherwise it returns `503` with
  `code = "use_browser_tts"` and `fallback = "browser"`.

### Honest browser caveats

- Browser voice names, quality, accents and language coverage come from the
  device/OS/browser. BizNova does not bundle voices and never assumes a Hindi
  (or Marathi) male/female voice exists.
- A browser voice is **not** claimed to sound human or like any celebrity. Speed
  and pitch are gentle adjustments; they cannot turn a synthetic voice into a
  human voice.
- Marathi (`mr-IN`) is often missing even when Hindi exists. BizNova warns
  explicitly and may fall back to a Hindi Devanagari voice for Marathi text;
  pronunciation will be imperfect. It never silently pretends Marathi exists.
- Chrome's Web Speech recognition may send microphone audio to the browser
  vendor's online recognition service. That is controlled by the browser, not
  billed by BizNova, and BizNova never receives or stores the audio. Offline
  environments/text-only browsers should use typed input (always available).
- Speech playback is controlled by the browser's audio/autoplay rules and
  device volume. The microphone is requested only when the user taps the
  microphone button; the `Permissions-Policy` header allows microphone only for
  this origin (`camera=(), microphone=(self), geolocation=()`).

## Multilingual text processing

`app/services/voice_assistant.py` contains a deterministic, offline engine:

- Supported language codes: `auto`, `en-IN` (English India), `hi-IN` (Hindi),
  `mr-IN` (Marathi), `hi-Latn` (Hinglish, Roman script).
- `detect_language(text, preferred)` uses Devanagari + Marathi function-word
  markers for Marathi vs Hindi, and a Hinglish word list for Roman-script
  Hindi, with plain English kept as English. Explicit language selection always
  wins over detection. `auto` detects per message.
- `BusinessDataService` builds **read-only, tenant-scoped** reports from the
  current tenant's existing sales, payments, purchases, expenses, products and
  GST data: sales, collections, expenses, purchases, profit/operating surplus,
  stock (in/low/out), outstanding receivables, GST estimate, returns and
  business summary. No external API is called.
- Answers are generated locally first; only unsupported free-form English
  questions may use the optional server LLM fallback when `AI_API_KEY` is set.
- Money is formatted in Indian numbering (lakh/crore). Each answer includes a
  `speech_text` where `₹`, `Rs`, percentages and amounts are expanded into
  spoken words (`amount_to_words`, `prepare_speech_text`) — e.g.
  `₹12,34,567.89` becomes "twelve lakh thirty-four thousand … rupees … paise"
  in English/Hinglish and the corresponding Devanagari words in Hindi/Marathi.
- Hindi/Marathi/Hinglish replies keep their language script; Hinglish replies
  use Roman script.
- Financial actions (record payment, mark paid, delete product, void sale, etc.)
  are refused with a confirmation/safety message and **never executed**. The
  API also reports `executes_financial_actions: false`. Completing an action
  requires the authorised user to do it in the relevant form with its normal
  confirmation; voice never bypasses role permissions, CSRF or tenant isolation.
- Customer names appear only in the receivables report's top-overdue lines,
  consistent with the existing English report; sales/expense/profit/stock
  reports stay aggregate-only.

## Voice selection and fallbacks (browser)

`app/static/js/voice-engine.js` exposes `window.BizNovaVoice` with the shared
`BrowserSpeechSynthesisProvider` and `BrowserSpeechRecognitionProvider`.

- `getVoices()` is normalised and re-read on `voiceschanged`; the voice list in
  the floating panel and settings page is populated from the device.
- `pickVoice(voices, {language, voiceId})` prefers a matching language voice and
  prefers `localService` (on-device) voices. Language chains:
  - `en-IN → en-IN → en-GB → en-US → en-AU → en`
  - `hi-IN → hi-IN → hi`
  - `mr-IN → mr-IN → mr → hi-IN → hi`
  - `hi-Latn → en-IN → en-GB → en-US → en → hi-IN → hi`
- If a saved voice is no longer installed, the UI warns and uses the best
  available voice instead of failing.
- Missing voices produce visible fallback notes; no gender is inferred from a
  voice name.
- `stop()`/`cancel()` interrupts playback; the floating panel has a
  **Stop voice** control and closes/interrupts speech when hidden or navigating.

## Floating assistant panel

- Microphone button (browser STT only), text input/send, quick chips, new chat,
  language select (Auto/English/Hindi/Marathi/Hinglish), device voice select,
  **Preview** button, spoken-answers toggle, Stop voice and stop generating.
- Each bot message has **Copy**, **Speak** and, where applicable, **Retry**.
- Microphone permission denied, unsupported STT, no speech caught, audio busy
  or browser network failure each show a specific message pointing to typed
  input. Typing always works.
- Voice input respects the selected/typed language; replies come back from the
  server with `lang` and `speech_text` and are spoken with the matching voice.
- The assistant respects account/tenant permissions, the `assistant` plan
  feature, `AI_ASSISTANT_ENABLED`, the per-user `assistant_enabled` switch,
  `text_only` and `auto_speak`.

## Voice settings page (`/assistant/voice-settings`)

Protected by login + `assistant.view` + Commercial `assistant` entitlement,
matching the existing assistant feature gate.

- **Preferences:** conversation language (including `mr-IN`), personality,
  speech provider (`browser` / optional `piper`), detected device voice, local
  Piper voice (when installed), speaking speed (`0.75x–1.5x`), pitch
  (`0.8x–1.2x`), `assistant_enabled`, `auto_speak`, `text_only`, and owner voice
  verification (existing optional feature) — saved per user.
- **Preview selected voice** uses browser SpeechSynthesis first; if local Piper
  is selected and installed it requests `/assistant/tts` and falls back to the
  browser voice on any error.
- **Compatibility & diagnostics**, live in this browser: TTS support, detected
  voice count (on-device vs browser service), resolved voice for the selected
  language, whether Marathi `mr-IN` is installed, STT support, microphone
  permission state (where queryable), local Piper availability/status and voice
  count. Unavailable voices and fallbacks are shown as warnings.
- **Honest copy:** ₹0 recurring cost, no paid speech provider, no human/celebrity
  voice claims, and device/browser variability explained.
- No credentials or secrets are rendered. Strict CSP is preserved
  (`script-src 'self'; style-src 'self'` — no inline scripts/styles/handlers);
  all JS uses DOM APIs (`textContent`), no `innerHTML`/`eval`.

## Optional offline Piper TTS (self-hosted)

Nothing is downloaded or installed automatically. To use offline server TTS:

1. Install the Piper binary yourself on the server and ensure it runs
   (`PIPER_BINARY=/path/to/piper`, or put `piper` on `PATH`).
2. Download voice model files (for example a Hindi `hi_IN` or Marathi `mr_IN`
   voice from the Piper voices catalog) into a local folder and point
   `PIPER_MODEL_DIR` at it (default `instance/piper-voices`). Each voice needs
   its `.onnx` file and `.onnx.json` metadata.
3. Optionally set `PIPER_DEFAULT_VOICE` and `PIPER_TIMEOUT_SECONDS` (default 30s).
4. Open `/assistant/voice-settings`, confirm diagnostics show "Local Piper
   installed", choose the provider/voice and preview. The floating assistant
   will request `/assistant/tts` and still fall back to the browser voice if
   Piper is unavailable or errors.

Piper runs as a local subprocess with text on stdin and a temporary output file;
there is no network call, no API key and no per-use cost. The server caps TTS
input at 900 characters and output at 8 MiB.

## Data model and migration

`user_assistant_preferences` (migration `f3b8c2a1d4e9`, applied before
Commercial `a7c4d9e2b6f1`) stores `language`, `voice_provider`, `voice_id`,
`speech_speed_bps`, `speech_pitch_bps`, `assistant_enabled`, `voice_gender`
(legacy compatibility field, default `browser`), `auto_speak`, `text_only` and
`voice_verify_enabled`. Constraints allow `mr-IN` and `hi-Latn` and validate the
provider/pitch ranges. The migration is additive and reversible; the
Commercial 1.0 migration remains untouched.

## Tests

```sh
.venv/bin/python -m pytest tests/test_voice_assistant.py tests/test_ai_assistant.py tests/test_commercial_v1.py -q
.venv/bin/python scripts/voice_browser_qa.py
```

- `tests/test_voice_assistant.py` covers: language detection for English/Hindi/
  Marathi/Hinglish, Indian currency/large-number speech text, real-data answers
  in all four languages, tenant isolation and anonymous guards, action refusal
  with no DB change, zero-cost status and legacy paid-env ignoring, `/assistant/tts`
  and `/assistant/stt` zero-cost behaviour, preference validation/disabling/
  clamping, optional local Piper with a fake local binary/model (no network),
  and strict CSP/UI/JS contracts.
- `scripts/voice_browser_qa.py` drives Chromium with deterministic injected
  voice/SpeechRecognition stubs: dynamic voice lists, Hindi/Marathi/Hinglish
  previews and replies, missing-Marathi warning + Hindi fallback, browser with
  zero voices and no STT (text still works), microphone permission denial,
  voice input → answer → spoken reply, stop/interrupt and 360/768/1440 layout.
  Screenshots and results go to `artifacts/voice/`.

## Honest limitations / not yet verified locally

- Real Safari macOS and Android Chrome audio/microphone behaviour has **not**
  been tested locally; only Chromium via Playwright. The QA stubs verify BizNova's
  logic/UI, not the quality of any OS voice.
- Headless Chromium on the test machine reported no OS voices, so voice tests
  inject stubs. Real device voice quality, Hindi pronunciation and Marathi
  availability will vary by machine and OS/browser update.
- Browser STT may depend on a vendor online service (e.g. Chrome) and may not
  work offline; typed input is the reliable fallback.
- Local Piper is optional and not bundled; a real Piper binary/model was not
  installed in this repository's tests (a fake local executable/model verifies
  the integration only). Model quality, size and exact CLI flags depend on the
  Piper release the owner installs.
- Hinglish is handled as Roman-script Hindi with an English-oriented (`en-IN`)
  voice; an Indian-English voice pronounces Hinglish more naturally than a
  generic US/UK voice, but pronunciation will vary.
- No production deployment, DNS, payment or secret changes were made as part of
  this voice work.
