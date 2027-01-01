"""track when a sprint started and which tickets joined later

Revision ID: c5e80f1d93a4
Revises: 9d41b6e02c7f
"""

import sqlalchemy as sa

from alembic import op

revision = "c5e80f1d93a4"
down_revision = "9d41b6e02c7f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unknown for sprints already started, so nothing in them is called a late addition.
    op.add_column("sprint", sa.Column("started_at", sa.DateTime(), nullable=True))
    op.add_column(
        "sprint_ticket_history",
        sa.Column("added_after_start", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("sprint_ticket_history", "added_after_start")
    op.drop_column("sprint", "started_at")
