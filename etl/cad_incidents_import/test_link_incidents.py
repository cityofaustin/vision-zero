"""Run with: python -m unittest"""

import unittest
from datetime import datetime
from unittest import mock

import link_incidents
from link_incidents import TZ, get_changes, get_large_changes
from utils.events import Call, Crash, build_events, get_evidence_level

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR
T0 = datetime(2025, 6, 1, 12, tzinfo=TZ).timestamp()
METERS_PER_DEGREE = 111_195


def make_call(id, *, seconds=0, meters=0, agency="apd", **kwargs):
    defaults = {
        "case_id": f"case-{id}",
        "disposition": "6 - No Report" if agency == "apd" else "Transported",
        "problem": "Crash Service",
    }
    return Call(
        id=id,
        agency=agency,
        timestamp=T0 + seconds,
        lat=30.25 + meters / METERS_PER_DEGREE,
        lon=-97.75,
        **{**defaults, **kwargs},
    )


def make_crash(id, *, seconds=0, meters=0, case_id=None, **kwargs):
    return Crash(
        id=id,
        case_id=case_id,
        agency_id=kwargs.pop("agency_id", 74),
        timestamp=T0 + seconds,
        lat=30.25 + meters / METERS_PER_DEGREE,
        lon=-97.75,
        **kwargs,
    )


def group(calls):
    return sorted(sorted(event.call_ids) for event in build_events(calls, []))


class TestGrouping(unittest.TestCase):
    def test_follows_chains_of_cad_groups(self):
        calls = [
            make_call(1, group_ids=[10]),
            make_call(2, seconds=HOUR, meters=5000, group_ids=[10, 20]),
            make_call(3, seconds=2 * HOUR, meters=9000, group_ids=[20]),
            make_call(4, meters=9000),
        ]
        self.assertEqual(group(calls), [[1, 2, 3], [4]])

    def test_splits_groups_at_gaps_over_two_hours(self):
        first, second = make_call(1, group_ids=[10]), make_call(2, group_ids=[10])
        second.timestamp = T0 + 2 * HOUR
        self.assertEqual(group([first, second]), [[1, 2]])
        second.timestamp += 1
        self.assertEqual(group([first, second]), [[1], [2]])

    def test_joins_different_agencies(self):
        for meters, seconds, joined in [
            (195, 30 * MINUTE, True),
            (195, 31 * MINUTE, False),
            (205, 30 * MINUTE, False),
            (595, 2 * MINUTE, True),
            (595, 3 * MINUTE, False),
            (605, 0, False),
        ]:
            with self.subTest(meters=meters, seconds=seconds):
                other = make_call(2, meters=meters, seconds=seconds, agency="ems")
                self.assertEqual(len(group([make_call(1), other])), 1 if joined else 2)

    def test_does_not_join_the_same_agency(self):
        self.assertEqual(group([make_call(1), make_call(2)]), [[1], [2]])


class TestEvidence(unittest.TestCase):
    def test_levels(self):
        for agency, disposition, kwargs, level in [
            ("apd", "1 - Report Written", {"arrived": False}, 2),
            ("apd", "2 - Supplement Written", {}, 2),
            ("apd", "6 - No Report", {}, 3),
            ("apd", "6 - No Report", {"problem": "BLUE FORM"}, 3),
            ("apd", "6 - No Report", {"problem": "Traffic Hazard"}, 7),
            ("apd", "6 - No Report", {"arrived": False}, 7),
            ("apd", "3 - Unable To Locate", {}, 6),
            ("apd", None, {}, 7),
            ("afd", "MedPT-Patient Contact Only", {"arrived": False}, 4),
            ("afd", "Other", {}, 5),
            ("afd", "* CBD - (Dispatch Use Only)", {}, 7),
            ("ems", "Transported", {}, 4),
            ("ems", "Transported", {"arrived": False}, 7),
            ("ems", "No Patient", {}, 5),
            ("ems", "Referred to TCSO", {}, 5),
            ("ems", None, {}, 5),
        ]:
            with self.subTest(agency=agency, disposition=disposition, **kwargs):
                call = make_call(1, agency=agency, disposition=disposition, **kwargs)
                self.assertEqual(get_evidence_level(call, False), level)
                self.assertEqual(get_evidence_level(call, True), 1)

    def test_event_uses_strongest_evidence(self):
        calls = [
            make_call(
                1,
                disposition="3 - Unable To Locate",
                location_id="weak",
                in_austin_full_purpose=False,
            ),
            make_call(2, seconds=60, agency="ems", location_id=None),
            make_call(3, seconds=90, agency="ems", location_id="strong"),
        ]
        [event] = build_events(calls, [])
        self.assertEqual(event.id, 1)
        self.assertEqual(event.category, "no_report")
        self.assertEqual(event.location_id, "strong")
        self.assertTrue(event.in_austin_full_purpose)


class TestCrashMatching(unittest.TestCase):
    def match(self, call, *crashes):
        [event] = build_events([call], crashes)
        return event.category, event.crashes

    def test_case_id(self):
        call = make_call(1, case_id="A")
        no_match = ("no_report", {})
        far = {"meters": 50_000, "case_id": "A"}
        self.assertEqual(
            self.match(call, make_crash(9, seconds=2 * DAY, **far)),
            ("has_report", {9: "case_id"}),
        )
        self.assertEqual(
            self.match(call, make_crash(9, seconds=2 * DAY + 1, **far)), no_match
        )
        self.assertEqual(self.match(call, make_crash(9, agency_id=1, **far)), no_match)

    def test_event_can_have_several_reports(self):
        crashes = [make_crash(8, case_id="A"), make_crash(9, case_id="A")]
        self.assertEqual(
            self.match(make_call(1, case_id="A"), *crashes),
            ("has_report", {8: "case_id", 9: "case_id"}),
        )

    def test_nearby(self):
        for meters, seconds, category in [
            (595, 30 * MINUTE, "probably_reported"),
            (595, -30 * MINUTE, "probably_reported"),
            (605, 0, "no_report"),
            (0, 31 * MINUTE, "no_report"),
        ]:
            with self.subTest(meters=meters, seconds=seconds):
                crash = make_crash(9, meters=meters, seconds=seconds)
                self.assertEqual(self.match(make_call(1), crash)[0], category)

    def test_nearby_uses_closest_report(self):
        crashes = [make_crash(8, meters=300), make_crash(9, meters=100)]
        self.assertEqual(self.match(make_call(1), *crashes)[1], {9: "nearby"})

    def test_nearby_ignores_unusable_reports(self):
        no_coordinates = make_crash(8)
        no_coordinates.lat = no_coordinates.lon = None
        temp_record = make_crash(9, is_temp_record=True)
        self.assertEqual(
            self.match(make_call(1), no_coordinates, temp_record), ("no_report", {})
        )

    def test_nearby_ignores_reports_with_a_case_id_match(self):
        calls = [make_call(1, case_id="A"), make_call(2, seconds=60)]
        events = build_events(calls, [make_crash(9, case_id="A")])
        self.assertEqual([e.category for e in events], ["has_report", "no_report"])

    def test_several_events_can_share_a_report(self):
        calls = [make_call(1), make_call(2, seconds=60)]
        events = build_events(calls, [make_crash(9)])
        self.assertEqual([e.crashes for e in events], [{9: "nearby"}] * 2)


class TestSaving(unittest.TestCase):
    def setUp(self):
        self.calls = [
            make_call(1, case_id="A"),
            make_call(2, seconds=60, agency="ems"),
            make_call(3, seconds=5 * HOUR),
        ]
        self.crashes = [make_crash(9, case_id="A")]
        self.events = build_events(self.calls, self.crashes)

    def test_no_changes(self):
        changes = get_changes(self.events, build_events(self.calls, self.crashes))
        self.assertFalse(any(changes.values()), changes)

    def test_late_crash_report(self):
        changes = get_changes(build_events(self.calls, []), self.events)
        self.assertEqual([e["category"] for e in changes["events"]], ["has_report"])
        self.assertEqual([c["crash_pk"] for c in changes["crashes"]], [9])
        self.assertEqual(changes["calls"], [])

    def test_earliest_call_is_cancelled(self):
        """The event ID changes, so the remaining call must be saved again"""
        changes = get_changes(self.events, build_events(self.calls[1:], self.crashes))
        self.assertEqual(changes["deleted_event_ids"], [1])
        self.assertEqual([e["id"] for e in changes["events"]], [2])
        self.assertEqual(
            changes["calls"], [{"cad_incident_id": 2, "cad_event_id": 2}]
        )

    def test_later_call_is_cancelled(self):
        calls = [self.calls[0], self.calls[2]]
        changes = get_changes(self.events, build_events(calls, self.crashes))
        self.assertEqual(changes["deleted_event_ids"], [])
        self.assertEqual(changes["deleted_call_ids"], [2])


class TestLargeChanges(unittest.TestCase):
    def check(self, before, after, year=2025):
        counts = lambda n: {year: {"all": n, "no_report": 0}}
        return get_large_changes(counts(before), counts(after), current_year=2026)

    def test_past_year(self):
        self.assertFalse(self.check(1000, 1050))
        self.assertTrue(self.check(1000, 1051))
        self.assertTrue(self.check(1000, 949))
        self.assertFalse(self.check(10, 30))

    def test_current_year_can_grow_but_not_shrink(self):
        self.assertFalse(self.check(1000, 2000, year=2026))
        self.assertTrue(self.check(1000, 0, year=2026))


class TestRange(unittest.TestCase):
    """A run over a date range must give the same results as a run over everything"""

    def test_events_that_straddle_the_edge(self):
        midnight = datetime(2025, 6, 2, tzinfo=TZ)
        edge = midnight.timestamp() - T0
        calls = [
            # starts before the range, so it must not be saved
            make_call(1, seconds=edge - 60, group_ids=[10]),
            make_call(2, seconds=edge + 60, group_ids=[10]),
            # the report is dated before the range
            make_call(3, seconds=edge + HOUR, meters=9000, case_id="A"),
            # the nearby report belongs to a call before the range
            make_call(4, seconds=edge + 60, meters=20_000),
            make_call(5, seconds=edge - 1.5 * DAY, meters=40_000, case_id="B"),
        ]
        crashes = [
            make_crash(8, seconds=edge - 1.9 * DAY, meters=9000, case_id="A"),
            make_crash(9, seconds=edge + 60, meters=20_000, case_id="B"),
        ]
        in_range = lambda rows, start, end: [
            r for r in rows if start.timestamp() <= r.timestamp < end.timestamp()
        ]
        saved = []
        with (
            mock.patch.object(
                link_incidents, "fetch_calls", lambda *r: in_range(calls, *r)
            ),
            mock.patch.object(
                link_incidents, "fetch_crashes", lambda *r: in_range(crashes, *r)
            ),
            mock.patch.object(link_incidents, "fetch_stored_events", return_value=[]),
            mock.patch.object(
                link_incidents,
                "make_hasura_request",
                lambda *, query, variables: saved.append(variables),
            ),
            self.assertNoLogs(level="ERROR"),
        ):
            link_incidents.process_range(
                midnight,
                datetime(2025, 6, 3, tzinfo=TZ),
                dry_run=False,
                check_changes=True,
            )
        expected = [e for e in build_events(calls, crashes) if e.id in (3, 4)]
        [changes] = saved
        self.assertEqual(changes, get_changes([], expected))
        self.assertEqual(
            {e["id"]: e["category"] for e in changes["events"]},
            {3: "has_report", 4: "no_report"},
        )


if __name__ == "__main__":
    unittest.main()
