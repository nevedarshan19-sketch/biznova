"""Add BizNova Universal AI 3.0 tables (conversations, prefs, voice identity, usage).

Includes zero-cost voice assistant preferences (Marathi language, local TTS
provider, pitch and per-user assistant enable switch).

Revision ID: f3b8c2a1d4e9
Revises: e9a1c4d72b30
Create Date: 2026-12-29 23:20:00.000000

Purely additive migration. Preserves all existing tenants, users, sales,
purchases, expenses, payments, products, GST records and shop media unchanged.
"""
from alembic import op
import sqlalchemy as sa


revision = "f3b8c2a1d4e9"
down_revision = "e9a1c4d72b30"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "assistant_conversations",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=12), nullable=False, server_default="auto"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "language IN ('auto', 'en-IN', 'hi-IN', 'mr-IN', 'hi-Latn')",
            name="ck_assistant_conv_language",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_assistant_conversations_tenant_id", "assistant_conversations", ["tenant_id"])
    op.create_index("ix_assistant_conversations_user_id", "assistant_conversations", ["user_id"])
    op.create_index(
        "ix_assistant_conv_tenant_user_updated",
        "assistant_conversations",
        ["tenant_id", "user_id", "updated_at"],
    )

    op.create_table(
        "assistant_messages",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=12), nullable=True),
        sa.Column("source", sa.String(length=24), nullable=True),
        sa.Column("intent", sa.String(length=48), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant', 'tool')", name="ck_assistant_msg_role"),
        sa.ForeignKeyConstraint(["conversation_id"], ["assistant_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_assistant_messages_conversation_id", "assistant_messages", ["conversation_id"])
    op.create_index("ix_assistant_messages_tenant_id", "assistant_messages", ["tenant_id"])
    op.create_index("ix_assistant_messages_created_at", "assistant_messages", ["created_at"])

    op.create_table(
        "user_assistant_preferences",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(length=12), nullable=False, server_default="auto"),
        sa.Column("voice_gender", sa.String(length=12), nullable=False, server_default="browser"),
        sa.Column("voice_id", sa.String(length=80), nullable=True),
        sa.Column("voice_provider", sa.String(length=12), nullable=False, server_default="browser"),
        sa.Column("personality", sa.String(length=20), nullable=False, server_default="friendly"),
        sa.Column("speech_speed_bps", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("speech_pitch_bps", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("assistant_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("auto_speak", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("voice_verify_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("text_only", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "language IN ('auto', 'en-IN', 'hi-IN', 'mr-IN', 'hi-Latn')",
            name="ck_user_asst_pref_language",
        ),
        sa.CheckConstraint(
            "voice_gender IN ('male', 'female', 'browser')",
            name="ck_user_asst_pref_voice_gender",
        ),
        sa.CheckConstraint(
            "voice_provider IN ('browser', 'piper')",
            name="ck_user_asst_pref_voice_provider",
        ),
        sa.CheckConstraint(
            "speech_pitch_bps >= 50 AND speech_pitch_bps <= 150",
            name="ck_user_asst_pref_pitch",
        ),
        sa.CheckConstraint(
            "personality IN ('friendly', 'professional', 'calm', 'energetic')",
            name="ck_user_asst_pref_personality",
        ),
        sa.CheckConstraint(
            "speech_speed_bps >= 75 AND speech_speed_bps <= 150",
            name="ck_user_asst_pref_speed",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", name="uq_user_asst_pref_user"),
    )
    op.create_index("ix_user_assistant_preferences_tenant_id", "user_assistant_preferences", ["tenant_id"])
    op.create_index("ix_user_assistant_preferences_user_id", "user_assistant_preferences", ["user_id"])

    op.create_table(
        "voice_identities",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("template_encrypted", sa.Text(), nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("enrolled_at", sa.DateTime(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("sample_count >= 1 AND sample_count <= 10", name="ck_voice_identity_samples"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", name="uq_voice_identities_user"),
    )
    op.create_index("ix_voice_identities_tenant_id", "voice_identities", ["tenant_id"])
    op.create_index("ix_voice_identities_user_id", "voice_identities", ["user_id"])

    op.create_table(
        "voice_challenges",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("phrase", sa.String(length=200), nullable=False),
        sa.Column("nonce_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("purpose IN ('enroll', 'verify')", name="ck_voice_challenge_purpose"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("nonce_hash", name="uq_voice_challenges_nonce_hash"),
    )
    op.create_index("ix_voice_challenges_tenant_id", "voice_challenges", ["tenant_id"])
    op.create_index("ix_voice_challenges_user_id", "voice_challenges", ["user_id"])
    op.create_index("ix_voice_challenges_expires_at", "voice_challenges", ["expires_at"])

    op.create_table(
        "ai_usage_logs",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("units_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("units_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_microusd", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('llm', 'stt', 'tts', 'search', 'verify')", name="ck_ai_usage_kind"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_ai_usage_logs_tenant_id", "ai_usage_logs", ["tenant_id"])
    op.create_index("ix_ai_usage_logs_user_id", "ai_usage_logs", ["user_id"])
    op.create_index("ix_ai_usage_logs_kind", "ai_usage_logs", ["kind"])
    op.create_index("ix_ai_usage_logs_created_at", "ai_usage_logs", ["created_at"])
    op.create_index("ix_ai_usage_tenant_kind_created", "ai_usage_logs", ["tenant_id", "kind", "created_at"])


def downgrade():
    op.drop_index("ix_ai_usage_tenant_kind_created", table_name="ai_usage_logs")
    op.drop_index("ix_ai_usage_logs_created_at", table_name="ai_usage_logs")
    op.drop_index("ix_ai_usage_logs_kind", table_name="ai_usage_logs")
    op.drop_index("ix_ai_usage_logs_user_id", table_name="ai_usage_logs")
    op.drop_index("ix_ai_usage_logs_tenant_id", table_name="ai_usage_logs")
    op.drop_table("ai_usage_logs")

    op.drop_index("ix_voice_challenges_expires_at", table_name="voice_challenges")
    op.drop_index("ix_voice_challenges_user_id", table_name="voice_challenges")
    op.drop_index("ix_voice_challenges_tenant_id", table_name="voice_challenges")
    op.drop_table("voice_challenges")

    op.drop_index("ix_voice_identities_user_id", table_name="voice_identities")
    op.drop_index("ix_voice_identities_tenant_id", table_name="voice_identities")
    op.drop_table("voice_identities")

    op.drop_index("ix_user_assistant_preferences_user_id", table_name="user_assistant_preferences")
    op.drop_index("ix_user_assistant_preferences_tenant_id", table_name="user_assistant_preferences")
    op.drop_table("user_assistant_preferences")

    op.drop_index("ix_assistant_messages_created_at", table_name="assistant_messages")
    op.drop_index("ix_assistant_messages_tenant_id", table_name="assistant_messages")
    op.drop_index("ix_assistant_messages_conversation_id", table_name="assistant_messages")
    op.drop_table("assistant_messages")

    op.drop_index("ix_assistant_conv_tenant_user_updated", table_name="assistant_conversations")
    op.drop_index("ix_assistant_conversations_user_id", table_name="assistant_conversations")
    op.drop_index("ix_assistant_conversations_tenant_id", table_name="assistant_conversations")
    op.drop_table("assistant_conversations")
