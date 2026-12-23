"""Real-world formats with synthetic clubs, prices and no personal account data."""

import asyncio
import json
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from playwright.async_api import BrowserType
from playwright.async_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from tennis_overview import discovery, region_board
from tennis_overview.club_schedules import Club, catalog, monthly_slots, term_slots
from tennis_overview.config import load_config
from tennis_overview.member_calendar import MemberCalendar, member_slots
from tennis_overview.models import AppConfig, Config
from tennis_overview.public_web import Page, PageLink
from tennis_overview.server import TennisServer

NOW = datetime(2026, 12, 19, 4, 30, tzinfo=timezone.utc)
URL = "https://app.courtreserve.com/Online/Events/List/123/EXAMPLE"
ZONE = "America/Los_Angeles"
PAGE = "https://example.org/adult"
CLUB = "Example Athletic Club"
CARD = {
    "category": "Adult Tennis Programming",
    "title": "Live Ball",
    "date": "Sat, Dec 19th, 10a - 11:30a",
    "slots": "FULL",
    "price": "$52.00 + tax",
}
SERIES = {
    "category": CARD["category"],
    "title": "Live Ball - Holiday Week",
    "date": "Mon, Dec 21st, 6p - 7:30p (3 dates)",
    "price": "$52.00 - $155.00 + tax",
    "registration_shown": True,
    "details": "https://app.courtreserve.com/Online/Events/Details/123/DEMO?tab=dates",
    "dates": [
        "MON\n21\nDEC\n6p - 7:30p\n$52.00",
        "TUE\n22\nDEC\n6p - 7:30p\n$52.00\nRegister",
        "WED\n23\nDEC\n6p - 7:30p\n$52.00\nFull",
    ],
}
JAN = {
    "category": CARD["category"],
    "title": "Court drills",
    "date": "Sun, Jan 3rd 2027, 9a - 10a",
    "slots": "2 Spots Left",
}
DATA = {"captured_at": NOW.isoformat(), "url": URL, "cards": [CARD, SERIES, JAN]}
GRID = "https://example.my.accusportview.com/"
CELL = {
    "category": "Tennis Adult",
    "title": "Tennis Adult Doubles Strategy 3.0-3.5 (Tue)",
    "date": "2026-12-22 20:00-21:30",
    "slots": "1/12",
}


def test_grid_occupancy_is_not_a_booking_or_a_court_price():
    def payload(**fields):
        return MemberCalendar.model_validate(DATA | dict(url=GRID, cards=[CELL | fields]))

    (row,) = member_slots(payload(), CLUB, NOW, ZONE)
    assert (row["start"], row["end"], row["level"], row["spots"]) == (
        "20:00",
        "21:30",
        "3.0-3.5",
        "11",
    )
    assert not row["price"] and row["availability"] == "unknown"
    assert member_slots(payload(slots="8/8"), CLUB, NOW, ZONE)[0]["availability"] == "full"
    for change in [
        dict(slots="9/8"),
        dict(slots="0/0"),
        dict(price="$30"),
        dict(title="Tennis Juniors"),
        dict(date="2027-01-04 09:00-10:00"),
        dict(details=URL),
        dict(date="2026-12-19 11:00-09:00"),
    ]:
        with pytest.raises(ValueError):
            member_slots(payload(**change), CLUB, NOW, ZONE)


def test_grid_collector_waits_for_updated_cells_and_never_selects_a_booking():
    source = (Path(__file__).parents[1] / "edge-calendar" / "grid.js").read_text()
    html = """<div><button></button><div><button id="label"></button></div>
    <button type="button" id="forward"><svg></svg></button></div>
    <aside id="chooser">
      <button onclick="chooser.hidden=true;types.hidden=false">Tennis</button>
      <button onclick="window.unwanted=true">Pickleball</button>
    </aside>
    <aside id="types" hidden>
      <button onclick="types.hidden=true;paint(0)">Schedule<div>Court rental, private lessons and groups</div></button>
      <button onclick="window.unwanted=true">Group catalog</button>
      <button onclick="window.unwanted=true">Quick Booking</button>
    </aside>
    <main onclick="window.unwanted=true">
    <div style="height:24px"><div><span>06:00 AM</span></div></div>
    <div style="height:24px"><div><span>06:30 AM</span></div></div>
    <section></section><span>Tennis Juniors</span>
    </main><script>
    let d=new Date('2026-12-18T12:00Z');
    function paint(delay) {
      const value=d.toLocaleDateString('en-US',{weekday:'short',month:'long',year:'numeric',day:'numeric',timeZone:'UTC'});
      label.innerText=value;
      setTimeout(()=>document.querySelector('section').innerHTML=
        '<div style="height:72px"><div><div><div>08:00 PM</div>1/12</div><div><span>Tennis Adult Drills 3.0 ('+
        value.slice(0,3)+')</span></div><div>Private name</div></div></div>',delay)
    }
    forward.onclick=()=>{
      d.setUTCDate(d.getUTCDate()+1);
      // A previously painted day can be replaced by a short empty frame.
      if(d.getUTCDate()===20)document.querySelector('section').replaceChildren();
      paint(d.getUTCDate()===20?80:4);
    };
    </script>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(timezone_id="UTC")
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
        page.clock.set_fixed_time(NOW)
        page.goto(GRID)
        fast = source.replace("setTimeout(resolve,ms)", "setTimeout(resolve,10)")
        payload = page.evaluate("(" + fast + ")", GRID)
        assert not page.evaluate("!!window.unwanted")
        assert "Private name" not in json.dumps(payload)
        rows = member_slots(MemberCalendar.model_validate(payload), CLUB, NOW, ZONE)
        assert len(rows) == 17 and rows[-1]["date"] == "2027-01-03"
        assert all(r["end"] == "21:30" for r in rows)
        browser.close()


def test_dated_series_owns_its_price_clock_and_registration_status():
    incoming = MemberCalendar.model_validate(DATA)
    rows = member_slots(incoming, CLUB, NOW, ZONE)
    assert len(rows) == 5
    assert rows[0]["availability"] == "full"
    assert {r["price"] for r in rows[1:4]} == {"$52.00"}
    assert rows[1]["start"] == "18:00" and rows[1]["end"] == "19:30"
    assert rows[1]["access"] == "" and rows[2]["access"] == "Registration shown"
    assert not rows[2]["spots"] and rows[3]["availability"] == "full"
    assert rows[4]["date"] == "2027-01-03" and rows[4]["spots"] == "2"
    with pytest.raises(ValueError):
        member_slots(incoming, CLUB, NOW + timedelta(hours=1), ZONE)


def test_extension_requests_only_configured_sites_and_hides_key():
    extension = Path(__file__).parents[1] / "edge-calendar"
    manifest = json.loads((extension / "manifest.json").read_text())
    assert manifest["host_permissions"] == ["https://app.courtreserve.com/*"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        page.add_init_script("""{
          window.chrome ??= {};
          const local = {get: async()=>({}), remove: async()=>{},
                         set:async state=>{window.saved=state.config}};
          window.chrome.storage={local,onChanged:{addListener(){}}};
          window.chrome.alarms={clear:async()=>{}};
          window.chrome.runtime={sendMessage:async()=>{}};
          window.chrome.permissions={request:async({origins})=>{window.origins=origins;return true}};
        }""")
        page.route("**/settings.html", lambda r: r.fulfill(path=extension / "settings.html"))
        page.route("**/settings.js", lambda r: r.fulfill(path=extension / "settings.js"))
        page.goto("https://example.org/settings.html")
        page.fill("#source", URL)
        page.fill("#app", "https://example.test.ts.net/tennis/")
        page.fill("#key", "x" * 36)
        page.fill("#shared", "https://app.courtreserve.com/Online/Events/List/456")
        page.fill("#branches", "North, North")
        page.fill("#grid", "example")
        page.click("button[type=submit]")
        assert page.evaluate("!window.origins && !window.saved")
        page.fill("#branches", "North, South")
        page.click("button[type=submit]")
        page.wait_for_function("!!window.saved", timeout=3000)
        assert page.evaluate("window.origins") == [
            "https://example.test.ts.net/*",
            GRID + "*",
        ]
        assert page.evaluate("window.saved.branches") == "North,South"
        assert page.input_value("#key") == ""
        browser.close()


def test_grid_retries_are_bounded_and_do_not_resync_other_clubs():
    script = (Path(__file__).parents[1] / "edge-calendar" / "worker.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        observed = page.evaluate(
            """async () => {
          const importScripts=()=>{}, listener={addListener(){}}, delays=[], reads=[], events=[];
          const collectGrid=()=>{},collectCalendar=()=>{};
          const state={config:{source:'fixture',grid:'example',app:'https://test.invalid/',key:'fixture-key'},
                       portalChecked:true,reports:{CourtReserve:'still current'}};
          let alarm;
          const chrome={
            runtime:{onStartup:listener,onInstalled:listener,onMessage:listener,
                     getManifest:()=>({optional_host_permissions:['http://127.0.0.1/*']})},
            action:{onClicked:listener},alarms:{onAlarm:{addListener:f=>alarm=f},clear(){},
              create:(name,opts)=>delays.push([name,opts.delayInMinutes])},
            storage:{local:{setAccessLevel(){},get:()=>state,set:o=>Object.assign(state,o),
                            remove:key=>delete state[key]}}
          };
          const fetch=async (_,args)=>{events.push(JSON.parse(args.body))};
        """
            + script
            + """
          await recovery;
          let outcomes=[];
          collect=async (config,url,reader,attempt)=>{
            reads.push([reader===collectGrid,attempt]);return outcomes.shift()
          };
          const failed={error:'Temporary network issue'};
          const start=()=>sync(false,{attempt:1,remaining:1});
          const follow=()=>alarm({name:'grid-followup'});
          outcomes=[failed,failed,{accepted:12}];
          await start();await follow();await follow();await follow();
          const successful=state.status;
          outcomes=[failed,failed,failed];
          await start();await follow();await follow();await follow();
          outcomes=[{error:'Forbidden',retry:false},{paused:true}];
          await start();await follow();await start();await follow();
          await logWrite;
          return {successful,reads,delays,paused:state.paused.AccuSportView,events};
        }"""
        )
        browser.close()
    assert observed["reads"] == [[True, n] for n in [1, 2, 3, 1, 2, 3, 1, 1]]
    assert observed["delays"] == [["grid-followup", n] for n in [1, 3, 1, 3]]
    assert observed["paused"] is True
    assert "CourtReserve: still current" in observed["successful"]
    assert "Synced 12 class times" in observed["successful"]
    assert sum(e["stage"] == "retry" for e in observed["events"]) == 4
    assert "fixture" not in json.dumps(observed["events"])


def test_private_grid_verification_finishes_after_three_successes():
    script = (Path(__file__).parents[1] / "edge-calendar" / "worker.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        observed = page.evaluate(
            """async () => {
          const importScripts=()=>{}, listener={addListener(){}}, alarms=[], diagnostics=[];
          const collectGrid=()=>{}, collectCalendar=()=>{};
          let alarm, uploads=0;
          const state={portalChecked:true,config:{app:'https://club.invalid/',grid:'example',key:'test'}};
          const chrome={
            runtime:{onStartup:listener,onInstalled:listener,onMessage:listener,
                     getManifest:()=>({version:'test'}),getURL:path=>path},
            action:{onClicked:listener},alarms:{onAlarm:{addListener:f=>alarm=f},clear(){},
              create:(name,opts)=>alarms.push([name,opts.delayInMinutes])},
            storage:{local:{setAccessLevel(){},get:()=>state,set:o=>Object.assign(state,o),
                            remove:key=>delete state[key]}},
            tabs:{create:()=>({id:1}),get:async()=>({url:gridSource('example'),status:'complete'}),remove:async()=>{}},
            scripting:{executeScript:()=>[{result:{cards:[{}],url:gridSource('example')}}]}
          };
          const fetch=async (url,opts)=>{
            if(url==='verify.json')return {json:()=>({version:'test'})};
            if(url.endsWith('/progress'))diagnostics.push(JSON.parse(opts.body).stage);
            else uploads++;
            return {ok:true,json:()=>({accepted:1})}
          };
        """
            + script
            + """
          await recovery;
          for(let i=0;i<3;i++)await alarm({name:'grid-followup'});
          await verifyUpgrade(false);
          await logWrite;
          return {uploads,alarms,diagnostics};
        }"""
        )
        browser.close()
    assert observed["uploads"] == 3
    assert observed["alarms"] == [["courses", 30], ["grid-followup", 1], ["grid-followup", 1]]
    assert observed["diagnostics"] == ["check", "opening", "parsed", "upload", "accepted"] * 3


def test_opted_in_shared_list_runs_once_per_cycle_and_does_not_block_grid():
    script = (Path(__file__).parents[1] / "edge-calendar" / "worker.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        actual = page.evaluate(
            """async () => {
            const importScripts=()=>{}, listener={addListener(){}}, reads=[], alarms=[];
            const collectGrid=()=>{},collectCalendar=()=>{};
            const state={portalChecked:true,config:{source:'sample',shared:'https://app.courtreserve.com/Online/Events/List/456',branches:'North,South',grid:'example',key:'test',app:'https://test.invalid/'}};
            let alarm;
            const chrome={
              runtime:{onStartup:listener,onInstalled:listener,onMessage:listener,
                       getManifest:()=>({version:'test'}),getURL:path=>path},
              action:{onClicked:listener},alarms:{onAlarm:{addListener:f=>alarm=f},clear(){},
                create:(name,opts)=>alarms.push([name,opts.periodInMinutes])},
              storage:{local:{setAccessLevel(){},get:()=>state,set:o=>Object.assign(state,o),
                              remove:key=>delete state[key]}}
            };
            const fetch=async (url)=>({json:()=>({version:'test',all:true})});
            """
            + script
            + """
            collect=async (config,url,reader)=>{
              const isShared=url===config.shared;
              reads.push(isShared?'shared':reader===collectGrid?'grid':'primary');
              return isShared && reads.length===2?{error:'timeout'}:{accepted:15};
            };
            await recovery;
            const repeated=await verifyUpgrade(false);
            await alarm({name:'courses'});
            await active;
            await logWrite;
            return {reads,alarms,repeated,enabled:!!state.config.shared,status:state.status};
            }"""
        )
        browser.close()
    assert actual["reads"] == ["primary", "shared", "grid"] * 2
    assert actual["alarms"] == [["courses", 30]]
    assert actual["enabled"] and not actual["repeated"]
    assert "Shared CourtReserve: Synced 15" in actual["status"]


def test_worker_moves_only_its_grid_and_stops_for_sign_in():
    script = (Path(__file__).parents[1] / "edge-calendar" / "worker.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        result = page.evaluate(
            """async () => {
          const importScripts=()=>{}, listener={addListener(){}}, calls=[];
          const collectGrid=()=>{}, config={grid:'example'}, popupId=55;
          let paused=false;
          const chrome={
            runtime:{onStartup:listener,onInstalled:listener,onMessage:listener,
                     getManifest:()=>({optional_host_permissions:['http://127.0.0.1/*']})},
            action:{onClicked:listener},alarms:{onAlarm:listener},
            storage:{local:{setAccessLevel(){},get:()=>({config,portalChecked:true})}},
            tabs:{
              create:()=>({id:7}),
              get:async()=>({status:'complete',url:gridSource('example'),windowId:popupId}),
              remove:async id=>calls.push(['close',id])
            },
            windows:{create:options=>{calls.push(['window',options.tabId,options.focused]);return {id:popupId}}},
            scripting:{executeScript:({args})=>{
              calls.push(['read',args[1]]);
              return [{result:paused?{paused:true}:args[1]?{needsWindow:true}:{error:'done'}}]
            }}
          };
        """
            + script
            + """
          await collect(config,gridSource('example'),collectGrid);
          paused=true;
          await collect(config,gridSource('example'),collectGrid);
          return calls;
        }"""
        )
        assert result == [
            ["read", True],
            ["window", 7, True],
            ["read", False],
            ["close", 7],
            ["read", True],
            ["close", 7],
        ]
        browser.close()


def test_worker_recovers_slow_portal_without_reading_or_retrying_login():
    script = (Path(__file__).parents[1] / "edge-calendar" / "worker.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        observed = page.evaluate(
            """async source => {
          const importScripts=()=>{}, listener={addListener(){}};
          const collectCalendar=()=>{}, collectGrid=()=>{};
          const portal='https://app.courtreserve.com/Online/Portal/Index/123';
          const login='https://app.courtreserve.com/Online/Account/LogIn/123';
          let now=0, redirect=portal, ready=35000, alarm;
          const Date={now:()=>now}, setTimeout=(resolve,ms)=>{now+=ms;resolve()};
          const state={config:{source,grid:'example'},paused:{CourtReserve:true,AccuSportView:true}};
          const chrome={
            runtime:{onStartup:listener,onMessage:listener,onInstalled:listener},
            action:{onClicked:listener},alarms:{onAlarm:listener,create:(_,opts)=>alarm=opts},
            storage:{local:{setAccessLevel(){},get:()=>state,set:obj=>Object.assign(state,obj)}},
            tabs:{get:()=>({status:'complete',url:now<ready?redirect:source})}
          };
        """
            + script
            + """
          let manual;
          sync=async (flag)=>{manual=flag};
          await recovery;
          const paused=state.paused;
          state.paused={CourtReserve:true};
          const repeated=await recoverPortalPause();
          const loaded=await waitForSchedule(1,source);
          const elapsed=now;
          ready=Infinity;
          const slow=await waitForSchedule(1,source);
          redirect=login;
          const auth=await waitForSchedule(1,source);
          return {loaded,elapsed,retries:!!slow.error&&!slow.paused,auth,paused,repeated,
                  alarm,manual,kept:state.config.source===source};
        }""",
            URL,
        )
        browser.close()
    assert observed == {
        "loaded": None,
        "elapsed": 35000,
        "retries": True,
        "auth": {"paused": True},
        "paused": {"CourtReserve": False, "AccuSportView": True},
        "repeated": False,
        "alarm": {"delayInMinutes": 3, "periodInMinutes": 30},
        "manual": False,
        "kept": True,
    }


@pytest.mark.parametrize(
    "change",
    [
        {"url": "https://example.org/Online/Events/List/123"},
        {"url": URL + "?cookie=never"},
        {"cards": [SERIES | {"details": SERIES["details"].replace("/123/", "/456/")}]},
        {"cards": [CARD | {"arbitrary_account_field": "no"}]},
        {"cards": []},
    ],
)
def test_rejects_untrusted_or_empty_uploads(change):
    with pytest.raises(ValueError):
        member_slots(MemberCalendar.model_validate(DATA | change), CLUB, NOW, ZONE)


def test_agenda_occurrence_is_scoped_to_one_series_date():
    url = "https://app.courtreserve.com/Online/Events/Details/123/SECOND"
    series = SERIES | {"session_links": {"2026-12-22": url}}
    payload = MemberCalendar.model_validate(DATA | {"cards": [series]})
    rows = member_slots(payload, CLUB, NOW, ZONE)
    assert [r["link_kind"] for r in rows] == ["series", "occurrence", "series"]
    assert rows[1]["url"] == rows[1]["signup_url"] == url
    assert rows[0]["url"] == rows[2]["url"] == SERIES["details"]
    for day, target in [
        ("2026-12-24", url),
        ("2026-12-22", url.replace("/123/", "/456/")),
        ("2026-12-22", url.replace("Details", "SignUpToWaitingList")),
        ("2026-12-22", url + "?tab=registration"),
        ("2026-12-22", url + "#private"),
        ("2026-12-22", url.replace("app.", "other.")),
    ]:
        bad = SERIES | {"session_links": {day: target}}
        with pytest.raises(ValueError, match="session link"):
            member_slots(MemberCalendar.model_validate(DATA | {"cards": [bad]}), CLUB, NOW, ZONE)


def test_agenda_links_only_unique_dates_and_never_clicks_signup():
    source = (Path(__file__).parents[1] / "edge-calendar" / "agenda.js").read_text()
    calendar = "https://app.courtreserve.com/Online/Calendar/Events/123"
    root = "/Online/Events/Details/123/"
    repeated = CARD | {"date": "Sat, Dec 26th, 10a - 11:30a"}
    clash = CARD | {"title": "Shared time"}
    html = """
        <label><input type="radio" name="mode" onchange="paint()">Agenda</label>
        <button data-testid="calendar-next-btn" onclick="week++;paint()">Next</button>
        <div id="rows"></div>
        <script>
        let week=0;
        function paint(){
          const row=(title,link,start='10:00 AM',end='11:30 AM')=>
            '<div><div><div>'+start+'</div><div>'+end+'</div></div><div><div>'+title+
            '</div><span>FULL</span><a href="'+link+'" onclick="window.unwanted=true">JOIN WAITLIST</a></div></div>';
          const root='/Online/Events/Details/123/';
          const heading=['19 Sat Dec 2026','26 Sat Dec 2026','3 Sun Jan 2027'][week];
          rows.innerHTML='<div>'+heading+'</div><div>'+(week===2
            ? row('Court drills',root+'THIRD','9:00 AM','10:00 AM')
            : row('Live Ball',root+(week?'SECOND':'FIRST'))+
              row('Live Ball',root+'LATE','10:30 AM')+
              row('Shared time',root+'CLASH')+
              row('Two links',root+'A')+row('Two links',root+'B')+
              row('Live Ball','/Online/Events/Details/456/WRONG')+
              row('Live Ball','/Online/Events/SignUpToWaitingList/123/WRONG'))+'</div>';
        }
        </script>"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        page.route(calendar, lambda route: route.fulfill(body=html, content_type="text/html"))
        page.goto(calendar)
        cards = [CARD, repeated, JAN, clash, clash, CARD | {"title": "Two links"}]
        links = page.evaluate("args=>(" + source + ")(...args)", [calendar, cards, NOW.isoformat()])
        assert page.evaluate("!window.unwanted && week===2")
        browser.close()
    assert [(s["index"], s["date"], s["href"]) for s in links] == [
        (i, d, "https://app.courtreserve.com" + root + code)
        for i, (d, code) in enumerate(
            [("2026-12-19", "FIRST"), ("2026-12-26", "SECOND"), ("2027-01-03", "THIRD")]
        )
    ]


def test_season_bounds_and_holiday_omissions():
    page = Page(
        PAGE,
        "Adult tennis",
        """Adult tennis class schedule
Fall 3 · Nov 9–Dec 20, 2026
Thursday
8:00–9:30 PM
Patterns
Regular Thursday classes skip Thanksgiving (Nov 26).
NTRP 2.5 ADVANCED-3.5
Patterns""",
        (),
        link_details=(PageLink(URL, "Patterns"),),
    )
    rows = term_slots(page, CLUB)
    assert len(rows) == 5 and rows[-1]["date"] == "2026-12-17"
    assert all(r["date"] != "2026-11-26" and "spots" not in r for r in rows)


def test_two_pdf_columns_and_short_holiday_series():
    pdf = Page(
        PAGE,
        "",
        """Adult Tennis Sessions
 December 1 - 30, 2026
3.0    Daytime Classes 3.0                       Evening Classes 3.0
 Mondays    2 weeks - $85    A   9:00-10:30am   Mondays   4 weeks - $160   B    6:15-7:30pm
 Wednesdays 5 weeks - $185   A   9:00-10:30am
""",
        (),
    )
    rows = monthly_slots(pdf, CLUB)
    assert len(rows) == 9
    assert rows[3]["date"] == "2026-12-28"
    assert rows[3]["price"] == "$160 / 4 weeks"
    assert rows[-1]["date"] == "2026-12-30"
    assert all(r["price"] != "$85 / 2 weeks" for r in rows)


def test_weekly_entries_across_rating_pages_merge_without_multiplying_inventory():
    base = dict(
        title="Drill", venue=CLUB, date="2026-12-20", start="10:30", end="12:00", basis="weekly"
    )
    rows = region_board.merge_sessions(
        [base | dict(level="3.0", url=PAGE), base | dict(level="3.5", url=PAGE + "/2")]
    )
    assert len(rows) == 1 and rows[0]["level"] == "3.0 / 3.5" and "spots" not in rows[0]


@pytest.mark.parametrize(
    "other, expected",
    [
        ("$275 / 8-week session", "$275 / 8-week session"),
        ("$305 / 8-week session", ""),
        ("", ""),
    ],
)
def test_shared_weekly_prices_require_evidence_on_each_rating_page(other, expected):
    base = dict(
        title="Drill", venue=CLUB, date="2026-12-20", start="10:30", end="12:00", basis="weekly"
    )
    first = base | dict(level="3.0", price="$275 / 8-week session · $40 / 1 drop-in class")
    second = base | dict(level="3.5", price=other)
    for pair in ([first, second], [second, first]):
        [row] = region_board.merge_sessions(pair)
        assert row["price"] == expected and "spots" not in row


def test_three_week_window_independent_of_directory_outage(monkeypatch):
    page = Page(
        PAGE,
        "3.0 Programs - Sample",
        "Example City adult tennis\nLive Ball Schedule\nDrop-In Spots\nSaturdays\n6:00 - 7:30 PM\n8",
        (),
    )
    failure = region_board.SourceUnavailable("offline")
    monkeypatch.setattr(region_board, "run_public_worker", AsyncMock(side_effect=failure))
    monkeypatch.setattr(region_board, "search_public_courses", AsyncMock(side_effect=failure))
    monkeypatch.setattr(region_board, "read_public_document", AsyncMock(return_value=page))
    monkeypatch.setattr(region_board, "catalog", lambda *_: [])
    result = asyncio.run(
        region_board.collect(
            dict(query="Example City", timezone=ZONE, level="3.0", sources=[PAGE]), NOW, AppConfig()
        )
    )
    guide = result["weekly_guide"]
    assert (guide["start"], guide["end"]) == ("2026-12-14", "2027-01-03")
    assert [r["date"] for r in guide["options"]] == ["2026-12-19", "2026-12-26", "2027-01-02"]
    assert all("spots" not in r for r in guide["options"])
    assert result["warnings"]


@pytest.mark.parametrize("mode", ["local_only", "fallback", "worker_down", "denied"])
def test_program_rendering_isolated_from_other_clubs(monkeypatch, mode):
    rendered = Club(club=CLUB, pages=[PAGE], render=True)
    other = Club(club="Other Club", pages=["https://example.net/classes"])
    page = Page(
        other.pages[0],
        "3.0 Programs - Sample",
        "Example City adult tennis\nLive Ball Schedule\nDrop-In Spots\nSaturdays\n6:00 - 7:30 PM\n8",
        (),
    )
    monkeypatch.setattr(region_board, "catalog", lambda *_: [rendered, other])
    monkeypatch.setattr(
        region_board, "run_public_worker", AsyncMock(return_value=b'{"week":[],"operators":[]}')
    )
    monkeypatch.setattr(region_board, "search_public_courses", AsyncMock(return_value=[]))
    monkeypatch.setattr(region_board, "read_public_document", AsyncMock(return_value=page))
    app = AppConfig()
    if mode != "local_only":
        app = replace(
            app, discovery_browser_url="http://127.0.0.1:8134", discovery_browser_key="x" * 32
        )
    if mode == "denied":
        monkeypatch.setattr(
            region_board,
            "read_browser",
            AsyncMock(side_effect=region_board.BrowserReadError("browser_attention_required")),
        )
    else:
        monkeypatch.setattr(
            BrowserType, "launch", AsyncMock(side_effect=PlaywrightError("No usable sandbox"))
        )
    remote = AsyncMock(
        return_value=Page(
            PAGE,
            "Adult tennis",
            "Adult tennis class schedule\nFall · Dec 14–Dec 20, 2026\n"
            "Thursday\n8:00–9:30 PM\nPatterns\nNTRP 3.0\nPatterns",
            (),
            link_details=(PageLink(URL, "Patterns"),),
        )
    )
    if mode == "worker_down":
        remote.side_effect = region_board.SourceUnavailable("offline")
    monkeypatch.setattr(region_board.BrowserClient, "render_venue", remote)
    result = asyncio.run(
        region_board.collect(
            dict(query="Example City", timezone=ZONE, level="3.0", sources=[]), NOW, app
        )
    )
    if mode in {"fallback", "worker_down"}:
        remote.assert_awaited_once_with(PAGE)
    else:
        remote.assert_not_awaited()
    success = mode == "fallback"
    assert result["warnings"] == ([] if success else ["Unavailable: example.org"])
    assert [c["checked"] for c in result["clubs"]] == [success, True]
    rows = result["weekly_guide"]["options"]
    assert len([r for r in rows if r["venue"] != CLUB]) == 3
    assert [(r["title"], r["date"]) for r in rows if r["venue"] == CLUB] == (
        [("Patterns", "2026-12-17")] if success else []
    )


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


def test_independent_member_snapshots_and_site_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "datetime", Clock)
    path = tmp_path / "catalog.json"
    path.write_text(
        json.dumps(
            {
                "Sample": [
                    dict(club=CLUB, pages=[PAGE], courtreserve_org="123"),
                    dict(club="Another club", pages=[PAGE], accusportview_site="example"),
                ]
            }
        )
    )
    service = discovery.DiscoveryService(
        AppConfig(
            database_path=str(tmp_path / "test.db"),
            discovery_enabled=True,
            regional_calendar_enabled=True,
            course_catalog_path=str(path),
        )
    )
    service.add(dict(query="Sample", timezone=ZONE, level="2.5-3.5"))

    def submit(body):
        return service.import_calendar(json.dumps(body).encode())

    assert submit(DATA) == 5
    grid = DATA | dict(url=GRID, cards=[CELL])
    assert submit(grid) == 1
    newer = (NOW + timedelta(seconds=1)).isoformat()
    assert submit(grid | dict(captured_at=newer, cards=[CELL | dict(slots="2/12")])) == 1
    with pytest.raises(ValueError):
        submit(grid)
    with pytest.raises(ValueError):
        submit(grid | dict(url="https://unknown.my.accusportview.com/"))
    with pytest.raises(ValueError):
        submit(DATA | dict(captured_at=newer, cards=[]))
    rows = service.list()[0]["result"]["weekly_guide"]["options"]
    assert len(rows) == 6
    assert [r["spots"] for r in rows if r["venue"] == "Another club"] == ["10"]
    disabled = discovery.DiscoveryService(replace(service.app, regional_calendar_enabled=False))
    old_id = disabled.list()[0]["id"]
    disabled.delete(old_id)
    assert disabled.add(dict(query="Different region", timezone=ZONE)) == old_id
    assert service.list()[0]["result"] is None


def test_regional_catalog_is_local_and_optional(tmp_path, monkeypatch):
    monkeypatch.delenv("TENNIS_COURSE_CATALOG_PATH", raising=False)
    config = tmp_path / "clubs.toml"
    config.write_text("[app]\n")
    assert load_config(str(config)).app.course_catalog_path == ""
    assert catalog("Example City", "") == []
    path = tmp_path / "regional" / "course-regions.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"Example City": [dict(club=CLUB, pages=[PAGE])]}))
    assert load_config(str(config)).app.course_catalog_path == str(path)
    monkeypatch.setenv("TENNIS_COURSE_CATALOG_PATH", str(tmp_path / "override.json"))
    assert load_config(str(config)).app.course_catalog_path == str(tmp_path / "override.json")


def test_shared_catalog_preserves_venue_and_occurrence(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "datetime", Clock)
    path = tmp_path / "catalog.json"
    clubs = [
        dict(
            club=f"Example {branch}",
            pages=[PAGE],
            courtreserve_org="456",
            courtreserve_branch=branch,
        )
        for branch in ("North", "South")
    ]
    path.write_text(json.dumps({"Example City": clubs}))
    service = discovery.DiscoveryService(
        AppConfig(
            database_path=str(tmp_path / "test.db"),
            discovery_enabled=True,
            regional_calendar_enabled=True,
            course_catalog_path=str(path),
        )
    )
    service.add(dict(query="Example City", timezone=ZONE, level="2.5-3.5"))
    branches = [c for c in catalog("Example City", str(path)) if c.courtreserve_branch]
    assert {c.courtreserve_branch for c in branches} == {"South", "North"}
    assert len({c.courtreserve_org for c in branches}) == 1
    url = "https://app.courtreserve.com/Online/Events/List/" + branches[0].courtreserve_org
    clinic = dict(
        title="DOUBLE STRATEGY 2.5 - 3.0",
        category="SOUTH ADULT TENNIS CLINIC",
        slots="FULL",
        date="Sat, Dec 19th, 12p - 1:30p",
        price="$49.00 - $172.00 + tax",
    )
    other = clinic | dict(
        category="NORTH ADULT TENNIS CLINIC",
        slots="1 of 6 spots remaining",
        registration_shown=True,
    )
    later = clinic | dict(date="Sat, Dec 26th, 12p - 1:30p", slots="11 of 12 spots remaining")
    point = JAN | dict(title="POINT PLAY LEVEL 3.0-3.5", category="North Adult Point Play")
    cards = [
        clinic,
        other,
        later,
        point,
        clinic | dict(category="OTHER ADULT TENNIS CLINIC"),
        clinic | dict(category="SOUTH JUNIOR TENNIS PROGRAM"),
        clinic | dict(title="Adult 4.5", date="Sat, Dec 19th, 2p - 3p"),
    ]

    def submit(items, delta=0):
        return service.import_calendar(
            json.dumps(
                dict(url=url, captured_at=(NOW + timedelta(seconds=delta)).isoformat(), cards=items)
            ).encode()
        )

    assert submit(cards) == 5
    result = service.list()[0]["result"]
    assert {c["club"] for c in result["clubs"] if c.get("member_checked_at")} == {
        "Example North",
        "Example South",
    }
    options = result["weekly_guide"]["options"]
    assert [(o["venue"], o["date"], o["spots"], o["availability"]) for o in options] == [
        ("Example North", "2026-12-19", "1", "unknown"),
        ("Example South", "2026-12-19", "", "full"),
        ("Example South", "2026-12-26", "11", "unknown"),
        ("Example North", "2027-01-03", "2", "unknown"),
    ]
    assert options[0]["price"] == clinic["price"] and options[0]["access"] == "Registration shown"
    assert options[0]["level"] == "2.5 - 3.0"
    assert options[0]["start"] == "12:00" and options[0]["end"] == "13:30"
    with pytest.raises(ValueError):
        submit([later], 1)
    with pytest.raises(ValueError):
        submit([later, other | dict(slots="7 of 6 spots remaining")], 2)
    assert service.list()[0]["result"]["weekly_guide"]["options"] == options
    assert submit(cards, 3) == 5
    assert len(service.list()[0]["result"]["weekly_guide"]["options"]) == 4


def test_shared_list_reader_scopes_repeated_ids_and_large_catalogs():
    source = (Path(__file__).parents[1] / "edge-calendar" / "collector.js").read_text()

    def card(category, date, slots):
        return f"""<div data-testid="events-list-card-9">
        <span data-testid="events-list-card-category-tag-9">{category}</span>
        <div data-testid="events-list-card-name-9">Point Play 3.0</div>
        <div data-testid="events-list-card-date-9">{date}</div>
        <div data-testid="events-list-slots-9">{slots}</div>
        <div data-testid="events-list-card-organizers-9">Not exported</div>
        <button data-testid="events-list-register-btn-9" onclick="window.unwanted=true">Register</button>
        </div>"""

    first = card("North Adult Tennis Clinic", CARD["date"], "FULL")
    more = "".join(
        card(
            "NORTH ADULT TENNIS CLINIC",
            f"Sat, Dec 26th, {n // 60 + 1}:{n % 60:02d}p - 5p",
            "11 of 12 spots remaining",
        )
        for n in range(105)
    )
    html = first + more + card("South Adult Point Play", JAN["date"], "1 of 6 spots remaining")
    for ignored in ("Other Adult Tennis Clinic", "North Junior Tennis", "South Adult Pickleball"):
        html += card(ignored, CARD["date"], "FULL")
    html += card("South Adult Point Play", "Mon, Jan 4th 2027, 10a - 11a", "FULL")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
        page.clock.set_fixed_time(NOW)
        page.goto(URL)
        payload = page.evaluate("url=>(" + source + ")(url,['North','South'])", URL)
        assert not page.evaluate("!!window.unwanted")
        assert "Not exported" not in json.dumps(payload)
        assert len(payload["cards"]) == 107
        assert payload["cards"][0]["slots"] == "FULL"
        assert payload["cards"][1]["slots"] == "11 of 12 spots remaining"
        assert payload["cards"][-1]["category"] == "South Adult Point Play"
        reply = MemberCalendar.model_validate(payload)
        assert len(member_slots(reply, "North", NOW, ZONE, branch="North")) == 106
        assert len(member_slots(reply, "South", NOW, ZONE, branch="South")) == 1
        browser.close()


def test_edge_to_three_week_calendar(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(discovery, "datetime", Clock)
    monkeypatch.setattr(discovery.DiscoveryService, "start", lambda self: None)
    catalog = tmp_path / "catalog.json"
    catalog.write_text(
        json.dumps({"Sample": [dict(club=CLUB, pages=[PAGE], courtreserve_org="123")]})
    )
    app = AppConfig(
        database_path=str(tmp_path / "test.db"),
        base_path="/tennis",
        discovery_enabled=True,
        regional_calendar_enabled=True,
        course_catalog_path=str(catalog),
        course_import_token="a" * 36,
    )
    server = TennisServer(("127.0.0.1", 0), Config(app, [], "test"))
    location_id = server.discovery.add(dict(query="Sample", timezone=ZONE, level="2.5-3.5"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/tennis"

    def upload(key):
        req = Request(
            base + "/api/discovery/member-calendar",
            data=json.dumps(DATA).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    try:

        def progress(key, **values):
            event = {"stage": "day", "day": 3, "count": 5, "attempt": 2} | values
            req = Request(
                base + "/api/discovery/member-calendar/progress",
                data=json.dumps(event).encode(),
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
            )
            with urlopen(req, timeout=5) as response:
                return json.load(response)

        with pytest.raises(HTTPError) as error:
            progress("incorrect")
        assert error.value.code == 401
        assert progress(app.course_import_token) == {"ok": True}
        for bad in (
            {"day": 22},
            {"count": True},
            {"stage": "private-text"},
            {"extra": "private-text"},
        ):
            with pytest.raises(HTTPError) as error:
                progress(app.course_import_token, **bad)
            assert error.value.code == 400
        output = capsys.readouterr().out
        assert "club-grid stage=day day=3 count=5 attempt=2" in output
        assert "private-text" not in output and app.course_import_token not in output
        assert not server.discovery.list()[0]["result"]
        with pytest.raises(HTTPError) as error:
            upload("incorrect")
        assert error.value.code == 401
        for key in ("admin_token", "calendar_token", "discovery_api_key", "discovery_browser_key"):
            server.config = Config(replace(app, **{key: app.course_import_token}), [], "test")
            with pytest.raises(HTTPError) as error:
                upload(app.course_import_token)
            assert error.value.code == 401
        server.config = Config(app, [], "test")
        assert upload(app.course_import_token) == {"accepted": 5}
        with pytest.raises(HTTPError) as error:
            upload(app.course_import_token)
        assert error.value.code == 400
        # Public refresh cannot replace the private snapshot.
        elapsed = dict(
            date="2026-12-14",
            start="23:00",
            title="Already over",
            venue=CLUB,
            basis="weekly",
            url=PAGE,
        )
        with server.discovery.connect() as conn:
            conn.execute(
                "UPDATE locations SET status='ready',result=?",
                (
                    json.dumps(
                        dict(checked_at=NOW.isoformat(), weekly_guide=dict(options=[elapsed]))
                    ),
                ),
            )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
            page = browser.new_page(timezone_id="UTC")
            page.clock.set_fixed_time(NOW)
            page.goto(base + "/discover")
            page.locator("#week .session").first.wait_for(timeout=5000)
            assert page.locator("#week .day-heading").count() == 7
            assert page.locator("#week .hour").count() == 10
            assert page.locator("#week .session").count() == 4
            page.locator("#week .session").first.click()
            assert page.locator("#className").inner_text() == "Live Ball"
            assert page.locator("#detail a").inner_text() == "Club class list ↗"
            page.keyboard.press("Escape")
            page.locator("#mode [data-mode=list]").click()
            for width in [390, 1366]:
                page.set_viewport_size(dict(width=width, height=850))
                assert page.evaluate("document.documentElement.scrollWidth") <= width
                for i, count in enumerate([5, 1, 3, 1]):
                    page.locator("#period button").nth(i).click()
                    assert page.locator("article").count() == count
                    assert "Already over" not in page.locator("#list").inner_text()
                    assert page.locator("#days button").count() == (7 if i else 21)
                page.locator("#period button").first.click()
                for part, count in [("morning", 2), ("afternoon", 0), ("evening", 3)]:
                    page.locator(f"#times .{part}").click()
                    assert page.locator("article").count() == count
                    assert page.locator(f"article time.{part}").count() == count
                page.locator("#times button").first.click()
                assert page.locator("article").count() == 5
                assert page.locator("#days .breakdown").count() == 5
            assert page.evaluate("() => ['11:59','12:00','16:59','17:00'].map(partOf)") == [
                "morning",
                "afternoon",
                "afternoon",
                "evening",
            ]
            page.locator("#filter").select_option("open")
            assert page.locator("article").count() == 1
            page.locator("#mode [data-mode=week]").click()
            page.locator("#period button").last.click()
            assert page.locator("#week .session").count() == 1
            assert "Court drills" in page.locator("#week .session").inner_text()
            browser.close()
        monkeypatch.setattr(sys.modules[__name__], "NOW", NOW + timedelta(minutes=65))
        data = server.discovery.list()[0]["result"]
        assert data["warnings"] and all(not r.get("spots") for r in data["weekly_guide"]["options"])
        server.discovery.delete(location_id)
        with server.discovery.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM member_calendars").fetchone()[0] == 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@contextmanager
def weekly_page(rows, width):
    region = dict(
        id=1,
        query="Example",
        level="3.0",
        timezone=ZONE,
        status="ready",
        result=dict(checked_at=NOW.isoformat(), weekly_guide=dict(options=rows)),
    )
    html = (Path(__file__).parents[1] / "tennis_overview/static/regions.html").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page(viewport=dict(width=width, height=850))
        page.clock.set_fixed_time(NOW)
        page.route(
            "**/tennis/discover",
            lambda r: r.fulfill(
                body=html.replace("__HOME__", "/tennis/"), content_type="text/html"
            ),
        )
        page.route("**/tennis/api/discovery", lambda r: r.fulfill(json={"locations": [region]}))
        page.goto("https://example.org/tennis/discover")
        page.locator("#week .session").first.wait_for(timeout=5000)
        try:
            yield page
        finally:
            browser.close()


@pytest.mark.parametrize("width", [390, 1440])
def test_camp_shows_schedule_and_portal_without_claiming_vacancies(width):
    pdf = "https://example.org/schedule.pdf"
    portal = "https://app.courtreserve.com/Online/Portal/Index/123"
    row = dict(
        venue="Example Club",
        title="Adult tennis camp: Intermediate",
        date="2026-12-21",
        start="09:00",
        end="12:00",
        price="$150 resident / $180 non-resident for 3-day camp",
        basis="dated",
        url=pdf,
        signup_url=portal,
    )
    with weekly_page([row], width) as page:
        page.locator("#week .session").click()
        detail = page.locator("#detail")
        assert row["price"] in detail.inner_text()
        assert "Confirm availability" in detail.inner_text()
        assert detail.get_by_role("link", name="Club portal").get_attribute("href") == portal
        assert detail.get_by_role("link", name="Schedule PDF").get_attribute("href") == pdf
        page.keyboard.press("Escape")
        page.locator("#filter").select_option("open")
        assert page.locator("#week .session").count() == 0


@pytest.mark.parametrize("width", [390, 1440])
def test_rated_and_single_class_filters_do_not_imply_open_seats(width):
    base = dict(
        venue="Example",
        date="2026-12-21",
        start="18:30",
        end="19:50",
        basis="term",
        url=PAGE,
    )
    rows = [
        dict(
            base, title="Weekly Clinic", level="2.5 - 3.0", fee_basis="class", price="$48 per class"
        ),
        dict(base, title="Academy", level="3.0", fee_basis="term", price="$240 for 8 weeks"),
        dict(base, title="Adult Beginning", fee_basis="term", price="$185 for 8 weeks"),
        dict(base, title="Drills", level="UTR 3.0", fee_basis="class", price="$36 per class"),
    ]
    with weekly_page(rows, width) as page:
        names = page.locator("#week .session .name")
        page.locator("#filter").select_option("rated")
        assert set(names.all_text_contents()) == {"Weekly Clinic", "Academy"}
        assert "2 term times · 0 verified dates" in page.locator("#total").inner_text()
        page.locator("#filter").select_option("single")
        assert set(names.all_text_contents()) == {"Weekly Clinic", "Drills"}
        assert "0 with spots" in page.locator("#total").inner_text()
        page.locator("#mode [data-mode=list]").click()
        assert page.locator("article").count() == 2
        page.locator("#filter").select_option("open")
        assert page.locator("article").count() == 0


def test_unreachable_calendar_hides_open_dialog_inventory_until_reconnected():
    row = dict(
        venue="Example",
        title="Adult Intermediate Drop In",
        basis="dated",
        url=PAGE,
        date="2026-12-21",
        start="09:00",
        end="10:00",
        spots="3",
        access="Guest checkout",
    )
    with weekly_page([row], 390) as page:
        page.locator("#week .session").click()
        detail = page.locator("#detail")
        assert "3 spots" in detail.inner_text()
        assert "Intermediate · NTRP unverified" in detail.inner_text()
        page.route("**/tennis/api/discovery", lambda r: r.fulfill(status=503), times=1)
        page.evaluate("load()")
        assert "Seat counts hidden" in page.locator("#alert").inner_text()
        assert "0 verified dates · 0 with spots" in page.locator("#total").inner_text()
        assert "Out of date" in detail.inner_text()
        assert "Guest checkout" not in detail.inner_text() and "3 spots" not in detail.inner_text()
        assert page.locator("#week .recheck").count() == 1
        row["spots"] = "1"
        page.evaluate("load()")
        assert "1 spot at last check" in detail.inner_text()
        assert "1 with spots" in page.locator("#total").inner_text()
        row["title"] = "Adult Serve & Return Drop In 3.0-4.0"
        page.evaluate("load()")
        assert not page.locator("#session").is_visible()
        page.locator("#week .session").click()
        assert detail.locator(".muted").inner_text() == "3.0-4.0"


def test_stale_rows_are_not_verified_and_filters_reset_between_regions():
    old = dict(
        venue="First Club",
        title="Morning session",
        date="2026-12-21",
        start="09:00",
        end="10:00",
        basis="dated",
        spots="3",
        origin="member",
        checked_at=(NOW - timedelta(days=3)).isoformat(),
        url=URL,
    )
    limited = dict(
        venue="First Club",
        title="Weekly class",
        date="2026-12-22",
        start="09:00",
        end="10:00",
        basis="weekly",
        url=PAGE,
        limited_hours_url=PAGE + "/faq",
    )
    with weekly_page([old, limited], 390) as page:
        assert (
            "0 verified dates · 0 with spots · 1 out of date" in page.locator("#total").inner_text()
        )
        page.locator("#week .limited").click()
        assert "Limited hours" in page.locator("#detail").inner_text()
        assert (
            page.locator("#detail").get_by_role("link", name="Holiday hours").get_attribute("href")
            == PAGE + "/faq"
        )
        page.keyboard.press("Escape")
        page.locator("#filter").select_option("dated")
        assert page.locator("#week .session").count() == 0
        page.locator("#times .morning").click()
        page.locator("#regions button").first.click()
        assert page.locator("#times [aria-pressed=true]").inner_text() == "All day"
        assert page.locator("#week .session").count() == 2


@pytest.mark.parametrize("width", [390, 1440])
def test_week_opens_on_first_upcoming_class_and_keeps_manual_position(width):
    row = dict(venue="Example", basis="dated", url=PAGE)
    rows = [
        dict(row, title="Evening", date="2026-12-21", start="19:30", end="21:00"),
        dict(row, title="Morning", date="2026-12-22", start="06:00", end="07:30"),
    ]
    with weekly_page(rows, width) as page:
        week = page.locator("#week")
        evening = week.locator(".session").first.bounding_box()
        corner = week.locator(".corner").bounding_box()
        if width == 390:
            assert evening["x"] == pytest.approx(corner["x"] + corner["width"], abs=2)
        else:
            assert week.evaluate("w=>w.scrollLeft") == 0
        for selector in (".name", "time"):
            box = week.locator(".session").first.locator(selector).bounding_box()
            assert box["y"] + box["height"] <= page.viewport_size["height"]
            assert box["x"] + box["width"] <= width
        assert (
            corner["y"] + corner["height"]
            <= evening["y"]
            < week.bounding_box()["y"] + week.bounding_box()["height"]
        )
        assert week.evaluate("w=>w.scrollTop") > 0
        page.get_by_role("button", name="Jump to Tuesday, December 22").click()
        assert week.evaluate("w=>w.scrollTop") == 0
        x = week.evaluate("w=>w.scrollLeft")
        page.evaluate("render()")
        assert week.evaluate("w=>[w.scrollLeft,w.scrollTop]") == [x, 0]


def test_simultaneous_sessions_keep_each_clubs_destination_in_week_and_list():
    detail = "https://app.courtreserve.com/Online/Events/Details/123/ONLYTHISDATE"
    destinations = [
        (detail, "occurrence", "Event details"),
        (SERIES["details"], "series", "Series dates"),
        (URL, "catalog", "Club class list"),
        (GRID, "", "Club portal"),
        (PAGE, "", "Program page"),
        (PAGE + ".pdf", "", "Schedule PDF"),
    ]
    rows = [
        dict(
            venue=f"Club {i}",
            title="Competitive Point Play 3.5-4.0",
            date="2026-12-21",
            start="20:15",
            end="21:45",
            url=url,
            link_kind=kind,
            basis="dated" if i < 4 else "weekly",
        )
        for i, (url, kind, _) in enumerate(destinations)
    ]
    with weekly_page(rows, 390) as page:
        assert page.locator("#week .hour").all_inner_texts() == ["8 PM", "9 PM"]
        assert page.locator("#week .end-tick").inner_text() == "10 PM"
        assert page.locator("#week .more").count() == 0
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
        assert page.locator("#week .session").count() == len(rows)
        first_hour, second_hour = [el.bounding_box() for el in page.locator("#week .hour").all()]
        height = first_hour["height"]
        assert second_hour["y"] - first_hour["y"] == second_hour["height"] == height
        boxes = [el.bounding_box() for el in page.locator("#week .session").all()]
        for box in boxes:
            assert box["y"] == pytest.approx(first_hour["y"] + height / 4, abs=0.1)
            assert box["height"] == pytest.approx(1.5 * height, abs=0.1)
            assert box["width"] >= 180
        for a, b in zip(boxes, boxes[1:]):
            assert a["x"] + a["width"] <= b["x"] + 0.1
        week = page.locator("#week")
        assert week.evaluate("w=>w.scrollWidth>w.clientWidth")
        assert page.locator("#jump button").count() == 7
        page.get_by_role("button", name="Jump to Monday, December 21").click()
        gutter = page.locator("#week .hours").bounding_box()
        monday = page.locator('#week .track[data-date="2026-12-21"]').bounding_box()
        assert monday["x"] == pytest.approx(gutter["x"] + gutter["width"], abs=1)
        assert week.evaluate("w=>w.scrollLeft") > 0
        assert page.locator("#week .session").count() == len(rows)
        for width in [390, 1440]:
            page.set_viewport_size(dict(width=width, height=900))
            labels = week.locator(".session .name, .session time")
            assert labels.count() == 2 * len(rows)
            assert labels.evaluate_all("""labels=>labels.every(el=>{
                const style=getComputedStyle(el);
                return style.writingMode==='horizontal-tb' && style.transform==='none'
                    && el.offsetWidth>0 && el.scrollWidth<=el.clientWidth+1
                    && el.scrollHeight<=el.clientHeight+1
                    && el.getBoundingClientRect().bottom<=el.closest('.session').getBoundingClientRect().bottom;
            })""")
        page.set_viewport_size(dict(width=390, height=850))
        for i, (url, _, label) in enumerate(destinations):
            page.locator("#week .session").nth(i).click()
            assert page.locator("#detail strong").inner_text() == f"Club {i}"
            assert page.locator("#detail time").inner_text() == "8:15 PM – 9:45 PM"
            assert page.locator("#detail a").get_attribute("href") == url
            assert page.locator("#detail a").inner_text() == label + " ↗"
            page.keyboard.press("Escape")
        page.locator("#jump button").first.click()
        assert week.evaluate("w=>w.scrollLeft") == 0
        page.set_viewport_size(dict(width=1440, height=900))
        assert page.locator("#week .session").count() == len(rows)
        page.locator("#week .session").first.hover()
        assert "8:15 PM" in page.locator("#peek").inner_text()
        assert "Club 0" in page.locator("#peek").inner_text()
        page.keyboard.press("Escape")
        assert page.locator("#peek").is_hidden()
        page.locator("#mode [data-mode=list]").click()
        assert page.locator("article").count() == len(rows)
        assert page.locator("article a").evaluate_all("links=>links.map(a=>a.href)") == [
            detail,
            detail,
        ]
        page.locator("article").nth(3).locator(".cost button").click()
        assert page.locator("#detail a").get_attribute("href") == GRID


def test_week_geometry_reuses_touching_lanes_and_expands_after_a_busy_group():
    rows = [
        dict(
            venue=CLUB,
            title=title,
            date="2026-12-21",
            start=start,
            end=end,
            url=PAGE,
            basis="dated",
        )
        for title, start, end in [
            ("Touching", "19:30", "20:00"),
            ("Early", "18:00", "19:30"),
            ("Long", "19:15", "21:15"),
            ("Solo", "21:15", "21:45"),
            ("Brief", "19:20", "19:30"),
            ("Uncertain", "22:00", ""),
        ]
    ]
    with weekly_page(rows, 1440) as page:
        assert page.locator("#week .session").count() == len(rows)
        assert page.locator("#week .untimed").count() == 1
        heights = page.locator("#week .hour").evaluate_all(
            "hours=>hours.map(h=>h.getBoundingClientRect().height)"
        )
        assert len(set(heights)) == 1
        hour = page.locator("#week .hour").first.bounding_box()["height"]
        early, long, brief, touching, solo, marker = [
            el.bounding_box() for el in page.locator("#week .session").all()
        ]
        assert long["y"] - early["y"] == pytest.approx(1.25 * hour, abs=0.1)
        assert early["x"] + early["width"] <= long["x"] + 0.1
        assert long["x"] + long["width"] <= brief["x"] + 0.1
        assert touching["x"] == early["x"]
        assert touching["y"] == pytest.approx(early["y"] + early["height"], abs=0.1)
        assert solo["height"] == pytest.approx(hour / 2, abs=0.1)
        assert solo["width"] == pytest.approx(3 * early["width"], abs=0.1)
        assert marker["height"] < solo["height"]
        # Width follows simultaneous classes, not the six starts on this day.
        monday = page.locator('#week .track[data-date="2026-12-21"]')
        assert monday.bounding_box()["width"] == pytest.approx(3 * early["width"], abs=2)
        page.locator("#search").fill("Solo")
        assert early["width"] - 1 <= monday.bounding_box()["width"] < 2 * early["width"]
        assert page.locator("#week .session").count() == 1


def test_companion_reads_visible_fields_without_clicking_registration():
    source = (Path(__file__).parents[1] / "edge-calendar" / "collector.js").read_text()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL") or None)
        page = browser.new_page()
        html = """<div data-testid="events-list-card-7">
        <span data-testid="events-list-card-category-tag-7">Adult Tennis Programming</span>
        <div data-testid="events-list-card-name-7">Future series</div>
        <div data-testid="events-list-card-date-7">Thu, Jan 7th 2027 - Thu, Feb 4th 2027, 10a - 11:30a (5 dates)</div>
        <button data-testid="events-list-view-upcoming-dates-btn-7" onclick="window.unwanted=true">VIEW UPCOMING DATES</button>
        </div><div data-testid="events-list-card-8">
        <span data-testid="events-list-card-category-tag-8">Adult Tennis Programming</span>
        <div data-testid="events-list-card-name-8">Evening Flights</div>
        <div data-testid="events-list-card-date-8">Mon, Dec 21st - Mon, Jan 18th 2027, 6p - 7:30p (5 dates)</div>
        <button data-testid="events-list-register-btn-8" onclick="window.unwanted=true">Register</button>
        </div><div data-testid="events-list-card-9">
        <span data-testid="events-list-card-category-tag-9">Adult Tennis Programming</span>
        <div data-testid="events-list-card-name-9">Live Ball - Holiday Week</div>
        <div data-testid="events-list-card-date-9">Mon, Dec 21st - Wed, Dec 23rd, 6p - 7:30p (3 dates)</div>
        <button data-testid="events-list-register-btn-9" onclick="window.unwanted=true">Register</button>
        <button data-testid="events-list-view-upcoming-dates-btn-9" onclick="dates()">VIEW UPCOMING DATES</button>
        </div><script>
        const original=document.body.innerHTML;
        onpopstate=()=>document.body.innerHTML=original;
        function dates(){history.pushState({},'', '/Online/Events/Details/123/EXAMPLE?tab=dates');
          document.body.innerHTML='<div role="tabpanel" data-testid="events-details-card-9">'+
          ['MON','TUE','WED'].map((label,i)=>'<div>'+label+'<div>'+(21+i)+'</div>DEC<div data-testid="events-details-date-row-time-'+i+'">6p - 7:30p</div>'+
          (i===0?'<div>Full</div><div data-testid="events-details-date-row-price-0">$52.00</div><div data-testid="events-details-date-row-slots-0">Full</div>':
           i===1?'<div data-testid="events-details-date-row-price-1">$53.00</div><div data-testid="events-details-date-row-slots-1">2 of 5 spots remaining</div>':
           '<div>$54.00</div>')+'</div>').join('')+'</div>'}
        </script>"""
        page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
        page.clock.set_fixed_time(NOW)
        page.goto(URL)
        payload = page.evaluate("(" + source + ")", URL)
        assert not page.evaluate("!!window.unwanted")
        assert payload.pop("seriesOnly") == 1 and len(payload["cards"]) == 1
        slots = member_slots(MemberCalendar.model_validate(payload), CLUB, NOW, ZONE)
        assert [(s["price"], s["availability"], s["spots"]) for s in slots] == [
            ("$52.00", "full", ""),
            ("$53.00", "unknown", "2"),
            ("$54.00", "unknown", ""),
        ]
        page.locator('[data-testid="events-list-card-date-8"]').evaluate(
            "el=>el.textContent='Mon, Dec 21st, 6p - 7:30p (5 dates)'"
        )
        assert page.evaluate("(" + source + ")", URL) == {"error": "Missing series link."}
        assert not page.evaluate("!!window.unwanted")
        browser.close()
