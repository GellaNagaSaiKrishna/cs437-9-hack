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
* **Consolidating Travel Requests:** A single place for IIT Gandhinagar residents to post an upcoming trip. Posting only — requests are not browsable, by design.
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
GOOGLE_CLIENT_ID=<your OAuth client id> python3 app/server.py
# PowerShell: $env:GOOGLE_CLIENT_ID="<id>"; python app/server.py
# a different port:  PORT=8080 python3 app/server.py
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
same destination and direction with a shared time. Both trips show **In a group**; each student presses
**Accept this group**, and names and masked contacts appear 15 minutes before
departure. Requests are kept in `rides.db` in the folder you ran from; delete
it to start fresh.

Fifteen statements (T1-T15), a test class for each, all passing. The tests
check the store and the grouping rules directly, and also drive the real web
app on a free local port. The spec is in [`SPEC.md`](SPEC.md); the cab limits
and credibility order are `app/matching.py`, storage and the rule enforcement
are `app/store.py`, and the web app is `app/server.py` with `index.html`.

### Inside the InsIIT app

The cab sharing service also runs as the **Cabshare** screen of
[InsIIT](https://github.com/Metis-IITGandhinagar/insiit-ui-react-native), the
IITGN campus app. InsIIT already signs students in with their IITGN Google
account; its Cabshare screen sends that account's Google ID token to our
`/signin` and then uses our API like the web page does. To allow it, set
`INSIIT_GOOGLE_CLIENT_ID` to InsIIT's Google web client ID. The drop-in screen
and setup steps are in [`integrations/insiit/`](integrations/insiit/README.md).

The live app is deployed to Azure App Service; every merge to `main` runs the
tests and deploys (`.github/workflows/deploy.yml`).

---

## 4. Core Features & Use Cases

| Feature | Description |
| :--- | :--- |
| **Travel Posting** | Users publish intended destination, departure date, and flexible time window. |
| **Ride Matching** | The system pairs users itself. Nobody browses other people's requests and nobody picks a co-passenger from a list — see `SPEC.md` T4. |
| **Coordination Hub** | Names and masked contacts appear only when everyone in the group has accepted and departure is 15 minutes away — see `SPEC.md` T9, T10. |
| **Verification** | "Continue with Google" for verified `@iitgn.ac.in` accounts only — see `SPEC.md` T1, T14. |
