# Campus cab sharing (Group 9)

Python standard library only for the app and tests (`psycopg` is needed only when `DATABASE_URL` is Postgres).

- Run:  `python -m app.server` (http://localhost:8000; `PORT`, `HOST`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`). Sign-in is Google only; there is no dev sign-in (issue #14).
- Test: `python -m unittest discover -s tests -v`. On Windows `python3` is a Store stub, so use `python`.
- Spec: `SPEC.md`, statements T1-T17 (T1-T15 adopted from `spec_10.md`; T16 chat, T17 no-shows). Each has a test class in `tests/test_spec.py` whose name starts with its ID (`T10_NeverRawPhone`).
- Code: `app/models.py` the domain objects (Student, Request, Trip) and the one seating rule `Trip.refusal`; `app/store.py` loads/saves them: requests, grouping, accept/cancel/reveal, `my_trips` behind `GET /trips`; `matching.py` cab limits, credibility order and the T-15 `regroup`; `checkin.py` GPS check-in point and window; `geo.py` + `fares.py` road distance (OSRM) and fare split; `auth.py` Google sign-in (token `aud` = our client ID, verified email, `hd` = `iitgn.ac.in`); `credibility.py` (plain-language guide: `docs/credibility-and-chat.md`); `places.py`; `db.py` (SQLite/Postgres); `server.py` + `index.html` web app.
- The server owns time: tests move a fake clock (`fresh()`, `at()`) and never read the real one.
- A raw phone never leaves `store.py`; responses carry only random relay handles from `Store._handle()` (T10). No fare, price or payment anywhere (T13).
- Every request endpoint needs a session (T1); `/signout` ends it (T15).
- Deploy: merging to `main` runs `.github/workflows/deploy.yml` (tests, then zip deploy to the Azure web app `cabsharing`).
- Never edit an existing test to make the suite pass. Change only through a branch and a reviewed PR.
