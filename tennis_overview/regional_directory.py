"""Bounded, anonymous discovery from CourtReserve's public regional HTML listings."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from geographiclib.geodesic import Geodesic
from geonamescache import GeonamesCache

from .discovery_geography import gazetteer, resolve_city
from .player_event import event_path
from .public_web import fetch_resource

ORIGIN = "https://courtreserve.com"
RADIUS_METERS = 40_000
MAX_TOWNS = 6
MAX_RESULTS = 8
MAX_PAGES_PER_TOWN = 2
OTHER = re.compile(
    r"\b(pickleball|padel|golf|pilates|junior|academy|kids|youth|red ball|orange ball|green ball|private|pvt|fitness)\b",
    re.I,
)
GROUP = re.compile(
    r"\b(adult|clinic|drills?|doubles|group|tennis|strokes?|backhand|forehand|live ball)\b", re.I
)
YOUTH_OR_MAKEUP = re.compile(
    r"\b(?:make[- ]?up|super (?:green|orange|red)|(?:tournament )?yellow (?:group|ball)|"
    r"ages? \d+[-–]\d+|under \d+|\d+u|teen[s]?)\b",
    re.I,
)


def read_listing(url: str) -> bytes:
    final, _, body = fetch_resource(url, ("text/html",))
    if final.rstrip("/") != url.rstrip("/"):
        raise ValueError("Directory redirected away from requested listing")
    return body


def facilities(body: bytes, state: str) -> list[tuple[str, str, str]]:
    return [(slug, town, club) for slug, town, club, _ in facility_pages(body, state)]


def facility_pages(body: bytes, state: str) -> list[tuple[str, str, str, str]]:
    """Take the town label and route slug from the same tennis facility card."""
    towns = []
    for article in BeautifulSoup(body, "html.parser").select("article"):
        anchor = article.select_one("h3 a[href]")
        location = article.find("p")
        if not anchor or not location:
            continue
        link = urlsplit(urljoin(ORIGIN, str(anchor["href"])))
        match = re.fullmatch(
            rf"/players/courts/us/{re.escape(state)}/([a-z0-9-]+)/[a-z0-9-]+", link.path
        )
        if (
            link.scheme == "https"
            and link.netloc == "courtreserve.com"
            and not (link.query or link.fragment)
            and match
        ):
            towns.append(
                (
                    match[1],
                    location.get_text(" ", strip=True).split(",")[0].casefold(),
                    anchor.get_text(" ", strip=True).casefold(),
                    link.geturl(),
                )
            )
    return towns


def dated_cards(
    page: BeautifulSoup,
    day: date,
    level: str,
    clubs: set[str],
    *,
    weekly: list[dict[str, str]] | None = None,
    horizon: int = 7,
) -> list[tuple[int, str, str, str]]:
    """Unknown ratings are verified on the detail; never borrow adjacent card fields."""
    from .discovery import matches_level

    rows: list[tuple[int, str, str, str]] = []
    for card in page.select("article"):
        anchors = card.select("h3 a[href]")
        times = card.select("time[datetime]")
        if len(anchors) != 1 or len(times) != 1:
            continue
        venue_lines = [
            p.get_text(" ", strip=True).split("·")
            for p in card.find_all("p")
            if "·" in p.get_text()
        ]
        if len(venue_lines) != 1 or (venue := venue_lines[0][0].strip()).casefold() not in clubs:
            continue
        try:
            start = datetime.fromisoformat(str(times[0]["datetime"]))
        except ValueError:
            continue
        title = anchors[0].get_text(" ", strip=True)
        url = urljoin(ORIGIN, str(anchors[0]["href"]))
        if not event_path(url) or not title or OTHER.search(title) or YOUTH_OR_MAKEUP.search(title):
            continue
        if not matches_level({"title": title}, level):
            continue
        if weekly is not None and day <= start.date() < day + timedelta(days=horizon):
            # A listed price and start are public leads, not inventory or proof
            # of an end time, guest access, or an exact numeric rating.
            wanted = re.findall(r"[1-7]\.[05]", level)
            beginner = re.search(r"\b(beginner|introductory|learn to play)\b", title, re.I)
            if (GROUP.search(title) or re.search(r"\bdrop[ -]in\b", title, re.I)) and not (
                beginner and wanted and min(map(float, wanted)) >= 3.5
            ):
                cost = venue_lines[0][-1].strip()
                weekly.append(
                    dict(
                        title=title[:240],
                        venue=venue,
                        url=url,
                        date=start.date().isoformat(),
                        start=start.strftime("%H:%M"),
                        end="",
                        price=cost if re.fullmatch(r"\$\d+(?:\.\d{2})?|Free", cost, re.I) else "",
                        basis="listed",
                        access="Not verified",
                    )
                )
        if start.date() != day:
            continue
        rows.append((0 if GROUP.search(title) else 1, title[:240], url, venue))
    return rows


def next_listing(page: BeautifulSoup, base: str) -> str | None:
    """Follow published pagination only, on this city listing and never a detail or action URL."""
    links = page.select("a[rel~=next][href], link[rel~=next][href]")
    choices = set()
    for link in links:
        url = urljoin(base, str(link["href"]))
        target = urlsplit(url)
        if (
            target.scheme == "https"
            and target.netloc == "courtreserve.com"
            and target.path == urlsplit(base).path
            and not target.fragment
            and re.fullmatch(r"page=[1-9][0-9]{0,3}", target.query)
        ):
            choices.add(url)
    return next(iter(choices)) if len(choices) == 1 else None


def regional_courses(
    city: str,
    level: str,
    day: date,
    *,
    read: Callable[[str], bytes] = read_listing,
    cutoffs: list[dict[str, str]] | None = None,
    operators: list[dict[str, str]] | None = None,
    horizon: int = 7,
    weekly: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    center = resolve_city(city)
    if not center or center["countrycode"] != "US":
        return []
    state_code = center["admin1code"]
    state_name = gazetteer().get_us_states()[state_code]["name"].lower().replace(" ", "-")
    root = f"{ORIGIN}/players/tennis-courts/us/{state_name}"
    venues = facility_pages(read(root), state_name)
    towns = {slug: town for slug, town, _, _ in venues}
    names = set(towns.values())
    # Include smaller suburbs represented in facility listings, without expanding
    # every large city's normal web searches or using the visitor's IP location.
    local: dict[str, float] = {}
    for town in GeonamesCache(min_city_population=5000).get_cities().values():
        if town["countrycode"] != "US" or town["admin1code"] != state_code:
            continue
        name = town["name"].casefold()
        if name not in names or abs(town["latitude"] - center["latitude"]) > 0.4:
            continue
        meters = Geodesic.WGS84.Inverse(
            center["latitude"], center["longitude"], town["latitude"], town["longitude"]
        )["s12"]
        if meters <= RADIUS_METERS:
            local[name] = meters
    ranked = sorted((local[name], slug) for slug, name in towns.items() if name in local)
    hits: list[tuple[int, int, float, str, str, str, str]] = []
    operator_reads = 0
    for meters, slug in ranked[:MAX_TOWNS]:
        listing: str | None = f"{ORIGIN}/players/events/us/{state_name}/{slug}"
        seen: set[str] = set()
        clubs = {club for town, _, club, _ in venues if town == slug}
        if operators is not None:
            operators.extend(
                {"club": c, "town": towns[slug], "url": url} for t, _, c, url in venues if t == slug
            )
        within_rank: dict[int, int] = defaultdict(int)
        while listing and listing not in seen and len(seen) < MAX_PAGES_PER_TOWN:
            seen.add(listing)
            try:
                page = BeautifulSoup(read(listing), "html.parser")
            except (ValueError, OSError):
                break
            for rank, title, url, club in dated_cards(
                page, day, level, clubs, weekly=weekly, horizon=horizon
            ):
                hits.append((rank, within_rank[rank], meters, title, url, listing, club))
                within_rank[rank] += 1
            following = next_listing(page, listing)
            heading = page.find("h1")
            # The publisher's "N+ upcoming programs" means this is a capped list,
            # not an assertion that the remaining hours of its last day are empty.
            if cutoffs is not None and heading and re.search(r"\b\d+\+", heading.get_text()):
                days = []
                for stamp in page.select("article time[datetime]"):
                    try:
                        days.append(datetime.fromisoformat(str(stamp["datetime"])).date())
                    except ValueError:
                        continue
                if (
                    days
                    and max(days) <= day
                    and (not following or following in seen or len(seen) >= MAX_PAGES_PER_TOWN)
                ):
                    for club in sorted(clubs):
                        cutoffs.append({"venue": club, "listing": listing, "town": towns[slug]})
            listing = following
        if weekly is not None:
            # Facility program cards can cover dates omitted by the mixed-sport city list.
            for town, _, club, url in venues:
                if town != slug or operator_reads >= 6:
                    continue
                operator_reads += 1
                try:
                    facility = BeautifulSoup(read(url), "html.parser")
                except (ValueError, OSError):
                    continue
                heading = facility.find("h1")
                if heading and heading.get_text(" ", strip=True).casefold() == club:
                    dated_cards(facility, day, level, {club}, weekly=weekly, horizon=horizon)
    unique: dict[str, dict[str, str]] = {}
    for _, _, _, title, url, listing, club in sorted(hits):
        unique.setdefault(url, {"url": url, "title": title, "listing": listing, "club": club[:240]})
    return list(unique.values())[:MAX_RESULTS]
