# Three-week club calendar

The regional calendar replaces the discovery view only when explicitly enabled.
It does not register players, change bookings, write to the personal iCalendar
feed, or invoke a model. Existing wall maps and booked sessions are independent.

**Week** starts with the next seven local dates. The other date controls
select Monday–Sunday weeks. Each day uses the same hour scale. Class blocks
start and end at the reported local minutes, with simultaneous sessions
side by side. A dashed start marker indicates a missing end time, not a
duration. Colors identify clubs; the time axis marks morning, afternoon
and evening. Each date grows to fit its peak number of simultaneous classes
after filtering. Titles and times stay horizontal. Scroll sideways or use
the date shortcuts to jump between days without filtering the week.
**List** also supports all three weeks.
Select a class to inspect the venue, date, level, price and availability.
An event detail link is distinct from a club portal, program or schedule PDF.

## Server

Enable these settings and restart the tennis service:

```dotenv
TENNIS_DISCOVERY_ENABLED=true
TENNIS_REGIONAL_CALENDAR_ENABLED=true
```

For Ansible, set `tennis_regional_calendar_enabled: true`. No model key is
required. In the app, open **Find Courses → Manage regions** and add
your city, the desired rating range, and the local time zone. The regional view takes precedence over the
experimental agent while enabled. Turn the regional flag off to restore the
previous discovery UI.

For an existing Compose host without access to the deployment Vault, an
owner-only `.regional.env` beside the Compose file can hold the regional flag
and dedicated import key. It is excluded from Git, Docker builds and deployment
syncs. Later environment files take precedence; make sure discovery is enabled
in the existing configuration. When migrating to Vault, remove the local
override after verifying the Vault-backed deployment.

There is no built-in club list. Public discovery works without one. To add
known programs or enable member imports, create a private
`config/regional/course-regions.json` next to your club configuration. Git
and the Docker build exclude this directory. Both deployment methods copy
it to the configured private server and protect the remote copy from deletion
when deploying from a clean checkout. Compose mounts the directory read-only.
An explicit `TENNIS_COURSE_CATALOG_PATH` (Ansible: `tennis_course_catalog_path`)
overrides this default. Use a container path when running Compose.

```json
{
  "Example City, WA": [
    {
      "club": "Example Tennis",
      "pages": ["https://example.org/adult"],
      "courtreserve_org": "123",
      "render": true
    },
    {
      "club": "Example North",
      "pages": ["https://example.org/north"],
      "courtreserve_org": "456",
      "courtreserve_branch": "North"
    },
    {
      "club": "Example South",
      "pages": ["https://example.org/south"],
      "courtreserve_org": "456",
      "courtreserve_branch": "South"
    },
    {
      "club": "Example Tennis Center",
      "pages": ["https://example.org/classes"],
      "accusportview_site": "example"
    }
  ]
}
```

Only configure trusted public pages without query secrets. The optional
`courtreserve_org` is the public organization number, not an account ID.
For multiple locations on one list, give each a distinct `courtreserve_branch`
matching the start of its category label, for example `North` in
`NORTH ADULT TENNIS CLINIC`. Shared lists must not have an unlabeled fallback.
`render` enables anonymous rendering for a JavaScript timetable.
`monthly` follows same-site Schedule & Prices documents in the supported
adult PDF format. A listing alone cannot guarantee a site is parseable.

For holiday camps, configure the venue's public schedule page, not a seasonal
PDF URL. The regional reader follows same-site links labeled "Adult Holiday
Camps" with a publication year. It reads the adult tennis table with day,
dates, time, and resident/non-resident fees. Each camp day appears separately;
the fee covers the whole camp. A level name is not a verified NTRP rating,
and a player-to-coach ratio is not a seat count.

The same page can publish seasonal **Adult Tennis** and **Weekly Coach Specific
Clinics** PDFs. The calendar checks the publication year, weekday, first and
last dates, and stated term length. It shows prepaid resident/non-resident
rates separately from daily clinic fees. An approval requirement is not an
invitation to register. The source PDF and its explicitly linked club portal
are separate destinations, neither implies live availability.

Use **NTRP listed** to hide unrated and UTR-only options, or **Per-class
price** to focus on single-session fees rather than multi-week packages.
Neither filter relaxes the region's level range. **Spots reported** still
requires a fresh, dated observation with a positive count.

For ongoing clinics, saved pages can link to public USTA adult clinic summaries.
An explicit session for the same club, weekday and time replaces the weekly
estimate. Unverified weeks remain labeled weekly; neither source implies space.

Add a club's annual closure FAQ to its public program pages when available.
Recognized full-day closures suppress that venue's recurring slots only.
Limited-hour days retain their times with a warning and link to the policy.
Individually published event dates and other venues are not overridden.
Old results remain visible for reference but do not count as verified dates
or available spots.

## Optional Edge Companion

1. Generate a dedicated random import key (for example, `openssl rand -hex 32`).
   Set `TENNIS_COURSE_IMPORT_TOKEN` or the Vault variable
   `vault_tennis_course_import_token` and restart the server. The import route
   is disabled without a separate key of at least 32 ASCII characters.
   Do not reuse any calendar feed, browser worker, account or admin credential.
2. In a signed-in Edge profile, open the club's adult tennis **list**, not
   a personal calendar or registration page. The address must have the form
   `https://app.courtreserve.com/Online/Events/List/<org>[/<filter>]`.
   Select the adult programming category. A pre-set course name is cleared in
   the temporary tab only; other catalog filters still apply.
3. In Edge's extensions manager enable Developer mode and load the unpacked
   [edge-calendar](../edge-calendar/) folder. Open the extension settings.
   Enter the list URL, the private app base URL including any path prefix
   (for example `http://127.0.0.1:8097/tennis/`), and the dedicated import key.
   For a shared list, enter its unfiltered URL and the comma-separated
   category prefixes from the catalog (for example, `North, South`).
   For AccuSportView, enter the site's subdomain (for example, `example`
   for `example.my.accusportview.com`). Sign in separately to each provider
   in this profile. Save, approve the specific hosts, and
   verify each imported count. The password field stays blank after saving.
4. Leave Edge running and signed in. The extension checks on startup and
   requests a refresh every 30 minutes. It opens a background tab, reads
   visible adult tennis cards and **View upcoming dates**, and closes the tab
   unless it was brought to the foreground. For each CourtReserve organization
   it also reads up to three weeks of the club's **Agenda** in a temporary tab.
   Only an unambiguous match on title, local date, start and end gets a
   same-organization event link. The reader never follows a registration
   or waitlist action. If the Agenda cannot be read, the list still syncs.
   A date range with only a **Register** button and no individual dates
   is skipped and counted in the extension status. Other missing series
   links or incomplete date tables still stop that import.
   AccuSportView can draw a date header
   without updating the classes in a hidden tab. Before reading that grid,
   the extension moves its own hidden tab to a temporary focused window and
   closes it after the read. Disconnect to remove the local configuration
   and schedule. A slow CourtReserve club portal has up to
   90 seconds to return to the list. A portal timeout retries on the next
   scheduled check. For a sign-in redirect or verification
   challenge, sign in normally and select **Sync now**. Only the affected
   site pauses. The first scheduled recheck is three minutes after setup
   or manual sync. It cannot run while Edge or the computer is asleep.

The extension supports a primary CourtReserve list, an optional shared
list and an optional AccuSportView court grid per profile. The date readers
currently use Pacific time. It stores settings
in local extension storage, not synced storage. It never exports cookies, HTML,
account controls or purchase history. The private destination is limited to
loopback HTTP or a Tailscale HTTPS host. The importer accepts only a known club
for a saved region and a fresh observation. The app stores normalized session
rows; deleting the region removes those rows. Keep the server private: viewers
of its discovery endpoint can see these classes.

### Shared organizations

Club Sync reads the shared CourtReserve list once per regular check,
keeping only the configured branches' adult tennis
clinics and adult point play. The same card number can appear on different
dates. Seat counts belong to that occurrence, not the whole series. A fee
range is the displayed range, not a guaranteed drop-in price. A shared title
and time across branches cannot identify a single event. In this case the
local class details link to the shared list explicitly rather than picking
one branch's registration page.

When a branch is missing, a partial read cannot replace the previous snapshots.
Check the club filters and sign-in in Edge. The other sources run independently.

### Troubleshooting AccuSportView

The reader waits for a stable grid on each date. If a date cannot be read,
the extension discards the incomplete run and keeps the last good import.
It retries just the grid after one minute and, if that fails, after another
three minutes. Network errors and server errors also qualify for retries.
An import rejected with a 4xx response waits for the regular check. Sign-in
or verification prompts pause the site instead of retrying.

The extension settings show the last 120 grid milestones. Look for window
activation, sport and schedule selection, daily counts, parsing, upload and
acceptance. Day 1 is the first date read in Pacific time, not necessarily Monday.
Outside preview mode, the extension also sends these events to the configured
private app at `POST api/discovery/member-calendar/progress` with the same
authentication as imports. Only a predefined stage, day number, count (or
rejection status) and attempt number are accepted. Page text, URLs and
exception messages are excluded. Diagnostics are best effort: check the
actual import timestamp and session counts to confirm a successful refresh.

### Staged private installs

An operator can package an unpacked copy outside source control with exact
host permissions instead of optional permissions and an owner-only
`setup.json`. Its fields are `app` (ending in a slash), `source`, `grid`
(optional AccuSportView subdomain) and `key`. For a shared organization,
set `shared` to its list URL and `branches` to a comma-separated string
without spaces around commas. A staging build may also carry `preview.app` and
`preview.key` for a single, preapproved HTTPS destination on the tailnet.
Keep the destination key distinct from the local key. Never distribute this
directory or include it in a backup of the project source.

The extension reads enrollment on installation. Clear the enrollment file
afterward. Preview-only cutover milestones go to loopback only. A local
`ready.json` flag initially set to `{"ready":false}` can be switched to
`{"ready":true}` within an hour after enrollment, after both sources pass
and the destination is live. The extension switches once, drops the preview
configuration and syncs immediately. It never accepts a destination from
the network. Verify both club timestamps at the destination. A normal install
from the source directory does not use these files.

For a one-time check on an already configured private build with fixed host
permissions, place a local `verify.json` containing the installed version
(for example, `{"version":"0.2.5"}`) alongside its manifest and reload it.
This requests three automatic grid imports, one minute after each success,
without changing the destination. It runs at most once per matching version,
skips paused sites and previews, and leaves normal 30-minute checks enabled.
The short verification intervals do not test a full 30-minute cycle.

For an approved private installation, a local version-matched
`{"version":"0.2.7","all":true}` instead starts one normal cycle for already
configured sources. It cannot add a source or change the import destination.

## What the dates mean

The window runs Monday through Sunday in the region's time zone for this
week and the next two. Elapsed start times are omitted. The public worker
checks every four hours and at local date rollover, with a 15-minute retry on
failed checks. A public update never replaces the last browser import.

Start-time filters use the region's local clock. Morning starts before noon,
afternoon runs from noon to before 5 PM, and evening starts at 5 PM. A class
crossing a boundary counts once, in the period when it starts. The colored
counts describe matching listings, not open seats.

- **Dated**: an individual event or a row on a series' Dates tab. A registration
  button does not establish seat count, eligibility or successful enrollment.
- **Term**: a dated season and a matching published schedule. Shortened series
  without named skip dates are omitted. A series price is not a drop-in fee.
- **Weekly**: a regular timetable only. Holidays and seasonal changes may
  invalidate it. Select **Dated & term** to exclude unconfirmed weekly patterns.
- **Spots reported**: numeric evidence only. Member availability expires after
  one hour and public inventory after four hours. Check the club before travel.

AccuSportView uses the signed-in **Tennis → Schedule** court grid. The reader changes
dates only, never selecting a class or opening checkout. It derives duration
from the grid's half-hour scale and free capacity from enrolled / total.
Capacity does not prove a sale is open. Rental prices are not class fees.
The portal's root URL opens the schedule chooser, not a registration form.
Some clubs require
passes, placement approval or additional fees. UTR is not converted to NTRP.
