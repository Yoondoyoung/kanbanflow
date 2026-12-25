"""The ticket activity log: what changed, who changed it, and how to say so in plain words."""

from sqlmodel import Session, select

from app.labels import STATUS_LABELS, TYPE_LABELS
from app.models import Sprint, Ticket, TicketComment, TicketEvent, User

VALUE_MAX_LENGTH = 500
TIMELINE_LIMIT = 100
COMMENT_EXCERPT_LENGTH = 140
# What a requester follows; edits to the wording of a ticket are not progress.
_PROGRESS_FIELDS = ("status", "sprint_id", "assignee_id", "blocked_reason", "due_date")

# Long text is logged as edited, without copying it.
_UNQUOTED = {
    "description": "Edited the details",
    "resolution_notes": "Updated the outcome notes",
}
_IGNORED = {"meta"}
_NOUNS = {
    "type": "category",
    "priority": "priority",
    "story_points": "effort",
    "due_date": "due date",
}
# Log lines written before this table existed; the migration stores them already worded.
LEGACY_FIELD = "legacy"


def record_changes(session: Session, ticket: Ticket, actor: User | None, **changes) -> None:
    """Log each value that differs from the ticket's current one. Call before assigning them."""
    for field, new in changes.items():
        old = getattr(ticket, field)
        if field in _IGNORED or old == new:
            continue
        quoted = field not in _UNQUOTED
        session.add(
            TicketEvent(
                ticket_id=ticket.id,
                actor_id=actor.id if actor else None,
                field=field,
                old_value=_text(old) if quoted else None,
                new_value=_text(new) if quoted else None,
            )
        )


def _text(value) -> str | None:
    return None if value is None else str(value)[:VALUE_MAX_LENGTH]


def describe(event: TicketEvent, names: dict[str, str]) -> str:
    """One sentence for an event; `names` maps sprint and user ids to what people call them."""
    field, old, new = event.field, event.old_value, event.new_value
    if field == LEGACY_FIELD:
        return new or ""
    if field in _UNQUOTED:
        return _UNQUOTED[field]
    if field == "status":
        return f"Moved from {STATUS_LABELS.get(old, old)} to {STATUS_LABELS.get(new, new)}"
    if field == "sprint_id":
        return f"Scheduled into {names.get(new, 'a sprint')}" if new else "Moved to the backlog"
    if field == "assignee_id":
        return f"Assigned to {names.get(new, 'someone')}" if new else "Removed the owner"
    if field == "blocked_reason":
        return f"Marked blocked: {new}" if new else "Cleared the blocker"
    if field == "title":
        return f"Renamed from “{old}” to “{new}”"
    return f"Changed {_NOUNS.get(field, field)} from {_value(field, old)} to {_value(field, new)}"


def _value(field: str, value: str | None) -> str:
    if value is None:
        return "none"
    if field == "type":
        return TYPE_LABELS.get(value, value)
    return value.capitalize()


def names_for(session: Session, events: list[TicketEvent]) -> dict[str, str]:
    users = {event.actor_id for event in events if event.actor_id}
    sprints = set()
    for event in events:
        if event.field == "assignee_id" and event.new_value:
            users.add(event.new_value)
        if event.field == "sprint_id" and event.new_value:
            sprints.add(event.new_value)
    names = {}
    if users:
        names.update(session.exec(select(User.id, User.name).where(User.id.in_(users))).all())
    if sprints:
        names.update(
            session.exec(select(Sprint.id, Sprint.name).where(Sprint.id.in_(sprints))).all()
        )
    return names


def actor_name(event: TicketEvent, names: dict[str, str]) -> str:
    if event.field == LEGACY_FIELD:
        return "Earlier edit"
    # Pull requests are the only thing that changes a ticket without a signed-in user.
    return names.get(event.actor_id, "Someone") if event.actor_id else "GitHub"


def timeline(session: Session, ticket: Ticket) -> list[dict]:
    """Newest first, ending with the ticket's creation."""
    events = session.exec(
        select(TicketEvent)
        .where(TicketEvent.ticket_id == ticket.id)
        .order_by(TicketEvent.created_at.desc())
        .limit(TIMELINE_LIMIT)
    ).all()
    names = names_for(session, events)
    creator = session.get(User, ticket.creator_id)
    return [
        {
            "actor": actor_name(event, names),
            "text": describe(event, names),
            "at": event.created_at,
        }
        for event in events
    ] + [
        {
            "actor": creator.name,
            "text": "Created",
            "at": ticket.created_at,
        }
    ]


def latest_updates(session: Session, tickets: list[Ticket], viewer: User) -> dict[str, dict]:
    """The newest progress or comment on each ticket by anyone but the viewer."""
    ticket_ids = [ticket.id for ticket in tickets]
    if not ticket_ids:
        return {}
    # ponytail: reads every such row for a dashboard's worth of tickets (at most 25); use a
    # window function if tickets grow thousands of events.
    events = session.exec(
        select(TicketEvent)
        .where(
            TicketEvent.ticket_id.in_(ticket_ids),
            TicketEvent.field.in_(_PROGRESS_FIELDS),
            TicketEvent.actor_id.is_distinct_from(viewer.id),
        )
        .order_by(TicketEvent.created_at)
    ).all()
    newest = {event.ticket_id: event for event in events}
    names = names_for(session, list(newest.values()))
    updates = {
        ticket_id: {
            "actor": actor_name(event, names),
            "text": describe(event, names),
            "at": event.created_at,
        }
        for ticket_id, event in newest.items()
    }
    comments = session.exec(
        select(TicketComment, User.name)
        .join(User, User.id == TicketComment.author_id)
        .where(TicketComment.ticket_id.in_(ticket_ids), TicketComment.author_id != viewer.id)
        .order_by(TicketComment.created_at)
    ).all()
    for comment, author in comments:
        known = updates.get(comment.ticket_id)
        if known is None or known["at"] <= comment.created_at:
            body = " ".join(comment.body.split())
            if len(body) > COMMENT_EXCERPT_LENGTH:
                body = body[:COMMENT_EXCERPT_LENGTH].rstrip() + "…"
            updates[comment.ticket_id] = {
                "actor": author,
                "text": f"Commented: {body}",
                "at": comment.created_at,
            }
    return updates
