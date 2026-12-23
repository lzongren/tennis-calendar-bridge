"""Regional calendar coverage across a winter break, with synthetic club data."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from tennis_overview import region_board as board
from tennis_overview.club_schedules import Club, holiday_hours
from tennis_overview.models import AppConfig
from tennis_overview.public_web import Page, PageLink, page_from_html
from tennis_overview.seasonal_tables import holiday_camp_slots, schedule_downloads, seasonal_slots

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 12, 23, 20, tzinfo=timezone.utc)
VENUE = "Example Tennis Center"
HOME = "https://example.org/programs/"
PDF = "https://example.org/uploads/adults.pdf"
PORTAL = "https://app.courtreserve.com/Online/Portal/Index/123"
INDEX = Page(
    HOME,
    VENUE,
    "Adult tennis",
    (PDF,),
    link_details=(PageLink(PDF, "Adult Holiday Camps | Dec 2026 View Schedule"),),
)
TABLE = Page(
    PDF,
    "Camps",
    """[PDF page 1]
Adult Tennis Holiday Camps     DAY   DATES    TIME   R FEE   NR FEE
Intermediate - Return game     Sa-Su  12/26-12/27  9am-12pm  $140 $155
Advanced Beginning - Volleys   M-W    12/28-12/30  9am-12pm  $210 $235
Beginning - Footwork           Sa-Su  1/2/27-1/3/27 9am-12pm  $140 $155
Adult Pickleball Holiday Camps DAY DATES TIME R FEE NR FEE
Intermediate - Return game     M-W   12/28-12/30   9am-12pm  $210 $235
Youth Holiday Camps DAY DATES TIME R FEE NR FEE
Advanced - Matchplay           M-W   12/28-12/30   2pm-4pm   $100 $135"""
    + f"\nRegister on CourtReserve: {PORTAL}",
    (PORTAL,),
    content_type="application/pdf",
)


def collect(monkeypatch, pages, *, programs=(), sources=()):
    async def read(url, *, timeout):
        if pages[url] is None:
            raise board.SourceUnavailable("offline")
        return pages[url]

    monkeypatch.setattr(board, "catalog", lambda *_: programs)
    monkeypatch.setattr(
        board, "run_public_worker", AsyncMock(return_value=b'{"week":[],"operators":[]}')
    )
    monkeypatch.setattr(board, "search_public_courses", AsyncMock(return_value=[]))
    monkeypatch.setattr(board, "read_public_document", read)
    return asyncio.run(
        board.collect(
            dict(query="Example City", timezone=ZONE, level="NTRP 3.0", sources=list(sources)),
            NOW,
            AppConfig(),
        )
    )


def test_camps_are_dated_and_charged_per_series_not_per_day(monkeypatch):
    result = collect(
        monkeypatch, {HOME: INDEX, PDF: TABLE}, programs=[Club(club=VENUE, pages=[HOME])]
    )
    assert result["sources_checked"] == 2 and not result["warnings"]
    rows = result["weekly_guide"]["options"]
    assert [r["date"] for r in rows] == [
        "2026-12-26",
        "2026-12-27",
        "2026-12-28",
        "2026-12-29",
        "2026-12-30",
        "2027-01-02",
        "2027-01-03",
    ]
    assert all(
        r["basis"] == "dated" and r["url"] == PDF and r["signup_url"] == PORTAL for r in rows
    )
    assert all((r["start"], r["end"]) == ("09:00", "12:00") and not r.get("spots") for r in rows)
    assert rows[2]["price"] == "$210 resident / $235 non-resident for 3-day camp"
    assert rows[2]["level"] == "Advanced Beginning"
    assert rows[-1]["price"].endswith("2-day camp")


def test_ignore_untrusted_camp_links_and_mismatched_rows():
    links = (
        PageLink(PDF, "Youth Holiday Camps 2026"),
        PageLink(PDF, "Adult Holiday Camps"),
        PageLink(PDF, "Adult Holiday Camps 2025 and 2026"),
        PageLink(PDF + "?id=123", "Adult Holiday Camps 2026"),
        PageLink("https://other.example.org/camp.pdf", "Adult Holiday Camps 2026"),
    )
    assert not schedule_downloads(replace(INDEX, link_details=links))
    assert not holiday_camp_slots(replace(TABLE, content_type="text/html"), VENUE, 2026)
    broken = TABLE.text.replace("12/26", "12/32").replace("M-W", "M-F").replace("1/3/27", "1/3/28")
    assert not holiday_camp_slots(replace(TABLE, text=broken), VENUE, 2026)


def test_camp_does_not_link_to_an_unrelated_or_ambiguous_portal():
    other = PORTAL + "4"
    for page in [
        replace(TABLE, links=(other,)),
        replace(TABLE, text=TABLE.text.replace("Register on CourtReserve:", "Directions:")),
        replace(
            TABLE, text=TABLE.text + f"\nRegister on CourtReserve: {other}", links=(PORTAL, other)
        ),
    ]:
        rows = holiday_camp_slots(page, VENUE, 2026)
        assert rows and all(r["url"] == PDF and not r["signup_url"] for r in rows)


def test_contiguous_cross_year_camp():
    text = TABLE.text.splitlines()[1] + "\nIntermediate - Volley W-F 12/30-1/1 10am-12pm $90 $100"
    rows = holiday_camp_slots(replace(TABLE, text=text), VENUE, 2026)
    assert [r["date"] for r in rows] == ["2026-12-30", "2026-12-31", "2027-01-01"]


def test_same_publisher_different_club_does_not_cross_link(monkeypatch):
    other = PageLink(PORTAL + "4", "Register for Classes")
    index = replace(INDEX, link_details=(*INDEX.link_details, other))
    backup = Page(
        "https://alt.example.org/",
        "Adult Tennis in Example City",
        "Adult Clinic\nMondays 6 to 8 pm\nClasses are $25 per session",
        (),
    )
    result = collect(
        monkeypatch,
        {HOME: index, PDF: TABLE, backup.url: backup},
        programs=[Club(club=VENUE, pages=[HOME])],
        sources=[backup.url],
    )
    assert all(r["venue"] != VENUE for r in result["weekly_guide"]["options"])
    assert any("portal mismatch" in warning for warning in result["warnings"])


def test_new_year_coach_clinics_have_their_own_level_and_daily_fee(monkeypatch):
    link = PageLink(PDF, "Weekly Coach Specific Clinics | Winter 2027 View Schedule")
    index = replace(INDEX, link_details=(link,))
    clinics = replace(
        TABLE,
        text=f"""EX · WINTER TENNIS CLINICS 2027 16+
Register on CourtReserve: {PORTAL}
Coach Grey's Weekly Clinic (NTRP 2.5 - 3.0)
CLINIC AGE DAY TIME SESSION DAILY FEE $
Coah Grey's Weekly Clinics 16+ MONDAYS 6:30- 7:50PM 1/4 - 2/22 $48
Coach Lee's Weekly Clinic 16+ TUESDAYS 1:00 - 2:00PM 1/5 - 2/23 $39
Coach Tanner's Weekly Clinics
CLINIC AGE DAY TIME SESSION DAILY FEE $
Coach Tanner's Hit With A Pro Clinic 16+ TUESDAYS 12:00 - 1:00PM 1/5 - 2/23 $39
Coach West's Weekly Clinic (NTRP 3.5 - 4.0)
CLINIC AGE DAY TIME SESSION DAILY FEE $
Coach West's Weekly Clinic 16+ WEDNESDAYS 10:00 - 11:00AM 1/6 - 2/24 $39""",
    )
    result = collect(
        monkeypatch, {HOME: index, PDF: clinics}, programs=[Club(club=VENUE, pages=[HOME])]
    )
    assert not result["warnings"]
    rows = result["weekly_guide"]["options"]
    assert [
        (s["title"], s["level"], s["date"], s["start"], s["end"], s["price"]) for s in rows
    ] == [
        (
            "Coach Grey's Weekly Clinic",
            "2.5 - 3.0",
            "2027-01-04",
            "18:30",
            "19:50",
            "$48 per class",
        ),
        (
            "Coach Tanner's Hit With A Pro Clinic",
            "",
            "2027-01-05",
            "12:00",
            "13:00",
            "$39 per class",
        ),
    ]
    for row in rows:
        assert row["url"] == PDF and row["signup_url"] == PORTAL
        assert row["basis"] == "term" and row["fee_basis"] == "class" and "spots" not in row
    assert not seasonal_slots(
        replace(clinics, text=clinics.text.replace("16+", "12+")), VENUE, 2027
    )


def test_regular_term_fees_and_levels_are_bounded_by_table_headers(monkeypatch):
    index = replace(
        INDEX, link_details=(PageLink(PDF, "Adult Tennis | Winter 2027 View Schedule"),)
    )
    page = replace(
        TABLE,
        text="""EX ∙ WINTER 2027 ∙ ADULT TENNIS
8-Week Session
Adult Specialty Tennis Programs ★ Instructor approval required for NTRP classes
CLASS/LEVEL RATIO DAY TIME SESSION II RESIDENT $ NON-RES $
Adult Cardio 8:1 MON 10 - 11AM 1/4 - 2/22 damaged $235
Adult 3.0 NTRP ★ 5:1 MON 6:30p-7:50p 1/4-2/22 $250 $290
Adult NTRP 3.5 5:1 MON 8:00p-9:20p 1/4-2/22 $250 $290
Adult Beginning Tennis (1.5)
DAY RATIO TIME SESSION RES $ NON-RES $
TUE 8:1 6:10 - 7:30pm 1/5 - 2/23 $230 $256
Adult Academy (Approval Required)
NTRP DAY RATIO TIME SESSION RES $ NON-RES $
3.0 THUR 5:1 8 - 9:20pm 1/7 - 2/25 $360 $410
3.0 FRI 5:1 7 - 8:20pm 1/7 - 2/25 $360 $410
3.0 SAT 5:1 7 - 8:20pm 1/9 - 2/20 $360 $410
Adult Pickleball
DAY RATIO TIME SESSION RES $ NON-RES $
SUN 8:1 9 - 10am 1/10 - 2/28 $100 $130""",
    )
    result = collect(
        monkeypatch, {HOME: index, PDF: page}, programs=[Club(club=VENUE, pages=[HOME])]
    )
    assert not result["warnings"]
    rows = result["weekly_guide"]["options"]
    assert [(r["date"], r["title"], r["price"]) for r in rows] == [
        ("2027-01-04", "Adult Cardio", ""),
        ("2027-01-04", "Adult 3.0 NTRP", "$250 resident / $290 non-resident for 8 weeks"),
        ("2027-01-07", "Adult Academy 3.0", "$360 resident / $410 non-resident for 8 weeks"),
    ]
    assert rows[1]["access"] == "Instructor approval required"
    assert rows[2]["access"] == "Club approval required"
    assert all(r["fee_basis"] == "term" and "spots" not in r and not r["signup_url"] for r in rows)
    full = seasonal_slots(page, VENUE, 2027)
    assert len(full) == 40
    assert {r["level"] for r in full} == {"", "1.5", "3.0", "3.5"}
    assert not seasonal_slots(page, VENUE, 2026)
    assert not seasonal_slots(replace(page, text=page.text + "\nNo classes Jan 18"), VENUE, 2027)
    assert not seasonal_slots(replace(page, content_type="text/html"), VENUE, 2027)


def test_holiday_policy_only_adjusts_the_publishing_clubs_recurring_schedule(monkeypatch):
    faq = Page(
        "https://example.org/faq/",
        "Club FAQ",
        """What days of the year will the club be closed?
    Christmas Day
    Maintenance days - TBD
    Half Days or limited hours:
    Christmas Eve
    New Year's Day
    What are your special events?
    New Year's Eve""",
        (),
    )
    assert holiday_hours(faq, NOW.date(), 21) == {
        "2026-12-24": "limited",
        "2026-12-25": "closed",
        "2027-01-01": "limited",
    }
    assert not holiday_hours(replace(faq, text="Special Events\nChristmas Day"), NOW.date(), 21)
    timetable = Page(
        HOME,
        "3.0 Programs - " + VENUE,
        """Adult tennis in Example City
    Live Ball Schedule
    Thursday
    9am - 10am
    Friday
    9am - 10am""",
        (),
    )
    other = replace(timetable, url="https://other.example.org/", title="3.0 Programs - Other Club")
    result = collect(
        monkeypatch,
        {HOME: timetable, faq.url: faq, other.url: other},
        programs=[
            Club(club=VENUE, pages=[HOME, faq.url]),
            Club(club="Other Club", pages=[other.url]),
        ],
    )
    rows = result["weekly_guide"]["options"]
    assert [o["venue"] for o in rows if o["date"] == "2026-12-25"] == ["Other Club"]
    assert {(o["venue"], o["date"]) for o in rows if o.get("limited_hours_url") == faq.url} == {
        (VENUE, "2026-12-24"),
        (VENUE, "2027-01-01"),
    }
    assert result["clubs"][0]["hours_url"] == faq.url
    assert "hours" not in result["clubs"][1]


ENTRY = "https://playtennis.usta.com/example-club/BookClass/00000000-1111-2222-3333-444444444444"
SUMMARY = ENTRY.replace("BookClass", "Coaching/Summary")
WEEKLY = Page(
    HOME,
    "Clinics | Example Club",
    "Adult clinics are ongoing\nWednesday Intermediate\nAdult Clinic: 7:00pm-8:00pm, 2.5-3.0 level",
    (ENTRY,),
    link_details=(PageLink(ENTRY, "Wednesday Adult Clinic"),),
)


@pytest.mark.parametrize(
    "case", ["match", "low", "no_rating", "wrong_club", "wrong_id", "wrong_time", "offline"]
)
def test_only_exact_registration_rows_override_weekly_projection(monkeypatch, case):
    club = "Other Club" if case == "wrong_club" else "Example Club"
    title = "Rally 2.0 - 2.5" if case == "low" else "Rally 2.5 - 3.0"
    if case == "no_rating":
        title = "Rally"
    url = SUMMARY + "1" if case == "wrong_id" else SUMMARY
    clock = "6:00 pm - 7:00 pm" if case == "wrong_time" else "7:00 pm - 8:00 pm"
    detail = page_from_html(
        url,
        f"""<title>{club} - Programming / Summary</title>
        <header><h1>{club}</h1></header><h1>{title}</h1>
        <p>Age:</p><p>From 18 years old</p><p>Non-members:</p><p>$40.00</p>
        <p>Wed, Dec 23, 2026</p><p>7:00 pm - 8:00 pm</p>
        <h2>Sessions</h2><p>Wed, Dec 30, 2026</p><p>{clock}</p>
        <p>Wed, Dec 30, 2026</p><p>{clock}</p><h2>Where to find us</h2>""".encode(),
    )
    result = collect(
        monkeypatch, {HOME: WEEKLY, ENTRY: None if case == "offline" else detail}, sources=[HOME]
    )
    rows = result["weekly_guide"]["options"]
    assert rows[0]["date"] == "2026-12-23" and rows[0]["basis"] == "weekly"
    assert rows[-1]["date"] == "2027-01-06" and rows[-1]["basis"] == "weekly"
    if case == "low":
        assert len(rows) == 2
    elif case in {"match", "no_rating"}:
        assert len(rows) == 3
        assert rows[1]["title"] == title and rows[1]["price"] == "$40.00 non-member"
        assert rows[1]["url"] == SUMMARY and rows[1]["basis"] == "dated"
        assert rows[1]["level"].replace(" ", "") == "2.5-3.0"
    else:
        assert len(rows) == 3 and all(r["basis"] == "weekly" for r in rows)
