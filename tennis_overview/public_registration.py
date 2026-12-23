"""Read-only adapter for public USTA/ClubSpark course detail pages, not member portals."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dateutil.parser import parse

from .public_web import Page, PageLink

_SUMMARY = re.compile(
    r"https://playtennis\.usta\.com/([A-Za-z0-9-]+)/(?:BookClass|Coaching/Summary)/"
    r"([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})",
    re.I,
)


def adult_clinic_links(page: Page) -> list[PageLink]:
    return [
        link
        for link in page.link_details
        if _SUMMARY.fullmatch(link.url)
        and re.search(r"\badult\b.*\bclinic\b", link.title, re.I)
        and not re.search(r"\b(pickleball|junior|youth|private)\b", link.title, re.I)
    ]


def confirm_weekly_dates(
    courses: list[dict[str, Any]], link: PageLink, detail: Page, zone: str, start: date
) -> None:
    """Replace only matching projections, and only with dated registration rows."""
    source, target = _SUMMARY.fullmatch(link.url), _SUMMARY.fullmatch(detail.url)
    if not source or not target or source.groups() != target.groups():
        return
    before, _, table = detail.text.partition("\nSessions\n")
    if not table or not re.search(
        r"\bAdult Clinic\b|\bFrom (?:16|17|18) years old\b", before, re.I
    ):
        return
    if re.search(r"\b(junior|youth|pickleball|private)\b", detail.heading, re.I):
        return
    table = table.split("\nWhere to find us", 1)[0]
    registered = registration_courses(replace(detail, text=table), zone, start)
    if not registered:
        return
    course = registered[0]
    rating = re.search(r"\b[1-7]\.[05](?:\s*[-–]\s*[1-7]\.[05])?\+?", detail.heading)
    price = re.search(r"^Non-members:\n((?:from )?\$\d+(?:\.\d\d)?)$", before, re.M | re.I)
    dated = [
        session
        for session in course["sessions"]
        if re.match(
            datetime.fromisoformat(session["starts_at"]).strftime("%A") + r"\b", link.title, re.I
        )
    ]
    candidates = [
        c
        for c in courses
        if c.get("schedule_basis") == "weekly_timetable"
        and c["club"].casefold() == course["club"].casefold()
        and any(session in c["sessions"] for session in dated)
    ]
    if len(candidates) != 1:
        return
    original = candidates[0]
    course.update(
        sessions=[s for s in dated if s in original["sessions"]],
        level=rating[0] if rating else original["level"],
        price=f"{price[1]} non-member" if price else "",
        schedule_basis="published_dates",
    )
    original["sessions"] = [s for s in original["sessions"] if s not in dated]
    courses.append(course)


def registration_courses(page: Page, zone: str, start: date) -> list[dict[str, Any]] | None:
    parsed = urlsplit(page.url)
    if parsed.hostname != "playtennis.usta.com" or not re.search(
        r"/Coaching/(?:Course|Summary)/", parsed.path, re.I
    ):
        return None  # Other public pages use the generic model extractor.
    if not page.heading:
        return None
    lines = page.text.splitlines()
    sessions: dict[str, dict[str, str]] = {}
    evidence = []
    dated = False
    for i, line in enumerate(lines):
        if not re.fullmatch(
            r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*,\s*\w+\s+\d{1,2},\s*20\d{2}", line
        ):
            continue
        dated = True
        try:
            day = parse(line).date()
            if not start <= day < start + timedelta(days=28):
                continue
            if day.strftime("%a").lower() != line[:3].lower():
                continue
            for time_line in lines[i + 1 : i + 4]:
                match = re.fullmatch(
                    r"(\d{1,2}:\d{2}\s*[ap]m)\s*[-\u2013]\s*(\d{1,2}:\d{2}\s*[ap]m)",
                    time_line,
                    re.I,
                )
                if not match:
                    continue
                begins, ends = [
                    datetime.combine(day, parse(t).time(), ZoneInfo(zone)) for t in match.groups()
                ]
                if ends <= begins or any(
                    dt.astimezone(timezone.utc).astimezone(ZoneInfo(zone)) != dt
                    for dt in (begins, ends)
                ):
                    continue
                sessions[begins.isoformat()] = {
                    "starts_at": begins.isoformat(),
                    "ends_at": ends.isoformat(),
                }
                evidence.append(f"{line} {time_line}")
                break
        except (ValueError, OverflowError):
            continue
    if not dated:
        return None
    if not sessions:
        return []  # Explicitly past/out-of-window courses are not undated suggestions.

    def label_value(label: str) -> str:
        try:
            return lines[lines.index(label) + 1][:240]
        except (ValueError, IndexError):
            return ""

    return [
        {
            "id": hashlib.sha256(page.url.encode()).hexdigest()[:20],
            "title": page.heading,
            "club": page.title.split(" - Programming")[0],
            "venue": label_value("Where to find us"),
            "level": label_value("Level:"),
            "price": label_value("Price:"),
            "signup_url": page.url,
            "source_url": page.url,
            "availability": "Not checked",
            "evidence": "\n".join(dict.fromkeys(evidence)),
            "sessions": sorted(sessions.values(), key=lambda s: s["starts_at"]),
        }
    ]
