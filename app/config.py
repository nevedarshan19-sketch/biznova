import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _database_uri() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        demo = os.environ.get("DEMO_MODE", "false").lower() == "true"
        return f"sqlite:///{BASE_DIR / 'instance' / ('biznova_demo.sqlite' if demo else 'biznova.sqlite')}"
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def engine_options(database_uri: str) -> dict:
    """Explicit connection pool limits suited to a small free-tier deployment."""
    if database_uri.startswith("sqlite:"):
        return {"connect_args": {"timeout": 15, "check_same_thread": False}}
    return {
        "pool_pre_ping": True,
        "pool_recycle": 240,
        "pool_size": 4,
        "max_overflow": 4,
        "pool_timeout": 10,
        "pool_use_lifo": True,
        "connect_args": {"connect_timeout": 10},
    }


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    DEMO_MODE = os.environ.get("DEMO_MODE", "false").lower() == "true"
    ALLOW_SIGNUP = os.environ.get("ALLOW_SIGNUP", "true").lower() == "true"
    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = engine_options(SQLALCHEMY_DATABASE_URI)
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024  # upload limit; ordinary forms enforce 1 MiB in create_app
    MAX_FORM_PARTS = 600
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
    SESSION_IDLE_TIMEOUT = timedelta(hours=8)
    SESSION_REFRESH_EACH_REQUEST = False
    WTF_CSRF_TIME_LIMIT = 8 * 60 * 60
    SQLITE_BUSY_TIMEOUT_MS = 15000
    LOGIN_MAX_ATTEMPTS = int(os.environ.get("LOGIN_MAX_ATTEMPTS", "5"))
    LOGIN_WINDOW_SECONDS = int(os.environ.get("LOGIN_WINDOW_SECONDS", "600"))
    LOGIN_ACCOUNT_MAX_ATTEMPTS = int(os.environ.get("LOGIN_ACCOUNT_MAX_ATTEMPTS", "10"))
    MFA_PENDING_SECONDS = int(os.environ.get("MFA_PENDING_SECONDS", "300"))
    MFA_MAX_ATTEMPTS = int(os.environ.get("MFA_MAX_ATTEMPTS", "5"))
    MFA_WINDOW_SECONDS = int(os.environ.get("MFA_WINDOW_SECONDS", "300"))
    SIGNUP_MAX_ATTEMPTS = int(os.environ.get("SIGNUP_MAX_ATTEMPTS", "10"))
    SIGNUP_WINDOW_SECONDS = int(os.environ.get("SIGNUP_WINDOW_SECONDS", "3600"))
    RATE_LIMIT_BACKEND = os.environ.get("RATE_LIMIT_BACKEND", "db")
    CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "")
    PROXY_FIX_HOPS = int(os.environ.get("PROXY_FIX_HOPS", "0"))
    CREDENTIAL_ENCRYPTION_KEY = os.environ.get("CREDENTIAL_ENCRYPTION_KEY", "")
    # Payment provider (Razorpay-compatible) and object storage are configured per workspace;
    # environment defaults below allow a single-tenant deployment to supply them globally.
    RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
    RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
    RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    RAZORPAY_API_BASE = os.environ.get("RAZORPAY_API_BASE", "https://api.razorpay.com/v1")
    # --- Commercial 1.0 SaaS billing (separate from customer invoice payments) ---
    # Leave the billing keys blank until the owner supplies merchant credentials and
    # approves test-mode verification. Never put live keys in source control.
    BILLING_RAZORPAY_KEY_ID = os.environ.get("BILLING_RAZORPAY_KEY_ID", "")
    BILLING_RAZORPAY_KEY_SECRET = os.environ.get("BILLING_RAZORPAY_KEY_SECRET", "")
    BILLING_RAZORPAY_WEBHOOK_SECRET = os.environ.get("BILLING_RAZORPAY_WEBHOOK_SECRET", "")
    BILLING_RAZORPAY_API_BASE = os.environ.get("BILLING_RAZORPAY_API_BASE", "https://api.razorpay.com/v1")
    TRIAL_DAYS = int(os.environ.get("TRIAL_DAYS", "60"))
    UPLOAD_STORAGE = os.environ.get("UPLOAD_STORAGE", "local")
    UPLOAD_DIR = os.environ.get("UPLOAD_DIR", str(BASE_DIR / "instance" / "uploads"))
    AI_PROVIDER_URL = os.environ.get("AI_PROVIDER_URL", "")
    AI_PROVIDER_API_KEY = os.environ.get("AI_PROVIDER_API_KEY", "")
    # --- Optional AI business assistant (server-side only; never exposed to templates) ---
    AI_ASSISTANT_ENABLED = (
        os.environ.get("AI_ENABLED", os.environ.get("AI_ASSISTANT_ENABLED", "true")).lower() == "true"
    )
    AI_PROVIDER = (os.environ.get("AI_PROVIDER") or "gemini").strip().lower()
    AI_API_KEY = (os.environ.get("AI_API_KEY") or os.environ.get("AI_PROVIDER_API_KEY") or "").strip()
    AI_MODEL = (os.environ.get("AI_MODEL") or ("gemini-2.5-flash" if AI_PROVIDER == "gemini" else "gpt-4o-mini")).strip()
    AI_BASE_URL = (os.environ.get("AI_BASE_URL") or os.environ.get("AI_PROVIDER_URL") or "").strip()
    AI_TEMPERATURE = float(os.environ.get("AI_TEMPERATURE", "0.4"))
    AI_MAX_TOKENS = int(os.environ.get("AI_MAX_TOKENS", "1024"))
    AI_TIMEOUT_SECONDS = int(os.environ.get("AI_TIMEOUT_SECONDS", "25"))
    AI_STREAMING_ENABLED = os.environ.get("AI_STREAMING_ENABLED", "true").lower() == "true"
    AI_HISTORY_RETENTION_DAYS = int(os.environ.get("AI_HISTORY_RETENTION_DAYS", "30"))
    AI_DAILY_TOKEN_BUDGET = int(os.environ.get("AI_DAILY_TOKEN_BUDGET", "250000"))
    ASSISTANT_RATE_LIMIT = int(os.environ.get("ASSISTANT_RATE_LIMIT", "30"))
    ASSISTANT_RATE_WINDOW_SECONDS = int(os.environ.get("ASSISTANT_RATE_WINDOW_SECONDS", "60"))
    # --- Optional live web search (none | tavily | brave) ---
    AI_SEARCH_PROVIDER = (os.environ.get("AI_SEARCH_PROVIDER") or "none").strip().lower()
    AI_SEARCH_API_KEY = (os.environ.get("AI_SEARCH_API_KEY") or "").strip()
    # --- Zero-cost multilingual speech (₹0 recurring; no paid speech API paths) ---
    # STT is browser Web Speech API only. TTS is browser SpeechSynthesis, with an
    # optional offline Piper binary + local voice models (never auto-downloaded).
    STT_PROVIDER = "browser"
    TTS_PROVIDER = (os.environ.get("TTS_PROVIDER") or "browser").strip().lower()
    PIPER_BINARY = (os.environ.get("PIPER_BINARY") or "piper").strip()
    PIPER_MODEL_DIR = (os.environ.get("PIPER_MODEL_DIR") or "").strip()
    PIPER_DEFAULT_VOICE = (os.environ.get("PIPER_DEFAULT_VOICE") or "").strip()
    PIPER_TIMEOUT_SECONDS = int(os.environ.get("PIPER_TIMEOUT_SECONDS", "30"))
    # --- Optional owner speaker verification sidecar (disabled | http_sidecar) ---
    VOICE_VERIFY_PROVIDER = (os.environ.get("VOICE_VERIFY_PROVIDER") or "disabled").strip().lower()
    VOICE_VERIFY_URL = (os.environ.get("VOICE_VERIFY_URL") or "").strip()
    VOICE_VERIFY_API_KEY = (os.environ.get("VOICE_VERIFY_API_KEY") or "").strip()
    VOICE_VERIFY_THRESHOLD = float(os.environ.get("VOICE_VERIFY_THRESHOLD", "0.78"))
    VOICE_VERIFY_UNCERTAIN_MIN = float(os.environ.get("VOICE_VERIFY_UNCERTAIN_MIN", "0.68"))
    VOICE_VERIFY_MAX_ATTEMPTS = int(os.environ.get("VOICE_VERIFY_MAX_ATTEMPTS", "5"))
    VOICE_VERIFY_WINDOW_SECONDS = int(os.environ.get("VOICE_VERIFY_WINDOW_SECONDS", "300"))
    VOICE_STEP_UP_SECONDS = int(os.environ.get("VOICE_STEP_UP_SECONDS", "600"))
    DEBUG = False


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret-key-not-for-production"
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    DEMO_MODE = False
    SESSION_COOKIE_SECURE = False


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True


CONFIGS = {"development": Config, "testing": TestingConfig, "production": ProductionConfig}


def get_config(name=None):
    key = name or os.environ.get("BIZNOVA_ENV", "development")
    if key not in CONFIGS:
        raise RuntimeError("BIZNOVA_ENV must be development, testing or production.")
    return CONFIGS[key]
