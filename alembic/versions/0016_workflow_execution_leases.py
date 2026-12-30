"""Add durable workflow execution worker leases.

Revision ID: 0016_workflow_execution_leases
Revises: 0015_tool_contract_fingerprint
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0016_workflow_execution_leases"
down_revision: Union[str, None] = "0015_tool_contract_fingerprint"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_execution_leases",
        sa.Column("execution_id", sa.String(length=36), primary_key=True),
        sa.Column("worker_id", sa.String(length=36), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_workflow_execution_leases_worker_id",
        "workflow_execution_leases",
        ["worker_id"],
    )
    op.create_index(
        "ix_workflow_execution_leases_expires_at",
        "workflow_execution_leases",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workflow_execution_leases_expires_at",
        table_name="workflow_execution_leases",
    )
    op.drop_index(
        "ix_workflow_execution_leases_worker_id",
        table_name="workflow_execution_leases",
    )
    op.drop_table("workflow_execution_leases")
