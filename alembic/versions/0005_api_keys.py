"""Persist API key metadata and revocation state.

Revision ID: 0005_api_keys
Revises: 0004_approval_decided_by
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_api_keys"
down_revision: Union[str, None] = "0004_approval_decided_by"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("key_id", sa.String(length=16), primary_key=True),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("roles_json", sa.Text(), nullable=False),
        sa.Column("not_before", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("managed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("token_digest", name="uq_api_keys_token_digest"),
    )
    op.create_index("ix_api_keys_token_digest", "api_keys", ["token_digest"])
    op.create_index("ix_api_keys_subject", "api_keys", ["subject"])


def downgrade() -> None:
    op.drop_index("ix_api_keys_subject", table_name="api_keys")
    op.drop_index("ix_api_keys_token_digest", table_name="api_keys")
    op.drop_table("api_keys")
