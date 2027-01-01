"""Every way a ticket can change leaves one readable line saying who changed what."""

import json
import os
import subprocess
from datetime import date, timedelta

from sqlalchemy import text
from sqlmodel import Session, select

from app.activity import timeline
from app.auth import make_csrf_token
from app.db import make_engine
from app.github_sync import advance_tickets_for_pull_request
from app.models import (
    GitHubArtifact,
    GitHubArtifactState,
    ProjectGitHubRepository,
    Ticket,
    TicketEvent,
    TicketStatus,
)
from app.services import (
    close_sprint,
    create_sprint,
    create_ticket,
    delete_project,
    delete_ticket_record,
    plan_backlog_tickets,
    set_status,
    start_sprint,
    update_ticket,
)

START = date(2026, 9, 21)


def _lines(session, ticket):
    return [(entry["actor"], entry["text"]) for entry in timeline(session, ticket)]


def _sprint(session, project, name="Sprint 1"):
    return create_sprint(
        session, project, name=name, goal="g", start_date=START, end_date=START + timedelta(7)
    )


def test_timeline_reads_newest_first_in_plain_words(session, make_user, make_project):
    ada = make_user(email="ada@example.com", name="Ada")
    project = make_project(ada)
    ticket = create_ticket(session, project, ada, title="Retry")

    set_status(session, ticket, TicketStatus.IN_PROGRESS, actor=ada)
    update_ticket(session, ticket, project, actor=ada, blocked_reason="Waiting for keys")
    update_ticket(session, ticket, project, actor=ada, blocked_reason=None)
    update_ticket(session, ticket, project, actor=ada, assignee_id=ada.id)
    update_ticket(session, ticket, project, actor=ada, description="secret " * 200)
    update_ticket(session, ticket, project, actor=ada, story_points=5)

    assert _lines(session, ticket) == [
        ("Ada", "Changed effort from none to 5"),
        ("Ada", "Edited the details"),
        ("Ada", "Assigned to Ada"),
        ("Ada", "Cleared the blocker"),
        ("Ada", "Marked blocked: Waiting for keys"),
        ("Ada", "Moved from Not planned to In progress"),
        ("Ada", "Created"),
    ]


def test_unchanged_values_are_not_recorded(session, make_user, make_project):
    ada = make_user(name="Ada")
    project = make_project(ada)
    ticket = create_ticket(session, project, ada, title="Retry")

    set_status(session, ticket, TicketStatus.BACKLOG, actor=ada)
    update_ticket(session, ticket, project, actor=ada, title="Retry", priority=ticket.priority)

    assert _lines(session, ticket) == [("Ada", "Created")]


def test_sprint_moves_are_recorded_when_planning_and_closing(session, make_user, make_project):
    ada = make_user(name="Ada")
    project = make_project(ada)
    ticket = create_ticket(session, project, ada, title="Retry")
    first = _sprint(session, project)
    plan_backlog_tickets(session, project, first.id, [ticket.id], actor=ada)
    start_sprint(session, first)
    second = _sprint(session, project, "Sprint 2")

    close_sprint(session, first, second, actor=ada)
    start_sprint(session, second)
    close_sprint(session, second, None, actor=ada)

    assert _lines(session, ticket)[:3] == [
        ("Ada", "Moved to the backlog"),
        ("Ada", "Scheduled into Sprint 2"),
        ("Ada", "Scheduled into Sprint 1"),
    ]


def test_pull_request_moves_are_attributed_to_github(session, make_user, make_project):
    ada = make_user(name="Ada")
    project = make_project(ada)
    ticket = create_ticket(session, project, ada, title="Retry")

    advance_tickets_for_pull_request(
        session,
        ProjectGitHubRepository(project_id=project.id),
        GitHubArtifact(state=GitHubArtifactState.OPEN),
        "opened",
        [f"{project.key}-1"],
    )

    assert _lines(session, ticket)[0] == ("GitHub", "Moved from Not planned to In progress")


def test_web_and_api_changes_name_the_signed_in_user(
    client, engine, make_user, make_project, add_member, login_as
):
    ada = make_user(email="ada@example.com", name="Ada")
    bob = make_user(email="bob@example.com", name="Bob")
    project = make_project(ada)
    add_member(project, bob)
    with Session(engine) as session:
        ticket_id = create_ticket(session, project, ada, title="Retry").id
    login_as(bob.email)
    csrf = {"_csrf": make_csrf_token(bob.id)}
    url = f"/projects/{project.slug}/tickets/1"

    client.post(f"{url}/status", data={**csrf, "status": "SELECTED"})
    client.patch(f"/api/v1/tickets/{ticket_id}/status", json={"status": "IN_PROGRESS"})
    client.patch(f"/api/v1/tickets/{ticket_id}", json={"priority": "HIGH"})
    client.post(
        url,
        data={
            **csrf,
            "title": "Retry twice",
            "type": "TASK",
            "priority": "HIGH",
            "status": "IN_PROGRESS",
        },
    )

    with Session(engine) as session:
        assert _lines(session, session.get(Ticket, ticket_id))[:4] == [
            ("Bob", "Renamed from “Retry” to “Retry twice”"),
            ("Bob", "Changed priority from Medium to High"),
            ("Bob", "Moved from Ready to In progress"),
            ("Bob", "Moved from Not planned to Ready"),
        ]
    page = client.get(url).text
    assert "Moved from Not planned to Ready" in page


def test_a_ticket_can_be_edited_any_number_of_times(client, make_user, make_project, login_as):
    """The log used to live in meta, whose 8 KB cap made heavily edited tickets unsaveable."""
    ada = make_user(email="ada@example.com", name="Alexandria Montgomery")
    project = make_project(ada)
    login_as(ada.email)
    csrf = {"_csrf": make_csrf_token(ada.id)}
    client.post(f"/projects/{project.slug}/tickets", data={**csrf, "title": "t"})

    for number in range(45):
        odd = number % 2
        response = client.post(
            f"/projects/{project.slug}/tickets/1",
            data={
                **csrf,
                "title": f"t{number}",
                "description": f"d{number}",
                "type": ["BUG", "TASK"][odd],
                "priority": ["LOW", "HIGH"][odd],
                "story_points": ["1", "2"][odd],
                "due_date": ["2026-01-01", "2026-01-02"][odd],
                "status": ["SELECTED", "IN_PROGRESS"][odd],
                "resolution_notes": f"r{number}",
                "blocked_reason": f"b{number}",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303, number


def test_saving_without_changes_ignores_browser_line_endings(
    client, engine, make_user, make_project, login_as
):
    ada = make_user(email="ada@example.com", name="Ada")
    project = make_project(ada)
    with Session(engine) as session:
        ticket_id = create_ticket(session, project, ada, title="T", description="one\ntwo").id
    login_as(ada.email)

    client.post(
        f"/projects/{project.slug}/tickets/1",
        data={
            "_csrf": make_csrf_token(ada.id),
            "title": "T",
            "description": "one\r\ntwo",
            "type": "TASK",
            "priority": "MEDIUM",
            "status": "BACKLOG",
        },
    )

    with Session(engine) as session:
        assert _lines(session, session.get(Ticket, ticket_id)) == [("Ada", "Created")]


def test_deleting_a_ticket_or_project_removes_its_events(session, make_user, make_project):
    ada = make_user()
    project = make_project(ada)
    first = create_ticket(session, project, ada, title="One")
    second = create_ticket(session, project, ada, title="Two")
    set_status(session, first, TicketStatus.SELECTED, actor=ada)
    set_status(session, second, TicketStatus.SELECTED, actor=ada)

    delete_ticket_record(session, first)
    assert len(session.exec(select(TicketEvent)).all()) == 1
    delete_project(session, session.merge(project), project.slug)
    assert session.exec(select(TicketEvent)).all() == []


def test_migration_moves_the_old_log_out_of_meta(tmp_path):
    db = tmp_path / "old.db"
    env = {"DATABASE_URL": f"sqlite:///{db}", "PATH": os.environ["PATH"]}
    subprocess.run(["uv", "run", "alembic", "upgrade", "e5c1a7d3b902"], check=True, env=env)
    engine = make_engine(f"sqlite:///{db}")
    entry = {"at": "2026-09-20T10:00:00+00:00", "actor": "Ada", "summary": "Updated: status"}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user (id, name, email, password_hash, created_at) "
                "VALUES ('u', 'Ada', 'a@example.com', 'x', CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO project (id, name, slug, key, next_ticket_number, created_at) "
                "VALUES ('p', 'P', 'p', 'P', 3, CURRENT_TIMESTAMP)"
            )
        )
        for number, meta in ((1, {"source": "gmail", "activity": [entry]}), (2, {"keep": 1})):
            connection.execute(
                text(
                    "INSERT INTO ticket (id, ticket_number, project_id, title, description, type,"
                    " status, priority, backlog_rank, rollover_count, creator_id, meta, created_at)"
                    " VALUES (:id, :n, 'p', 'T', '', 'TASK', 'BACKLOG', 'MEDIUM', 1, 0, 'u', :meta,"
                    " '2026-09-19 10:00:00')"
                ),
                {"id": f"t{number}", "n": number, "meta": json.dumps(meta)},
            )

    subprocess.run(["uv", "run", "alembic", "upgrade", "head"], check=True, env=env)

    with Session(engine) as session:
        ticket = session.get(Ticket, "t1")
        assert ticket.meta == {"source": "gmail"}
        assert session.get(Ticket, "t2").meta == {"keep": 1}
        entries = timeline(session, ticket)
        assert [entry["text"] for entry in entries] == ["Updated: status (Ada)", "Created"]
        assert entries[0]["at"].isoformat() == "2026-09-20T10:00:00"
    engine.dispose()
