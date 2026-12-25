"""Board cards say why a ticket needs attention, so nobody has to open each one."""

import re
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import Session

from app.auth import make_csrf_token
from app.models import (
    GitHubArtifact,
    GitHubArtifactKind,
    GitHubArtifactState,
    GitHubCIState,
    GitHubInstallation,
    GitHubReviewState,
    ProjectGitHubConnection,
    ProjectGitHubRepository,
    Ticket,
    TicketGitLink,
    TicketStatus,
)
from app.services import create_sprint, create_ticket, start_sprint


@pytest.fixture
def board(client, engine, make_user, make_project, login_as):
    owner = make_user(email="ada@example.com", name="Ada")
    project = make_project(owner)
    today = date.today()
    with Session(engine) as session:
        sprint = create_sprint(
            session,
            project,
            name="S1",
            goal="g",
            start_date=today,
            end_date=today + timedelta(7),
        )
        start_sprint(session, sprint)
        sprint.started_at = None  # keep the added-after-start signal out of these tests
        session.add(sprint)
        session.commit()
        sprint_id = sprint.id
    login_as(owner.email)

    class Board:
        slug = project.slug
        csrf = make_csrf_token(owner.id)

        def add(self, title, status=TicketStatus.IN_PROGRESS, **fields):
            with Session(engine) as session:
                ticket = create_ticket(session, project, owner, title=title, sprint_id=sprint_id)
                ticket.status = status
                for name, value in fields.items():
                    setattr(ticket, name, value)
                session.add(ticket)
                session.commit()
                return ticket.id, ticket.ticket_number

        def page(self, query=""):
            return client.get(f"/projects/{project.slug}{query}").text

        def link_pull(self, ticket_id, state, review=None, ci=GitHubCIState.NONE):
            with Session(engine) as session:
                installation = GitHubInstallation(
                    github_installation_id=1,
                    account_id=1,
                    account_login="acme",
                    connected_by_id=owner.id,
                )
                session.add(installation)
                session.flush()
                session.add(
                    ProjectGitHubConnection(project_id=project.id, installation_id=installation.id)
                )
                session.flush()
                repository = ProjectGitHubRepository(
                    project_id=project.id,
                    installation_id=installation.id,
                    github_repository_id=5,
                    full_name="acme/api",
                    html_url="https://github.com/acme/api",
                    default_branch="main",
                )
                session.add(repository)
                session.flush()
                artifact = GitHubArtifact(
                    repository_connection_id=repository.id,
                    kind=GitHubArtifactKind.PULL_REQUEST,
                    external_id="PR1",
                    number=1,
                    title="PR",
                    html_url="https://github.com/acme/api/pull/1",
                    author_login="ada",
                    state=state,
                    review_state=review,
                    ci_state=ci,
                    occurred_at=datetime(2026, 9, 1, tzinfo=UTC),
                )
                session.add(artifact)
                session.flush()
                session.add(TicketGitLink(ticket_id=ticket_id, artifact_id=artifact.id))
                session.commit()

    return Board()


def _signals(page, ticket_id):
    card = re.search(rf'<article id="ticket-{ticket_id}".*?</article>', page, re.S).group()
    return re.findall(r'<span class="ticket-signal[^"]*">([^<]+)</span>', card)


def test_card_shows_each_reason_a_ticket_is_at_risk(board):
    blocked, _ = board.add("Blocked", blocked_reason="Waiting for <keys>")
    slipping, _ = board.add("Slipping", rollover_count=2, delayed_days=15)
    fine, _ = board.add("Fine", rollover_count=1, delayed_days=3)
    done, _ = board.add("Done", TicketStatus.DONE, blocked_reason="Old", rollover_count=4)

    page = board.page()

    assert _signals(page, blocked) == ["Blocked: Waiting for &lt;keys&gt;"]
    assert _signals(page, slipping) == ["Rolled over 2×", "15 days late"]
    assert _signals(page, fine) == []
    assert _signals(page, done) == []


@pytest.mark.parametrize(
    ("state", "review", "ci", "expected"),
    [
        (GitHubArtifactState.OPEN, GitHubReviewState.REVIEW_REQUIRED, "PASSED", ["In review"]),
        (GitHubArtifactState.OPEN, GitHubReviewState.APPROVED, "PASSED", ["Approved"]),
        (
            GitHubArtifactState.OPEN,
            GitHubReviewState.CHANGES_REQUESTED,
            "FAILED",
            ["Changes requested", "Checks failing"],
        ),
        (GitHubArtifactState.DRAFT, None, "NONE", []),
        (GitHubArtifactState.MERGED, GitHubReviewState.APPROVED, "FAILED", []),
    ],
)
def test_card_shows_where_the_pull_request_stands(board, state, review, ci, expected):
    ticket_id, _ = board.add("Work")
    board.link_pull(ticket_id, state, review, GitHubCIState(ci))

    assert _signals(board.page(), ticket_id) == expected


def test_at_risk_count_opens_exactly_those_tickets(board):
    board.add("Blocked one", blocked_reason="Keys")
    board.add("Overdue one", due_date=date.today() - timedelta(1))
    board.add("Healthy one")

    assert '<dt>At risk</dt><dd><a href="?risk=1">2</a></dd>' in board.page()
    columns = board.page("?risk=1").split('class="board-columns"')[1]
    assert "Blocked one" in columns and "Overdue one" in columns
    assert "Healthy one" not in columns


def test_signals_survive_a_card_refresh_and_a_drag(board, client):
    ticket_id, number = board.add("Blocked", blocked_reason="Keys")
    url = f"/projects/{board.slug}/tickets/{number}"

    refreshed = client.get(f"{url}?card=true").text
    dragged = client.post(f"{url}/status", data={"_csrf": board.csrf, "status": "SELECTED"}).text

    assert _signals(refreshed, ticket_id) == _signals(dragged, ticket_id) == ["Blocked: Keys"]


def test_new_ticket_form_accepts_a_priority(board, client, engine):
    assert '<select id="ticket-priority" name="priority">' in board.page()

    client.post(
        f"/projects/{board.slug}/tickets",
        data={"_csrf": board.csrf, "title": "Outage", "type": "BUG", "priority": "URGENT"},
    )

    from sqlmodel import select

    with Session(engine) as session:
        assert session.exec(select(Ticket.priority)).one() == "URGENT"
