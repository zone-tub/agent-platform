"""Add durable cross-process workflow cancellation requests.

Revision ID: 0017_execution_cancel_requests
Revises: 0016_workflow_execution_leases
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0017_execution_cancel_requests"
down_revision: Union[str, None] = "0016_workflow_execution_leases"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.add_column(
            sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("workflow_executions") as batch_op:
        batch_op.drop_column("cancel_requested_at")
