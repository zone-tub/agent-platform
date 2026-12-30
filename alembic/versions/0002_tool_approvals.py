"""Persist human tool approval requests and decisions.

Revision ID: 0002_tool_approvals
Revises: 0001_initial
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_tool_approvals"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tool_approvals",
        sa.Column("approval_id", sa.String(length=36), primary_key=True),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=255), nullable=False),
        sa.Column("tool_name", sa.String(length=255), nullable=False),
        sa.Column("arguments_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_tool_approvals_execution_id", "tool_approvals", ["execution_id"])
    op.create_index("ix_tool_approvals_status", "tool_approvals", ["status"])


def downgrade() -> None:
    op.drop_index("ix_tool_approvals_status", table_name="tool_approvals")
    op.drop_index("ix_tool_approvals_execution_id", table_name="tool_approvals")
    op.drop_table("tool_approvals")
