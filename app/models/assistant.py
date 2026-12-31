"""Additive models for BizNova Universal AI 3.0 (conversations, preferences, voice identity & usage)."""
from app.extensions import db
from app.models.base import utcnow

ASSISTANT_LANGUAGES = ("auto", "en-IN", "hi-IN", "mr-IN", "hi-Latn")
VOICE_GENDERS = ("male", "female", "browser")
VOICE_PROVIDERS = ("browser", "piper")
ASSISTANT_PERSONALITIES = ("friendly", "professional", "calm", "energetic")
MESSAGE_ROLES = ("user", "assistant", "tool")
USAGE_KINDS = ("llm", "stt", "tts", "search", "verify")
VOICE_CHALLENGE_PURPOSES = ("enroll", "verify")


class AssistantConversation(db.Model):
    __tablename__ = "assistant_conversations"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=True)
    summary = db.Column(db.Text, nullable=True)
    language = db.Column(db.String(12), nullable=False, default="auto", server_default="auto")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    messages = db.relationship(
        "AssistantMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="AssistantMessage.id.asc()",
    )

    __table_args__ = (
        db.CheckConstraint(
            "language IN ('auto', 'en-IN', 'hi-IN', 'mr-IN', 'hi-Latn')",
            name="ck_assistant_conv_language",
        ),
        db.Index("ix_assistant_conv_tenant_user_updated", "tenant_id", "user_id", "updated_at"),
    )


class AssistantMessage(db.Model):
    __tablename__ = "assistant_messages"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey("assistant_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(16), nullable=False)
    content = db.Column(db.Text, nullable=False)
    language = db.Column(db.String(12), nullable=True)
    source = db.Column(db.String(24), nullable=True)
    intent = db.Column(db.String(48), nullable=True)
    tokens_in = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    tokens_out = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    conversation = db.relationship("AssistantConversation", back_populates="messages")

    __table_args__ = (
        db.CheckConstraint("role IN ('user', 'assistant', 'tool')", name="ck_assistant_msg_role"),
    )


class UserAssistantPreference(db.Model):
    __tablename__ = "user_assistant_preferences"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    language = db.Column(db.String(12), nullable=False, default="auto", server_default="auto")
    voice_gender = db.Column(db.String(12), nullable=False, default="browser", server_default="browser")
    voice_id = db.Column(db.String(80), nullable=True)
    voice_provider = db.Column(db.String(12), nullable=False, default="browser", server_default="browser")
    personality = db.Column(db.String(20), nullable=False, default="friendly", server_default="friendly")
    speech_speed_bps = db.Column(db.Integer, nullable=False, default=100, server_default="100")
    speech_pitch_bps = db.Column(db.Integer, nullable=False, default=100, server_default="100")
    assistant_enabled = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    auto_speak = db.Column(db.Boolean, nullable=False, default=True, server_default="1")
    voice_verify_enabled = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    text_only = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint(
            "language IN ('auto', 'en-IN', 'hi-IN', 'mr-IN', 'hi-Latn')",
            name="ck_user_asst_pref_language",
        ),
        db.CheckConstraint(
            "voice_gender IN ('male', 'female', 'browser')",
            name="ck_user_asst_pref_voice_gender",
        ),
        db.CheckConstraint(
            "voice_provider IN ('browser', 'piper')",
            name="ck_user_asst_pref_voice_provider",
        ),
        db.CheckConstraint(
            "speech_pitch_bps >= 50 AND speech_pitch_bps <= 150",
            name="ck_user_asst_pref_pitch",
        ),
        db.CheckConstraint(
            "personality IN ('friendly', 'professional', 'calm', 'energetic')",
            name="ck_user_asst_pref_personality",
        ),
        db.CheckConstraint(
            "speech_speed_bps >= 75 AND speech_speed_bps <= 150",
            name="ck_user_asst_pref_speed",
        ),
    )

    def to_dict(self) -> dict:
        return {
            "language": self.language,
            "voice_gender": self.voice_gender,
            "voice_id": self.voice_id or "",
            "voice_provider": self.voice_provider or "browser",
            "personality": self.personality,
            "speech_speed": round(self.speech_speed_bps / 100.0, 2),
            "speech_speed_bps": self.speech_speed_bps,
            "speech_pitch": round(self.speech_pitch_bps / 100.0, 2),
            "speech_pitch_bps": self.speech_pitch_bps,
            "assistant_enabled": bool(self.assistant_enabled),
            "auto_speak": bool(self.auto_speak),
            "voice_verify_enabled": bool(self.voice_verify_enabled),
            "text_only": bool(self.text_only),
        }


class VoiceIdentity(db.Model):
    """Encrypted speaker-verification embedding bound to one owner account.

    Raw audio is NEVER stored here or on disk. ``template_encrypted`` holds a
    Fernet-encrypted JSON vector produced by the configured verifier backend.
    """

    __tablename__ = "voice_identities"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    model_version = db.Column(db.String(64), nullable=False)
    template_encrypted = db.Column(db.Text, nullable=False)
    sample_count = db.Column(db.Integer, nullable=False, default=3, server_default="3")
    enrolled_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    last_verified_at = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.CheckConstraint("sample_count >= 1 AND sample_count <= 10", name="ck_voice_identity_samples"),
    )

    def public_summary(self) -> dict:
        return {
            "enrolled": True,
            "model_version": self.model_version,
            "sample_count": self.sample_count,
            "enrolled_at": self.enrolled_at.isoformat() if self.enrolled_at else None,
            "last_verified_at": self.last_verified_at.isoformat() if self.last_verified_at else None,
        }


class VoiceChallenge(db.Model):
    """Short-lived randomized spoken challenge phrase for replay/liveness defense."""

    __tablename__ = "voice_challenges"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    purpose = db.Column(db.String(16), nullable=False)
    phrase = db.Column(db.String(200), nullable=False)
    nonce_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        db.CheckConstraint("purpose IN ('enroll', 'verify')", name="ck_voice_challenge_purpose"),
    )


class AIUsageLog(db.Model):
    """Per-request AI/speech metering without storing prompts, transcripts or audio."""

    __tablename__ = "ai_usage_logs"

    id = db.Column(db.Integer, primary_key=True)
    tenant_id = db.Column(db.Integer, db.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    kind = db.Column(db.String(16), nullable=False, index=True)
    provider = db.Column(db.String(32), nullable=False)
    model = db.Column(db.String(64), nullable=True)
    units_in = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    units_out = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    estimated_cost_microusd = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    __table_args__ = (
        db.CheckConstraint("kind IN ('llm', 'stt', 'tts', 'search', 'verify')", name="ck_ai_usage_kind"),
        db.Index("ix_ai_usage_tenant_kind_created", "tenant_id", "kind", "created_at"),
    )
