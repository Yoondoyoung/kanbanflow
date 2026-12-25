"""What a board card says about a ticket beyond its own fields."""

from datetime import date

from sqlmodel import Session, select

from app.models import (
    GitHubArtifact,
    GitHubArtifactKind,
    GitHubArtifactState,
    GitHubCIState,
    GitHubReviewState,
    ProjectGitHubRepository,
    Sprint,
    Ticket,
    TicketGitLink,
    TicketStatus,
    User,
)
from app.services import tickets_added_after_start

OVERDUE = "Overdue"
STALE_ROLLOVERS = 2
STALE_DAYS = 14

_REVIEW_SIGNALS = {
    GitHubReviewState.APPROVED: "Approved",
    GitHubReviewState.CHANGES_REQUESTED: "Changes requested",
}


def risk_reasons(ticket: Ticket, today: date) -> list[str]:
    """Why an open ticket is at risk; empty when it is not."""
    if ticket.status is TicketStatus.DONE:
        return []
    reasons = []
    if ticket.blocked_reason:
        reasons.append(f"Blocked: {ticket.blocked_reason}")
    if ticket.due_date is not None and ticket.due_date < today:
        reasons.append(OVERDUE)
    if ticket.rollover_count >= STALE_ROLLOVERS:
        reasons.append(f"Rolled over {ticket.rollover_count}×")
    if (ticket.delayed_days or 0) >= STALE_DAYS:
        reasons.append(f"{ticket.delayed_days} days late")
    return reasons


def _review_signals(session: Session, ticket_ids: list[str]) -> dict[str, list[dict]]:
    signals: dict[str, list[dict]] = {}
    rows = session.exec(
        select(TicketGitLink.ticket_id, GitHubArtifact.review_state, GitHubArtifact.ci_state)
        .join(GitHubArtifact, GitHubArtifact.id == TicketGitLink.artifact_id)
        .join(
            ProjectGitHubRepository,
            ProjectGitHubRepository.id == GitHubArtifact.repository_connection_id,
        )
        .where(
            TicketGitLink.ticket_id.in_(ticket_ids),
            GitHubArtifact.kind == GitHubArtifactKind.PULL_REQUEST,
            GitHubArtifact.state == GitHubArtifactState.OPEN,
            ProjectGitHubRepository.active.is_(True),
        )
        .order_by(GitHubArtifact.occurred_at)
    ).all()
    for ticket_id, review, ci in rows:
        found = [{"text": _REVIEW_SIGNALS.get(review, "In review"), "risk": False}]
        if ci is GitHubCIState.FAILED:
            found.append({"text": "Checks failing", "risk": False})
        known = signals.setdefault(ticket_id, [])
        known.extend(signal for signal in found if signal not in known)
    return signals


def _added_after_start(session: Session, tickets: list[Ticket]) -> set[str]:
    sprint_ids = {ticket.sprint_id for ticket in tickets if ticket.sprint_id}
    sprints = session.exec(select(Sprint).where(Sprint.id.in_(sprint_ids))).all()
    return set().union(*(tickets_added_after_start(session, sprint) for sprint in sprints))


def card_context(session: Session, tickets: list[Ticket]) -> dict:
    """Everything partials/ticket_card.html needs besides the ticket and its project."""
    today = date.today()
    open_ids = [ticket.id for ticket in tickets if ticket.status is not TicketStatus.DONE]
    reviews = _review_signals(session, open_ids) if open_ids else {}
    assignee_ids = {ticket.assignee_id for ticket in tickets if ticket.assignee_id}
    assignees = (
        session.exec(select(User).where(User.id.in_(assignee_ids))).all() if assignee_ids else []
    )
    added = _added_after_start(session, tickets)
    return {
        "today": today,
        "assignee_names": {user.id: user.name or user.email for user in assignees},
        "card_signals": {
            # The card already prints an overdue due date in its own style.
            ticket.id: [
                {"text": reason, "risk": True}
                for reason in risk_reasons(ticket, today)
                if reason != OVERDUE
            ]
            + reviews.get(ticket.id, [])
            + ([{"text": "Added after start", "risk": False}] if ticket.id in added else [])
            for ticket in tickets
        },
    }
