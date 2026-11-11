# Scale review: thousands of students, thousands of rides

What was measured, what changed, the numbers before and after, and what is
still a risk. Built on the multi-stop rides (#77, T26) and the block list
(T25). New statements: T27 (long lists come a page at a time) and T28
(nothing a client sends is unbounded).

## How it was measured

`tools/loadtest.py` seeds a database straight through SQL, so seeding does
not depend on the code being timed, then times the store call behind each
endpoint (median of 3-5 calls) and, with `--http N`, the real threaded
server with N clients at once.

```bash
python3 tools/loadtest.py --http 8                       # SQLite file
DATABASE_URL=postgresql://... python3 tools/loadtest.py --http 8
```

The seed: 2000 students, 5600 requests over four weeks (two back, two
ahead) to every stop, both directions, cab and auto: about 60% grouped
into 1713 cabs of 2-4, 30% waiting with 1-3 times, 10% cancelled; 8254
chat messages, 6410 score changes, 500 blocks, 2000 sessions, and one
student with 300 past rides (the long-standing user whose My trips and
history only grow). It empties every table first: never point it at a live
database.

"Before" is `origin/jils-multistop` (bc8dbf7); "after" is this branch.
Same seed, same laptop (Apple Silicon, Postgres 16 in Docker), one run
after the other. Absolute numbers move with the machine; the ratios are
the point.

## Before and after

Times in ms (median). HTTP rows: 8 client threads, median latency and
requests per second.

| Endpoint (store call) | SQLite before | SQLite after | Postgres before | Postgres after |
| --- | ---: | ---: | ---: | ---: |
| `GET /browse` whole feed (777 rides) | 870 | 53 | 3976 | 100 |
| `GET /browse` first page (50), as the page asks | - | 6.6 | - | 26 |
| `GET /browse` a page after 200 rides | - | 6.2 | - | 23 |
| `GET /trips` (300 past rides, all) | 114 | 21 | 1249 | 116 |
| `GET /trips` first page of the past (20), as the page asks | - | 2.3 | - | 14 |
| `GET /open-slots` | 132 | 14 | 944 | 27 |
| `POST /requests` | 23 | 1.0 | 219 | 8.6 |
| `POST /join` | 157 | 19 | 920 | 47 |
| `settle_due` (runs on every My trips read) | 5.3 | 0.0 | 250 | 0.1 |
| `GET /me` | 0.3 | 0.1 | 0.9 | 0.8 |
| HTTP `/browse` x8, latency | 4568 | 62 | 31094 | 86 |
| HTTP `/browse` x8, req/s | 1.7 | 122 | 0.3 | 68 |
| HTTP `/trips` x8, req/s | 84 | 875 | 2.2 | 330 |

(HTTP `/browse` and `/trips` after are the default first page; before,
the whole list, which was the only thing there was.)

`GET /requests` (every request with its full view, used by no page) stays
O(requests) per call at 54 ms (SQLite) / 760 ms (Postgres) for the
300-ride student when asked for all of them; over HTTP it now defaults to
20 per page.

## What was slow, and why

1. **The feed asked `open_slots` (now `_joinable`) per direction and
   vehicle, and each read every cab and every waiting request one row at a
   time.** `_as_req` ran 3-5 queries per row (cab time, offered slots, the
   score with its fade check, the blocks both ways), and `_members` /
   `_waiting` called it per row: the classic N+1. With 2000 students that
   was tens of thousands of queries per feed load, about 7 s on Postgres,
   where each query is a network round trip.
2. **`_waiting` returned every waiting request ever.** A request whose
   times all passed stays `waiting` for ever, so the list grew all term.
3. **`settle_due` tried every unsettled cab, including every one still
   ahead, on every My trips read**, each in its own lock and transaction.
4. **My trips built a card for every request the student ever made**,
   about a dozen queries per card, and the past list only grows.
5. **One database connection for every thread**, behind one lock: on
   Postgres every page load waited for every other page's round trips.

## What changed

- `_as_reqs` builds many `Request`s in a fixed number of queries (cab
  times, offered slots, scores, blocks both ways), chunked for SQLite's
  parameter limit. `_members`, `_waiting`, `requests_of` use it. Reads that
  never look at the score (open times, trip cards) take the stored score
  without the fade check (T21); every read of a score still fades it first.
- `_waiting` leaves out requests with no time still ahead, and `_place`,
  `_refill` and `_regroup` ask only for riders offering the one time they
  need.
- `_candidates` loads a direction's cabs still ahead with their members,
  and its waiting riders, once; `_joinable` (and so `open_slots`,
  `join_time` and the feed) works from that. The feed loads it once per
  direction, not per vehicle. The seating rule itself is untouched:
  `matching.fits` / `Trip.refusal` decide, as before.
- Road distances and stop-to-stop legs are kept in memory for a minute
  (each feed ride prices its legs); `warm_routes`/`warm_legs` drop the copy.
- `settle_due` only tries rides whose two hours have passed; `_busy_times`
  is two queries; `credibility` counts in SQL and reads only the 20 rows it
  shows; My trips reads the student's rows as bare numbers, sorts, and
  builds cards only for what it returns, from one batch of reads
  (`_card_context`).
- Indexes: cabs by time, by direction and time, unsettled by time;
  requests by state; messages by cab and time; score log by student and
  time; sessions by expiry; blocks by the blocked student.
- **Postgres read pool** (`DB_POOL`, default 4): reads outside a write
  transaction use one of a few extra autocommit connections; writes stay
  one at a time on the main connection inside `with db.lock`, exactly as
  before, and a thread inside a write keeps reading its own writes there.
  A reader never sees a half-done write (Postgres only shows committed
  rows), which is what the single lock guaranteed before. Measured with 8
  threads: about 1.6-1.9x the requests per second of `DB_POOL=1`. SQLite
  keeps one connection (an in-memory test database cannot be shared, and
  SQLite writes one at a time anyway).

Checked for equal behaviour: on the seeded database, the feed (all
directions, a direction, `to` a stop), `open_slots` for three stops and
both vehicles, My trips and the credibility card for seven students come
out identical before and after (the only difference: chat messages now
carry their `id`, for paging).

## Pagination (T27)

Cursor-based: each cursor names the last item shown, not an offset, so a
ride filling up or going between two pages never makes a list skip or
repeat. Page sizes are whole numbers of at least one, capped; a bad size
or a cursor the server did not make is a 400.

| Endpoint | Ask | Default / cap | Answer |
| --- | --- | --- | --- |
| `GET /browse` | `limit`, `after` (plus `direction`, `to`) | 50 / 200 | `rides`, `next` |
| `GET /trips` | `past_limit`, `past_before` | 20 / 100 past trips; upcoming and waiting always whole | `trips`, `requests`, `past`, `past_next` |
| `GET /requests/<id>/messages` | `limit`, `before` | latest 50 / 200, oldest first | `messages` (each with `id`), `older` |
| `GET /requests` | `limit`, `before` | 20 / 100, newest first | `requests`, `next` |

The feed works out only as far ahead as a page needs: a window of
departures from the cursor (6 hours, widened 4x until it holds more than a
page or passes the last departure anyone holds). Which ride a time belongs
to depends only on who is going at that time, so the window also loads the
cabs and riders at every time its riders offer; a rider waiting with
several times (one feed card with `times`) comes out exactly as in the
whole feed. The tests check that following the cursors gives the whole
list for every page size, and so did a run over the seeded database (48
feeds, page sizes 1 to 200).

The page: the feed shows "Show more rides" and loads the next page when
the button scrolls into view, and a refresh refetches as many rides as
were on screen; My trips shows 20 past trips with "Show older trips"; a
chat shows its latest 50 with "Load older messages", kept across the
8-second refresh. The credibility history in `/me` was already capped at
20 rows; now only those rows are read.

## Limits (T28)

- Request bodies over 64 KB are refused with 413 without being read (the
  largest real body, a Google ID token, is about 2 KB); a non-numeric
  `Content-Length` is a 400 instead of a crashed handler thread.
- A connection that sends nothing, or never finishes its request, is
  dropped after 30 seconds: each one holds a server thread.
- At most 12 times per trip (each is a row, and a slot list was unbounded).
- Chat messages were already capped at 500 characters, blocks at 100.

## What remains a risk

- **One process, threads, one write lock.** Every write in the app is
  serialised by `db.lock`; that is how the store keeps its rules (T5, T17
  settling once) without row locks. At campus scale writes are a few ms,
  so this is fine, but it caps write throughput at one at a time, and a
  second app instance would need database-level locking (`SELECT ... FOR
  UPDATE` or advisory locks) before it could be added safely.
- **Threads are unbounded.** `ThreadingHTTPServer` starts a thread per
  connection; the timeout stops idle ones piling up, but a burst of
  thousands of real requests would still start thousands of threads.
  Azure's front end limits this in practice; a worker pool or a proper WSGI
  server would be the fix.
- **The whole feed is still O(rides ahead).** A page only works out its
  window, but `GET /browse` without paging (the store's `browse`, used by
  `join_time` via `open_slots` for one direction) still reads every ride
  ahead in that direction. At 777 open rides that is 14-27 ms; at ten times
  that it would want a time window too.
- **Regroup, settle and fading still run lazily on reads.** They are cheap
  when nothing is due, but the first read after a quiet spell (or a
  redeploy) does every due regroup and settlement in that request.
- **SQLite in production** (`sqlite:///home/cabshare.db` on Azure) is one
  connection; with several app workers it would need WAL mode and busy
  timeouts. Postgres is the scale path.
- **Sessions**: expired ones are deleted on each sign-in (now indexed), but
  nothing caps how many live sessions one account holds within two weeks.
- **Rate limiting**: none. A signed-in student can call the feed as often
  as they like; each call is now cheap, but there is no per-user cap.
