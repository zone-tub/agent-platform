"""Record the authenticated actor for approval decisions."""

from alembic import op
import sqlalchemy as sa


revision = "0004_approval_decided_by"
down_revision = "0003_execution_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tool_approvals",
        sa.Column("decided_by", sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tool_approvals", "decided_by")
