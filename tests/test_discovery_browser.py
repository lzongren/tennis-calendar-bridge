"""Acceptance: public HTML -> discovery storage/API -> visible calendar entries."""

import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright, expect
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from tennis_overview import agent_discovery, discovery
from tennis_overview.discovery_sources import PublicSourceBackend, identity
from tennis_overview.models import AppConfig, Config
from tennis_overview.public_web import page_from_html
from tennis_overview.server import TennisServer

NOW = datetime(2026, 10, 25, 23, tzinfo=timezone.utc)


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


@pytest.fixture(params=["legacy", "agent"])
def populated_server(tmp_path, monkeypatch, request):
    fixtures = Path(__file__).parent / "fixtures"
    urls = ["https://club.example.org/ongoing", "https://academy.example.org/terms"]
    pages = {
        url: page_from_html(url, (fixtures / name).read_bytes())
        for url, name in zip(urls, ["discovery_ongoing.html", "discovery_terms.html"])
    }
    monkeypatch.setattr(discovery, "datetime", FrozenDateTime)
    monkeypatch.setattr(discovery, "fetch_page", lambda url: pages[url])
    monkeypatch.setattr(discovery, "search_courses", lambda *a: [])
    monkeypatch.setattr(
        discovery, "extract", lambda *a: pytest.fail("Structured schedule must not depend on LLM")
    )
    monkeypatch.setattr(discovery.DiscoveryService, "start", lambda *a: None)
    if request.param == "agent":
        details = pages[urls[1]].links
        for url in details:
            pages[url] = page_from_html(
                url,
                b"<p>Public registration information without additional dated sessions for this fixture.</p>",
            )
        calls = iter(
            [
                *(
                    ToolCallPart("search_courses", {"city": "Example City", "focus": focus})
                    for focus in ("overview", "registration", "schedule")
                ),
                *(
                    ToolCallPart("read_source", {"source_id": identity(url)})
                    for url in (*urls, *details)
                ),
                ToolCallPart("finish_discovery", {"outcome": "sources_checked"}),
            ]
        )

        async def respond(messages, info):
            if any(tool.name == "extract_courses" for tool in info.output_tools):
                return ModelResponse([ToolCallPart("extract_courses", {"courses": []})])
            return ModelResponse([next(calls)])

        @asynccontextmanager
        async def model_context(config):
            yield FunctionModel(respond)

        async def read(url):
            return pages[url]

        async def search(*args):
            return []

        monkeypatch.setattr(agent_discovery, "datetime", FrozenDateTime)
        monkeypatch.setattr(agent_discovery, "private_model", model_context)
        monkeypatch.setattr(
            agent_discovery,
            "PublicSourceBackend",
            lambda extractor, sources, **kwargs: PublicSourceBackend(
                extractor, sources, reader=read, searcher=search, **kwargs
            ),
        )
    config = Config(
        AppConfig(
            database_path=str(tmp_path / "test.db"),
            base_path="/tennis",
            timezone="America/Los_Angeles",
            discovery_enabled=True,
            discovery_agent_enabled=request.param == "agent",
            discovery_api_url="https://model.example.ts.net/v1",
            discovery_api_key="test-only-key",
            admin_token="test-admin",
        ),
        [],
        "test",
    )
    server = TennisServer(("127.0.0.1", 0), config)
    server.discovery.add(
        {
            "query": "Example City",
            "level": "3.0",
            "sources": urls,
            "timezone": "America/Los_Angeles",
        }
    )
    assert server.discovery.run_one()
    assert server.discovery.list()[0]["status"] == "ready"
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield server
    server.shutdown()
    server.server_close()
    worker.join(timeout=5)


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_realistic_source_html_reaches_calendar_and_week_navigation(
    populated_server, width, height
):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(viewport={"width": width, "height": height}, locale="en-US")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.clock.install(time=NOW)
        page.goto(f"http://127.0.0.1:{populated_server.server_port}/tennis/discover")
        expect(page.locator("#range")).to_have_text("Oct 26 - Nov 1")
        expect(page.locator("#calendar .course")).to_have_count(4)
        if populated_server.config.app.discovery_agent_enabled:
            expect(page.locator("#guide")).to_be_visible()
            expect(page.locator("#guideRows")).to_contain_text("Weekly timetable")
            expect(page.locator("#guideRows")).to_contain_text("Confirm date")
            expect(page.locator("#guideRows a").first).to_have_attribute(
                "href", re.compile("^https://")
            )
        else:
            expect(page.locator("#guide")).to_be_hidden()
        wed = page.locator('[data-start="2026-10-28T19:00:00-07:00"]')
        expect(wed).to_be_visible()
        expect(wed.locator("time")).to_have_text("7:00 PM - 8:00 PM")
        expect(wed).to_contain_text("Weekly timetable")
        # A seasonal row must never get a remaining-seat label. Render the same
        # production card with a single dated observation to cover zero as well.
        expect(wed).not_to_contain_text("at last check")
        labels = page.evaluate("""() => {
            const s = {starts_at:'2026-10-28T19:00:00-07:00', ends_at:'2026-10-28T20:00:00-07:00'};
            const c = {title:'Group clinic', signup_url:'https://example.org/', sessions:[s]};
            return [0, 1, 3, null].map(n => courseNode({...c, spots_left:n}, s).textContent);
        }""")
        assert "Full at last check" in labels[0] and "1 spot left at last check" in labels[1]
        assert "3 spots left at last check" in labels[2] and "at last check" not in labels[3]
        sat = page.locator('[data-start="2026-10-31T10:00:00-07:00"]')
        expect(sat).to_contain_text("Year inferred")
        expect(sat.locator("a")).to_have_attribute(
            "href", "https://registration.example.org/Coaching/Book/saturday-term"
        )
        expect(page.locator("#pending article")).to_have_count(2)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Next week", exact=True).click()
        expect(page.locator("#range")).to_have_text("Nov 2 - Nov 8")
        expect(page.locator('[data-start="2026-11-04T19:00:00-08:00"]')).to_be_visible()
        if width > 760:
            page.get_by_role("button", name="List", exact=True).click()
            expect(page.locator("#calendar")).to_have_class("list")
            expect(page.locator("#calendar .course")).to_have_count(4)
        assert errors == []
        browser.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_undated_only_result_is_visible_without_a_spurious_calendar(width):
    from tennis_overview.discovery_ui import discovery_html

    cfg = Config(AppConfig(base_path="/tennis", timezone="America/Los_Angeles"), [], "test")
    base = {
        "query": "Example City",
        "level": "3.0",
        "timezone": cfg.app.timezone,
        "status": "ready",
    }
    course = {
        "title": "Evening clinic | Monday 6:00p-7:30p",
        "level": "3.0",
        "source_url": "https://club.example.org/timetable.pdf",
        "signup_url": "https://club.example.org/timetable.pdf",
        "evidence": "MON 6-7:30p 3.0",
        "price": "$15 resident, $25 non-resident",
        "sessions": [],
        "spots_left": None,
        "schedule_basis": "published_weekly_slot",
        "schedule_note": "Confirm the date with the club.",
    }

    def result(courses):
        return {"courses": courses, "sources": [], "partial": True, "checked_at": NOW.isoformat()}

    dated = {
        **course,
        "schedule_basis": "published_dates",
        "sessions": [
            {"starts_at": "2026-10-26T18:00:00-07:00", "ends_at": "2026-10-26T19:30:00-07:00"}
        ],
    }
    data = {
        "enabled": True,
        "locations": [
            {**base, "id": 1, "result": result([course])},
            {
                **base,
                "id": 2,
                "result": result([dated, {**course, "schedule_basis": "unresolved"}]),
            },
            {**base, "id": 3, "status": "error", "error": "Search unavailable", "result": None},
            {
                **base,
                "id": 4,
                "status": "error",
                "error": "Search unavailable",
                "result": result([dated]),
            },
        ],
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(viewport={"width": width, "height": 844}, locale="en-US")
        page.clock.install(time=NOW)
        page.route(
            "**/tennis/discover",
            lambda r: r.fulfill(content_type="text/html", body=discovery_html(cfg)),
        )
        page.route("**/tennis/api/discovery", lambda r: r.fulfill(json=data))
        page.goto("https://app.example.org/tennis/discover")
        expect(
            page.get_by_role("heading", name="Published weekly times · Confirm dates")
        ).to_be_visible()
        expect(page.locator("#datedView")).to_be_hidden()
        page.evaluate("""() => renderGuide({
            start:'2026-10-25',end:'2026-10-31',timezone:'America/Los_Angeles',options:[
            {date:'2026-10-25',start:'13:00',end:'14:00',title:'Finished clinic',venue:'Club',basis:'weekly',url:'https://club.example.org/',price:'$20'},
            {date:'2026-10-26',start:'18:00',end:'19:00',title:'Monday clinic',venue:'Club',basis:'listed',url:'https://club.example.org/',price:'$20'}
        ]})""")
        expect(page.locator("#guideRows")).to_contain_text("No remaining options found")
        expect(page.locator("#guideRows")).not_to_contain_text("Finished clinic")
        expect(page.locator("#guideRows")).to_contain_text("Monday clinic")
        item = page.locator("#pending article")
        expect(item).to_contain_text(course["price"])
        expect(item).not_to_contain_text("spots left")
        item.locator("summary").click()
        expect(item.get_by_text(course["evidence"], exact=True)).to_be_visible()
        page.locator("#locations").select_option("2")
        expect(page.locator("#calendar .course")).to_have_count(1)
        expect(page.locator("#datedView")).to_be_visible()
        expect(page.get_by_role("heading", name="Unresolved schedules")).to_be_visible()
        page.locator("#locations").select_option("3")
        expect(page.locator("#error")).to_have_text("Search unavailable")
        expect(page.locator("#emptyWeek")).not_to_be_visible()
        page.locator("#locations").select_option("4")
        expect(page.locator("#status")).to_contain_text("Last checked")
        expect(page.locator("#calendar .course")).to_have_count(1)
        expect(page.locator("#datedView")).to_be_visible()
        browser.close()
