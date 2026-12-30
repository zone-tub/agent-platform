"""Add immutable workflow definition versions and run version references.

Revision ID: 0007_workflow_versions
Revises: 0006_api_key_events
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_workflow_versions"
down_revision: Union[str, None] = "0006_api_key_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_definition_versions",
        sa.Column("name", sa.String(length=255), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("definition_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column(
        "workflow_executions",
        sa.Column("workflow_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.alter_column("workflow_executions", "workflow_version", server_default=None)
    op.execute(sa.text(
        "INSERT INTO workflow_definition_versions (name, version, definition_json, created_at) "
        "SELECT name, 1, definition_json, updated_at FROM workflow_definitions"
    ))


def downgrade() -> None:
    op.drop_column("workflow_executions", "workflow_version")
    op.drop_table("workflow_definition_versions")
