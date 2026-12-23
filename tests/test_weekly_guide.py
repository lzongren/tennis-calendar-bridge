from datetime import date
import asyncio
import pytest
from unittest.mock import AsyncMock
from unittest.mock import Mock

from tennis_overview.player_event import PlayerEvent
from tennis_overview.public_web import Page, PageLink
from tennis_overview.weekly_guide import operator_slots, program_slots, weekly_guide
from tennis_overview.public_documents import weekly_operator
from tennis_overview.discovery_agent import DiscoveryRun, DiscoveryRequest, SourceUnavailable
from tennis_overview.discovery_sources import PublicSourceBackend


def test_program_fees_stay_with_their_own_schedule():
    page = Page(
        "https://example.org/clinics",
        "3.0 Programs - Example Club",
        """Adult tennis
Intensive 3.0 Schedule
Monday
10:00 AM - 11:15 AM
Register
Price for 4-week session: $150 + tax
Volley Clinic Schedule
Tuesday
7:00 - 8:00 PM
Ball Machine 2.0+
Learn about volleys.
Price for 8-week session: $300 + tax
Price for 1 drop-in class: $40 + tax
Register
Ball Machine Clinic Schedule
Drop-In Spots
Wednesday
7:00 - 8:15 AM
6
Cardio Tennis Schedule
Thursday
6:00 - 7:00 PM
Price for 8-week session: $240 Price for 1 drop-in class: $34 (prorated for 60-minute classes)
Live Ball Schedule
Friday
5:00 - 6:00 PM
Price for 8-week session: $275
Price for 1 drop-in class: $45""",
        (),
    )
    rows = program_slots(page, date(2026, 12, 21))
    assert [(r["title"], r["price"]) for r in rows] == [
        ("Intensive 3.0", "$150 + tax / 4-week session"),
        ("Volley Clinic", ""),
        ("Ball Machine Clinic", "$300 + tax / 8-week session · $40 + tax / 1 drop-in class"),
        (
            "Cardio Tennis",
            "$240 / 8-week session · $34 (prorated for 60-minute classes) / 1 drop-in class",
        ),
        ("Live Ball", "$275 / 8-week session · $45 / 1 drop-in class"),
    ]
    assert all(row["basis"] == "weekly" and "spots" not in row for row in rows)


def test_weekly_text_is_not_lost_when_later_extraction_fails():
    url = "https://club.example.org/adult"
    page = Page(
        url,
        "Adult Tennis in Example City",
        "Adult Clinic\nMondays 6 to 8 pm\nClasses are $25 per session",
        (),
    )
    backend = PublicSourceBackend(
        Mock(extract=AsyncMock(side_effect=SourceUnavailable())),
        reader=AsyncMock(return_value=page),
    )
    ref = backend.register(url, page.title, 0)
    assert ref
    req = DiscoveryRequest(city="Example City", timezone="UTC", start=date(2030, 6, 9), level="3.0")
    with pytest.raises(SourceUnavailable):
        asyncio.run(backend.read(ref.id, req))
    assert [(s["date"], s["price"]) for s in backend.week_listings] == [
        ("2030-06-10", "$25 per session")
    ]


def test_detail_enrichment_is_bounded_and_does_not_retry_denied_sources(monkeypatch):
    backend = PublicSourceBackend(Mock())
    base = "https://courtreserve.com/players/events/e-"
    denied = backend.register(base + "0", "Adult clinic", 0)
    assert denied
    backend.sources[denied.id].status = "unavailable"
    backend.week_listings = [
        dict(
            title="Adult clinic",
            url=base + str(i),
            venue="Example Club",
            date="2030-06-11",
            start="10:00",
            basis="listed",
            price="$20",
        )
        for i in range(10)
    ]
    read = AsyncMock(side_effect=SourceUnavailable())
    monkeypatch.setattr("tennis_overview.discovery_sources.read_public_document", read)
    request = DiscoveryRequest(
        city="Example City", timezone="UTC", start=date(2030, 6, 11), level="3.5"
    )
    run = DiscoveryRun(
        sessions=(),
        sources=(),
        searched_cities=(),
        audit=(),
        partial=True,
        model_requests=0,
        tool_calls=0,
    )
    report = asyncio.run(backend.finish_result(run, request))
    assert [c.args[0] for c in read.await_args_list] == [base + str(i) for i in range(1, 7)]
    assert not report["courses"] and len(report["weekly_guide"]["options"]) == 10
    assert all("spots" not in o for o in report["weekly_guide"]["options"])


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


def test_conflicting_weekday_text_is_not_a_second_class_or_verified_time():
    contact = "https://www.exampletennis.org/contact"
    page = Page(
        "https://www.exampletennis.org/clinics",
        "Adult Clinics Example City | Example Tennis",
        "Wednesday nights from 6:30 to 8 pm.\nAdult Clinic\nWednesdays 5:30 to 7 pm",
        (contact,),
        link_details=(
            PageLink("https://elsewhere.example.org/contact", "Reserve a Spot in a Clinic"),
            PageLink(contact, "Reserve a Spot in a Clinic"),
        ),
    )
    (row,) = operator_slots(page, "Example City", date(2030, 6, 9))
    assert row["venue"] == "Example Tennis" and row["contact_url"] == contact
    assert row["basis"] == "weekly" and (row["start"], row["end"]) == ("17:30", "19:00")
    assert (row["alternate_start"], row["alternate_end"]) == ("18:30", "20:00")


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
