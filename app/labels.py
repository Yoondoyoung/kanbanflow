"""Plain-language display labels shared by every web template.

The web workspace serves non-technical leads, so enum values never reach the
screen raw: the board, ticket modal, lists, and history all read from here.
"""

TYPE_LABELS = {
    "STORY": "Initiative",
    "BUG": "Issue",
    "DEMO_REQUEST": "Review request",
    "TASK": "Task",
}

STATUS_LABELS = {
    "BACKLOG": "To do",
    "SELECTED": "Ready",
    "IN_PROGRESS": "In progress",
    "DONE": "Done",
}

# What each board column is for, and what an empty one should tell a newcomer.
LANES = {
    "BACKLOG": {
        "hint": "Waiting to be picked up",
        "empty": "Nothing waiting",
        "next": "Tickets added to this sprint start here.",
    },
    "SELECTED": {
        "hint": "Clear enough to start",
        "empty": "Nothing ready yet",
        "next": "Move a ticket here when someone can start it.",
    },
    "IN_PROGRESS": {
        "hint": "Being worked on now",
        "empty": "Nothing in progress",
        "next": "Move a ticket here when work begins.",
    },
    "DONE": {
        "hint": "Finished this sprint",
        "empty": "Nothing finished yet",
        "next": "Finished tickets collect here.",
    },
}
