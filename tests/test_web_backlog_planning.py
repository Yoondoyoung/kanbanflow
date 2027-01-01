"""Picking backlog tickets for a sprint, checked against the HTML a browser would build."""

from datetime import date, timedelta
from html.parser import HTMLParser

import pytest
from sqlmodel import Session, select

from app.auth import make_csrf_token
from app.models import Sprint, SprintStatus, Ticket, TicketStatus
from app.services import create_sprint, create_ticket, set_status, start_sprint


class _Forms(HTMLParser):
    """Browsers ignore a <form> inside a <form>, which silently detaches later controls."""

    def __init__(self, page):
        super().__init__()
        self.open = None
        self.nested = 0
        self.controls = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            if self.open is not None:
                self.nested += 1
            else:
                self.open = attrs.get("id", "")
        elif tag in ("input", "button"):
            self.controls.append((tag, attrs, attrs.get("form", self.open)))

    def handle_endtag(self, tag):
        if tag == "form":
            self.open = None


@pytest.fixture
def world(engine, make_user, make_project, login_as):
    owner = make_user(email="ada@example.com", name="Ada")
    project = make_project(owner)
    today = date.today()
    with Session(engine) as session:
        dates = {"start_date": today, "end_date": today + timedelta(7)}
        active = create_sprint(session, project, name="Now", goal="g", **dates)
        start_sprint(session, active)
        planning = create_sprint(session, project, name="Later", goal="g", **dates)
        tickets = [
            create_ticket(session, project, owner, title=f"Item {number}") for number in (1, 2, 3)
        ]
        ids = active.id, planning.id, [ticket.id for ticket in tickets]
    login_as(owner.email)

    class World:
        slug = project.slug
        csrf = make_csrf_token(owner.id)
        active_id, planning_id, ticket_ids = ids

    World.owner, World.project = owner, project
    return World


def test_every_checkbox_and_add_button_belongs_to_the_planning_form(client, world):
    forms = _Forms(client.get(f"/projects/{world.slug}/backlog").text)

    boxes = [form for tag, attrs, form in forms.controls if attrs.get("name") == "ticket_ids"]
    actions = {
        attrs["formaction"]: form for tag, attrs, form in forms.controls if "formaction" in attrs
    }
    base = f"/projects/{world.slug}/sprints"
    assert forms.nested == 0
    assert boxes == ["plan-form"] * 3
    assert actions == {
        f"{base}/{world.active_id}/tickets": "plan-form",
        f"{base}/{world.planning_id}/tickets": "plan-form",
    }


def test_owner_can_pull_an_urgent_ticket_into_the_active_sprint(client, engine, world):
    response = client.post(
        f"/projects/{world.slug}/sprints/{world.active_id}/tickets",
        data={"_csrf": world.csrf, "ticket_ids": [world.ticket_ids[0]]},
        follow_redirects=False,
    )

    assert response.status_code == 303
    with Session(engine) as session:
        assert session.get(Ticket, world.ticket_ids[0]).sprint_id == world.active_id


def test_tickets_cannot_be_planned_into_a_closed_sprint(client, engine, world):
    with Session(engine) as session:
        sprint = session.get(Sprint, world.planning_id)
        sprint.status = SprintStatus.CLOSED
        session.add(sprint)
        session.commit()

    response = client.post(
        f"/projects/{world.slug}/sprints/{world.planning_id}/tickets",
        data={"_csrf": world.csrf, "ticket_ids": world.ticket_ids},
    )

    assert response.status_code == 404


def test_finished_tickets_leave_the_backlog_and_do_not_absorb_moves(client, engine, world):
    first, second, third = world.ticket_ids
    with Session(engine) as session:
        set_status(session, session.get(Ticket, second), TicketStatus.DONE, actor=world.owner)

    page = client.get(f"/projects/{world.slug}/backlog").text
    assert "Item 1" in page and "Item 3" in page
    assert "Item 2" not in page

    client.post(
        f"/projects/{world.slug}/backlog/{first}/move",
        data={"_csrf": world.csrf, "direction": "up"},
    )
    page = client.get(f"/projects/{world.slug}/backlog").text
    assert page.index("Item 1") < page.index("Item 3")


def test_backlog_rows_show_status_priority_and_risk(client, engine, world):
    with Session(engine) as session:
        ticket = session.exec(select(Ticket).where(Ticket.title == "Item 1")).one()
        ticket.status = TicketStatus.IN_PROGRESS
        ticket.priority = "URGENT"
        ticket.blocked_reason = "Keys"
        session.add(ticket)
        session.commit()

    row = client.get(f"/projects/{world.slug}/backlog").text.split("Item 1")[1].split("</div>")[0]

    for text in ("In progress", "Urgent", "Blocked: Keys"):
        assert text in row
