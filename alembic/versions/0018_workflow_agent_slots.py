"""Add database-backed shared agent concurrency slots.

Revision ID: 0018_workflow_agent_slots
Revises: 0017_execution_cancel_requests
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0018_workflow_agent_slots"
down_revision: Union[str, None] = "0017_execution_cancel_requests"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_agent_slots",
        sa.Column("slot_number", sa.Integer(), primary_key=True),
        sa.Column("execution_id", sa.String(length=36), nullable=True),
        sa.Column("agent_id", sa.String(length=255), nullable=True),
        sa.Column("worker_id", sa.String(length=36), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_workflow_agent_slots_execution_id",
        "workflow_agent_slots",
        ["execution_id"],
    )
    op.create_index(
        "ix_workflow_agent_slots_worker_id",
        "workflow_agent_slots",
        ["worker_id"],
    )
    op.create_index(
        "ix_workflow_agent_slots_expires_at",
        "workflow_agent_slots",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_agent_slots_expires_at", table_name="workflow_agent_slots")
    op.drop_index("ix_workflow_agent_slots_worker_id", table_name="workflow_agent_slots")
    op.drop_index("ix_workflow_agent_slots_execution_id", table_name="workflow_agent_slots")
    op.drop_table("workflow_agent_slots")
