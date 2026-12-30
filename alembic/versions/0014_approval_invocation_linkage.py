"""Link human approval decisions to exact tool invocation identities.

Revision ID: 0014_approval_invocation_linkage
Revises: 0013_tool_invocation_attempt_count
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0014_approval_invocation_linkage"
down_revision: Union[str, None] = "0013_tool_invocation_attempt_count"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tool_approvals") as batch_op:
        batch_op.add_column(sa.Column("call_index", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("arguments_fingerprint", sa.String(length=64), nullable=True))

    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.add_column(sa.Column("approval_id", sa.String(length=36), nullable=True))

    op.create_index(
        "ix_workflow_tool_invocations_approval_id",
        "workflow_tool_invocations",
        ["approval_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workflow_tool_invocations_approval_id",
        table_name="workflow_tool_invocations",
    )
    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.drop_column("approval_id")

    with op.batch_alter_table("tool_approvals") as batch_op:
        batch_op.drop_column("arguments_fingerprint")
        batch_op.drop_column("call_index")
