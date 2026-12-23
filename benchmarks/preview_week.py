"""Render only the weekly guide from a saved blind report to an offline HTML preview."""

import argparse
import html
import json
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

from tennis_overview.discovery_ui import discovery_html
from tennis_overview.models import AppConfig, Config


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--city", required=True)
    parser.add_argument("--level", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    guide = report["weekly_guide"]
    if not guide["options"]:
        raise SystemExit("No weekly options to preview.")
    config = Config(AppConfig(timezone=guide["timezone"]), [], "preview")
    row = {
        "id": 1,
        "query": args.city,
        "level": args.level,
        "timezone": guide["timezone"],
        "status": "ready",
        "result": {
            "checked_at": report["checked_at"],
            "courses": [],
            "sources": [],
            "weekly_guide": guide,
        },
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(locale="en-US")
        page.clock.install(time=datetime.fromisoformat(report["checked_at"]))
        page.route(
            "**/*",
            lambda r: (
                r.fulfill(content_type="text/html", body=discovery_html(config))
                if r.request.resource_type == "document"
                else r.fulfill(json={"enabled": True, "locations": [row]})
                if r.request.url.endswith("/api/discovery")
                else r.abort()
            ),
        )
        page.goto("https://preview.invalid/discover")
        page.locator("#guide").wait_for(state="visible")
        section = page.locator("#guide").evaluate("e=>e.outerHTML")
        styles = page.locator("style").inner_text()
        browser.close()
    with args.output.open("x", encoding="utf-8") as output:
        output.write(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly course guide</title>'
            f"<style>{styles}</style><main>{section}<p>Snapshot: {html.escape(report['checked_at'])}</p></main></html>"
        )


if __name__ == "__main__":
    main()
