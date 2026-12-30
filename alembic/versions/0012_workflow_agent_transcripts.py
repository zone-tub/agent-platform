"""Persist per-agent model and tool conversation transcripts.

Revision ID: 0012_workflow_agent_transcripts
Revises: 0011_workflow_tool_invocations
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0012_workflow_agent_transcripts"
down_revision: Union[str, None] = "0011_workflow_tool_invocations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_agent_transcripts",
        sa.Column("transcript_id", sa.String(length=36), nullable=False),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("agent_id", sa.String(length=255), nullable=False),
        sa.Column("attempt_index", sa.Integer(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("message_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "attempt_index >= 0 AND sequence >= 0",
            name="ck_workflow_agent_transcript_position",
        ),
        sa.PrimaryKeyConstraint("transcript_id"),
        sa.UniqueConstraint(
            "execution_id", "agent_id", "attempt_index", "sequence",
            name="uq_workflow_agent_transcript_position",
        ),
    )
    op.create_index(
        "ix_workflow_agent_transcripts_execution_id",
        "workflow_agent_transcripts",
        ["execution_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_workflow_agent_transcripts_execution_id",
        table_name="workflow_agent_transcripts",
    )
    op.drop_table("workflow_agent_transcripts")
