"""Regional program directories and term-bounded adult group schedules."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .browser_protocol import read_url
from .clinic_grid import local_interval
from .public_schedules import WEEKDAYS
from .public_web import Page


class Club(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    club: str = Field(min_length=1, max_length=120)
    pages: list[str] = Field(min_length=1, max_length=8)
    render: bool = False
    monthly: bool = False
    note: str = ""
    courtreserve_org: str = Field(default="", pattern=r"^[0-9]{1,10}$")
    courtreserve_branch: str = Field(default="", pattern=r"^[A-Za-z][A-Za-z -]{0,49}$")
    accusportview_site: str = Field(default="", pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")

    @model_validator(mode="after")
    def validate_sources(self) -> "Club":
        if self.courtreserve_branch and not self.courtreserve_org:
            raise ValueError("A branch requires a CourtReserve organization")
        for page in self.pages:
            read_url(page)
        return self


def catalog(city: str, path: str) -> list[Club]:
    if not path:
        return []
    regions = TypeAdapter(dict[str, list[Club]]).validate_json(Path(path).read_bytes())
    city = city.casefold().strip()
    return [
        c
        for name, clubs in regions.items()
        if city == name.casefold() or ("," not in city and city == name.split(",")[0].casefold())
        for c in clubs
    ][:12]


def _days(first: date, last: date, weekday: str) -> list[date]:
    day = first + timedelta(days=(WEEKDAYS.index(weekday) - first.weekday()) % 7)
    return [day + timedelta(days=i) for i in range(0, (last - day).days + 1, 7)]


def holiday_hours(page: Page, start: date, days: int) -> dict[str, str]:
    """Only dates named in the venue's annual closure list, in local calendar days."""
    lines = [
        " ".join(s.lower().replace("’", "'").split()) for s in page.text.splitlines() if s.strip()
    ]
    heading = next(
        (
            i
            for i, s in enumerate(lines)
            if re.fullmatch(r"what days of the year will .{1,100} be closed\?", s)
        ),
        None,
    )
    if heading is None:
        return {}
    kind = "closed"
    policies: dict[str, str] = {}
    for line in lines[heading + 1 : heading + 17]:
        if line == "half days or limited hours:":
            kind = "limited"
        elif line.endswith("?") or line.endswith(":"):
            break
        else:
            policies[line] = kind
    result = {}
    last = start + timedelta(days=days)
    for year in range(start.year, last.year + 1):
        holidays = {
            "new year's day": date(year, 1, 1),
            "memorial day": _days(date(year, 5, 25), date(year, 5, 31), "Monday")[0],
            "independence day": date(year, 7, 4),
            "labor day": _days(date(year, 9, 1), date(year, 9, 7), "Monday")[0],
            "thanksgiving day": _days(date(year, 11, 22), date(year, 11, 28), "Thursday")[0],
            "christmas eve": date(year, 12, 24),
            "christmas day": date(year, 12, 25),
            "new year's eve": date(year, 12, 31),
        }
        for name, day in holidays.items():
            if name in policies and start <= day < last:
                result[day.isoformat()] = policies[name]
    return result


def term_slots(page: Page, venue: str) -> list[dict[str, str]]:
    """Recurring classes within an explicit season, not inferred beyond its end."""
    match = re.search(
        r"Adult tennis class schedule\s+[^·\n]+·\s+([A-Z][a-z]{2} \d{1,2})\s*[-–]\s*([A-Z][a-z]{2} \d{1,2}), (20\d\d)",
        page.text,
    )
    if not match:
        return []
    try:
        first, last = (
            datetime.strptime(f"{s} {match[3]}", "%b %d %Y").date() for s in match.group(1, 2)
        )
    except ValueError:
        return []
    if not 0 <= (last - first).days <= 180:
        return []
    excluded = set(re.findall(r"\bskip [^\n.]*?\(([A-Z][a-z]{2} \d{1,2})\)", page.text, re.I))
    lines = page.text[match.end() :].strip().splitlines()
    out = []
    ratings = {
        title: rating for rating, title in re.findall(r"^NTRP ([^\n]+)\n([^\n]+)", page.text, re.M)
    }
    for i, line in enumerate(lines):
        if line not in WEEKDAYS:
            continue
        j = i + 1
        while j + 1 < len(lines) and (times := local_interval(lines[j])):
            title = lines[j + 1]
            j += 2
            if title not in ratings or not any(link.title == title for link in page.link_details):
                continue
            for day in _days(first, last, line):
                if day.strftime("%b %d").replace(" 0", " ") in excluded:
                    continue
                out.append(
                    dict(
                        title=title,
                        venue=venue,
                        url=page.url,
                        date=str(day),
                        start=times[0],
                        end=times[1],
                        price="",
                        level=ratings[title],
                        basis="term",
                    )
                )
    return out


def monthly_slots(page: Page, venue: str) -> list[dict[str, str]]:
    """Two-column adult PDF. Shortened holiday series have no knowable skip dates."""
    header = re.search(
        r"Adult Tennis Sessions\s+([A-Z][a-z]+) (\d{1,2})\s*-\s*(\d{1,2}), (20\d{2})", page.text
    )
    if not header:
        return []
    try:
        first, last = (
            datetime.strptime(f"{header[1]} {n} {header[4]}", "%B %d %Y").date()
            for n in header.group(2, 3)
        )
    except ValueError:
        return []
    times = r"\d{1,2}:\d\d[ap]?m?\s*-\s*\d{1,2}:\d\d[ap]m"
    row = re.compile(r"(\w+)s\s+(\d+) weeks?\s*-\s*(\$\d+(?:\.\d+)?)\s+[^$\d]+?(" + times + r")\b")
    level = ""
    out = []
    for line in page.text.splitlines():
        if heading := re.match(r"\s*([1-7]\.[05])\s+", line):
            level = heading[1] if "Classes " + heading[1] in line else ""
            continue
        if not level:
            continue
        for weekday, weeks, price, clock in row.findall(line):
            if weekday not in WEEKDAYS or not (interval := local_interval(clock)):
                continue
            days = _days(first, last, weekday)
            if len(days) != int(weeks):
                continue
            for day in days:
                out.append(
                    dict(
                        title="Adult " + level,
                        venue=venue,
                        url=page.url,
                        date=str(day),
                        start=interval[0],
                        end=interval[1],
                        price=f"{price} / {weeks} weeks",
                        level=level,
                        basis="term",
                        access="Annual access pass required",
                    )
                )
    return out
