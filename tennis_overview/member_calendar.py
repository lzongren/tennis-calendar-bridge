"""Read the club's visible adult event cards and dated series, never registration actions."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .browser_protocol import AUTH_HOST, read_url
from .clinic_grid import local_interval
from .courtreserve_discovery import _date
from .discovery_agent import SourceUnavailable

DATE = re.compile(
    r"((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), [A-Z][a-z]{2} \d{1,2}(?:st|nd|rd|th)?)(?:,? (20\d\d))?, (.+?)(?: \((\d+) dates?\))?"
)
FEE = re.compile(r"\$\d+(?:\.\d\d)?(?: - \$\d+(?:\.\d\d)?)?(?: \+ tax)?")
ADULT = re.compile(r"\badult tennis\b", re.I)
RATING = re.compile(r"\b[1-7]\.[05](?:\s*[-–]\s*[1-7]\.[05])?\+?")
OTHER = re.compile(
    r"\b(?:junior|youth|private|pickleball|cancell?ed|kids|league|tournament)\b", re.I
)


def card_date(value: str, captured: date) -> date:
    m = DATE.fullmatch(value)
    if m is None:
        raise SourceUnavailable("Unsupported class date")
    return _date(m[1] + (", " + m[2] if m[2] else ""), captured)


Text = Annotated[str, Field(max_length=240)]


class CatalogCard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Text
    category: Text
    date: Text
    price: Text = ""
    slots: Text = ""
    registration_shown: bool = False
    details: str = Field(default="", max_length=2048)
    dates: list[Text] = Field(default_factory=list, max_length=21)
    session_links: dict[Text, Text] = Field(default_factory=dict, max_length=21)


class MemberCalendar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=2048)
    captured_at: AwareDatetime
    cards: list[CatalogCard] = Field(min_length=1, max_length=400)


def catalog_org(url: str) -> str:
    site = re.fullmatch(r"https://([a-z0-9][a-z0-9-]{0,62})\.my\.accusportview\.com/", url)
    if site:
        return "accusportview:" + site[1]
    match = re.fullmatch(
        r"https://app\.courtreserve\.com/Online/Events/List/(\d{1,10})(?:/[A-Za-z0-9]{1,80})?", url
    )
    if not match:
        raise ValueError("Not a club catalog")
    return match[1]


def grid_slots(reply: MemberCalendar, club: str, captured: date) -> list[dict[str, str]]:
    """A dated court grid shows occupancy, not eligibility or a drop-in price."""
    last = captured + timedelta(days=20 - captured.weekday())
    rows = []
    for card in reply.cards:
        if (
            card.category != "Tennis Adult"
            or not card.title.startswith("Tennis Adult ")
            or OTHER.search(card.title)
            or re.search(r"[@#\r\n]|\d{4}", card.title)
            or card.details
            or card.session_links
            or card.dates
            or card.registration_shown
            or card.price
        ):
            raise ValueError("Unexpected grid class")
        match = re.fullmatch(r"(20\d\d-\d\d-\d\d) (\d\d:\d\d)-(\d\d:\d\d)", card.date)
        counts = re.fullmatch(r"(\d{1,3})/(\d{1,3})", card.slots)
        if not match or not counts or not captured <= date.fromisoformat(match[1]) <= last:
            raise ValueError("Unexpected grid date or capacity")
        a, b = (datetime.fromisoformat(match[1] + "T" + x) for x in match.group(2, 3))
        used, capacity = map(int, counts.groups())
        if (
            not timedelta(minutes=15) <= b - a <= timedelta(hours=4)
            or not used <= capacity
            or not capacity
        ):
            raise ValueError("Inconsistent grid cell")
        rating = RATING.search(card.title)
        rows.append(
            dict(
                title=card.title,
                venue=club,
                date=match[1],
                start=match[2],
                end=match[3],
                basis="dated",
                level=rating[0] if rating else "",
                url=reply.url,
                signup_url=reply.url,
                price="",
                availability="full" if used == capacity else "unknown",
                spots=str(capacity - used),
                access="Check sales window and eligibility",
                waitlist_count="",
                origin="member",
                checked_at=reply.captured_at.isoformat(),
            )
        )
    return rows


def member_slots(
    reply: MemberCalendar, club: str, now: datetime, zone: str, *, branch: str = ""
) -> list[dict[str, str]]:
    url = reply.url
    org = catalog_org(url)
    if not timedelta(minutes=-1) <= now - reply.captured_at < timedelta(minutes=10):
        raise ValueError("Stale calendar")
    captured = reply.captured_at.astimezone(ZoneInfo(zone)).date()
    if not branch and len(reply.cards) > 100:
        raise ValueError("Too many class cards for one club")
    if org.startswith("accusportview:"):
        return grid_slots(reply, club, captured)
    categories = {f"{branch} Adult {kind}".casefold() for kind in ("Tennis Clinic", "Point Play")}
    out = []
    for card in reply.cards:
        if branch:
            if " ".join(card.category.split()).casefold() not in categories:
                continue
        elif not ADULT.search(card.category):
            continue
        m = DATE.fullmatch(card.date)
        if not m or OTHER.search(card.title):
            continue
        detail = card.details or url
        if card.details:
            target = urlsplit(read_url(detail))
            if target.hostname != AUTH_HOST or not target.path.startswith(
                f"/Online/Events/Details/{org}/"
            ):
                raise ValueError("Unexpected club")
        try:
            first = card_date(card.date, captured)
        except SourceUnavailable:
            continue
        rows = []
        if m[4]:
            for line in card.dates:
                fields = line.splitlines()
                if len(fields) not in (5, 6):
                    continue
                try:
                    day = _date(f"{fields[0].title()}, {fields[2].title()} {fields[1]}", captured)
                except SourceUnavailable:
                    continue
                if first <= day < first + timedelta(days=180):
                    rows.append(
                        (day, fields[3], fields[4], fields[5] if len(fields) == 6 else "", False)
                    )
        else:
            rows.append((first, m[3], card.price, card.slots, card.registration_shown))
        for key, href in card.session_links.items():
            if (
                sum(str(row[0]) == key for row in rows) != 1
                or not re.fullmatch(
                    rf"https://app\.courtreserve\.com/Online/Events/Details/{org}/"
                    r"[A-Za-z0-9]{1,100}(?:\?resId=\d+)?",
                    href,
                )
                or read_url(href) != href
            ):
                raise ValueError("Unexpected session link")
        for day, clock, price, status, register in rows:
            if not (times := local_interval(clock)) or OTHER.search(status):
                continue
            full = re.fullmatch(r"full(?: - (\d+) Registrant\(s\) Waitlisted)?", status, re.I)
            count = re.fullmatch(r"(\d{1,3}) (?:spots?|slots?) (?:left|available)", status, re.I)
            remaining = re.fullmatch(r"(\d{1,3}) of (\d{1,3}) spots? remaining", status, re.I)
            spots = count[1] if count else ""
            if remaining:
                if not 0 <= int(remaining[1]) <= int(remaining[2]) or not int(remaining[2]):
                    raise ValueError("Invalid remaining capacity")
                spots = remaining[1]
            sold_out = bool(full) or spots == "0"
            utr = re.search(r"\bUTR\s*[\d.]+(?:[-–][\d.]+|\+)?", card.title, re.I)
            rating = RATING.search(card.title) if branch else None
            occurrence = card.session_links.get(str(day))
            out.append(
                dict(
                    title=card.title,
                    venue=club,
                    date=str(day),
                    start=times[0],
                    end=times[1],
                    basis="dated",
                    level=utr[0] if utr else rating[0] if rating else "",
                    url=occurrence or detail,
                    signup_url=occurrence or detail,
                    catalog_url=url,
                    link_kind="occurrence"
                    if occurrence
                    else "series"
                    if card.details
                    else "catalog",
                    price=price if FEE.fullmatch(price) else "",
                    availability="full" if sold_out else "unknown",
                    access="Registration shown"
                    if (register or status == "Register") and not sold_out
                    else "",
                    spots=spots,
                    waitlist_count=full[1] if full and full[1] else "",
                    origin="member",
                    checked_at=reply.captured_at.isoformat(),
                )
            )
    return out
