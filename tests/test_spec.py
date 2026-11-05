"""One test class per SPEC.md statement. Run: python3 -m unittest discover -s tests

Class names carry the statement number so /spec-status can map them back.
Times are passed as minutes-to-departure, never read from the clock.
"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from app import credibility, fares, matching, places
from app.auth import AuthError, identity_allowed, verify_token
from app.matching import Rider
from app.store import Error, PICKUP, PICKUP_RADIUS_M, Store, mask_contact

A, B, C, D, E = (f"{n}@iitgn.ac.in" for n in ("asha", "bhav", "chit", "dev", "esha"))


def claims(email, verified=True, name=None):
    return {"email": email, "email_verified": verified,
            "name": name or email.split("@")[0]}


NOW = 1_000_000.0          # a fixed "now" so nothing depends on the real clock
HOUR = 3600.0


def fresh(*emails):
    """A store whose clock the test controls. The server owns time; the
    client never sends it, so tests move the clock instead."""
    box = {"t": NOW}
    s = Store(clock=lambda: box["t"])
    s.box = box
    for e in emails:
        s.sign_in("token", lambda t, e=e: claims(e))
    return s


def soon(s, hours=1):
    """A departure far enough ahead that the slot opens unfrozen."""
    return s.box["t"] + hours * HOUR


def at_minutes(s, slot_id, minutes):
    """Move the clock so `slot_id` is `minutes` away from departure."""
    s.box["t"] = s.slot(slot_id)["departure"] - minutes * 60.0


def at(metres_north=0.0):
    """A coordinate `metres_north` away from the pickup point."""
    return (PICKUP[0] + metres_north / 111_320.0, PICKUP[1])


class S1_CreatingASlot(unittest.TestCase):
    def test(self):
        s = fresh(A)
        sid = s.create_slot(A, "kudasan", soon(s), vehicle_pref="cab",
                            handbags=1, suitcases=1)
        row = s.members(sid)[0]
        self.assertEqual(s.slot(sid)["status"], "open")
        self.assertEqual(row["destination"], "kudasan")
        self.assertEqual(row["vehicle_pref"], "cab")
        self.assertEqual((row["handbags"], row["suitcases"]), (1, 1))


class S2_JoiningAnOpenSlot(unittest.TestCase):
    def test(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        self.assertEqual({m["email"] for m in s.members(sid)}, {A, B})


class S3_NeverOutsidersCannotUse(unittest.TestCase):
    def test(self):
        s = Store()
        with self.assertRaises(AuthError):
            s.sign_in("t", lambda t: claims("x@gmail.com"))
        with self.assertRaises(Error):
            s.create_slot("x@gmail.com", "kudasan", NOW + HOUR)

    def test_lookalike_domains_cannot_sign_in_create_or_join(self):
        s = fresh(A)
        sid = s.create_slot(A, "kudasan", soon(s))
        slots = s.db.execute("SELECT COUNT(*) c FROM slots").fetchone()["c"]
        members = s.db.execute("SELECT COUNT(*) c FROM members").fetchone()["c"]
        for outsider in ("x@xiitgn.ac.in", "x@iitgn.ac.in.evil.com",
                         "x@gmail.com"):
            with self.assertRaises(AuthError):
                s.sign_in("t", lambda t, o=outsider: claims(o))
            with self.assertRaises(Error):
                s.create_slot(outsider, "kudasan", soon(s))
            with self.assertRaises(Error):
                s.join_slot(outsider, sid, "sargasan")
        self.assertEqual(
            s.db.execute("SELECT COUNT(*) c FROM slots").fetchone()["c"], slots)
        self.assertEqual(
            s.db.execute("SELECT COUNT(*) c FROM members").fetchone()["c"], members)


class S4_NeverDestinationsFromKnownListOnly(unittest.TestCase):
    def test(self):
        s = fresh(A)
        with self.assertRaises(Error):
            s.create_slot(A, "Mumbai", soon(s))
        self.assertEqual(s.db.execute("SELECT COUNT(*) c FROM slots").fetchone()["c"], 0)

    def test_campus_is_not_a_destination(self):
        s = fresh(A)
        with self.assertRaises(Error):
            s.create_slot(A, places.CAMPUS, soon(s))


class S5_SystemFormsTheGroup(unittest.TestCase):
    def test(self):
        s = fresh(A, B, C)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        s.join_slot(C, sid, "sargasan")
        groups = s.grouping(sid)
        self.assertTrue(any(len(g) > 1 for g in groups))

    def test_no_endpoint_offers_candidates(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "kudasan")
        view = s.view(A, sid)
        self.assertNotIn("candidates", view)
        self.assertTrue(all(p == {"hidden": True} for p in view["partners"]))


class S6_NeverGroupedOffOneRoutePath(unittest.TestCase):
    def test_on_path_shares(self):
        self.assertTrue(places.can_share("kudasan", "dholakuva_metro"))

    def test_diverging_branches_never_share(self):
        self.assertFalse(places.can_share("kudasan", "airport"))
        self.assertFalse(places.can_share("gift_city", "kudasan"))

    def test_matcher_refuses(self):
        self.assertIsNone(matching.feasible(
            [Rider(A, "kudasan"), Rider(B, "airport")]))
        self.assertIsNotNone(matching.feasible(
            [Rider(A, "kudasan"), Rider(B, "dholakuva_metro")]))


class S7_NeverOppositeDirections(unittest.TestCase):
    def test(self):
        self.assertIsNone(matching.feasible([
            Rider(A, "kudasan", direction="from_campus"),
            Rider(B, "kudasan", direction="to_campus")]))


class S8_NeverSeatCapacityExceeded(unittest.TestCase):
    def test(self):
        riders = [Rider(str(i), "kudasan", vehicle_pref="cab") for i in range(5)]
        groups = matching.group_riders(riders)
        self.assertTrue(all(len(g) <= fares.SEATS["cab"] for g in groups))
        self.assertEqual(sum(len(g) for g in groups), 5)

    def test_auto_seats_three(self):
        riders = [Rider(str(i), "kudasan", vehicle_pref="auto") for i in range(4)]
        for g in matching.group_riders(riders):
            self.assertLessEqual(len(g), fares.SEATS["auto"])


class S9_NeverLuggageCapacityExceeded(unittest.TestCase):
    def test_two_heavy_riders_do_not_share_a_cab(self):
        self.assertIsNone(matching.feasible([
            Rider(A, "kudasan", vehicle_pref="cab", suitcases=2),
            Rider(B, "kudasan", vehicle_pref="cab", suitcases=2)]))

    def test_auto_cannot_take_two_suitcases(self):
        self.assertIsNone(matching.feasible(
            [Rider(A, "kudasan", vehicle_pref="auto", suitcases=2)]))

    def test_units(self):
        self.assertEqual(fares.luggage_units(handbags=2, suitcases=1), 5)


class S10_VehiclePreferenceHonoured(unittest.TestCase):
    def test_auto_and_cab_never_share(self):
        self.assertIsNone(matching.feasible([
            Rider(A, "kudasan", vehicle_pref="auto"),
            Rider(B, "kudasan", vehicle_pref="cab")]))

    def test_any_fits_either(self):
        self.assertEqual(matching.feasible([
            Rider(A, "kudasan", vehicle_pref="cab"),
            Rider(B, "kudasan", vehicle_pref="any")]), "cab")
        self.assertEqual(matching.feasible([
            Rider(A, "kudasan", vehicle_pref="auto"),
            Rider(B, "kudasan", vehicle_pref="any")]), "auto")


class S11_NeverInTwoGroups(unittest.TestCase):
    def test(self):
        riders = [Rider(A, "kudasan"), Rider(B, "dholakuva_metro"),
                  Rider(C, "airport")]
        groups = matching.group_riders(riders)
        seen = [r.id for g in groups for r in g]
        self.assertEqual(sorted(seen), sorted([A, B, C]))
        self.assertEqual(len(seen), len(set(seen)))

    def test_cannot_join_a_second_slot(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        other = s.create_slot(B, "sargasan", soon(s))
        with self.assertRaises(Error):
            s.join_slot(A, other, "sargasan")


class S12_NeverIdentitiesBeforeFifteen(unittest.TestCase):
    def test(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        view = s.view(A, sid)
        self.assertFalse(view["revealed"])
        body = repr(view)
        self.assertNotIn("bhav", body)
        self.assertNotIn("relay-", body)


class S13_FreezeAndRevealAtFifteen(unittest.TestCase):
    def test(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        at_minutes(s, sid, 15)
        before = s.freeze(sid)
        view = s.view(A, sid)
        self.assertTrue(view["revealed"])
        self.assertEqual(view["partners"][0]["name"], "bhav")
        self.assertIn("contact", view["partners"][0])
        self.assertEqual(before, s.freeze(sid))      # re-running changes nothing

    def test_nobody_can_join_after_the_freeze(self):
        s = fresh(A, B, C)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.freeze(sid)
        with self.assertRaises(Error):
            s.join_slot(C, sid, "kudasan")


class S14_NeverRawPhone(unittest.TestCase):
    def test(self):
        s = fresh(A, B)
        s.db.execute("UPDATE users SET phone=? WHERE email=?", ("9876543210", B))
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        at_minutes(s, sid, 15)
        s.freeze(sid)
        body = repr(s.view(A, sid))
        self.assertNotIn("9876543210", body)
        self.assertIn("relay-", body)

    def test_handle_is_stable(self):
        self.assertEqual(mask_contact(A), mask_contact(A))
        self.assertNotEqual(mask_contact(A), mask_contact(B))


class S15_CancelFreeUntilFreeze(unittest.TestCase):
    def test_free_before(self):
        s = fresh(A)
        sid = s.create_slot(A, "kudasan", soon(s, hours=8))
        at_minutes(s, sid, 7 * 60)          # more than six hours out
        s.cancel(A, sid)
        self.assertEqual(s.score(A), credibility.START)

    def test_cancelled_rider_is_not_grouped(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "kudasan")
        s.cancel(B, sid)
        self.assertEqual([g for g in s.grouping(sid)], [[A]])

    def test_after_freeze_costs(self):
        s = fresh(A)
        sid = s.create_slot(A, "kudasan", soon(s))
        at_minutes(s, sid, 5)               # inside the freeze
        s.cancel(A, sid)
        self.assertEqual(s.score(A), credibility.START - 15)


class S16_CredibilityStartsNeutralAndMoves(unittest.TestCase):
    def test_start(self):
        self.assertEqual(fresh(A).score(A), 70)

    def test_each_event(self):
        for event, expected in [("ride_completed", 73), ("cancel_early", 70),
                                ("cancel_late", 65), ("cancel_after_freeze", 55),
                                ("no_show", 45)]:
            s = fresh(A)
            s.adjust(A, event)
            self.assertEqual(s.score(A), expected, event)

    def test_clamped(self):
        self.assertEqual(credibility.apply_event(0, "no_show"), 0)
        self.assertEqual(credibility.apply_event(100, "ride_completed"), 100)

    def test_cancel_event_boundaries(self):
        self.assertEqual(credibility.cancel_event(14), "cancel_after_freeze")
        self.assertEqual(credibility.cancel_event(15), "cancel_late")
        self.assertEqual(credibility.cancel_event(6 * 60), "cancel_early")


class S17_CredibilityDecaysTowardNeutral(unittest.TestCase):
    def test(self):
        self.assertAlmostEqual(credibility.decay(20), 22.5, places=4)
        self.assertAlmostEqual(credibility.decay(100), 98.5, places=4)
        self.assertAlmostEqual(credibility.decay(70), 70.0, places=4)


class S18_NeverCredibilityExcludes(unittest.TestCase):
    def test_zero_score_still_grouped(self):
        riders = [Rider(A, "kudasan", score=0), Rider(B, "dholakuva_metro", score=100)]
        self.assertEqual(len(matching.reoptimise(riders)), 1)

    def test_spread_breaks_ties(self):
        # four riders to one stop, cab seats 4 -> all fit; spread is the tiebreak
        riders = [Rider(A, "kudasan", score=10), Rider(B, "kudasan", score=90)]
        self.assertEqual(credibility.spread([r.score for r in riders]), 80.0)
        self.assertEqual(credibility.spread([50]), 0.0)


class S19_GpsCheckInAtPickup(unittest.TestCase):
    def setUp(self):
        self.s = fresh(A)
        self.sid = self.s.create_slot(A, "kudasan", soon(self.s))

    def test_inside_window_and_fence(self):
        at_minutes(self.s, self.sid, 5)
        self.assertEqual(
            self.s.check_in(A, self.sid, *at(10), 20), "attended")
        self.assertEqual(self.s.score(A), credibility.START + 3)

    def test_outside_fence_rejected(self):
        at_minutes(self.s, self.sid, 5)
        with self.assertRaises(Error):
            self.s.check_in(A, self.sid, *at(500), 20)

    def test_outside_window_rejected(self):
        at_minutes(self.s, self.sid, 30)    # still half an hour out
        with self.assertRaises(Error):
            self.s.check_in(A, self.sid, *at(10), 20)

    def test_poor_accuracy_rejected(self):
        at_minutes(self.s, self.sid, 5)
        with self.assertRaises(Error):
            self.s.check_in(A, self.sid, *at(10), PICKUP_RADIUS_M + 1)

    def test_no_check_in_is_a_no_show(self):
        at_minutes(self.s, self.sid, -15)   # past T+10, window shut
        self.s.close_attendance(self.sid)
        self.assertEqual(self.s.score(A), credibility.START - 25)


class S20_ShareAndSavingShown(unittest.TestCase):
    def test_known_chain(self):
        riders = [(A, "dholakuva_metro"), (B, "kudasan")]
        share = fares.shares(riders, "cab")
        # cab: base 20 + 16.5/km; metro 6 km, kudasan 12 km
        self.assertAlmostEqual(share[A], 59.5, places=2)
        self.assertAlmostEqual(share[B], 158.5, places=2)

    def test_shares_sum_to_one_vehicle_fare(self):
        riders = [(A, "dholakuva_metro"), (B, "kudasan"), (C, "kudasan")]
        total = sum(fares.shares(riders, "cab").values())
        self.assertAlmostEqual(total, fares.solo_fare("kudasan", "cab"), places=1)

    def test_saving_is_solo_minus_share(self):
        out = fares.savings([(A, "dholakuva_metro"), (B, "kudasan")], "cab")
        self.assertAlmostEqual(out[A]["saving"],
                               out[A]["solo"] - out[A]["share"], places=2)
        self.assertTrue(out[A]["estimate"])


class S21_NeverHandlesMoney(unittest.TestCase):
    def test_every_amount_is_an_estimate(self):
        out = fares.savings([(A, "kudasan"), (B, "dholakuva_metro")], "cab")
        self.assertTrue(all(v["estimate"] for v in out.values()))

    def test_no_payment_surface(self):
        import app.server as server
        text = pathlib.Path(server.__file__).read_text().lower()
        for word in ("payment", "razorpay", "stripe", "upi", "card_number"):
            self.assertNotIn(word, text)


class S22_NeverActOnAnothersRequest(unittest.TestCase):
    def test_cancel(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        with self.assertRaises(Error):
            s.cancel(B, sid)

    def test_view(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        with self.assertRaises(Error):
            s.view(B, sid)

    def test_check_in(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        with self.assertRaises(Error):
            s.check_in(B, sid, *at(5), 20)


class S23_ProvisionalThenReoptimisedOnceAtFifteen(unittest.TestCase):
    def test_reoptimise_beats_join_order(self):
        # joined in an order that pairs the far rider with the near one first,
        # stranding a rider who could have shared
        riders = [Rider(A, "airport"), Rider(B, "dholakuva_metro"),
                  Rider(C, "kudasan"), Rider(D, "sargasan")]
        best = matching.reoptimise(riders)
        seated = sum(len(g) for g in best if len(g) > 1)
        self.assertGreaterEqual(seated, 3)

    def test_frozen_grouping_never_changes(self):
        s = fresh(A, B)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.join_slot(B, sid, "dholakuva_metro")
        first = s.freeze(sid)
        self.assertEqual(first, s.grouping(sid))
        self.assertEqual(first, s.freeze(sid))


class S24_NeverNonIitgnSignIn(unittest.TestCase):
    def test_verified_iitgn_allowed(self):
        self.assertTrue(identity_allowed(claims(A)))
        self.assertEqual(verify_token("t", lambda t: claims(A))["email"], A)

    def test_rejections(self):
        for bad in [claims("x@gmail.com"),
                    claims(A, verified=False),
                    claims("x@iitgn.ac.in.evil.com"),
                    claims("x@xiitgn.ac.in"),
                    claims("@iitgn.ac.in"),
                    {}]:
            self.assertFalse(identity_allowed(bad), bad)

    def test_missing_token(self):
        with self.assertRaises(AuthError):
            verify_token("", lambda t: claims(A))

    def test_no_session_no_action(self):
        s = Store()
        with self.assertRaises(Error):
            s.create_slot("nobody@iitgn.ac.in", "kudasan", NOW + HOUR)


class S25_NeverSilentlyUnmatched(unittest.TestCase):
    def test(self):
        s = fresh(A)
        sid = s.create_slot(A, "kudasan", soon(s))
        s.freeze(sid)
        view = s.view(A, sid)
        self.assertEqual(view["status"], "unmatched")
        self.assertEqual(view["partners"], [])
        self.assertEqual(s.score(A), credibility.START)


if __name__ == "__main__":
    unittest.main()
