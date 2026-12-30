"""Safely backfill ownership for legacy workflow versions.

Revision ID: 0009_backfill_workflow_version_owner
Revises: 0008_workflow_version_owner
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009_backfill_workflow_version_owner"
down_revision: Union[str, None] = "0008_workflow_version_owner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Older version rows did not record an owner. Attribute a legacy version
    # only when its matching execution history identifies exactly one owner.
    op.execute(sa.text(
        """
        UPDATE workflow_definition_versions
        SET owner_id = (
            SELECT MIN(executions.owner_id)
            FROM workflow_executions AS executions
            WHERE executions.workflow_name = workflow_definition_versions.name
              AND executions.workflow_version = workflow_definition_versions.version
              AND executions.owner_id IS NOT NULL
        )
        WHERE owner_id IS NULL
          AND (
            SELECT COUNT(DISTINCT executions.owner_id)
            FROM workflow_executions AS executions
            WHERE executions.workflow_name = workflow_definition_versions.name
              AND executions.workflow_version = workflow_definition_versions.version
              AND executions.owner_id IS NOT NULL
          ) = 1
        """
    ))


def downgrade() -> None:
    # Ownership may have been assigned before this migration. Reverting it
    # would erase valid ownership information, so the data backfill is kept.
    pass
