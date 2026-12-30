"""Rules for grouping CAD incidents into events and matching events to crash reports.

This module has no database access. See docs/research/cad-incident-groups for how the rules were chosen.
"""

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field

MINUTE = 60
DAY = 24 * 60 * MINUTE

# Consecutive calls in a CAD group which are further apart than this are separate events
SPLIT_GAP_SECONDS = 120 * MINUTE

# Calls from different agencies are the same event when they are within any of these (meters, seconds) limits
JOIN_LIMITS = [(200, 30 * MINUTE), (600, 2 * MINUTE)]

# How far apart a call and crash report with the same case ID can be
CASE_ID_MATCH_SECONDS = 2 * DAY

# How far apart a call and crash report can be when there is no case ID match
NEARBY_METERS = 600
NEARBY_SECONDS = 30 * MINUTE

APD_AGENCY_ID = 74

# Evidence levels, strongest first. An event takes the strongest level of its calls.
LEVEL_CRASH_REPORT = 1  # has a crash report with the same case ID
LEVEL_REPORT_WRITTEN = 2  # APD says they wrote a report, but we have no match
LEVEL_APD_NO_REPORT = 3  # APD arrived at a crash and did not write a report
LEVEL_PATIENT_CONTACT = 4  # EMS or AFD had contact with a patient
LEVEL_ARRIVED = 5  # EMS or AFD arrived
LEVEL_UNABLE_TO_LOCATE = 6  # APD arrived and could not find a crash
LEVEL_NOTHING_CONFIRMED = 7

CATEGORY_BY_LEVEL = {
    LEVEL_CRASH_REPORT: "has_report",
    LEVEL_REPORT_WRITTEN: "report_missing",
    LEVEL_APD_NO_REPORT: "no_report",
    LEVEL_PATIENT_CONTACT: "no_report",
    LEVEL_ARRIVED: "no_report",
    LEVEL_UNABLE_TO_LOCATE: "possible",
    LEVEL_NOTHING_CONFIRMED: "unconfirmed",
}

APD_REPORT_DISPOSITIONS = {"1 - Report Written", "2 - Supplement Written"}
AFD_PATIENT_DISPOSITIONS = {
    "MedPT-Patient Contact Only",
    "MedBoth-Both PT & NP Contacts",
    "ResQ - Rescue Incident",
}
EMS_NO_PATIENT_DISPOSITIONS = {"No Patient", "Other"}
EMS_NO_PATIENT_PREFIXES = ("Referred", "Dual")


@dataclass
class Call:
    """A CAD incident"""

    id: int
    case_id: str | None
    agency: str
    disposition: str | None
    problem: str | None
    timestamp: float
    lat: float
    lon: float
    arrived: bool = True
    in_austin_full_purpose: bool = True
    location_id: str | None = None
    group_ids: list[int] = field(default_factory=list)


@dataclass
class Crash:
    """A crash report"""

    id: int
    case_id: str | None
    agency_id: int | None
    timestamp: float
    lat: float | None
    lon: float | None
    is_temp_record: bool = False


@dataclass
class Event:
    """A group of calls that describe the same event"""

    id: int
    category: str
    first_call_timestamp: float
    location_id: str | None
    in_austin_full_purpose: bool
    call_ids: set[int]
    crashes: dict[int, str]  # crash ID: match method


class Groups:
    """Tracks which items are connected to each other, directly or through other items"""

    def __init__(self):
        self.parents = {}

    def find(self, item):
        self.parents.setdefault(item, item)
        while self.parents[item] != item:
            self.parents[item] = self.parents[self.parents[item]]
            item = self.parents[item]
        return item

    def join(self, a, b):
        self.parents[self.find(a)] = self.find(b)


def get_distance(a, b):
    """Distance in meters between two calls and/or crashes. Accurate at the scale of a city."""
    x = math.radians(b.lon - a.lon) * math.cos(math.radians((a.lat + b.lat) / 2))
    y = math.radians(b.lat - a.lat)
    return 6371009 * math.hypot(x, y)


def group_calls(calls):
    """Group calls into events.

    Args:
        calls (Call[]): calls sorted by timestamp and ID

    Returns:
        list[list[Call]]: the calls in each event, sorted by timestamp and ID
    """
    # Follow CAD groups: calls which share a group are connected, and so are groups which share a call
    cad_groups = Groups()
    for call in calls:
        for group_id in call.group_ids:
            cad_groups.join(("call", call.id), ("group", group_id))
    calls_by_group = defaultdict(list)
    for call in calls:
        calls_by_group[cad_groups.find(("call", call.id))].append(call)

    # Split where there is a long gap between calls
    part_by_call_id = {}
    part = 0
    for group in calls_by_group.values():
        previous = None
        for call in group:
            if (
                previous is None
                or call.timestamp - previous.timestamp > SPLIT_GAP_SECONDS
            ):
                part += 1
            part_by_call_id[call.id] = part
            previous = call

    # Join calls from different agencies which are close to each other
    events = Groups()
    timestamps = [call.timestamp for call in calls]
    max_seconds = max(seconds for _, seconds in JOIN_LIMITS)
    for i, call in enumerate(calls):
        for other in calls[
            i + 1 : bisect_right(timestamps, call.timestamp + max_seconds)
        ]:
            if call.agency == other.agency:
                continue
            distance = get_distance(call, other)
            elapsed = other.timestamp - call.timestamp
            if any(
                distance <= meters and elapsed <= seconds
                for meters, seconds in JOIN_LIMITS
            ):
                events.join(part_by_call_id[call.id], part_by_call_id[other.id])

    calls_by_event = defaultdict(list)
    for call in calls:
        calls_by_event[events.find(part_by_call_id[call.id])].append(call)
    return list(calls_by_event.values())


def match_case_ids(calls, crashes):
    """Find the crash reports with the same case ID as each APD call.

    Returns:
        dict[int, set[int]]: crash IDs by call ID
    """
    crashes_by_case_id = defaultdict(list)
    for crash in crashes:
        if crash.agency_id == APD_AGENCY_ID and crash.case_id:
            crashes_by_case_id[crash.case_id].append(crash)

    matches = {}
    for call in calls:
        if call.agency != "apd":
            continue
        crash_ids = {
            crash.id
            for crash in crashes_by_case_id.get(call.case_id, [])
            if abs(crash.timestamp - call.timestamp) <= CASE_ID_MATCH_SECONDS
        }
        if crash_ids:
            matches[call.id] = crash_ids
    return matches


def get_evidence_level(call, has_crash_report):
    """Get how strong the evidence is that a call was a crash. Lower is stronger."""
    disposition = call.disposition or ""
    problem = (call.problem or "").lower()

    if has_crash_report:
        return LEVEL_CRASH_REPORT

    if call.agency == "apd":
        if disposition in APD_REPORT_DISPOSITIONS:
            return LEVEL_REPORT_WRITTEN
        if (
            call.arrived
            and disposition == "6 - No Report"
            and ("crash" in problem or "blue form" in problem)
        ):
            return LEVEL_APD_NO_REPORT
        if call.arrived and disposition == "3 - Unable To Locate":
            return LEVEL_UNABLE_TO_LOCATE
        return LEVEL_NOTHING_CONFIRMED

    if call.agency == "afd" and disposition in AFD_PATIENT_DISPOSITIONS:
        return LEVEL_PATIENT_CONTACT
    if (
        call.agency == "ems"
        and call.arrived
        and disposition
        and disposition not in EMS_NO_PATIENT_DISPOSITIONS
        and not disposition.startswith(EMS_NO_PATIENT_PREFIXES)
    ):
        return LEVEL_PATIENT_CONTACT
    if call.arrived and disposition != "* CBD - (Dispatch Use Only)":
        return LEVEL_ARRIVED
    return LEVEL_NOTHING_CONFIRMED


def match_nearby(calls, crashes, event_index_by_call_id):
    """Match events to the closest crash report, by a combination of distance and time.

    Args:
        calls (Call[]): the calls in events which have no crash report, sorted by timestamp
        crashes (Crash[]): crash reports which have no case ID match
        event_index_by_call_id (dict): an identifier of each call's event

    Returns:
        dict: the closest crash ID by event identifier
    """
    timestamps = [call.timestamp for call in calls]
    closest = {}
    for crash in crashes:
        if crash.is_temp_record or crash.lat is None or crash.lon is None:
            continue
        start = bisect_left(timestamps, crash.timestamp - NEARBY_SECONDS)
        end = bisect_right(timestamps, crash.timestamp + NEARBY_SECONDS)
        for call in calls[start:end]:
            distance = get_distance(call, crash)
            if distance > NEARBY_METERS:
                continue
            elapsed = abs(call.timestamp - crash.timestamp)
            score = distance / NEARBY_METERS + elapsed / NEARBY_SECONDS
            event_index = event_index_by_call_id[call.id]
            candidate = (score, crash.id)
            if event_index not in closest or candidate < closest[event_index]:
                closest[event_index] = candidate
    return {event_index: crash_id for event_index, (_, crash_id) in closest.items()}


def build_events(calls, crashes):
    """Group calls into events, and match each event to its crash reports.

    Args:
        calls (Call[]): calls which are not cancelled
        crashes (Crash[]): crash reports which are not deleted

    Returns:
        list[Event]
    """
    calls = sorted(calls, key=lambda call: (call.timestamp, call.id))
    groups = group_calls(calls)
    case_id_matches = match_case_ids(calls, crashes)
    levels = {
        call.id: get_evidence_level(call, call.id in case_id_matches) for call in calls
    }

    matched_crash_ids = set().union(*case_id_matches.values())
    unmatched_event_by_call_id = {
        call.id: i
        for i, group in enumerate(groups)
        if not any(call.id in case_id_matches for call in group)
        for call in group
    }
    nearby_matches = match_nearby(
        [call for call in calls if call.id in unmatched_event_by_call_id],
        [crash for crash in crashes if crash.id not in matched_crash_ids],
        unmatched_event_by_call_id,
    )

    events = []
    for i, group in enumerate(groups):
        strongest_first = sorted(
            group, key=lambda call: (levels[call.id], call.timestamp, call.id)
        )
        if i in nearby_matches:
            category = "probably_reported"
            event_crashes = {nearby_matches[i]: "nearby"}
        else:
            category = CATEGORY_BY_LEVEL[levels[strongest_first[0].id]]
            event_crashes = {
                crash_id: "case_id"
                for call in group
                for crash_id in case_id_matches.get(call.id, ())
            }
        events.append(
            Event(
                id=group[0].id,
                category=category,
                first_call_timestamp=group[0].timestamp,
                location_id=next(
                    (call.location_id for call in strongest_first if call.location_id),
                    None,
                ),
                in_austin_full_purpose=any(
                    call.in_austin_full_purpose for call in group
                ),
                call_ids={call.id for call in group},
                crashes=event_crashes,
            )
        )
    return events
