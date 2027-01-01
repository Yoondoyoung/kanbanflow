"""The board fills the screen, explains its columns, and can be used without dragging."""

import re
from datetime import date, timedelta

import pytest
from sqlmodel import Session

from app.models import Ticket, TicketStatus
from app.services import create_sprint, create_ticket, start_sprint


@pytest.fixture
def board(client, engine, make_user, make_project, login_as):
    owner = make_user(email="ada@example.com", name="Ada")
    project = make_project(owner)
    today = date.today()
    with Session(engine) as session:
        sprint = create_sprint(
            session, project, name="S1", goal="g", start_date=today, end_date=today + timedelta(7)
        )
        start_sprint(session, sprint)
        sprint_id = sprint.id
    login_as(owner.email)

    class Board:
        slug = project.slug

        def add(self, title, status=TicketStatus.BACKLOG, **fields):
            with Session(engine) as session:
                ticket = create_ticket(session, project, owner, title=title, sprint_id=sprint_id)
                stored = session.get(Ticket, ticket.id)
                stored.status = status
                for name, value in fields.items():
                    setattr(stored, name, value)
                session.add(stored)
                session.commit()
                return stored.id

        def page(self, query=""):
            return client.get(f"/projects/{project.slug}{query}").text

    return Board()


def _lane(page, status):
    return page.split(f'data-lane="{status}"', 1)[1].split("</section>", 1)[0]


def test_lanes_come_right_after_the_header_and_tabs(board):
    board.add("Mine")
    page = board.page()

    before_lanes = page.split('class="board-columns"')[0]
    assert "my-requests" not in page  # the dashboard has them
    assert "<b>0 of 1</b> done" in before_lanes
    assert before_lanes.index('data-testid="project-tabs"') < before_lanes.index("of 1</b> done")


def test_every_card_has_a_menu_and_the_page_has_one_menu_listing_all_stages(board):
    first, second = board.add("One"), board.add("Two", TicketStatus.DONE)
    page = board.page()

    for ticket_id in (first, second):
        card = re.search(rf'<article id="ticket-{ticket_id}".*?</article>', page, re.S).group()
        assert card.count("data-card-menu") == 1
        # a button inside a button is invalid; the menu button follows the open button
        assert card.index("</button>") < card.index("data-card-menu")
    assert re.search(r'aria-label="Actions for \w+-1"', page)
    menu = page.split('id="card-menu"', 1)[1].split("</div>", 1)[0]
    assert re.findall(r'data-move-to="(\w+)"', menu) == [status.value for status in TicketStatus]
    for label in ("To do", "Ready", "In progress", "Done", "Open ticket"):
        assert label in menu


def test_empty_lanes_say_what_belongs_there(board):
    board.add("One")
    page = board.page()

    assert "Move a ticket here when someone can start it." in _lane(page, "SELECTED")
    assert "board-empty-state" not in _lane(page, "BACKLOG")


def test_a_filter_with_no_matches_does_not_pretend_the_lane_is_empty(board):
    board.add("One")
    page = board.page("?priority=URGENT")

    lane = _lane(page, "BACKLOG")
    assert "No tickets match the filter." in lane
    assert "Tickets added to this sprint start here." not in lane
    assert f'href="/projects/{board.slug}">Clear filters</a>' in page


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([TicketStatus.BACKLOG, TicketStatus.IN_PROGRESS], "IN_PROGRESS"),
        ([TicketStatus.DONE, TicketStatus.SELECTED], "SELECTED"),
        ([], "BACKLOG"),
    ],
)
def test_phones_open_on_a_lane_with_something_in_it(board, statuses, expected):
    for number, status in enumerate(statuses):
        board.add(f"T{number}", status)
    page = board.page()

    assert f"lane: '{expected}'" in page
    assert re.findall(r'class="board-column is-shown" data-lane="(\w+)"', page) == [expected]
    assert re.findall(r'data-show-lane="(\w+)"', page) == [status.value for status in TicketStatus]
