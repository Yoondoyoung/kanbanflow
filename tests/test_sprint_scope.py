"""Work added after a sprint starts is counted apart from what the team committed to."""

from datetime import date, timedelta

import pytest
from sqlmodel import Session, select

from app.models import Sprint, SprintTicketHistory, TicketStatus
from app.services import (
    close_sprint,
    create_sprint,
    create_ticket,
    plan_backlog_tickets,
    set_status,
    start_sprint,
    tickets_added_after_start,
)
from app.sprint_reports import build_payload


@pytest.fixture
def scope(session, make_user, make_project):
    owner = make_user(email="ada@example.com", name="Ada")
    project = make_project(owner)
    today = date.today()

    def sprint(name):
        return create_sprint(
            session, project, name=name, goal="g", start_date=today, end_date=today + timedelta(7)
        )

    first = sprint("S1")
    planned = create_ticket(
        session, project, owner, title="Planned", sprint_id=first.id, story_points=3
    )
    waiting = create_ticket(session, project, owner, title="Pulled in", story_points=5)
    start_sprint(session, first)
    plan_backlog_tickets(session, project, first.id, [waiting.id], actor=owner)
    created = create_ticket(
        session, project, owner, title="Filed late", sprint_id=first.id, story_points=8
    )
    return owner, project, first, planned, waiting, created, sprint


def test_only_later_arrivals_count_as_added(session, scope):
    _, _, first, _, waiting, created, _ = scope

    assert tickets_added_after_start(session, first) == {waiting.id, created.id}


def test_rolled_over_tickets_are_committed_work_in_the_next_sprint(session, scope):
    owner, _, first, planned, waiting, created, sprint = scope
    second = sprint("S2")
    close_sprint(session, first, second, actor=owner)
    start_sprint(session, second)

    assert tickets_added_after_start(session, second) == set()


def test_sprints_started_before_tracking_make_no_claim(session, scope):
    _, _, first, *_ = scope
    first.started_at = None
    session.add(first)
    session.commit()

    assert tickets_added_after_start(session, first) == set()


def test_board_shows_added_work(client, scope, login_as):
    owner, project, _, planned, waiting, _, _ = scope
    login_as(owner.email)

    page = client.get(f"/projects/{project.slug}").text

    assert '<span title="13 pts"><b>2</b> added after start</span>' in page
    late_card = page.split(f'<article id="ticket-{waiting.id}"')[1].split("</article>")[0]
    planned_card = page.split(f'<article id="ticket-{planned.id}"')[1].split("</article>")[0]
    assert "Added after start" in late_card
    assert "Added after start" not in planned_card


def test_close_freezes_added_work_for_history_and_report(client, engine, scope, login_as):
    owner, project, first, planned, waiting, created, _ = scope
    with Session(engine) as session:
        sprint = session.get(Sprint, first.id)
        for ticket in (planned, waiting):
            set_status(session, session.merge(ticket), TicketStatus.DONE, actor=owner)
        close_sprint(session, sprint, None, actor=owner)
        flags = dict(
            session.exec(
                select(SprintTicketHistory.ticket_id, SprintTicketHistory.added_after_start)
            ).all()
        )
        payload = build_payload(session, session.get(Sprint, first.id))

    assert flags == {planned.id: False, waiting.id: True, created.id: True}
    assert [ticket["added_after_start"] for ticket in payload["tickets"]] == [False, True, True]
    assert payload["totals"]["added_after_start_count"] == 2
    assert payload["totals"]["added_after_start_points"] == 13
    login_as(owner.email)
    page = client.get(f"/projects/{project.slug}/sprints/{first.id}").text
    assert "<dt>Added after start</dt><dd>2</dd>" in page
