from datetime import date
import asyncio
from unittest.mock import AsyncMock

from tennis_overview.player_event import PlayerEvent
from tennis_overview.public_web import Page, PageLink
from tennis_overview.weekly_guide import operator_slots, weekly_guide
from tennis_overview.public_documents import weekly_operator


def test_missing_directory_venue_follows_only_observed_first_party_adult_program(monkeypatch):
    home = "https://exampleclub.org/"
    program = home + "program"
    markup = "Adult Tennis\nWeekly clinics\nUSTA 4.0+\nMonday, Tuesday,\nThursday, & Saturday\n10:00 - 11:30 AM\n$20 Drop-In\n4.0+ clinic approval required\nBook a clinic\nUSTA 3.0-4.0\nWednesday & Friday\n7:00–8:30 PM\n$25 Drop-In\nBook A Clinic"
    reader = AsyncMock(
        side_effect=[
            Page(home, "Example Club", "", (), link_details=(PageLink(program, "Adult Tennis"),)),
            Page(program, "Adult Tennis", markup, ()),
        ]
    )
    search = AsyncMock(return_value=[{"href": "https://notexampleclub.org/adult"}, {"href": home}])
    monkeypatch.setattr("tennis_overview.public_documents.venue_index", search)
    monkeypatch.setattr("tennis_overview.public_documents.read_public_document", reader)
    day = date(2030, 6, 9)
    results = asyncio.run(weekly_operator("Example Club", "Example City", day))
    search.assert_awaited_once_with("Example Club", "Example City", day, "")
    assert [c.args[0] for c in reader.await_args_list] == [home, program]
    assert [(s["date"], s["price"]) for s in results] == [
        ("2030-06-10", "$20"),
        ("2030-06-11", "$20"),
        ("2030-06-13", "$20"),
        ("2030-06-15", "$20"),
        ("2030-06-12", "$25"),
        ("2030-06-14", "$25"),
    ]
    assert all(s["access"] == "Club approval required" for s in results[:4])
    assert all(s["access"] == "" for s in results[4:])


def test_operator_times_and_price_belong_to_same_adult_program():
    page = Page(
        "https://club.example.org/clinics",
        "Tennis clinics in Example City",
        "Adult Clinic\nWednesdays 6:30 to 8 pm\nFrom complete beginners through the 4.5 level.\nClasses are $25 per session\nSign up\nJunior clinic\n$10 per session",
        (),
    )
    start = date(2030, 6, 9)
    rows = operator_slots(page, "Example City, CA", start)
    guide = weekly_guide(start, "America/Los_Angeles", "3.5-4.0", rows, [])
    (option,) = guide["options"]
    assert (option["date"], option["start"], option["end"], option["price"]) == (
        "2030-06-12",
        "18:30",
        "20:00",
        "$25 per session",
    )
    assert option["basis"] == "weekly" and "spots" not in option
    assert not weekly_guide(start, "America/Los_Angeles", "5.0", rows, [])["options"]
    assert not operator_slots(page, "Unrelated City", start)


def test_guide_does_not_borrow_seats_from_reused_detail_url():
    url = "https://courtreserve.com/players/events/e-42"
    day = date(2030, 6, 11)
    listing = dict(
        title="Adult clinic",
        url=url,
        venue="Example Club",
        date=str(day),
        start="19:00",
        basis="listed",
        price="$30",
    )
    p = Page(
        url,
        "Adult clinic",
        "",
        (),
        link_details=(
            PageLink("https://courtreserve.com/players/courts/us/example/test", "Example Club"),
        ),
        player_event=PlayerEvent(
            "Adult clinic",
            "2030-06-11T19:00:00-07:00",
            "2030-06-11T20:30:00-07:00",
            "$35",
            3,
            "",
            True,
        ),
    )

    def option(row):
        return weekly_guide(day, "America/Los_Angeles", "3.5-4.0", [row], [], (p,))["options"][0]

    observed = option(listing)
    assert (observed["price"], observed["spots"], observed["access"]) == (
        "$35",
        "3",
        "Guest checkout",
    )
    for row in ({**listing, "date": "2030-06-12"}, {**listing, "venue": "Another Club"}):
        unverified = option(row)
        assert (
            "spots" not in unverified
            and unverified["price"] == "$30"
            and unverified["basis"] == "listed"
        )
