"""Zero-cost speech provider interfaces for BizNova's multilingual voice assistant.

Recurring software/API cost is strictly ₹0:

* Primary TTS and STT run in the user's browser (Web Speech API). No audio,
  text or credentials leave BizNova for a speech vendor.
* Optional offline TTS can use a locally installed Piper binary and local voice
  models (``LocalPiperProvider``). It runs as a local subprocess with no network
  call and no API key.
* Paid speech providers (Sarvam, Azure Speech, ElevenLabs, Deepgram, OpenAI
  audio, etc.) are intentionally not implemented here. Setting old environment
  variables such as ``TTS_PROVIDER=sarvam`` or ``TTS_API_KEY`` cannot trigger a
  billable call.

``BrowserSpeechSynthesisProvider`` and ``BrowserSpeechRecognitionProvider`` are
server-side adapters describing the client capability; the browser classes live
in ``app/static/js/voice-engine.js``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from abc import ABC, abstractmethod
from pathlib import Path

from flask import current_app

from app.config import BASE_DIR

MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_TTS_CHARS = 900
MAX_PIPER_OUTPUT_BYTES = 8 * 1024 * 1024
ALLOWED_AUDIO_MIMES = {"audio/webm", "audio/ogg", "audio/wav", "audio/mpeg", "audio/mp4", "audio/x-wav", "audio/aac"}

ZERO_COST_NOTE = (
    "Speech recognition and speech synthesis use the browser/device Web Speech APIs at ₹0. "
    "Optional local Piper TTS runs offline on your own server. No paid speech API is called."
)


class SpeechProviderError(RuntimeError):
    """Safe, user-presentable speech error (never contains secrets or provider payloads)."""

    def __init__(self, code: str = "speech_unavailable", message: str = "Speech is unavailable."):
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- provider interfaces


class TextToSpeechProvider(ABC):
    """Interface implemented by zero-cost text-to-speech providers."""

    provider_id = "base"
    zero_cost = True

    @abstractmethod
    def is_available(self) -> bool:
        """Return whether this provider can synthesize speech in the current deployment."""

    @abstractmethod
    def status(self) -> dict:
        """Return a safe, credential-free capability record."""

    @abstractmethod
    def synthesize(
        self,
        text: str,
        *,
        language: str = "en-IN",
        voice_id: str | None = None,
        speed: float = 1.0,
        pitch: float = 1.0,
    ) -> tuple[bytes, str]:
        """Return ``(audio_bytes, mime_type)`` or raise :class:`SpeechProviderError`."""


class SpeechRecognitionProvider(ABC):
    """Interface implemented by zero-cost speech-to-text providers."""

    provider_id = "base"
    zero_cost = True

    @abstractmethod
    def is_available(self) -> bool:
        """Return whether this provider can transcribe in the current deployment."""

    @abstractmethod
    def status(self) -> dict:
        """Return a safe, credential-free capability record."""

    @abstractmethod
    def transcribe(
        self,
        audio_bytes: bytes,
        *,
        content_type: str = "audio/webm",
        language: str = "auto",
    ) -> dict:
        """Return ``{'transcript': str, 'provider': str, 'language': str}`` or raise."""


# --------------------------------------------------------------------------- browser providers


class BrowserSpeechSynthesisProvider(TextToSpeechProvider):
    """Client-side browser speech synthesis (device voices are discovered in JS)."""

    provider_id = "browser"

    def is_available(self) -> bool:
        # Availability is determined dynamically in the browser; the server only
        # describes the fallback provider and never downloads or stores audio.
        return True

    def status(self) -> dict:
        return {
            "id": self.provider_id,
            "label": "Browser SpeechSynthesis (device voices)",
            "available": True,
            "mode": "browser",
            "zero_cost": True,
            "voices": "dynamic",
            "note": (
                "The browser detects installed device voices at runtime. Voice availability, "
                "pronunciation and quality vary by operating system and browser."
            ),
        }

    def synthesize(self, text, *, language="en-IN", voice_id=None, speed=1.0, pitch=1.0):
        raise SpeechProviderError(
            "use_browser_tts",
            "Use the browser's built-in speech synthesis (speechSynthesis) for zero-cost playback.",
        )


class BrowserSpeechRecognitionProvider(SpeechRecognitionProvider):
    """Client-side browser speech recognition (Web Speech API when available)."""

    provider_id = "browser"

    def is_available(self) -> bool:
        # Feature detection happens in the browser; no server-side audio upload is needed.
        return True

    def status(self) -> dict:
        return {
            "id": self.provider_id,
            "label": "Browser SpeechRecognition (Web Speech API)",
            "available": True,
            "mode": "browser",
            "zero_cost": True,
            "requires_user_permission": True,
            "note": (
                "The browser asks for microphone permission when the user taps the mic. "
                "If speech recognition is unsupported or denied, text input still works."
            ),
        }

    def transcribe(self, audio_bytes, *, content_type="audio/webm", language="auto"):
        raise SpeechProviderError(
            "use_browser_stt",
            "Server-side speech recognition is disabled to keep recurring cost at ₹0. Use the browser microphone or type instead.",
        )


# --------------------------------------------------------------------------- optional local Piper


def _clamp(value, low: float, high: float, default: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default if default is not None else low
    return max(low, min(high, number))


class LocalPiperProvider(TextToSpeechProvider):
    """Optional offline Piper TTS using a local binary and local voice models.

    Nothing is downloaded automatically. The provider is available only when
    ``PIPER_BINARY`` resolves to an executable and ``PIPER_MODEL_DIR`` contains
    at least one ``*.onnx`` voice model. Text is passed over stdin to the local
    process; no HTTP request is made and no API key is required.
    """

    provider_id = "piper"

    def __init__(self) -> None:
        self.binary_config = str(current_app.config.get("PIPER_BINARY") or "piper").strip() or "piper"
        configured_dir = str(current_app.config.get("PIPER_MODEL_DIR") or "").strip()
        default_dir = BASE_DIR / "instance" / "piper-voices"
        self.model_dir = Path(configured_dir).expanduser() if configured_dir else default_dir
        self.default_voice = str(current_app.config.get("PIPER_DEFAULT_VOICE") or "").strip()
        self.timeout = int(current_app.config.get("PIPER_TIMEOUT_SECONDS", 30) or 30)

    # -- discovery ---------------------------------------------------------

    def resolve_binary(self) -> str | None:
        candidate = Path(self.binary_config).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        if os.sep not in self.binary_config:
            return shutil.which(self.binary_config)
        return None

    def discover_voices(self) -> list[dict]:
        """Return local Piper voice models found in the configured directory."""
        try:
            if not self.model_dir.is_dir():
                return []
        except OSError:
            return []
        voices: list[dict] = []
        try:
            files = sorted(self.model_dir.glob("*.onnx"), key=lambda p: p.name.lower())
        except OSError:
            return []
        for model_path in files[:50]:
            stem = model_path.stem
            meta: dict = {}
            sidecar = model_path.with_suffix(model_path.suffix + ".json")
            if not sidecar.exists():
                sidecar = model_path.with_suffix(".onnx.json")
            if sidecar.exists():
                try:
                    if sidecar.stat().st_size <= 256 * 1024:
                        meta = json.loads(sidecar.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeDecodeError):
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}
            language = ""
            lang_meta = meta.get("language")
            if isinstance(lang_meta, dict):
                language = str(lang_meta.get("code") or "")
            espeak_meta = meta.get("espeak")
            if not language and isinstance(espeak_meta, dict):
                language = str(espeak_meta.get("voice") or "")
            dataset = str(meta.get("dataset") or "").strip()
            label = dataset or stem.replace("_", " ")
            lowered = f"{stem} {language} {dataset}".lower()
            if "hi" in lowered and ("hi_" in lowered or "hindi" in lowered or "hi-in" in lowered):
                language_label = "Hindi"
            elif "mr" in lowered and ("mr_" in lowered or "marathi" in lowered or "mr-in" in lowered):
                language_label = "Marathi"
            else:
                language_label = language or "Unknown language"
            voices.append({
                "id": stem,
                "label": f"{label} ({language_label})",
                "language": language_label,
                "_path": str(model_path),
            })
        return voices

    def is_available(self) -> bool:
        return bool(self.resolve_binary() and self.discover_voices())

    def status(self) -> dict:
        binary = self.resolve_binary()
        voices = self.discover_voices()
        public_voices = [
            {"id": v["id"], "label": v["label"], "language": v["language"], "provider": self.provider_id}
            for v in voices
        ]
        if binary and public_voices:
            reason = ""
        elif not binary:
            reason = "Piper binary not found. Install Piper locally and set PIPER_BINARY (or put 'piper' on PATH)."
        else:
            reason = (
                "No local Piper voice models found. Put downloaded .onnx models (and their .onnx.json "
                "metadata) in PIPER_MODEL_DIR."
            )
        return {
            "id": self.provider_id,
            "label": "Local Piper TTS (offline, optional)",
            "available": bool(binary and public_voices),
            "mode": "local",
            "zero_cost": True,
            "binary_found": bool(binary),
            "voice_count": len(public_voices),
            "voices": public_voices,
            "reason": reason,
            "install_hint": (
                "Optional: install Piper from your own offline package, download a voice model (for example a "
                "Hindi hi_IN voice from the Piper voices catalog) into PIPER_MODEL_DIR, then select Local Piper "
                "in voice settings. No model is downloaded automatically and no API key is needed."
            ),
        }

    # -- synthesis ---------------------------------------------------------

    def _select_voice(self, voice_id: str | None) -> dict:
        voices = self.discover_voices()
        if not voices:
            raise SpeechProviderError("piper_unavailable", "No local Piper voice models are installed.")
        requested = str(voice_id or "").strip()
        if requested:
            for voice in voices:
                if voice["id"] == requested:
                    return voice
        wanted = self.default_voice
        if wanted:
            for voice in voices:
                if voice["id"] == wanted or voice["id"].startswith(wanted):
                    return voice
        return voices[0]

    def synthesize(
        self,
        text: str,
        *,
        language: str = "en-IN",
        voice_id: str | None = None,
        speed: float = 1.0,
        pitch: float = 1.0,
    ) -> tuple[bytes, str]:
        binary = self.resolve_binary()
        if not binary:
            raise SpeechProviderError(
                "use_browser_tts",
                "Local Piper is not installed on this server. Falling back to the browser voice.",
            )
        spoken = " ".join(str(text or "").split())[:MAX_TTS_CHARS]
        if not spoken:
            raise SpeechProviderError("empty_text", "Nothing to speak.")
        voice = self._select_voice(voice_id)
        pace = _clamp(speed, 0.75, 1.5, 1.0)
        timeout = max(5, min(120, self.timeout))
        try:
            with tempfile.TemporaryDirectory(prefix="biznova-piper-") as tmp:
                out_path = Path(tmp) / "speech.wav"
                command = [binary, "--model", voice["_path"], "--output_file", str(out_path)]
                if abs(pace - 1.0) >= 0.01:
                    # Piper's length_scale is the inverse of speaking rate.
                    command.extend(["--length_scale", f"{1.0 / pace:.3f}"])
                subprocess.run(
                    command,
                    input=spoken.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=True,
                )
                if not out_path.is_file():
                    raise SpeechProviderError("tts_failed", "Local Piper did not produce audio.")
                size = out_path.stat().st_size
                if size <= 0 or size > MAX_PIPER_OUTPUT_BYTES:
                    raise SpeechProviderError("tts_failed", "Local Piper returned unusable audio.")
                return out_path.read_bytes(), "audio/wav"
        except SpeechProviderError:
            raise
        except (OSError, subprocess.SubprocessError, ValueError):
            raise SpeechProviderError(
                "tts_failed",
                "Local Piper could not synthesize speech. Check the binary, voice model and server logs.",
            ) from None


# --------------------------------------------------------------------------- registry & compatibility wrappers


def tts_provider() -> str:
    """Return the configured zero-cost TTS provider (browser or piper)."""
    configured = str(current_app.config.get("TTS_PROVIDER") or "browser").strip().lower()
    return "piper" if configured == "piper" else "browser"


def stt_provider() -> str:
    """Speech recognition is browser-only to guarantee ₹0 recurring cost."""
    return "browser"


def get_tts_provider(name: str | None = None) -> TextToSpeechProvider:
    selected = str(name or tts_provider()).strip().lower()
    if selected == "piper":
        return LocalPiperProvider()
    return BrowserSpeechSynthesisProvider()


def get_stt_provider(name: str | None = None) -> SpeechRecognitionProvider:
    # Unknown/legacy paid provider names are intentionally treated as browser-only.
    return BrowserSpeechRecognitionProvider()


def tts_configured() -> bool:
    return LocalPiperProvider().is_available()


def stt_configured() -> bool:
    # Browser recognition is available client-side; no server STT credential exists.
    return False


def speech_status() -> dict:
    """Credential-free capability snapshot for UI and developer settings."""
    piper = LocalPiperProvider()
    piper_info = piper.status()
    browser_tts = BrowserSpeechSynthesisProvider()
    browser_stt = BrowserSpeechRecognitionProvider()
    default_provider = "piper" if tts_provider() == "piper" and piper_info["available"] else "browser"
    return {
        "mode": "zero-cost",
        "zero_cost": True,
        "tts_provider": default_provider,
        "tts_server_enabled": bool(piper_info["available"]),
        "stt_provider": "browser",
        "stt_server_enabled": False,
        "paid_tts_enabled": False,
        "paid_stt_enabled": False,
        "piper": piper_info,
        "providers": [browser_tts.status(), browser_stt.status(), piper_info],
        "voices": piper_info["voices"],
        "browser_voice_note": (
            "Browser/device voices are detected dynamically at runtime. BizNova never assumes a Hindi male "
            "voice exists and never claims a voice sounds like a specific person."
        ),
        "note": ZERO_COST_NOTE,
    }


def synthesize_speech(
    text: str,
    *,
    language: str = "en-IN",
    voice_gender: str = "browser",
    speed: float = 1.0,
    pitch: float = 1.0,
    voice_id: str | None = None,
    provider: str | None = None,
    tenant_id: int | None = None,
    user_id: int | None = None,
) -> tuple[bytes, str]:
    """Synthesize offline with local Piper when available; otherwise direct the client to browser TTS.

    ``voice_gender`` is accepted only for backward-compatible call signatures and is
    not used to pick or impersonate any voice. Paid speech APIs are never called.
    """
    selected = get_tts_provider(provider)
    if isinstance(selected, LocalPiperProvider):
        return selected.synthesize(
            text,
            language=language,
            voice_id=voice_id,
            speed=_clamp(speed, 0.75, 1.5, 1.0),
            pitch=_clamp(pitch, 0.5, 1.5, 1.0),
        )
    # BrowserSpeechSynthesisProvider.synthesize always raises use_browser_tts.
    return selected.synthesize(
        text,
        language=language,
        voice_id=voice_id,
        speed=speed,
        pitch=pitch,
    )


def transcribe_audio(
    audio_bytes: bytes,
    *,
    content_type: str = "audio/webm",
    language: str = "auto",
    tenant_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Server-side STT is disabled; clients must use browser recognition or text input."""
    return get_stt_provider().transcribe(audio_bytes, content_type=content_type, language=language)
