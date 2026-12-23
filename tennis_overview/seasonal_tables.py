"""Public, publisher-linked adult tennis schedules with explicit dates and fees."""

import re
from datetime import date, timedelta
from urllib.parse import urlsplit

from .browser_protocol import read_url
from .clinic_grid import SLOT, local_interval
from .public_web import Page


def schedule_downloads(page: Page) -> dict[str, int]:
    """Use the publisher's season year, not the year of the refresh."""
    downloads: dict[str, int] = {}
    for link in page.link_details:
        if not re.match(
            r"^(?:adult (?:tennis )?holiday camps?\b|"
            r"(?:adult tennis|weekly coach specific clinics) \| (?:winter|spring|summer|fall) 20\d\d\b)",
            link.title,
            re.I,
        ) or re.search(r"\b(?:youth|pickleball|junior|kids)\b", link.title, re.I):
            continue
        try:
            target = urlsplit(read_url(link.url))
        except ValueError:
            continue
        years = set(re.findall(r"\b20\d\d\b", link.title))
        if (
            len(years) == 1
            and target.netloc == urlsplit(page.url).netloc
            and target.path.lower().endswith(".pdf")
            and not target.query
        ):
            downloads[link.url] = int(years.pop())
    return downloads


_CAMP_DAY = {"M": 0, "Tu": 1, "W": 2, "Th": 3, "F": 4, "Sa": 5, "Su": 6}
_CAMP_DATE = r"\d{1,2}/\d{1,2}(?:/(?:20)?\d{2})?"
_CAMP_ROW = re.compile(
    rf"(.+?)\s+([A-Za-z]+)\s*[-–]\s*([A-Za-z]+)\s+({_CAMP_DATE})\s*[-–]\s*"
    rf"({_CAMP_DATE})\s+({SLOT.pattern})\s+(\$\d+(?:\.\d{{2}})?)\s+(\$\d+(?:\.\d{{2}})?)",
    re.I,
)


def _calendar_day(value: str, year: int) -> date:
    month, day, *explicit = map(int, value.split("/"))
    if explicit:
        year = explicit[0] if explicit[0] >= 2000 else 2000 + explicit[0]
    return date(year, month, day)


_PORTAL = re.compile(r"https://app\.courtreserve\.com/Online/Portal/Index/\d{1,10}")


def _registration_portal(page: Page) -> str:
    portals = {
        url
        for url in page.links
        if _PORTAL.fullmatch(url)
        and re.search(r"Register on CourtReserve:\s+" + re.escape(url) + r"(?:\s|$)", page.text)
    }
    return next(iter(portals)) if len(portals) == 1 else ""


def matches_club_portal(index: Page, timetable: Page) -> bool:
    """A publisher may host several branches' identically titled PDFs."""
    portals = {
        link.url
        for link in index.link_details
        if _PORTAL.fullmatch(link.url) and re.search(r"\bregister\b", link.title, re.I)
    }
    portal = _registration_portal(timetable)
    return not portals or not portal or portals == {portal}


def holiday_camp_slots(page: Page, venue: str, year: int) -> list[dict[str, str]]:
    """Expand contiguous, weekday-checked adult tennis camp rows, never adjacent sports."""
    if page.content_type != "application/pdf":
        return []
    portal = _registration_portal(page)
    rows = []
    active = False
    for line in page.text.splitlines():
        text = " ".join(line.split())
        if not text:
            continue
        if text.upper() == "ADULT TENNIS HOLIDAY CAMPS DAY DATES TIME R FEE NR FEE":
            active = True
            continue
        if not active:
            continue
        match = _CAMP_ROW.fullmatch(text)
        if not match:
            active = False
            continue
        title, left, right, first, last, clock, resident, visitor = match.groups()
        if re.search(r"\b(?:youth|juniors?|kids?|pickleball|skip|except|excluding)\b", title, re.I):
            continue
        try:
            start = _calendar_day(first, year)
            finish = _calendar_day(last, start.year)
            if finish < start and start.month == 12 and finish.month == 1 and last.count("/") == 1:
                finish = _calendar_day(last, start.year + 1)
        except ValueError:
            continue
        days = (finish - start).days + 1
        if (
            not 1 <= days <= 7
            or start.year not in (year, year + 1)
            or start.weekday() != _CAMP_DAY.get(left.title())
            or finish.weekday() != _CAMP_DAY.get(right.title())
            or not (times := local_interval(clock))
        ):
            continue
        level, sep, _ = title.partition(" - ")
        for offset in range(days):
            rows.append(
                dict(
                    venue=venue,
                    title="Adult tennis camp: " + title,
                    date=str(start + timedelta(days=offset)),
                    start=times[0],
                    end=times[1],
                    level=level if sep else "",
                    price=f"{resident} resident / {visitor} non-resident for {days}-day camp",
                    access="Confirm NTRP and registration with the club",
                    url=page.url,
                    signup_url=portal,
                    basis="dated",
                )
            )
    return rows


# All four layouts end in the clock, term dates and either a daily rate or
# two term fees. Read the leading columns only under their own table header.
_DAY = r"(?P<day>Mon|Tues?|Wed|Thu(?:rs?)?|Fri|Sat|Sun)"
_RATIO = r"(?P<ratio>\d{1,2}:1)"
_COLUMNS = {
    "classes": re.compile(rf"(?P<title>.+?) {_RATIO} {_DAY}", re.I),
    "group": re.compile(rf"{_DAY} {_RATIO}", re.I),
    "academy": re.compile(rf"(?P<title>[1-7]\.[05]\+?(?: Intro)?) {_DAY} {_RATIO}", re.I),
    "daily": re.compile(
        r"(?P<title>.+? Clinics?) (?:16|17|18)\+ "
        r"(?P<day>Mondays|Tuesdays|Wednesdays|Thursdays|Fridays|Saturdays|Sundays)",
        re.I,
    ),
}
_TERM = re.compile(
    rf"(.+?) ({SLOT.pattern}) (\d{{1,2}}/\d{{1,2}})\s*[-–]\s*(\d{{1,2}}/\d{{1,2}}) (.+)", re.I
)
_FEE = r"\$\d+(?:\.\d{2})?"
_RATING = re.compile(r"\b[1-7]\.[05](?:\s*[-–]\s*[1-7]\.[05])?\b\+?")
_NON_GROUP = re.compile(
    r"\b(?:private|youth|juniors?|kids|pickleball|league|cancell?ed|RADD)\b", re.I
)


def _table_kind(line: str) -> str:
    if re.fullmatch(
        r"CLASS(?:/LEVEL)? RATIO DAY TIME SESSION(?: II)? RESIDENT \$ NON-RES \$", line
    ):
        return "classes"
    if line == "DAY RATIO TIME SESSION RES $ NON-RES $":
        return "group"
    if line == "NTRP DAY RATIO TIME SESSION RES $ NON-RES $":
        return "academy"
    if line == "CLINIC AGE DAY TIME SESSION DAILY FEE $":
        return "daily"
    return ""


def _term_days(first: str, last: str, year: int, weekday: str, weeks: int | None) -> list[date]:
    try:
        start, end = _calendar_day(first, year), _calendar_day(last, year)
        if end < start and start.month == 12 and end.month == 1:
            end = _calendar_day(last, year + 1)
    except ValueError:
        return []
    if not 0 <= (end - start).days < 7 * 16:
        return []
    if any(d.strftime("%a").casefold() != weekday[:3].casefold() for d in (start, end)):
        return []
    days = [start + timedelta(days=n) for n in range(0, (end - start).days + 1, 7)]
    return days if weeks is None or weeks == len(days) else []


def seasonal_slots(page: Page, venue: str, year: int) -> list[dict[str, str]]:
    """Keep coach-specific daily clinics separate from prepaid adult programs."""
    if page.content_type != "application/pdf":
        return []
    lines = [" ".join(s.split()) for s in page.text.splitlines() if s.strip()]
    season = r"(?:winter|spring|summer|fall)"
    head = " ".join(lines[:3])
    daily = bool(re.search(rf"\b{season} tennis clinics {year} (?:16|17|18)\+", head, re.I))
    if not daily and not re.search(rf"\b{season} {year} [∙·•] adult tennis\b", head, re.I):
        return []
    # A shortened schedule with unknown omitted dates must not be expanded.
    if re.search(r"\b(?:no classes|no clinics|skip|excluding|except)\b", page.text, re.I):
        return []
    weeks = set(re.findall(r"\b(\d{1,2})-week session\b", page.text, re.I))
    if not daily and len(weeks) != 1:
        return []
    count = None if daily else int(weeks.pop())
    portal = _registration_portal(page)
    academy_approval = "adult academy (approval required)" in page.text.casefold()
    instructor_approval = "instructor approval required" in page.text.casefold()
    out = []
    kind = heading = ""
    for index, line in enumerate(lines):
        if header := _table_kind(line):
            kind = header if daily == (header == "daily") else ""
            heading = lines[index - 1] if index else ""
            continue
        if not kind or len(line) > 250 or not (row := _TERM.fullmatch(line)):
            kind = ""
            continue
        prefix, clock, first, last, fees = row.groups()
        fields = _COLUMNS[kind].fullmatch(prefix)
        if not fields or not (interval := local_interval(clock)) or _NON_GROUP.search(line):
            continue
        title = fields.groupdict().get("title") or heading
        access = price = ""
        if kind == "daily":
            # Some publishers misspell the Coach prefix. Require the name
            # in both the heading and row before assigning a group rating.
            if not heading.startswith("Coach ") or heading.split()[1:2] != title.split()[1:2]:
                continue
            if "Weekly Clinic" in title:
                title = heading.partition(" (NTRP")[0]
            if re.fullmatch(_FEE, fees):
                price = f"{fees} per class"
        else:
            if kind == "academy":
                title = "Adult Academy " + title
                if academy_approval:
                    access = "Club approval required"
            elif kind == "group" and not heading.startswith("Adult "):
                continue
            if "★" in title and instructor_approval:
                access = "Instructor approval required"
            title = title.replace("★", "").strip()
            # A damaged PDF cell need not invalidate an otherwise well-formed
            # row, but a lone amount is ambiguous in a two-rate table.
            if pair := re.fullmatch(rf"({_FEE}) ({_FEE})", fees):
                price = f"{pair[1]} resident / {pair[2]} non-resident for {count} weeks"
        if _NON_GROUP.search(title):
            continue
        level = _RATING.search(heading if daily else title)
        for day in _term_days(first, last, year, fields["day"], count):
            out.append(
                dict(
                    title=title,
                    venue=venue,
                    date=str(day),
                    start=interval[0],
                    end=interval[1],
                    level=level[0] if level else "",
                    price=price,
                    access=access,
                    basis="term",
                    url=page.url,
                    signup_url=portal,
                    fee_basis="class" if daily else "term",
                )
            )
    return out
