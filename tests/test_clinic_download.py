import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

from tennis_overview.discovery_agent import DiscoveryLimits, DiscoveryRequest, ResearchState
from tennis_overview.discovery_sources import PublicSourceBackend, identity, related_links
from tennis_overview.public_web import page_from_html

URL = "https://club.example.org/lessons"
PDF = "https://club.example.org/_files/32af.pdf"


def clinic_page(heading: str, href: str, label: str, extra: str = ""):
    html = (
        f'<h1>{heading}</h1><p>See published program information.</p><a href="{href}">{label}</a>'
    )
    return page_from_html(URL, (html + extra).encode())


@pytest.mark.benchmark
def test_opaque_download_is_navigation_not_course_evidence():
    page = clinic_page("Adult Clinics", PDF, "Download")
    backend = PublicSourceBackend(
        Mock(extract=AsyncMock(return_value=())), reader=AsyncMock(return_value=page)
    )
    ref = backend.register(URL, "", 0)
    assert ref
    request = DiscoveryRequest(
        city="Example City", level="3.0", start=date(2030, 1, 1), timezone="UTC"
    )
    doc = asyncio.run(backend.read(ref.id, request))
    assert doc.navigation_ids == (identity(PDF),)
    assert doc.clinic_download_id == identity(PDF)
    assert not doc.records and not doc.required_ids


@pytest.mark.parametrize(
    "heading,href,label,extra",
    [
        ("Club news", PDF, "Download", ""),
        ("Adult Clinics", "https://other.example.org/file.pdf", "Download", ""),
        ("Adult Clinics", PDF, "Download waiver", ""),
        ("Adult Clinics", PDF, "Download", '<a href="/other.pdf">Download</a>'),
        ("Adult Clinics", PDF + ".zip", "Download", ""),
    ],
)
def test_generic_download_needs_unambiguous_clinic_context(heading, href, label, extra):
    assert not related_links(clinic_page(heading, href, label, extra))


@pytest.mark.benchmark
@pytest.mark.parametrize(
    "paths,chosen",
    [
        (["/", "/adult-clinics"], "/adult-clinics"),
        (["/", "/adult-clinics", "/adult-classes"], None),
        (["/about", "/adult-clinics"], None),
        (["/", "/adult-pickleball-clinics"], None),
    ],
)
def test_search_group_clinic_preference_is_scoped_and_budgeted(paths, chosen):
    async def scenario():
        host = "https://club.example.org"
        reader = AsyncMock(
            side_effect=lambda url: page_from_html(url, b"<p>Public adult tennis club page.</p>")
        )
        backend = PublicSourceBackend(
            Mock(extract=AsyncMock(return_value=())),
            reader=reader,
            searcher=AsyncMock(
                return_value=[{"url": host + path, "title": "Tennis club"} for path in paths]
            ),
        )
        request = DiscoveryRequest(
            city="Example City", level="3.0", start=date(2030, 1, 1), timezone="UTC"
        )
        state = ResearchState(request, backend, DiscoveryLimits())
        await state.search_required()
        await state.advance_required_reads()
        assert [call.args[0] for call in reader.await_args_list] == (
            [host + chosen] if chosen else []
        )
        assert state.read_attempts == int(chosen is not None)

    asyncio.run(scenario())


@pytest.mark.benchmark
def test_published_attachment_read_before_another_unattempted_search_group():
    async def scenario():
        clinic = "https://club.example.org/adult-clinics"

        def read(url):
            if url == clinic:
                return page_from_html(
                    clinic, f'<h1>Adult clinics</h1><a href="{PDF}">Download</a>'.encode()
                )
            assert url == PDF
            return page_from_html(PDF, b"<p>Published program; no dates or seats.</p>")

        def search(city, level, year, focus):
            urls = (
                [clinic, "https://another.example.org/overview"]
                if focus == "overview"
                else ["https://club.example.org/", "https://another.example.org/lessons"]
            )
            return [{"url": u, "title": "Tennis club"} for u in urls]

        reader = AsyncMock(side_effect=read)
        backend = PublicSourceBackend(
            Mock(extract=AsyncMock(return_value=())),
            reader=reader,
            searcher=AsyncMock(side_effect=search),
        )
        request = DiscoveryRequest(
            city="Example City", level="3.0", start=date(2030, 1, 1), timezone="UTC"
        )
        state = ResearchState(request, backend, DiscoveryLimits())
        await state.search_required()
        await state.advance_required_reads()
        assert [call.args[0] for call in reader.await_args_list] == [clinic, PDF]
        assert state.read_attempts == 2
        assert state.unattempted_search_groups()
        assert not state.documents[identity(PDF)].records

    asyncio.run(scenario())


def test_clinic_preference_is_bounded_across_publishers():
    async def scenario():
        hosts = [f"https://club{i}.example.org" for i in range(3)]
        rows = [
            {"url": host + path, "title": "Tennis program"}
            for host in hosts
            for path in ("/", "/adult-clinics")
        ]
        reader = AsyncMock(
            side_effect=lambda u: page_from_html(u, b"<p>Public tennis program information.</p>")
        )
        backend = PublicSourceBackend(
            Mock(extract=AsyncMock(return_value=())),
            reader=reader,
            searcher=AsyncMock(return_value=rows),
        )
        request = DiscoveryRequest(
            city="Example City", level="3.0", start=date(2030, 1, 1), timezone="UTC"
        )
        state = ResearchState(request, backend, DiscoveryLimits())
        await state.search_required()
        await state.advance_required_reads()
        assert [c.args[0] for c in reader.await_args_list] == [
            h + "/adult-clinics" for h in hosts[:2]
        ]
        assert not state.paired_clinic_id()

    asyncio.run(scenario())
