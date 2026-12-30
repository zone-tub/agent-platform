"""Track attempts made under a tool idempotency contract.

Revision ID: 0013_tool_invocation_attempt_count
Revises: 0012_workflow_agent_transcripts
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0013_tool_invocation_attempt_count"
down_revision: Union[str, None] = "0012_workflow_agent_transcripts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.add_column(
            sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.create_check_constraint(
            "ck_workflow_tool_invocation_attempt_count",
            "attempt_count >= 0",
        )


def downgrade() -> None:
    with op.batch_alter_table("workflow_tool_invocations") as batch_op:
        batch_op.drop_constraint(
            "ck_workflow_tool_invocation_attempt_count", type_="check"
        )
        batch_op.drop_column("attempt_count")
