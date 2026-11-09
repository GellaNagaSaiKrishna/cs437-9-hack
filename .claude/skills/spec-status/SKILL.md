---
name: spec-status
description: Report every SPEC.md statement as green, red, or no-test by running the test suite. Read-only — reports, never changes anything.
---

# spec-status

Print a status table for the cab-sharing spec: for each statement in
`SPEC.md`, say whether its test passes (green), fails (red), or has no test
(no-test). This skill **only reports** — it never edits code, tests, or
`SPEC.md`.

## How this repo is wired

- Statements live in `SPEC.md`, each as a heading `### T<N> — <title>`
  (T1, T2, …).
- Tests live in `tests/test_spec.py`, one class per statement, named
  `class T<N>_<Something>` (e.g. `T2_PostWithSeveralSlots`, `T10_NeverRawPhone`).
- The suite runs with: `python3 -m unittest discover -s tests`

## Steps

1. **Collect statements.** Read `SPEC.md` and list every heading matching
   `^### S(\d+) — (.+)$`. Keep the number and the short title, in order.

2. **Run the tests, verbose, capturing everything.** Run:
   `python3 -m unittest discover -s tests -v 2>&1`
   Each test prints a line ending in `... ok`, `... FAIL`, or `... ERROR`
   with its class somewhere on the line. The exact shape depends on the
   Python version — on 3.9 it is `test (test_spec.T2_PostWithSeveralSlots) ... ok`
   (no method after the class); on 3.11+ it is
   `test (tests.test_spec.T2_PostWithSeveralSlots.test) ... ok`. Do not assume one
   form — match the `T<N>_` class token wherever it appears on a result line,
   ignoring the module prefix and whether a method name follows.

3. **Decide each statement's status** by the class name `T<N>_…`:
   - **green** — the statement has at least one test and every test on its
     `T<N>_` class ended in `ok`.
   - **red** — the statement has a `T<N>_` class but any of its tests ended
     in `FAIL` or `ERROR`.
   - **no-test** — no `T<N>_` class exists for that statement number.
   Also note any `T<N>_` test class whose number has **no matching statement**
   in `SPEC.md` (a test for a dropped or renumbered statement).

4. **Print a table**, in statement order:

   | Statement | Status |
   | --- | --- |
   | T2 — Post a request with one or more slots | 🟢 green |
   | … | … |

   Follow it with a one-line summary: `N green, N red, N no-test` out of the
   total, and list any orphan test classes from step 3.

## Rules

- Read-only. Do not edit, create, or delete any file. Do not fix a red test;
  just report it.
- If the test command fails to start at all (import error, missing module),
  report that as the result instead of a table, with the first failing line.
- Base green/red strictly on the actual test run in this invocation — never
  assume a statement is green because it "should" be.
