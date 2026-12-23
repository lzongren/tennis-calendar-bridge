"""Compare public course options without treating directory or recurring slots as bookings."""

import re
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .clinic_grid import CLOCK, local_interval
from .discovery import matches_level
from .player_event import event_path
from .public_schedules import WEEKDAYS
from .public_web import Page
from .venue_schedules import matches_row


_PROGRAM_FEE = re.compile(
    r"Price for (\d+(?:-week session| drop-in class)):\s*"
    r"(\$\d+(?:\.\d{2})?(?: \+ tax)?(?: \(prorated for \d+-minute classes\))?)",
    re.I,
)


def _program_price(lines: list[str], heading: int, end: int, title: str) -> str:
    """Read this table's adjacent fee block, never the previous program's footer."""
    if lines[end : end + 1] == ["Register"]:
        end += 1
    block = lines[end : end + 2]
    if not block or not _PROGRAM_FEE.match(block[0]):
        # Some programs publish fees between their own description and schedule.
        end = heading - int(lines[heading - 1 : heading] == ["Register"])
        begin = end
        while begin > 0 and _PROGRAM_FEE.match(lines[begin - 1]):
            begin -= 1
        if begin == end:
            return ""
        name = re.sub(r" Clinic$", "", title, flags=re.I)
        for line in reversed(lines[max(0, begin - 10) : begin]):
            if line == "Register" or line.endswith(" Schedule"):
                return ""
            if re.fullmatch(rf"{re.escape(name)}(?: Clinic)?(?: [1-7]\.[05]\+?)?", line, re.I):
                break
        else:
            return ""
        block = lines[begin:end]
    fees: list[str] = []
    for line in block:
        if not _PROGRAM_FEE.match(line):
            break
        fees.extend(f"{price} / {label}" for label, price in _PROGRAM_FEE.findall(line))
    return " · ".join(dict.fromkeys(fees))


def program_slots(page: Page, start: date) -> list[dict[str, str]]:
    """Adult program tables: weekday, time, optional allocation (not live inventory)."""
    if not re.search(r"\badult players\b|\badult tennis\b", page.text, re.I):
        return []
    lines = [" ".join(s.split()) for s in page.text.splitlines() if s.strip()]
    parts = re.split(r"\s+[-–|]\s+", page.title)
    venue = parts[-1] if len(parts) > 1 else urlsplit(page.url).hostname or ""
    heading_level = re.search(r"\b([1-7]\.[05]) Programs\b", page.title, re.I)
    day_pattern = re.compile(
        r"(" + "|".join(WEEKDAYS) + r")s?(?: \(([1-7]\.[05](?:[-–][1-7]\.[05]|\+)?)\))?", re.I
    )
    out = []
    for i, header in enumerate(lines):
        if not header.endswith(" Schedule") or not re.search(
            r"clinic|workout|live ball|drill|intensive|cardio tennis|tactics", header, re.I
        ):
            continue
        if re.search(r"junior|kids|youth|private|pickleball|senior", header, re.I):
            continue
        title = header.removesuffix(" Schedule")
        pos = i + 1
        allocation = lines[pos : pos + 1] == ["Drop-In Spots"]
        pos += int(allocation)
        section = []
        while pos + 1 < len(lines) and (match := day_pattern.fullmatch(lines[pos])):
            times = local_interval(lines[pos + 1])
            if not times:
                break
            weekday = WEEKDAYS.index(match[1].title())
            slot_day = start + timedelta(days=(weekday - start.weekday()) % 7)
            section.append(
                dict(
                    title=title,
                    venue=venue,
                    url=page.url,
                    date=slot_day.isoformat(),
                    start=times[0],
                    end=times[1],
                    level=match[2] or (heading_level[1] if heading_level else ""),
                    basis="weekly",
                    price="",
                )
            )
            pos += 2
            if allocation and pos < len(lines) and lines[pos].isdigit():
                pos += 1
        if section:
            price = _program_price(lines, i, pos, title)
            for row in section:
                row["price"] = price
        out.extend(section)
    return out


def rated_clinic_slots(page: Page, venue: str, start: date) -> list[dict[str, str]]:
    """Read weekday/time groups scoped by a rating heading and its own fee."""
    lines = [" ".join(s.split()) for s in page.text.splitlines() if s.strip()]
    if not re.search(r"adult tennis|adult clinics", page.title, re.I) or not any(
        re.fullmatch(r"weekly clinics", s, re.I) for s in lines
    ):
        return []
    heading = re.compile(r"(?:USTA|NTRP)\s+([1-7]\.[05](?:\s*[-–]\s*[1-7]\.[05]|\+)?)", re.I)
    weekdays = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
    out = []
    for i, s in enumerate(lines):
        rating = heading.fullmatch(s)
        if not rating:
            continue
        section = []
        for line in lines[i + 1 : i + 24]:
            if heading.fullmatch(line) or re.match(r"Book\b", line, re.I):
                break
            section.append(line)
        name = (
            "Live ball clinic"
            if any(re.search(r"live[- ]ball", line, re.I) for line in section)
            else "Adult clinic"
        )
        access = (
            "Club approval required"
            if any(re.search(r"approval (?:needed|required)", line, re.I) for line in section)
            else ""
        )
        days: list[str] = []
        batch: list[dict[str, str]] = []
        for line in section:
            if re.fullmatch(r"(?:MORNINGS|EVENINGS)", line, re.I):
                days.clear()
                batch.clear()
            elif re.fullmatch(rf"(?:{weekdays}|and|&|,|\s)+(?:Mornings?|Evenings?)?", line, re.I):
                days.extend(d.title() for d in re.findall(weekdays, line, re.I))
            elif days and (times := local_interval(line)):
                for weekday in dict.fromkeys(days):
                    projected = start + timedelta(
                        days=(WEEKDAYS.index(weekday) - start.weekday()) % 7
                    )
                    slot = dict(
                        title=name,
                        venue=venue,
                        url=page.url,
                        date=projected.isoformat(),
                        start=times[0],
                        end=times[1],
                        level=rating[1],
                        basis="weekly",
                        price="",
                        access=access,
                    )
                    out.append(slot)
                    batch.append(slot)
                days.clear()
            elif batch and (price := re.fullmatch(r"(\$\d+(?:\.\d{2})?) Drop[- ]In", line, re.I)):
                for item in batch:
                    item["price"] = price[1]
                    item["fee_basis"] = "class"
                batch.clear()
            else:
                break
    return out


def operator_slots(page: Page, city: str, start: date) -> list[dict[str, str]]:
    """Adjacent adult program heading and weekly clock on a locally identified page."""
    town = city.split(",")[0].strip()
    if not town:
        return []
    if re.search(rf"\b{re.escape(town)}\b", page.text[:600], re.I) and (
        programs := program_slots(page, start)
    ):
        return programs
    if not re.search(rf"\b{re.escape(town)}\b", page.title, re.I):
        return []
    lines = [s.strip() for s in page.text.splitlines() if s.strip()]
    rows = []
    for i, line in enumerate(lines[1:], 1):
        m = re.fullmatch(
            r"(\w+)s\s+(\d{1,2}(?::\d\d)?\s*(?:[ap]m?)?)\s*(?:to|[-–])\s*(\d{1,2}(?::\d\d)?\s*[ap]m?)",
            line,
            re.I,
        )
        heading = lines[i - 1]
        if (
            not m
            or m[1].title() not in WEEKDAYS
            or not re.fullmatch(
                r"Adult (?:Tennis )?(?:Clinics?|Group Lessons?|Drills?)(?:\s*\([1-7]\.[05](?:\s*-\s*[1-7]\.[05])?\))?",
                heading,
                re.I,
            )
        ):
            continue
        times = local_interval(m[2].strip() + "-" + m[3].strip())
        if not times:
            continue
        body = []
        for s in lines[i + 1 : i + 6]:
            if re.fullmatch(r"(?:Looking for|Register|Sign up|Book|View)\b.*", s, re.I) or (
                len(s) < 60 and "clinic" in s.casefold() and "$" not in s and not s.endswith(".")
            ):
                break
            body.append(s)
        fees = set(re.findall(r"\$\d+(?:\.\d{2})? per session\b", " ".join(body), re.I))
        level = re.search(
            r"\b(?:complete )?beginners? through (?:the )?([1-7]\.[05])(?: level)?",
            " ".join(body),
            re.I,
        )
        # A ceiling is not a single required rating.
        rating = f"Beginner through {level[1]}" if level else ""
        day = start + timedelta(days=(WEEKDAYS.index(m[1].title()) - start.weekday()) % 7)
        rows.append(
            dict(
                title=heading,
                venue=urlsplit(page.url).hostname or "",
                date=day.isoformat(),
                start=times[0],
                end=times[1],
                level=rating,
                url=page.url,
                price=next(iter(fees)) if len(fees) == 1 else "",
                basis="weekly",
            )
        )
    if len(rows) == 1:
        # A single-program page can disagree with its own time table. Keep
        # one weekly lead, not two invented sessions, and expose both times.
        row = rows[0]
        weekday = WEEKDAYS[date.fromisoformat(row["date"]).weekday()]
        prose = re.search(
            rf"\b{weekday}(?: nights?| evenings?| mornings?)? from "
            rf"({CLOCK}(?:\s*[ap]m?)?) to ({CLOCK}\s*[ap]m?)\b",
            page.text,
            re.I,
        )
        other = local_interval(f"{prose[1]}-{prose[2]}") if prose else None
        if other and other != (row["start"], row["end"]):
            row["alternate_start"], row["alternate_end"] = other
        site = urlsplit(page.url)
        brand = page.title.rpartition(" | ")[2].strip()
        if (
            re.fullmatch(r"[A-Za-z0-9 ]{3,60}", brand)
            and brand.replace(" ", "").lower()
            == (site.hostname or "").removeprefix("www.").split(".")[0]
        ):
            row["venue"] = brand
        for link in page.link_details:
            if link.url == f"https://{site.netloc}/contact" and re.fullmatch(
                r"Reserve a Spot in a Clinic|Sign Up for Adult Clinic", link.title, re.I
            ):
                row["contact_url"] = link.url
                break
    return rows


def weekly_guide(
    start: date,
    timezone: str,
    level: str,
    listings: list[dict[str, str]],
    courses: list[dict[str, Any]],
    pages: tuple[Page, ...] = (),
    *,
    horizon: int = 7,
) -> dict[str, Any]:
    end = start + timedelta(days=horizon - 1)
    zone = ZoneInfo(timezone)
    entries: dict[tuple[str, ...], dict[str, str]] = {}

    def add(row: dict[str, str]) -> None:
        rating = row.get("level", "")
        match_fields = (
            {**row, "level": "1.0-" + rating.split()[-1]}
            if rating.startswith("Beginner through ")
            else row
        )
        if rating.startswith("UTR") and "UTR" not in level.upper():
            match_fields = {"level": "", "title": ""}
        if not start.isoformat() <= row["date"] <= end.isoformat() or not matches_level(
            match_fields, level
        ):
            return
        key = (
            row["url"],
            row["venue"].casefold(),
            row["date"],
            row["start"],
            row["title"].casefold(),
            row.get("level", "") if row["basis"] == "weekly" else "",
        )
        entries[key] = row

    for c in courses:
        for session in c.get("sessions", []):
            a, b = (
                datetime.fromisoformat(session[k]).astimezone(zone)
                for k in ("starts_at", "ends_at")
            )
            add(
                dict(
                    title=c["title"],
                    url=c["source_url"],
                    signup_url=c.get("signup_url") or c["source_url"],
                    availability=c.get("availability", "unknown"),
                    spots=c.get("spots", ""),
                    waitlist_count=c.get("waitlist_count", ""),
                    date=a.date().isoformat(),
                    start=a.strftime("%H:%M"),
                    end=b.strftime("%H:%M"),
                    venue=c.get("club")
                    or c.get("venue")
                    or urlsplit(c["source_url"]).hostname
                    or "",
                    level=c.get("level", ""),
                    price=c.get("price", ""),
                    basis={"weekly_timetable": "weekly", "year_inferred": "inferred"}.get(
                        c.get("schedule_basis", ""), "dated"
                    ),
                )
            )
    details = {event_path(p.url): p for p in pages if p.player_event and event_path(p.url)}
    for listing in listings:
        row = listing.copy()
        key = (
            row["url"],
            row["venue"].casefold(),
            row["date"],
            row["start"],
            row["title"].casefold(),
            "",
        )
        if row["basis"] == "listed":
            p = details.get(event_path(row["url"]))
            event = p.player_event if p else None
            if (
                p
                and event
                and matches_row(
                    p,
                    row["venue"],
                    date.fromisoformat(row["date"]),
                    row["title"],
                    row["start"],
                    finish := datetime.fromisoformat(event.end).strftime("%H:%M"),
                )
            ):
                row.update(
                    end=finish,
                    price=event.price,
                    level=event.level,
                    basis="dated",
                    access="Guest checkout" if event.guest_checkout else "",
                    spots=str(event.spots),
                )
            elif key in entries:
                continue
        add(row)

    def identity(row: dict[str, str]) -> tuple[str, ...]:
        return (row["venue"].casefold(), row["date"], row["start"], row["title"].casefold())

    confirmed = {identity(r) for r in entries.values() if r["basis"] == "dated"}
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "timezone": timezone,
        "options": sorted(
            (r for r in entries.values() if r["basis"] == "dated" or identity(r) not in confirmed),
            key=lambda row: (row["date"], row["start"], row["venue"], row["title"]),
        ),
    }
