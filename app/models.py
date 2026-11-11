"""The domain: students, the requests they post, and the trips those become.

A **Request** is one student's ask - a destination, a direction, every time
they could leave, and their luggage. While nobody matches it, it waits. When
the system groups it with others, it becomes part of a **Trip**: one cab, one
departure time, the requests riding in it.

The rules about who may share a trip live on `Trip`, in one place. Before
these objects existed the same checks were spread across the store, and one
of them was missing: nothing stopped a student taking two seats in the same
trip. `Trip.refusal` is now the single answer to "can this request take a
seat here?", and the database backs it with a unique index (see `db.py`).

These are plain data plus rules. They never touch the database; the store
loads them and saves the changes.
"""
from dataclasses import dataclass, field
from typing import Optional

from app import matching, places

LIVE = ("waiting", "grouped")


@dataclass(frozen=True)
class Student:
    """A signed-in IITGN student (T1). Their name always comes from Google
    (T14); `handle` is the relay handle shown instead of an address (T10)."""
    email: str
    name: str
    score: float
    handle: str


@dataclass
class Request:
    """One student's request for a ride.

    Carries the same fields as `matching.Req` (id, destination, direction,
    slots, luggage, score, created), so the grouping rules in `matching` work
    on it unchanged - plus who owns it and where it is in its life.
    """
    id: int
    email: str
    destination: str
    direction: str
    slots: tuple                      # every time offered; once grouped, the trip's
    handbags: int
    suitcases: int
    state: str                        # waiting | grouped | cancelled
    trip_id: Optional[int] = None
    accepted: bool = False
    rode: bool = False
    notice: Optional[str] = None
    created: float = 0.0
    score: float = 100.0              # the owner's credibility, for ordering (T7)
    avoid: frozenset = frozenset()    # emails never to share a cab with (T25)
    party: int = 1                    # people on this request, owner included (T22)
    vehicle: str = "cab"              # cab | auto (T22)

    @property
    def is_live(self):
        return self.state in LIVE

    @property
    def is_waiting(self):
        return self.state == "waiting"

    @property
    def is_grouped(self):
        return self.state == "grouped"


@dataclass
class Trip:
    """A cab: one direction, one departure, its riders.

    `destination` is the cab's final stop: the member's stop farthest from
    campus. Every member's stop is on the way to it (T26)."""
    id: int
    destination: str
    direction: str
    departure: float
    settled: bool = False
    members: list = field(default_factory=list)     # grouped Requests, by id

    @property
    def vehicle(self):
        """Every member asked for the same vehicle (T22); an empty trip has
        none yet."""
        return self.members[0].vehicle if self.members else None

    @property
    def riders(self):
        """People aboard, not requests: a rider with a friend is two (T22)."""
        return matching.people(self.members)

    @property
    def suitcases(self):
        return sum(m.suitcases for m in self.members)

    @property
    def handbags(self):
        return sum(m.handbags for m in self.members)

    @property
    def seats_left(self):
        cap = matching.VEHICLES[self.vehicle or "cab"]
        return cap["seats"] - self.riders

    @property
    def stops(self):
        """Each member's stop once, in the order the cab reaches them going
        out from campus: nearest first, the final stop last (T26)."""
        return places.order_for_drop(
            [m.destination for m in self.members] or [self.destination])

    @property
    def everyone_accepted(self):
        return bool(self.members) and all(m.accepted for m in self.members)

    def has_student(self, email):
        return any(m.email == email for m in self.members)

    def refusal(self, request):
        """Why `request` cannot take a seat in this trip, or None if it can.

        The one place that answers the question. Checks, in order: the
        request's stop on this trip's route, so nobody makes a detour (T4,
        T26), the same direction and this trip's time among the times the
        request offered (T4), the student not already aboard (T5), and room
        for one more rider and their luggage (T6).
        """
        if not places.one_route([self.destination, request.destination]
                                + [m.destination for m in self.members]):
            return "goes somewhere off this ride's route"
        if request.direction != self.direction:
            return "goes the other way"
        if self.departure not in request.slots:
            return "leaves at a time this request did not offer"
        if self.has_student(request.email):
            return "this student already has a seat in this trip"
        if self.vehicle and request.vehicle != self.vehicle:
            return "wants a different vehicle"
        if any(m.email in request.avoid or request.email in m.avoid
               for m in self.members):
            return "someone in this trip and this student must never ride together"
        if not matching.fits(self.members + [request]):
            return "no room for these riders and their luggage"
        return None

    def can_take(self, request):
        return self.refusal(request) is None
