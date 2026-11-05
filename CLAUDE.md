# Campus cab sharing (Group 9)

Python standard library only for the app and tests (`psycopg` is needed only when `DATABASE_URL` is Postgres).

- Run:  `python app/server.py` (http://localhost:8000; `PORT`, `DATABASE_URL`, `DEV_AUTH=1` for local sign-in)
- Test: `python -m unittest discover -s tests -v`. On Windows `python3` is a Store stub, so use `python`.
- Spec: `SPEC.md`, statements S1-S25, frozen. Each has a test class in `tests/test_spec.py` whose name starts with its ID (`S14_NeverRawPhone`).
- Code: `app/store.py` slots and rules, `matching.py` grouping, `auth.py` IITGN sign-in, `fares.py`, `credibility.py`, `places.py`, `db.py` (SQLite/Postgres), `server.py` + `index.html` web app.
- The server owns time: tests move a fake clock (`fresh()`, `at_minutes()`) and never read the real one.
- A raw phone never leaves `store.py`; responses carry only `mask_contact()` handles (S14).
- Every slot endpoint needs a session (S24).
- Never edit an existing test to make the suite pass. Change only through a branch and a reviewed PR.
