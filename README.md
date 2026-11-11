# Project Overview: Campus Cab & Travel Sharing Platform

**Group:** Group - 9  
**Target User:** IIT Gandhinagar campus residents planning travel to off-campus destinations (e.g., Sardar Vallabhbhai Patel International Airport, Kalupur Railway Station, central Ahmedabad).

---

## 1. Current Workflow & Problem Statement

Currently, campus residents rely on fragmented and manual methods to coordinate shared travel:
* **Immediate Networks & Group Chats:** Students rely solely on word-of-mouth with personal friends or unstructured messaging groups (e.g., WhatsApp/Telegram chats).
* **Missed Connections:** Riders frequently miss others leaving for the same destination within identical time windows due to a lack of visibility.
* **High Costs:** Travelers end up paying full, expensive cab fares individually rather than splitting expenses.

---

## 2. Proposed Solution & Software Impact

Our web application centralizes and streamlines campus travel coordination by:
* **Consolidating Travel Requests:** A single place for IIT Gandhinagar residents to post an upcoming trip, or join a time someone is already going. You see times and seat counts, never who the other riders are.
* **Smart Rider Matching:** Automatically grouping riders heading to the same destination within overlapping departure windows.
* **Cost Efficiency:** Reducing individual travel expenses by maximizing shared rides.

---

## 3. How to run, how to test

Standard library only. Nothing to install, Python 3.8+. Run every command
from the top folder of the repo.

```bash
git clone https://github.com/GellaNagaSaiKrishna/cs437-9-hack.git
cd cs437-9-hack
```

```bash
# run the app, then open http://localhost:8000
GOOGLE_CLIENT_ID=<your OAuth client id> python3 -m app.server
# PowerShell: $env:GOOGLE_CLIENT_ID="<id>"; python -m app.server
# a different port:  PORT=8080 python3 -m app.server
```

```bash
# run every test (one class per SPEC.md statement)
python3 -m unittest discover -s tests -v
```

On Windows, type `python` (or `py`) instead of `python3`.

Sign-in is only "Continue with Google" with an IITGN Workspace account; there
is no email or developer sign-in. To use it locally, add
`http://localhost:8000` to the OAuth client's *Authorized JavaScript origins*
in Google Cloud. To try a match: sign in as one IITGN account, post a trip with
one or more times, sign out, sign in as a second IITGN account and post the
same destination and direction with a shared time. Both trips show as grouped,
and names and masked contacts appear 15 minutes before departure (there is no
Accept step: joining is accepting). Requests are kept in `rides.db` in the folder you ran from; delete
it to start fresh.

Seventeen statements (T1-T17), a test class for each, all passing. The tests
check the store and the grouping rules directly, and also drive the real web
app on a free local port. The spec is in [`SPEC.md`](SPEC.md); the cab limits
and credibility order are `app/matching.py`, storage and the rule enforcement
are `app/store.py`, and the web app is `app/server.py` with `index.html`.

The live app is deployed to Azure App Service at
**https://www.cabshare-iitgn.live/**; every merge to `main` runs the tests and
deploys (`.github/workflows/deploy.yml`).

### Deployment configuration

Nothing secret is in the repo. The Azure web app `cabsharing` (resource group
`cabsharing_group`) needs:

| Setting | Value |
| :--- | :--- |
| Startup command | `python -m app.server` |
| `HOST` | `0.0.0.0` |
| `PORT` | set by Azure |
| `DATABASE_URL` | `sqlite:///home/cabshare.db` (Azure keeps `/home` across restarts), or a `postgresql://` URL |
| `GOOGLE_CLIENT_ID` | the OAuth client ID; add the site's origin to its *Authorized JavaScript origins* |
| `CHECKIN_LAT`, `CHECKIN_LNG` | the campus pickup point for GPS check-in (T18); default: the IITGN point in `app/places.py` |
| `CHECKIN_RADIUS_M` | how close to the pickup point a check-in must be, in metres; default 150 |
| `FARE_BASE`, `FARE_PER_KM` | the fare estimate (T19), in rupees; defaults 50 and 15 |
| `ROUTING_URL` / `ROUTING` | an OSRM server for road distances (default the public one); `ROUTING=off` uses straight-line estimates only |
| `CANONICAL_HOST` | `www.cabshare-iitgn.live`; requests for the bare domain are redirected there |
| `DB_POOL` | Postgres only: connections in all, one for writes and the rest for reads; default 4, `1` = one shared connection (see [`docs/scale-review.md`](docs/scale-review.md)) |
| `DB_LOCK_WAIT`, `DB_STATEMENT_TIMEOUT_MS` | how long a request waits for the database before a 503 (default 20 s), and the longest one Postgres statement may run (default 15000 ms) (T32) |
| `MAX_THREADS`, `MAX_LIVE` | connections served at once (default 256) and live-update streams (default 150); past either a request gets 503 at once (T32) |
| `GEOCODE`, `PHOTON_URL` | `GEOCODE=off` turns off "Not on the list?" search; `PHOTON_URL` replaces the public Photon server (T33) |

**Is it healthy?** `GET /health` (no sign-in) says how long the database has
been busy, how many threads and live streams are open, and whether the database
survives a deploy. If `kept_across_deploys` is `false`, every deploy wipes all
accounts, trips and credibility scores: set `DATABASE_URL`. Without it, on Azure
the app now keeps its SQLite file in `/home/data`. Turn on **Always On** in the
web app's configuration so the app is not unloaded when idle (the first visit
after that takes a cold start).

**Places people ask for.** `python tools/other_places.py --days 7` (with the
live `DATABASE_URL`) lists what students wrote under "Not on the list?" this
week, most asked first, with the stop they picked. Add the common ones to
`app/places.py` through a PR.

GitHub signs in to Azure with OIDC, so the repo stores only three IDs as
secrets — `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` — and
no password or publish profile.

Sessions are stored in the database and last two weeks, so a redeploy does not
sign anyone out.

### Running the tests against PostgreSQL

CI runs the suite twice, once on SQLite and once on a real PostgreSQL. To do
the same locally (needs Docker and `pip install "psycopg[binary]"`):

```bash
docker run -d --name cabshare-pg -e POSTGRES_PASSWORD=pg -p 55432:5432 postgres:16-alpine
DATABASE_URL=postgresql://postgres:pg@127.0.0.1:55432/postgres \
  python3 -m unittest discover -s tests
```

### The bare domain

`cabshare-iitgn.live` (without `www.`) redirects to `www.cabshare-iitgn.live`,
the one address Google sign-in is set up for. The app does the redirect when
`CANONICAL_HOST` is set; for requests to reach the app at all, the bare domain
needs DNS records (one-time setup):

1. **name.com → DNS records** for `cabshare-iitgn.live` (the domain's DNS is
   hosted there), add:

   | Type | Host | Answer |
   | :--- | :--- | :--- |
   | `A` | *(blank, i.e. the bare domain)* | the IP shown in Azure, step 2 (currently `172.198.93.0`) |
   | `TXT` | `asuid` | the same verification ID already on `asuid.www` |

2. **Azure portal → cabsharing → Custom domains → Add custom domain**: choose
   *App Service Managed Certificate*, enter `cabshare-iitgn.live`, and
   validate. Azure shows the IP and ID for step 1 here.
3. **Azure portal → cabsharing → Environment variables**: add
   `CANONICAL_HOST` = `www.cabshare-iitgn.live`, then restart.

---

## 4. Core Features & Use Cases

| Feature | Description |
| :--- | :--- |
| **Travel Posting** | Users publish intended destination, departure date, and flexible time window. |
| **Ride Matching** | The system groups riders itself. You may join a *time* someone is already going, shown only as counts; nobody ever picks a person — see `SPEC.md` T4. |
| **Vehicle & People** | Choose cab or auto and say how many are travelling with you; seats count people, and cabs and autos are never mixed — see `SPEC.md` T22. |
| **Group Chat** | Members of one cab can message each other, shown only by a random relay handle — see `SPEC.md` T16 and [`docs/credibility-and-chat.md`](docs/credibility-and-chat.md). |
| **Credibility** | Starts at 100, the maximum. A late cancel costs 10, not turning up costs 20, a completed ride earns 5 back (never above 100), and old mistakes fade (half the gap below 100 back every 30 days); it decides who rides together — see `SPEC.md` T7, T8, T11, T17, T21 and [`docs/credibility-and-chat.md`](docs/credibility-and-chat.md). |
| **Home feed** | The front page lists every ride you can join, everywhere, soonest first, with seats left and your share; filter by day, cab or auto, or search a place, and join in one sheet — see `SPEC.md` T24. |
| **Never ride with** | In Settings, block any IITGN email: you two never share a cab, whoever posts first, and neither sees the other's rides in the feed; they aren't told — see `SPEC.md` T25. |
| **Final regroup** | 15 minutes before departure, everyone leaving for the same place at that time is regrouped once: as many seated as possible, similar scores together, then fixed — see `SPEC.md` T20. |
| **GPS check-in** | From 10 minutes before to 10 minutes after departure, riders check in within a radius of the pickup point; that proves they turned up — see `SPEC.md` T18. |
| **Fare estimate** | Road distance from OSRM, base + per-km fare, split among the riders with your saving shown; the app never takes payment — see `SPEC.md` T13, T19. |
| **Coordination Hub** | Names and masked contacts appear to everyone in the cab 15 minutes before departure; joining counts as accepting — see `SPEC.md` T9, T10. |
| **Verification** | "Continue with Google" for verified `@iitgn.ac.in` accounts only — see `SPEC.md` T1, T14. |
