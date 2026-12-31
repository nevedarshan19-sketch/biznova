# BizNova Speaker Verification Sidecar (Optional)

Standalone microservice providing `ECAPA-TDNN` speaker embeddings, basic VAD, and
liveness/anti-spoofing checks without adding PyTorch/ML overhead to BizNova's main
free-tier Flask container.

## Quick Run (Docker)
```bash
docker build -t biznova-voice-verifier .
docker run -p 8090:8090 -e VOICE_VERIFY_API_KEY="replace-with-random-secret" biznova-voice-verifier
```

## Connect to BizNova
Set on your BizNova backend environment:
```dotenv
VOICE_VERIFY_PROVIDER=http_sidecar
VOICE_VERIFY_URL=https://your-private-sidecar-url
VOICE_VERIFY_API_KEY=same-secret-as-above
VOICE_VERIFY_THRESHOLD=0.78
VOICE_VERIFY_UNCERTAIN_MIN=0.68
```

> **Note:** Speaker verification is probabilistic and adds personalized protection on top
> of authenticated sessions. For production anti-spoofing, attach an AASIST/RawNet2 detector
> inside `embed()` where `spoof_score` is computed.
