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

Standard library only. Nothing to install, Python 3.8+.

```bash
# run the app, then open http://localhost:8000
python3 app/server.py
```

```bash
# run every test (one per SPEC.md statement)
python3 -m unittest discover -s tests
```

Eleven statements, a test for each, all passing. The spec is in
[`SPEC.md`](SPEC.md); the matching rule is `app/matching.py`, storage and the
rule enforcement are `app/store.py`.

---

## 4. Core Features & Use Cases

| Feature | Description |
| :--- | :--- |
| **Travel Posting** | Users publish intended destination, departure date, and flexible time window. |
| **Ride Matching** | The system pairs users itself. Nobody browses other people's requests and nobody picks a co-passenger from a list — see `SPEC.md` S3. |
| **Coordination Hub** | Contact details are exchanged only after both students accept the match — see `SPEC.md` S5. |
| **Verification** | Campus-restricted authentication (e.g., `@iitgn.ac.in` domain) to ensure safety and trust among riders. |
