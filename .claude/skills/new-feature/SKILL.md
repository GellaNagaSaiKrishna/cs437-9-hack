---
name: new-feature
description: Turn a plain-English feature request into a new SPEC.md statement, a failing test, and the code that makes it pass. Use when a user or the acceptance run asks for a new feature.
---

# New feature, spec first

Work in this order. Do not skip ahead.

0. Branch. Create and switch to a new branch feature/S<n>-<short-name> (S<n> = the next free statement ID, i.e. one more than the highest `### S<N> — ...` heading in SPEC.md) before touching any file.
1. Restate. Write the request back as one checkable sentence, in the style of the existing statements in SPEC.md. If it is ambiguous, ask one question and stop.
2. Spec. Add it to SPEC.md as "### S<n> — <title>" with a Test: line saying how it will be checked.
3. Failing test. Add a test class named S<n>_<CamelCaseTitle> in tests/test_spec.py (e.g. `S25_NeverSilentlyUnmatched`). Run the suite and show that this new test fails and every old test still passes. If the new test passes already, the test is wrong: fix the test, not the code.
4. Code. Change the smallest amount of code in app/ that makes it pass.
5. Check. Run the full suite: python3 -m unittest discover -s tests -v. Then run the spec-status skill.
6. Commit on that branch, one commit, message "S<n>: <statement>". Do not push and do not merge: a teammate reviews the pull request.

Never edit or delete an existing test to make the suite pass.
