"""Add workflow execution owner identity."""

from alembic import op
import sqlalchemy as sa


revision = "0003_execution_owner"
down_revision = "0002_tool_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow_executions",
        sa.Column("owner_id", sa.String(length=255), nullable=True),
    )
    op.create_index(
        "ix_workflow_executions_owner_id",
        "workflow_executions",
        ["owner_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_executions_owner_id", table_name="workflow_executions")
    op.drop_column("workflow_executions", "owner_id")
