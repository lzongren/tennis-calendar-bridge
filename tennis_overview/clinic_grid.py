"""Read fixed-width weekday columns in a publisher-linked adult clinic PDF."""

import hashlib
import re
from datetime import date, timedelta
from typing import Any

from .public_web import Page
from .public_schedules import WEEKDAYS

CELL = re.compile(r"\S+(?: \S+)*")
CLOCK = r"(?:1[0-2]|0?[1-9])(?::[0-5]\d)?"
SLOT = re.compile(rf"{CLOCK}(?:\s*[ap]m?)?\s*[-\u2013]\s*{CLOCK}\s*[ap]m?", re.I)
LEVEL = r"[1-7]\.[05]\s*\+?"
ENTRY = re.compile(rf"(?:(?P<name>[a-z][a-z -]+)\s+\((?P<named>{LEVEL})\)|(?P<bare>{LEVEL}))", re.I)
DAYS = {key.lower(): day for day in WEEKDAYS for key in (day, day[:3])}


def local_interval(slot: str) -> tuple[str, str] | None:
    bounds = re.split(r"\s*[-\u2013]\s*", slot.lower())

    def minutes(clock: str) -> list[int]:
        match = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*([ap])?m?", clock)
        if not match or not 1 <= int(match[1]) <= 12 or int(match[2] or 0) >= 60:
            return []
        base = int(match[1]) % 12 * 60 + int(match[2] or 0)
        return [
            base + offset for marker, offset in (("a", 0), ("p", 720)) if match[3] in (None, marker)
        ]

    if len(bounds) != 2:
        return None
    intervals = [(a, b) for a in minutes(bounds[0]) for b in minutes(bounds[1]) if 0 < b - a <= 240]
    if len(intervals) != 1:
        return None
    a, b = intervals[0]
    return f"{a // 60:02}:{a % 60:02}", f"{b // 60:02}:{b % 60:02}"


def clinic_grid_courses(
    page: Page, start: date, *, weekly: list[dict[str, str]] | None = None, venue: str = ""
) -> list[dict[str, Any]] | None:
    if page.content_type != "application/pdf" or "[PDF page 2]" in page.text:
        return None
    lines = page.text.splitlines()
    for index, line in enumerate(lines):
        heads = list(CELL.finditer(line))
        days = [DAYS.get(h[0].replace(" ", "").lower(), "") for h in heads]
        if len(days) >= 3 and all(days) and len(days) == len(set(days)):
            break
    else:
        return None
    prefix = "\n".join(lines[:index])
    season = re.search(
        r"\b(Spring|Summer|Fall|Autumn|Winter)\s+(?:20|['\u2019])(\d{2})\b", prefix, re.I
    )
    since = re.search(r"\beffective\s+(\d{1,2})/(\d{1,2})\b", prefix, re.I)
    if not (season and since and re.search(r"\bNTRP\b", page.text, re.I)):
        return None
    try:
        effective = date(2000 + int(season[2]), int(since[1]), int(since[2]))
    except ValueError:
        return []
    if start < effective or start.year != effective.year:
        return []
    prices = re.findall(r"^\s*drop[- ]in clinics:\s*([^\n]+)\s*$", prefix, re.I | re.M)
    price = prices[0].strip() if len(prices) == 1 and "$" in prices[0] else ""
    centers = [(h.start() + h.end() - 1) / 2 for h in heads]
    cuts = [(a + b) / 2 for a, b in zip(centers, centers[1:])]
    slots = [""] * len(days)
    by_day: dict[str, list[dict[str, Any]]] = {day: [] for day in days}
    for line in lines[index + 1 :]:
        # Examine the whole row before updating any column. Multiple cells in
        # one column or a cell across a gutter can mark a different table.
        cells = {}
        segments = list(CELL.finditer(line))
        for cell in segments:
            col = sum(c < cell.start() for c in cuts)
            if col in cells or any(cell.start() <= c < cell.end() - 1 for c in cuts):
                break
            cells[col] = cell[0]
        if len(cells) != len(segments):
            break
        for col, value in cells.items():
            if SLOT.fullmatch(value):
                slots[col] = value
                continue
            label = ENTRY.fullmatch(value)
            if not (label and slots[col]):
                # A new, unrecognized numeric/time header must not inherit
                # the last complete interval in this column.
                if re.match(r"\d", value):
                    slots[col] = ""
                continue
            if re.search(r"\b(junior|youth|kids?|pickleball|pilates|golf)\b", value, re.I):
                continue
            day, slot = days[col], slots[col]
            level = (label["bare"] or label["named"]).strip()
            title = f"{label['name'] or 'Adult clinic'} ({level}) | {day} {slot}"
            evidence = "\n".join([season[0], since[0], price, heads[col][0], slot, value])
            if weekly is not None and (times := local_interval(slot)):
                projected = start + timedelta(days=(WEEKDAYS.index(day) - start.weekday()) % 7)
                if projected.year == effective.year:
                    weekly.append(
                        dict(
                            title=label["name"] or "Adult clinic",
                            venue=venue,
                            date=projected.isoformat(),
                            start=times[0],
                            end=times[1],
                            level=level,
                            url=page.url,
                            price=price,
                            basis="weekly",
                        )
                    )
            by_day[day].append(
                {
                    "id": hashlib.sha256(f"{page.url}\n{evidence}".encode()).hexdigest()[:20],
                    "title": title,
                    "level": level,
                    "price": price,
                    "evidence": evidence,
                    "source_url": page.url,
                    "signup_url": page.url,
                    "sessions": [],
                    "schedule_basis": "published_weekly_slot",
                    "schedule_note": f"{season[0]}, {since[0]}. Published weekly slot; confirm the date with the club.",
                }
            )
    # The agent has a per-document result cap. Prioritize the requested weekday.
    order = WEEKDAYS[start.weekday() :] + WEEKDAYS[: start.weekday()]
    return [course for day in order for course in by_day.get(day, [])]
