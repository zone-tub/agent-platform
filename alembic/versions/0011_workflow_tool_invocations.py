"""Persist individual tool invocation lifecycle records.

Revision ID: 0011_workflow_tool_invocations
Revises: 0010_workflow_agent_checkpoints
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0011_workflow_tool_invocations"
down_revision: Union[str, None] = "0010_workflow_agent_checkpoints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_tool_invocations",
        sa.Column("invocation_id", sa.String(length=36), nullable=False),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=255), nullable=False),
        sa.Column("call_index", sa.Integer(), nullable=False),
        sa.Column("tool_name", sa.String(length=255), nullable=False),
        sa.Column("arguments_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("output_json", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('prepared', 'running', 'succeeded', 'failed')",
            name="ck_workflow_tool_invocation_status",
        ),
        sa.PrimaryKeyConstraint("invocation_id"),
        sa.UniqueConstraint(
            "execution_id", "agent_id", "call_index",
            name="uq_workflow_tool_invocation_position",
        ),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        "ix_workflow_tool_invocations_execution_id",
        "workflow_tool_invocations",
        ["execution_id"],
    )
    op.create_index(
        "ix_workflow_tool_invocations_status",
        "workflow_tool_invocations",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workflow_tool_invocations_status",
        table_name="workflow_tool_invocations",
    )
    op.drop_index(
        "ix_workflow_tool_invocations_execution_id",
        table_name="workflow_tool_invocations",
    )
    op.drop_table("workflow_tool_invocations")
