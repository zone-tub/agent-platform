"""Add durable API-key administration audit events.

Revision ID: 0006_api_key_events
Revises: 0005_api_keys
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_api_key_events"
down_revision: Union[str, None] = "0005_api_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_key_events",
        sa.Column("event_id", sa.String(length=32), primary_key=True),
        sa.Column("key_id", sa.String(length=16), nullable=False),
        sa.Column("actor_subject", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("details_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_api_key_events_key_id", "api_key_events", ["key_id"])


def downgrade() -> None:
    op.drop_index("ix_api_key_events_key_id", table_name="api_key_events")
    op.drop_table("api_key_events")
