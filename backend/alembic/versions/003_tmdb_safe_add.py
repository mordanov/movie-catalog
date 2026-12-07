"""persist normalized TMDB identities and integration idempotency

Revision ID: 003tmdbsafeadd
Revises: 002trailer
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "003tmdbsafeadd"
down_revision: str | None = "002trailer"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("media", sa.Column("origin", sa.String(64), nullable=True))
    op.add_column(
        "media", sa.Column("initiating_member_id", sa.String(255), nullable=True)
    )
    op.create_table(
        "media_provider_identities",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("media_type", sa.String(8), nullable=False),
        sa.Column("external_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "media_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("media.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "provider", "media_type", "external_id", name="uq_media_provider_identity"
        ),
    )
    op.create_table(
        "idempotency_requests",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False
        ),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "media_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("media.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "service", "idempotency_key", name="uq_idempotency_service_key"
        ),
    )


def downgrade() -> None:
    op.drop_table("idempotency_requests")
    op.drop_table("media_provider_identities")
    op.drop_column("media", "initiating_member_id")
    op.drop_column("media", "origin")
