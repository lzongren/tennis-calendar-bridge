"""Aggregate saved public programs, optional club-scoped member reads and directory results."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.async_api import Error as PlaywrightError
from pydantic import SecretStr

from .browser_client import BrowserClient
from .browser_documents import BrowserDocument
from .browser_protocol import AUTH_HOST, BrowserRequest, read_url
from .browser_runtime import BrowserLaunchError, BrowserReadError, read_browser
from .clinic_grid import clinic_grid_courses
from .club_schedules import catalog, holiday_hours, monthly_slots, term_slots
from .courtreserve_discovery import RegistrationOccurrence, courtreserve_observation
from .discovery_agent import AgentDiscoveryError, DiscoveryRequest, SourceUnavailable
from .discovery_sources import clinic_download
from .models import AppConfig
from .player_event import event_path
from .public_documents import (
    read_public_document,
    run_public_worker,
    search_public_courses,
    weekly_operator,
)
from .public_registration import adult_clinic_links, confirm_weekly_dates
from .public_schedules import timetable_courses
from .public_web import Page, PageLink
from .seasonal_tables import (
    holiday_camp_slots,
    matches_club_portal,
    schedule_downloads,
    seasonal_slots,
)
from .weekly_guide import operator_slots, weekly_guide


def member_rates(text: str) -> str:
    rates = re.findall(
        r"\$(?:\d+)(?:\.\d{2})? for (?:tennis members|fitness members & non-members)\b", text, re.I
    )
    return " · ".join(rates) if len(rates) == 2 else ""


def public_event(page: Page) -> dict[str, str] | None:
    event = page.player_event
    if not event or not event_path(page.url):
        return None
    venues = {
        link.title
        for link in page.link_details
        if urlsplit(link.url).netloc in ("courtreserve.com", "player.courtreserve.com")
        and urlsplit(link.url).path.startswith("/players/courts/us/")
    }
    if len(venues) != 1:
        return None
    start = datetime.fromisoformat(event.start)
    return dict(
        title=event.title,
        venue=next(iter(venues)),
        url=page.url,
        date=start.date().isoformat(),
        start=start.strftime("%H:%M"),
        end="",
        basis="listed",
        price=event.price,
    )


async def rendered_program(url: str) -> Page:
    # Anonymous rendering only for operator-configured sites, never search hits.
    result = await read_browser(
        BrowserRequest(operation="read", url=url), Path("unused"), channel=""
    )
    if result.url != url:
        raise SourceUnavailable("Unexpected program page")
    return Page(
        url,
        result.title,
        result.text,
        tuple(link.url for link in result.links),
        link_details=tuple(PageLink(link.url, link.title) for link in result.links),
    )


async def portal_courses(
    client: BrowserClient,
    url: str,
    request: DiscoveryRequest,
    *,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Only follow same-club course links, never personal data or booking controls."""
    doc = await client.read(url)
    if doc.url != url:
        raise SourceUnavailable("Unexpected club destination")
    if isinstance(doc, BrowserDocument):
        documents = [doc]
    else:
        scope = re.fullmatch(r"/Online/(?:Portal/Index|Events/List)/(\d+)", urlsplit(url).path)
        if not scope:
            return []
        documents = []
        for link in doc.links[:12]:
            target = urlsplit(read_url(link))
            if target.hostname != AUTH_HOST or not re.fullmatch(
                rf"/Online/Events/Details/{scope[1]}/[A-Za-z0-9]+", target.path
            ):
                continue
            try:
                detail = await client.read(link)
            except SourceUnavailable as exc:
                warnings.append(f"CourtReserve: {exc.reason.value.replace('_', ' ')}")
                if exc.reason.value != "page_unavailable":
                    break
                continue
            if isinstance(detail, BrowserDocument):
                documents.append(detail)
    courses = []
    for detail in documents:
        try:
            observed = courtreserve_observation(detail, request, now=datetime.now(timezone.utc))
        except SourceUnavailable:
            warnings.append("CourtReserve: unrecognized class details")
            continue
        selected = RegistrationOccurrence(
            observed.course, observed.availability, observed.waitlist_count, observed.spots
        )
        for item in (selected, *observed.additional):
            if item.course and item.availability != "cancelled":
                c = item.course.model_dump(mode="json")
                c["availability"] = item.availability
                if item.waitlist_count is not None:
                    c["waitlist_count"] = str(item.waitlist_count)
                if item.spots is not None:
                    c["spots"] = str(item.spots)
                courses.append(c)
    return courses


def merge_sessions(options: list[dict[str, str]]) -> list[dict[str, str]]:
    """Prefer the individual occurrence. Do not combine prices or capacity across sources."""
    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for row in options:
        key = (
            row["venue"].casefold(),
            row["date"],
            row["start"],
            row.get("end", ""),
            row["title"].casefold(),
        )
        groups.setdefault(key, []).append(row)
    result = []
    for matches in groups.values():
        member = next((r for r in matches if r.get("origin") == "member"), None)
        if member:
            # Prefer an exact public detail with a count unless membership indicates full.
            exact = next(
                (
                    r
                    for r in matches
                    if r.get("basis") == "dated" and r.get("spots") and r.get("origin") != "member"
                ),
                None,
            )
            chosen = member if member.get("availability") == "full" or not exact else exact
            result.append(chosen)
        elif len(matches) > 1 and all(r["basis"] == "weekly" for r in matches):
            first = matches[0].copy()
            first["level"] = " / ".join(
                dict.fromkeys(r["level"] for r in matches if r.get("level"))
            )
            # A rating page can omit the drop-in rate. Only display fee terms
            # explicitly shared by every rating, never extend a rate to another group.
            prices = [r.get("price", "").split(" · ") for r in matches]
            first["price"] = " · ".join(
                rate for rate in prices[0] if all(rate in other for other in prices[1:])
            )
            result.append(first)
        else:
            result.extend(matches)
    return result


def overlay_member_calendars(
    location: dict[str, Any], snapshots: list[sqlite3.Row], now: datetime
) -> None:
    """Overlay private and public schedules at read time so refreshes cannot race."""
    zone = location["timezone"]
    today = now.astimezone(ZoneInfo(zone)).date()
    start = today - timedelta(days=today.weekday())
    result = location["result"] or {"checked_at": None, "warnings": []}
    location["result"] = result
    slots = []
    for snapshot in snapshots:
        captured = datetime.fromisoformat(snapshot["checked_at"])
        rows = json.loads(snapshot["slots"])
        stale = now - captured > timedelta(hours=1)
        # A new branch can sync before the next four-hour public refresh.
        clubs = result.setdefault("clubs", [])
        venue = rows[0]["venue"]
        club = next((c for c in clubs if c["club"] == venue), None)
        if club is None:
            club = {"club": venue, "url": rows[0].get("catalog_url") or rows[0]["url"]}
            clubs.append(club)
        club["checked"] = True
        club["note"] = "Edge: refresh needed" if stale else ""
        club["member_checked_at"] = snapshot["checked_at"]
        if stale:
            result.setdefault("warnings", []).append(
                f"{rows[0]['venue']}: member calendar out of date"
            )
            for row in rows:
                row.update(
                    spots="", availability="unknown", access="", waitlist_count="", stale="yes"
                )
        result["member_checked_at"] = max(
            result.get("member_checked_at", ""), snapshot["checked_at"]
        )
        slots.extend(rows)
    guide = weekly_guide(start, zone, location["level"], slots, [], horizon=21)
    public = result.get("weekly_guide", {}).get("options", [])
    public = [r for r in public if guide["start"] <= r["date"] <= guide["end"]]
    combined = merge_sessions([*guide["options"], *public])
    guide["options"] = sorted(
        combined, key=lambda row: (row["date"], row["start"], row["venue"], row["title"])
    )
    result["weekly_guide"] = guide


async def collect(location: dict[str, Any], now: datetime, app: AppConfig) -> dict[str, Any]:
    city, level, zone = (location[key] for key in ("query", "level", "timezone"))
    today = now.astimezone(ZoneInfo(zone)).date()
    start = today - timedelta(days=today.weekday())
    clubs = catalog(city, app.course_catalog_path)
    programs = {url: c for c in clubs for url in c.pages}
    listings: list[dict[str, str]] = []
    operators = []
    warnings = []
    try:
        raw = await run_public_worker(
            "directory",
            json.dumps(dict(city=city, level=level, date=str(start), week=True, days=21)).encode(),
            timeout=60,
        )
        result = json.loads(raw)
        operators = result["operators"]
        listings = result["week"]
    except (SourceUnavailable, ValueError, KeyError):
        warnings.append("Regional directory unavailable")
    # Prefer saved program pages. A repeated event path is read once, even across aliases.
    urls: dict[str, str] = {}
    try:
        results = await search_public_courses(city, level, start.year, "overview")
    except SourceUnavailable:
        results = []
        warnings.append("Web search unavailable")
    city_name = city.split(",")[0].lower()
    web = [
        r["url"]
        for r in results
        if "tennis" in r["title"].lower()
        and re.search(r"adult|clinic", r["title"], re.I)
        and urlsplit(r["url"]).hostname != AUTH_HOST
        and not event_path(r["url"])
    ][:4]
    portals = []
    for url in [*programs, *location["sources"][:4], *web, *(s["url"] for s in listings)]:
        try:
            safe = read_url(url)
        except ValueError:
            warnings.append("Unsupported source")
            continue
        if urlsplit(safe).hostname == AUTH_HOST:
            if safe not in portals:
                portals.append(safe)
            continue
        urls.setdefault(event_path(safe) or safe, safe)
    client = None
    if app.discovery_browser_url and app.discovery_browser_key:
        try:
            client = BrowserClient(app.discovery_browser_url, SecretStr(app.discovery_browser_key))
        except ValueError:
            pass
    limit = asyncio.Semaphore(3)
    remote_render = asyncio.Lock()

    async def read(url: str) -> Page | None:
        async with limit:
            try:
                if url in programs and programs[url].render:
                    try:
                        return await rendered_program(url)
                    except BrowserLaunchError:
                        # Only retry before navigation. The private worker serves one
                        # anonymous venue read at a time and rejects portal URLs.
                        if client is None:
                            raise
                        async with remote_render:
                            return await client.render_venue(url)
                return await read_public_document(url, timeout=14)
            except (BrowserReadError, PlaywrightError, SourceUnavailable, ValueError):
                return None

    if len(urls) > 24:
        warnings.append("Some details were not inspected")
    selected = list(urls.values())[:24]
    documents = await asyncio.gather(*(read(url) for url in selected))
    pages: list[Page] = []
    courses: list[dict[str, Any]] = []

    if portals:
        request = DiscoveryRequest(city=city, level=level, timezone=zone, start=start)
        for portal in portals:
            name = "CourtReserve"
            if not client:
                warnings.append(f"{name}: private browser not configured")
                continue
            try:
                async with asyncio.timeout(65):
                    courses.extend(await portal_courses(client, portal, request, warnings=warnings))
            except SourceUnavailable as exc:
                warnings.append(f"{name}: {exc.reason.value.replace('_', ' ')}")
            except (TimeoutError, AgentDiscoveryError, ValueError):
                warnings.append(f"{name}: catalog unavailable")
    hours: dict[str, tuple[str, dict[str, str]]] = {}
    # Preserve directory leads only if not contradicted by an observed detail.
    extra_reads = 12
    for url, page in zip(selected, documents):
        if page is None:
            if url not in web:
                warnings.append(f"Unavailable: {urlsplit(url).hostname}")
            continue
        if path := event_path(url):
            if event_path(page.url) != path:
                continue
            event = public_event(page)
            if event:
                listings = [s for s in listings if event_path(s["url"]) != path]
                listings.append(event)
            elif page.player_event is None:
                # Unconfirmed mixed-sport cards are not necessarily adult tennis.
                listings = [s for s in listings if event_path(s["url"]) != path]
            pages.append(page)
            continue
        pages.append(page)
        if program := programs.get(url):
            if page.url == url and (policy := holiday_hours(page, start, 21)):
                hours[program.club] = (page.url, policy)
                continue
            listings.extend(term_slots(page, program.club))
            downloads = list(schedule_downloads(page).items()) if page.url == url else []
            if len(downloads) > extra_reads:
                warnings.append("Some schedules were not inspected")
            downloads = downloads[:extra_reads]
            extra_reads -= len(downloads)
            pdfs_read = await asyncio.gather(*(read(link) for link, _ in downloads))
            for (pdf_url, year), pdf in zip(downloads, pdfs_read):
                if pdf is None or pdf.url != pdf_url:
                    warnings.append(f"{program.club}: seasonal timetable unavailable")
                    continue
                if not matches_club_portal(page, pdf):
                    warnings.append(f"{program.club}: registration portal mismatch")
                    continue
                pages.append(pdf)
                rows = holiday_camp_slots(pdf, program.club, year) or seasonal_slots(
                    pdf, program.club, year
                )
                if not rows:
                    warnings.append(f"{program.club}: seasonal timetable not recognized")
                listings.extend(rows)
            if program.monthly:
                pdfs = [
                    link.url
                    for link in page.link_details
                    if link.title == "Schedule & Prices"
                    and urlsplit(link.url).hostname == urlsplit(url).hostname
                    and urlsplit(link.url).path.endswith(".pdf")
                ]
                if not pdfs:
                    warnings.append(f"{program.club}: monthly timetable missing")
                for pdf_url in pdfs[:3]:
                    if (
                        (pdf := await read(pdf_url))
                        and pdf.url == pdf_url
                        and pdf.content_type == "application/pdf"
                    ):
                        pages.append(pdf)
                        listings.extend(monthly_slots(pdf, program.club))
                    else:
                        warnings.append(f"{program.club}: monthly timetable unavailable")
        elif (
            url not in location["sources"]
            and city_name not in (page.title + " " + page.text).lower()
        ):
            continue
        for offset in (0, 7, 14):
            listings.extend(operator_slots(page, city, start + timedelta(days=offset)))
        download = clinic_download(page)
        if download and (pdf := await read(download.url)) and pdf.url == download.url:
            pages.append(pdf)
            for offset in (0, 7, 14):
                clinic_grid_courses(
                    pdf,
                    start + timedelta(days=offset),
                    weekly=listings,
                    venue=page.title.split("|")[-1].strip(),
                )
        schedule = timetable_courses(page, zone, start) or []
        for course in schedule:
            if not course.get("price"):
                course["price"] = member_rates(course["evidence"])
        if (program or url in location["sources"]) and any(
            c.get("schedule_basis") == "weekly_timetable" for c in schedule
        ):
            links = adult_clinic_links(page)
            if len(links) > extra_reads:
                warnings.append("Some schedules were not inspected")
            links = links[:extra_reads]
            extra_reads -= len(links)
            details = await asyncio.gather(*(read(link.url) for link in links))
            for link, detail in zip(links, details):
                if detail is not None:
                    pages.append(detail)
                    confirm_weekly_dates(schedule, link, detail, zone, start)
        courses.extend(schedule)
    # A capped public directory may show only the next occurrence for each class.
    # Recover weekly programs, without borrowing that occurrence's inventory.
    candidates = [
        op for op in operators if any(s["venue"].casefold() == op["club"] for s in listings)
    ]
    schedules = await asyncio.gather(
        *(weekly_operator(o["club"], o["town"], start) for o in candidates[:2])
    )
    dated = {
        (s["venue"].casefold(), s["date"], s["start"]) for s in listings if s["basis"] == "listed"
    }
    for slots in schedules:
        for slot in slots:
            for offset in (0, 7, 14):
                when = (
                    (datetime.fromisoformat(slot["date"]) + timedelta(days=offset))
                    .date()
                    .isoformat()
                )
                if (slot["venue"].casefold(), when, slot["start"]) not in dated:
                    listings.append({**slot, "date": when})
    guide = weekly_guide(start, zone, level, listings, courses, tuple(pages), horizon=21)
    options = []
    for row in merge_sessions(guide["options"]):
        # Holiday policies qualify recurring schedules, never explicit event dates.
        if row["basis"] in ("weekly", "term") and row["venue"] in hours:
            source, policy = hours[row["venue"]]
            if policy.get(row["date"]) == "closed":
                continue
            if policy.get(row["date"]) == "limited":
                row["limited_hours_url"] = source
        options.append(row)
    guide["options"] = options
    checked_pages = {p.url for p in pages} - {url for url, _ in hours.values()}
    known: list[dict[str, Any]] = []
    for c in clubs:
        club: dict[str, Any] = dict(
            club=c.club,
            url=c.pages[0],
            note=c.note,
            checked=any(u in checked_pages for u in c.pages),
        )
        if c.club in hours:
            club["hours_url"], club["hours"] = hours[c.club]
        known.append(club)
    if not guide["options"] and warnings:
        raise SourceUnavailable("No fresh course evidence")
    return dict(
        weekly_guide=guide,
        checked_at=now.isoformat(),
        operators=operators,
        clubs=known,
        warnings=sorted(set(warnings)),
        sources_checked=len(pages),
        partial=True,
        courses=courses,
        sources=[dict(title=p.title, url=p.url, status="checked") for p in pages],
    )
