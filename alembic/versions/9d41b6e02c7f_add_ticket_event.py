"""add ticket event log and move the old one out of ticket.meta

Revision ID: 9d41b6e02c7f
Revises: e5c1a7d3b902
"""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
import sqlmodel

from alembic import op

revision = "9d41b6e02c7f"
down_revision = "e5c1a7d3b902"
branch_labels = None
depends_on = None

STRING = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    event = op.create_table(
        "ticket_event",
        sa.Column("id", STRING(), nullable=False),
        sa.Column("ticket_id", STRING(), nullable=False),
        sa.Column("actor_id", STRING(), nullable=True),
        sa.Column("field", STRING(length=30), nullable=False),
        sa.Column("old_value", STRING(length=500), nullable=True),
        sa.Column("new_value", STRING(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["ticket_id"], ["ticket.id"]),
        sa.ForeignKeyConstraint(["actor_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ticket_event_ticket_id", "ticket_event", ["ticket_id"])

    ticket = sa.table("ticket", sa.column("id"), sa.column("meta", sa.JSON))
    connection = op.get_bind()
    for ticket_id, meta in connection.execute(sa.select(ticket.c.id, ticket.c.meta)).all():
        if not isinstance(meta, dict) or not isinstance(meta.get("activity"), list):
            continue
        rows = [row for entry in meta["activity"] if (row := _legacy_row(ticket_id, entry))]
        if len(rows) != len(meta["activity"]):
            continue  # not written by the web form; leave the caller's own data alone
        if rows:
            op.bulk_insert(event, rows)
        meta = {key: value for key, value in meta.items() if key != "activity"}
        connection.execute(ticket.update().where(ticket.c.id == ticket_id).values(meta=meta))


def _legacy_row(ticket_id: str, entry: object) -> dict | None:
    try:
        at = datetime.fromisoformat(entry["at"])
        summary = f"{entry['summary']} ({entry['actor']})"
    except (KeyError, TypeError, ValueError):
        return None
    if at.tzinfo is not None:
        at = at.astimezone(UTC).replace(tzinfo=None)
    return {
        "id": str(uuid.uuid4()),
        "ticket_id": ticket_id,
        "field": "legacy",
        "new_value": summary[:500],
        "created_at": at,
    }


def downgrade() -> None:
    op.drop_index("ix_ticket_event_ticket_id", table_name="ticket_event")
    op.drop_table("ticket_event")
