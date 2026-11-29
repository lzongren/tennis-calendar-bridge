import asyncio
from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

from tennis_overview.discovery_agent import DiscoveryRequest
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
