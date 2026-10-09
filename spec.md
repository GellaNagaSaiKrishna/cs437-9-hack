# Technical & Functional Specifications: Campus Cab & Travel Sharing Platform

**Project:** Campus Cab & Travel Sharing Platform  
**Group:** Group - 9  
**Institution:** Indian Institute of Technology Gandhinagar (IITGN)  
**Document Version:** 1.0  
**Status:** Approved Specification  

---

## 1. System Overview & Scope

The **Campus Cab & Travel Sharing Platform** is a web-based ride coordination application tailored for IIT Gandhinagar students, staff, and faculty. It replaces informal, scattered communication channels (such as chaotic WhatsApp/Telegram groups and word-of-mouth) with an automated, secure, and centralized portal.

### 1.1 Key Objectives
- **Cost Reduction:** Enable travelers to pool rides to major transit hubs and split costs transparently.
- **Automated Matching:** Algorithmic grouping of travelers with overlapping routes and departure windows.
- **Campus Trust & Security:** Mandatory institutional email verification (`@iitgn.ac.in`) to ensure a safe, verified travel community.
- **Coordination Streamlining:** Provide built-in group communication and contact sharing for finalized travel pools.

---

## 2. User Roles & Personas

| Role | Description | Key Needs |
| :--- | :--- | :--- |
| **Trip Creator / Organizer** | A user who schedules a trip first or books the actual cab. | Set departure constraints, approve/manage co-passengers, share booking status and split costs. |
| **Co-Passenger / Joiner** | A user searching for existing trips to avoid booking alone. | Search trips by destination and time window, request to join, view organizer contact info. |
| **Administrator** | Campus platform moderator (optional). | Monitor reported rides, view platform usage metrics, manage blocked or suspicious accounts. |

---

## 3. Functional Specifications (FR)

### FR-1: Authentication & Profile Management
- **FR-1.1 Institutional SSO:** Users must authenticate using Google OAuth restricted exclusively to `@iitgn.ac.in` email addresses.
- **FR-1.2 User Profile:** Each user maintains a minimal profile containing:
  - Full Name (fetched from Google OAuth).
  - Phone Number / WhatsApp contact (mandatory for ride coordination).
  - Optional Roll Number / Department and gender preference indicator (if preferred for safety/comfort).
- **FR-1.3 Privacy Controls:** Phone numbers and direct contact details are hidden until a ride request is mutually confirmed.

### FR-2: Travel Posting & Ride Creation
- **FR-2.1 Trip Parameters:**
  - **Origin:** Selection from predefined campus hubs (e.g., *Campus Main Gate*, *Housing Blocks*, *Academic Block*, *Lal Minar*) or custom pickup location.
  - **Destination:** Common transit hotspots (e.g., *Sardar Vallabhbhai Patel International Airport (Terminal 1 / 2)*, *Kalupur Railway Station*, *Sabarmati Railway Station*, *Central Ahmedabad / SG Highway*) or custom drop-off point.
  - **Departure Schedule:** Date, target departure time, and flexible time buffer window ($\pm 15$, $\pm 30$, or $\pm 60$ minutes).
  - **Luggage Capacity:** Declared luggage items per passenger (e.g., Small backpack, Cabin bag, Check-in trolley) to prevent vehicle overloading.
  - **Max Seats:** Total seats available (default: 3 or 4 for standard sedans/hatchbacks; up to 6 for SUVs).
- **FR-2.2 Ride Status Lifecycle:**
  - `OPEN`: Seats available, accepting join requests.
  - `FULL`: Capacity reached; pending departure.
  - `CONFIRMED`: Cab booked / co-passengers finalized.
  - `COMPLETED`: Ride finished.
  - `CANCELLED`: Ride withdrawn by organizer.

### FR-3: Smart Ride Matching & Search Engine
- **FR-3.1 Search & Filters:**
  - Filter by destination, date range, departure time window, and remaining seat/luggage capacity.
- **FR-3.2 Matching Algorithm:**
  - System scores and matches rides based on:
    1. Identical route or compatible waypoint.
    2. Overlapping departure windows ($|T_{\text{rider}} - T_{\text{ride}}| \le \text{Buffer}$).
    3. Combined luggage and seat constraint check.
- **FR-3.3 Automatic Match Alerts:**
  - When a user posts a travel request without an immediate match, they can subscribe to automated alerts (in-app or email) when a matching trip is created.

### FR-4: Ride Coordination & Fare Splitting
- **FR-4.1 Join Requests & Approval:**
  - Co-passengers can send a "Request to Join" or instantly join (based on trip settings set by creator).
  - Creator can accept or decline requests with real-time status updates.
- **FR-4.2 Coordination Hub:**
  - Dedicated private view for confirmed members with:
    - 1-click WhatsApp direct chat link (`https://wa.me/...`).
    - In-app group discussion thread.
- **FR-4.3 Fare Split Calculator:**
  - Estimated total fare input (e.g., based on Uber/Ola/local taxi rates: ~₹600–₹900 to Airport, ~₹700–₹1000 to Kalupur).
  - Automated per-person cost division based on confirmed rider count.

---

## 4. Non-Functional Specifications (NFR)

### NFR-1: Security & Data Privacy
- **NFR-1.1 Access Control:** Strict domain whitelisting (`@iitgn.ac.in`). Non-institutional logins are rejected with error `403 Forbidden`.
- **NFR-1.2 Data Encryption:** All communication enforced over HTTPS (TLS 1.3). Passwords/tokens stored securely via hashed session tokens or JWTs.
- **NFR-1.3 PII Protection:** Personal contact numbers are never exposed publicly on the open search dashboard.

### NFR-2: Performance & Scalability
- **NFR-2.1 Response Latency:** Ride search and listing queries must resolve in $< 400$ ms under normal load.
- **NFR-2.2 Peak Demand Handling:** Designed to handle burst traffic during end-semester breaks, vacation departures, and major campus festivals (e.g., Blithchron, Amalthea).

### NFR-3: Usability & Mobile Accessibility
- **NFR-3.1 Mobile-First UI:** Responsive layout optimized for smartphones (since most coordination occurs on-the-go).
- **NFR-3.2 Low Friction:** Posting a ride or finding a match should take no more than 3 steps / 60 seconds.

### NFR-4: Reliability & Data Integrity
- **NFR-4.1 Concurrency Safety:** Seat reservations must be transactional to prevent race conditions (overbooking beyond vehicle capacity).
- **NFR-4.2 System Availability:** 99.5% uptime target during academic sessions and transit rush weeks.

---

## 5. System Architecture & Tech Stack

```mermaid
graph TD
    A[Client - Responsive Web App] -->|HTTPS / REST API| B[Application Backend API]
    A -->|OAuth 2.0| C[Google Identity Services @iitgn.ac.in]
    B -->|Database Queries| D[(Relational Database / SQLite / PostgreSQL)]
    B -->|Notification Service| E[Email / Webhook Alerts]
```

### Recommended Technology Stack
- **Frontend:** Modern Web UI (React / Next.js or Vanilla HTML/CSS/JS with clean responsive design).
- **Backend / API:** Node.js (Express / Fastify) or Python (FastAPI).
- **Database:** PostgreSQL / SQLite (with Prisma or SQLAlchemy ORM).
- **Authentication:** Google OAuth 2.0 with domain constraint (`hd=iitgn.ac.in`).

---

## 6. Data Model / Entity Relationship

### 6.1 Users (`User`)
- `id` (UUID / Primary Key)
- `email` (String, Unique, `@iitgn.ac.in`)
- `name` (String)
- `phone_number` (String)
- `gender_preference` (Enum: `ANY`, `FEMALE_ONLY`, `MALE_ONLY`)
- `created_at` (Timestamp)

### 6.2 Rides (`Ride`)
- `id` (UUID / Primary Key)
- `creator_id` (Foreign Key $\rightarrow$ `User.id`)
- `origin` (String)
- `destination` (String)
- `departure_date` (Date)
- `departure_time` (Time)
- `flex_window_minutes` (Integer: 15, 30, 60)
- `total_seats` (Integer, default 4)
- `available_seats` (Integer)
- `max_luggage_pieces` (Integer)
- `estimated_fare` (Decimal, Optional)
- `status` (Enum: `OPEN`, `FULL`, `CONFIRMED`, `COMPLETED`, `CANCELLED`)
- `created_at` (Timestamp)

### 6.3 Ride Members (`RideMember`)
- `id` (UUID / Primary Key)
- `ride_id` (Foreign Key $\rightarrow$ `Ride.id`)
- `user_id` (Foreign Key $\rightarrow$ `User.id`)
- `status` (Enum: `REQUESTED`, `ACCEPTED`, `REJECTED`, `CANCELLED`)
- `luggage_count` (Integer)
- `joined_at` (Timestamp)

---

## 7. Core API Specifications

| Method | Endpoint | Description | Auth Required |
| :--- | :--- | :--- | :--- |
| `POST` | `/api/auth/google` | Verify Google token and validate `@iitgn.ac.in` domain | No |
| `GET` | `/api/users/me` | Fetch active user profile and active rides | Yes |
| `PUT` | `/api/users/me` | Update contact number and preferences | Yes |
| `GET` | `/api/rides` | List and search rides with date, route, and time filters | Yes |
| `POST` | `/api/rides` | Create a new ride posting | Yes |
| `GET` | `/api/rides/:id` | Get details of a specific ride and confirmed co-passengers | Yes |
| `POST` | `/api/rides/:id/join` | Request to join a ride | Yes |
| `PATCH` | `/api/rides/:id/members/:memberId`| Accept or reject a co-passenger request | Yes (Organizer) |
| `PATCH` | `/api/rides/:id/status` | Update ride status (`CONFIRMED`, `CANCELLED`, etc.) | Yes (Organizer) |

---

## 8. Implementation Roadmap

1. **Sprint 1: Foundation & Authentication**
   - Setup project structure, database schemas, and Google OAuth with `@iitgn.ac.in` restriction.
2. **Sprint 2: Ride Posting & Search Engine**
   - Implement trip creation, filterable public travel feed, and seat availability tracking.
3. **Sprint 3: Join Requests & Coordination Hub**
   - Build request approval system, contact reveals, and direct WhatsApp / coordination hub links.
4. **Sprint 4: Fare Calculator & Quality Polish**
   - Add automated fare splitting, mobile responsiveness optimization, and edge case validations.
