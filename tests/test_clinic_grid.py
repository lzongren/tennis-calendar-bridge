import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

from tennis_overview.clinic_grid import clinic_grid_courses
from tennis_overview.discovery_agent import DiscoveryRequest
from tennis_overview.discovery_sources import PublicSourceBackend, identity
from tennis_overview.public_web import Page, page_from_html

PDF = "https://tennis.example.org/a.pdf"
LANDING = "https://tennis.example.org/adults"
START = date(2030, 11, 18)


def row(*cells):
    return "".join(f"{cell:^28}" for cell in cells).rstrip()


def grid():
    text = "\n".join(
        [
            "[PDF page 1]",
            "Drop-in clinics: $15 resident, $25 non-resident",
            "Drop in schedule    Fall '30",
            "effective 10/10",
            row("M O N", "T U E", "W E D"),
            row("7:00p-8:30p", "9:00a-10:30a", "4:00p-5:30p"),
            row("Rallies (2.5)", "Precision (4.5)", "3.0"),
            row("", "7:30p", ""),
            row("", "No End (3.0)", ""),
            row("7-8a   9-10a", "Morning", "Evening"),
            row("Wrong Table (3.0)", "", ""),
            "Cap is 12. NTRP assessed by coach.",
        ]
    )
    return Page(PDF, "Timetable", text, (), content_type="application/pdf")


@pytest.mark.benchmark
def test_column_ownership_and_layout_change():
    rows = clinic_grid_courses(grid(), START)
    assert rows is not None
    assert [r["title"] for r in rows] == [
        "Rallies (2.5) | Monday 7:00p-8:30p",
        "Precision (4.5) | Tuesday 9:00a-10:30a",
        "Adult clinic (3.0) | Wednesday 4:00p-5:30p",
    ]
    assert not rows[0]["sessions"]
    assert rows[0]["schedule_basis"] == "published_weekly_slot"
    assert rows[0]["price"] == "$15 resident, $25 non-resident"
    assert clinic_grid_courses(grid(), date(2030, 8, 1)) == []
    assert clinic_grid_courses(grid(), date(2031, 11, 1)) == []


@pytest.mark.benchmark
def test_clinic_link_to_records_keeps_seats_and_single_price_unknown():
    async def run():
        request = DiscoveryRequest(
            city="Example City", level="NTRP 2.5-3.5", start=START, timezone="UTC"
        )
        extractor = Mock(extract=AsyncMock(return_value=()))
        landing = page_from_html(
            LANDING, f'<h1>Adult clinics</h1><a href="{PDF}">Download</a>'.encode()
        )
        backend = PublicSourceBackend(extractor, reader=AsyncMock(side_effect=[landing, grid()]))
        parent = backend.register(LANDING, "Adult clinics", 0)
        assert parent
        assert (await backend.read(parent.id, request)).clinic_download_id == identity(PDF)
        doc = await backend.read(identity(PDF), request)
        assert len(doc.records) == 2
        assert all(
            r.kind == "seasonal"
            and r.availability == "unknown"
            and r.spots_left is None
            and r.price_usd is None
            and r.starts_at is None
            for r in doc.records
        )
        assert extractor.extract.await_count == 1

    asyncio.run(run())


def test_guide_projects_weekdays_but_not_availability():
    from tennis_overview.weekly_guide import weekly_guide
    from tennis_overview.clinic_grid import local_interval

    weekly = []
    sunday = date(2030, 11, 17)
    clinic_grid_courses(grid(), sunday, weekly=weekly, venue="Example Club")
    guide = weekly_guide(sunday, "America/Los_Angeles", "2.5-3.5", weekly + weekly, [])
    assert [(o["date"], o["start"], o["end"]) for o in guide["options"]] == [
        ("2030-11-18", "19:00", "20:30"),
        ("2030-11-20", "16:00", "17:30"),
    ]
    assert all(o["basis"] == "weekly" and "spots_left" not in o for o in guide["options"])
    assert local_interval("10:30-12p") == ("10:30", "12:00")
    assert local_interval("8-8a") is None
