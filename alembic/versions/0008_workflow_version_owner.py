"""Scope workflow definition versions to their creating owner.

Revision ID: 0008_workflow_version_owner
Revises: 0007_workflow_versions
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_workflow_version_owner"
down_revision: Union[str, None] = "0007_workflow_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "workflow_definition_versions",
        sa.Column("owner_id", sa.String(length=255), nullable=True),
    )
    op.create_index(
        "ix_workflow_definition_versions_owner_id",
        "workflow_definition_versions",
        ["owner_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workflow_definition_versions_owner_id",
        table_name="workflow_definition_versions",
    )
    op.drop_column("workflow_definition_versions", "owner_id")
