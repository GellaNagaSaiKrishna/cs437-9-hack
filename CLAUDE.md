# Campus cab sharing (Group 9)

Python standard library only for the app and tests (`psycopg` is needed only when `DATABASE_URL` is Postgres).

- Run:  `python app/server.py` (http://localhost:8000; `PORT`, `HOST`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `INSIIT_GOOGLE_CLIENT_ID`). Sign-in is Google only; there is no dev sign-in (issue #14).
- Test: `python -m unittest discover -s tests -v`. On Windows `python3` is a Store stub, so use `python`.
- Spec: `SPEC.md`, statements T1-T15 (adopted from `spec_10.md`). Each has a test class in `tests/test_spec.py` whose name starts with its ID (`T10_NeverRawPhone`).
- Code: `app/store.py` requests, grouping, accept/cancel/reveal; `matching.py` cab limits and credibility order; `auth.py` Google sign-in (token `aud` = our client ID, verified email, `hd` = `iitgn.ac.in`); `credibility.py`; `places.py`; `db.py` (SQLite/Postgres); `server.py` + `index.html` web app.
- The server owns time: tests move a fake clock (`fresh()`, `at()`) and never read the real one.
- A raw phone never leaves `store.py`; responses carry only `mask_contact()` handles (T10). No fare, price or payment anywhere (T13).
- Every request endpoint needs a session (T1); `/signout` ends it (T15).
- InsIIT (Metis-IITGandhinagar/insiit-ui-react-native) embeds us as its Cabshare screen: it sends its Google ID token (`aud` = `INSIIT_GOOGLE_CLIENT_ID`) to `/signin`, never a Firebase token (no `hd`). Drop-in client code: `integrations/insiit/` (TypeScript, not part of the app or tests).
- Deploy: merging to `main` runs `.github/workflows/deploy.yml` (tests, then zip deploy to the Azure web app `cabsharing`).
- Never edit an existing test to make the suite pass. Change only through a branch and a reviewed PR.
