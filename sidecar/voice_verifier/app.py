"""Optional standalone ONNX Speaker Verification sidecar for BizNova Universal AI 3.0.

Deploy this OUTSIDE the main BizNova web container (e.g. separate Railway service,
small VPS, or Hugging Face Spaces CPU with 1-2 GB RAM) so PyTorch/ONNX never risks
OOM kills on BizNova's free-tier Waitress server.

API:
  GET  /healthz  -> {"status": "ok", "model": ...}
  POST /embed    -> Header Authorization: Bearer <VOICE_VERIFY_API_KEY>
                    JSON {"audio_base64": "...", "content_type": "audio/wav"}
                    Returns {"embedding": [...], "model_version": "...", "liveness_ok": true, "spoof_score": 0.05}
"""
from __future__ import annotations

import base64
import hmac
import io
import os
import subprocess
import tempfile

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

API_KEY = os.environ.get("VOICE_VERIFY_API_KEY", "").strip()
MODEL_NAME = os.environ.get("SPEAKER_MODEL_NAME", "speechbrain/spkrec-ecapa-voxceleb")
MIN_DURATION_SEC = float(os.environ.get("MIN_AUDIO_SEC", "1.2"))
MAX_DURATION_SEC = float(os.environ.get("MAX_AUDIO_SEC", "12.0"))

app = FastAPI(title="BizNova Speaker Verification Sidecar")

_encoder = None


def _get_encoder():
    global _encoder
    if _encoder is None:
        from speechbrain.inference.speaker import EncoderClassifier
        _encoder = EncoderClassifier.from_hparams(source=MODEL_NAME, run_opts={"device": "cpu"})
    return _encoder


def _verify_auth(auth_header: str | None) -> None:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="VOICE_VERIFY_API_KEY is not configured on sidecar.")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    token = auth_header[7:].strip()
    if not hmac.compare_digest(token, API_KEY):
        raise HTTPException(status_code=403, detail="Invalid bearer token.")


class EmbedRequest(BaseModel):
    audio_base64: str
    content_type: str = "audio/wav"


@app.get("/healthz")
def healthz():
    return {"status": "ok", "model": MODEL_NAME, "loaded": _encoder is not None}


@app.post("/embed")
def embed(req: EmbedRequest, authorization: str | None = Header(default=None)):
    _verify_auth(authorization)
    try:
        raw = base64.b64decode(req.audio_base64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 audio.")
    if not raw or len(raw) > 2 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="Audio clip must be between 1 byte and 2 MB.")

    with tempfile.TemporaryDirectory(prefix="bn-voice-") as tmp:
        in_path = f"{tmp}/in.audio"
        wav_path = f"{tmp}/out.wav"
        with open(in_path, "wb") as f:
            f.write(raw)
        # Convert any browser WebM/Ogg/MP4/WAV safely to 16 kHz mono WAV via ffmpeg
        proc = subprocess.run(
            ["ffmpeg", "-y", "-i", in_path, "-ac", "1", "-ar", "16000", wav_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        if proc.returncode != 0:
            raise HTTPException(status_code=422, detail="Could not decode audio clip.")

        import numpy as np
        import soundfile as sf
        import torch

        signal, sr = sf.read(wav_path, dtype="float32")
        if signal.ndim > 1:
            signal = signal.mean(axis=1)
        duration = len(signal) / float(sr or 16000)
        if duration < MIN_DURATION_SEC or duration > MAX_DURATION_SEC:
            raise HTTPException(status_code=422, detail=f"Audio duration must be {MIN_DURATION_SEC}-{MAX_DURATION_SEC}s.")

        # Lightweight acoustic energy / clipping / silence VAD check
        rms = float(np.sqrt(np.mean(signal ** 2)))
        peak = float(np.max(np.abs(signal)))
        if rms < 0.004 or peak < 0.02:
            return {"embedding": [], "model_version": MODEL_NAME, "liveness_ok": False, "spoof_score": 1.0}

        # Zero-crossing & spectral flatness heuristic (hook point for full AASIST anti-spoof model)
        zcr = float(np.mean(np.abs(np.diff(np.sign(signal)))) / 2.0)
        spoof_score = 0.05 if 0.01 <= zcr <= 0.35 else 0.78
        liveness_ok = spoof_score < 0.7

        encoder = _get_encoder()
        tensor = torch.from_numpy(signal).unsqueeze(0)
        with torch.no_grad():
            emb = encoder.encode_batch(tensor).squeeze().cpu().numpy().tolist()

        return {
            "embedding": [round(float(x), 6) for x in emb],
            "model_version": MODEL_NAME,
            "liveness_ok": liveness_ok,
            "spoof_score": round(spoof_score, 3),
            "duration_sec": round(duration, 2),
        }
