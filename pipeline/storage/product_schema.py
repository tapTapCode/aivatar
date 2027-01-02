"""Additive product columns used by both database upgrade paths."""

import sqlalchemy as sa


def product_columns():
    return {
        "channels": [
            sa.Column("production_mode", sa.String(40), server_default="documentary_explainer", nullable=False),
            sa.Column("niche", sa.String(40), server_default="general", nullable=False),
            sa.Column("profile_version", sa.Integer(), server_default="1", nullable=False),
        ],
        "avatars": [
            sa.Column("likeness_consent_status", sa.String(16), server_default="pending", nullable=False),
            sa.Column("voice_consent_status", sa.String(16), server_default="pending", nullable=False),
            sa.Column("rights_json", sa.JSON(), server_default="{}", nullable=False),
        ],
        "assets": [sa.Column("rights_json", sa.JSON(), server_default="{}", nullable=False)],
        "credit_ledger": [
            sa.Column("bucket", sa.String(16), server_default="pack", nullable=False),
            sa.Column("entry_type", sa.String(16), server_default="legacy", nullable=False),
            sa.Column("expires_at", sa.DateTime()),
            sa.Column("grant_id", sa.String(36)),
        ],
    }


def profile_revision_columns():
    """Keep M2 definitions separate so downgrading M0 never drops M2 columns twice."""
    return {
        "channels": [sa.Column("revision", sa.Integer(), nullable=False, server_default="1")],
        "avatars": [
            sa.Column(name, sa.Integer(), nullable=False, server_default="1")
            for name in ("revision", "voice_epoch", "likeness_epoch")
        ],
    }
