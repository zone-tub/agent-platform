"""Persist explicit tool contract fingerprints for safe recovery.

Revision ID: 0015_tool_contract_fingerprint
Revises: 0014_approval_invocation_linkage
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0015_tool_contract_fingerprint"
down_revision: Union[str, None] = "0014_approval_invocation_linkage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.add_column(
            sa.Column("tool_contract_fingerprint", sa.String(length=64), nullable=True)
        )


def downgrade() -> None:
    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.drop_column("tool_contract_fingerprint")
