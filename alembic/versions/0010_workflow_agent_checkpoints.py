"""Persist successful per-agent workflow checkpoints.

Revision ID: 0010_workflow_agent_checkpoints
Revises: 0009_backfill_workflow_version_owner
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010_workflow_agent_checkpoints"
down_revision: Union[str, None] = "0009_backfill_workflow_version_owner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_agent_checkpoints",
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=255), nullable=False),
        sa.Column("output_json", sa.Text(), nullable=False),
        sa.Column("usage_json", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("execution_id", "agent_id"),
    )


def downgrade() -> None:
    op.drop_table("workflow_agent_checkpoints")
