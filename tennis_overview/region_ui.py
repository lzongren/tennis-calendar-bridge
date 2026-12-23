"""Regional course calendar served by the existing discovery application."""

import html
from pathlib import Path

from .models import Config


def regional_html(config: Config) -> str:
    return (
        (Path(__file__).parent / "static" / "regions.html")
        .read_text(encoding="utf8")
        .replace("__HOME__", html.escape(config.app.base_path + "/", quote=True))
    )
