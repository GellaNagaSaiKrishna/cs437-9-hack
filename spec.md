# Product Specifications: Campus Cab & Travel Sharing

**Target:** IIT Gandhinagar Community | **Group:** Group - 9

---

### 1. Functional Specifications (FR)
- **FR-1 Authentication:** Google OAuth restricted strictly to institutional `@iitgn.ac.in` accounts.
- **FR-2 Ride Creation:** Post trips with origin, destination (Airport, Kalupur, etc.), departure date/time, flexible time buffer (±15–30 min), seats, and luggage capacity.
- **FR-3 Smart Matching:** Search and filter trips; automatically group travelers with matching routes and overlapping departure windows.
- **FR-4 Coordination Hub:** Join request & approval workflow, revealing mutual contact info and a 1-click WhatsApp chat link once accepted.
- **FR-5 Fare Splitting:** Automatic cost calculator dividing estimated cab fare equally among confirmed co-passengers.

---

### 2. Non-Functional Specifications (NFR)
- **NFR-1 Security & Privacy:** Campus-restricted access; phone numbers remain hidden until ride confirmation.
- **NFR-2 Performance:** Search and ride queries resolve in < 500 ms, even during end-semester rush.
- **NFR-3 Usability:** Mobile-first, responsive interface; post or join a ride in under 60 seconds.
- **NFR-4 Data Integrity:** Transactional seat allocations to prevent vehicle overbooking.

---

### 3. Architecture & Data Model
- **Tech Stack:** Modern Web UI (React/HTML5), Lightweight REST API (Node.js/FastAPI), SQLite/PostgreSQL.
- **Key Entities:** `User` (email, contact), `Ride` (route, time window, capacity, status), `RideMember` (status, luggage).
