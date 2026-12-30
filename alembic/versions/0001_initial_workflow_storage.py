"""Create workflow persistence tables.

Revision ID: 0001_initial
Revises:
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_definitions",
        sa.Column("name", sa.String(length=255), primary_key=True),
        sa.Column("definition_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "workflow_executions",
        sa.Column("execution_id", sa.String(length=36), primary_key=True),
        sa.Column("workflow_name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("definition_json", sa.Text(), nullable=False),
        sa.Column("results_json", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_workflow_executions_workflow_name", "workflow_executions", ["workflow_name"])
    op.create_index("ix_workflow_executions_status", "workflow_executions", ["status"])
    op.create_table(
        "workflow_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workflow_id", sa.String(length=36), nullable=True),
        sa.Column("agent_id", sa.String(length=255), nullable=True),
        sa.Column("data_json", sa.Text(), nullable=False),
    )
    op.create_index("ix_workflow_events_execution_id", "workflow_events", ["execution_id"])


def downgrade() -> None:
    op.drop_index("ix_workflow_events_execution_id", table_name="workflow_events")
    op.drop_table("workflow_events")
    op.drop_index("ix_workflow_executions_status", table_name="workflow_executions")
    op.drop_index("ix_workflow_executions_workflow_name", table_name="workflow_executions")
    op.drop_table("workflow_executions")
    op.drop_table("workflow_definitions")
