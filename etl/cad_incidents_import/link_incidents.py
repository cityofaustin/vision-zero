#!/usr/bin/ python
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import logging
import sys
import time
from zoneinfo import ZoneInfo

from utils.events import Call, Crash, Event, build_events
from utils.graphql import make_hasura_request
from utils.queries import (
    GET_CAD_EVENTS_QUERY,
    GET_CAD_INCIDENT_GROUPS_QUERY,
    GET_CAD_INCIDENTS_QUERY,
    GET_CRASHES_QUERY,
    SAVE_CAD_EVENTS_MUTATION,
)

TZ = ZoneInfo("America/Chicago")

# The first year with CAD data
FIRST_YEAR = 2016

DEFAULT_DAYS = 730

# Extra days to read on either side of the range, so that events at the edges are complete
CONTEXT_DAYS = 5

PAGE_SIZE = 10_000

# A nightly run stops if a past year's count changes by more than this share and this many events
MAX_CHANGE_SHARE = 0.05
MAX_CHANGE_COUNT = 20

CATEGORIES = [
    "has_report",
    "probably_reported",
    "no_report",
    "report_missing",
    "possible",
    "unconfirmed",
]

logging.basicConfig(stream=sys.stdout, level=logging.INFO)


def to_timestamp(date_string):
    return datetime.fromisoformat(date_string).timestamp()


def to_iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def to_float(value):
    return None if value is None else float(value)


def get_year(timestamp):
    return datetime.fromtimestamp(timestamp, TZ).year


def get_midnight(date):
    return datetime(date.year, date.month, date.day, tzinfo=TZ)


def fetch_all(query, key, start, end):
    """Fetch every record in a date range, one page at a time"""
    rows = []
    last_id = 0
    while True:
        page = make_hasura_request(
            query=query,
            variables={
                "start": start.isoformat(),
                "end": end.isoformat(),
                "last_id": last_id,
                "limit": PAGE_SIZE,
            },
        )[key]
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            return rows
        last_id = page[-1]["id"]


def fetch_calls(start, end):
    """Fetch CAD incidents which are not cancelled, with their CAD group IDs"""
    rows = fetch_all(GET_CAD_INCIDENTS_QUERY, "cad_incidents", start, end)

    group_ids = defaultdict(list)
    for i in range(0, len(rows), PAGE_SIZE):
        memberships = make_hasura_request(
            query=GET_CAD_INCIDENT_GROUPS_QUERY,
            variables={
                "ids": [row["master_incident_id"] for row in rows[i : i + PAGE_SIZE]]
            },
        )["cad_incident_groups"]
        for membership in memberships:
            group_ids[membership["master_incident_id"]].append(
                membership["incident_group_id"]
            )

    return [
        Call(
            id=row["id"],
            case_id=row["master_incident_number"],
            agency=row["agency_type_short"],
            disposition=row["call_disposition"],
            problem=row["final_problem"],
            timestamp=to_timestamp(row["response_date"]),
            lat=float(row["latitude"]),
            lon=float(row["longitude"]),
            arrived=row["time_first_unit_arrived"] is not None,
            in_austin_full_purpose=bool(row["in_austin_full_purpose"]),
            location_id=row["location_id"],
            group_ids=group_ids[row["master_incident_id"]],
        )
        for row in rows
    ]


def fetch_crashes(start, end):
    return [
        Crash(
            id=row["id"],
            case_id=row["case_id"],
            agency_id=row["investigat_agency_id"],
            timestamp=to_timestamp(row["crash_timestamp"]),
            lat=to_float(row["latitude"]),
            lon=to_float(row["longitude"]),
            is_temp_record=row["is_temp_record"],
        )
        for row in fetch_all(GET_CRASHES_QUERY, "crashes", start, end)
    ]


def fetch_stored_events(start, end):
    return [
        Event(
            id=row["id"],
            category=row["category"],
            first_call_timestamp=to_timestamp(row["first_call_at"]),
            location_id=row["location_id"],
            in_austin_full_purpose=row["in_austin_full_purpose"],
            call_ids={call["cad_incident_id"] for call in row["cad_event_incidents"]},
            crashes={
                crash["crash_pk"]: crash["match_method"]
                for crash in row["cad_event_crashes"]
            },
        )
        for row in fetch_all(GET_CAD_EVENTS_QUERY, "cad_events", start, end)
    ]


def get_event_row(event):
    return {
        "id": event.id,
        "category": event.category,
        "first_call_at": to_iso(event.first_call_timestamp),
        "location_id": event.location_id,
        "in_austin_full_purpose": event.in_austin_full_purpose,
    }


def get_changes(stored, events):
    """Get the mutation variables that turn the stored events into the calculated ones.

    Deleting an event also deletes its cad_event_incidents and cad_event_crashes.
    """
    stored_by_id = {event.id: event for event in stored}
    events_by_id = {event.id: event for event in events}
    deleted_event_ids = stored_by_id.keys() - events_by_id.keys()

    # calls and crashes of the stored events which will not be deleted
    stored_event_by_call = {}
    stored_crashes = {}
    for event in stored:
        if event.id not in deleted_event_ids:
            stored_event_by_call.update(dict.fromkeys(event.call_ids, event.id))
            for crash_id, method in event.crashes.items():
                stored_crashes[(event.id, crash_id)] = method

    event_by_call = {call_id: event.id for event in events for call_id in event.call_ids}
    crashes = {
        (event.id, crash_id): method
        for event in events
        for crash_id, method in event.crashes.items()
    }

    return {
        "deleted_event_ids": sorted(deleted_event_ids),
        "events": [
            get_event_row(event)
            for event in events
            if event.id not in stored_by_id
            or get_event_row(event) != get_event_row(stored_by_id[event.id])
        ],
        "deleted_call_ids": sorted(stored_event_by_call.keys() - event_by_call.keys()),
        "calls": [
            {"cad_incident_id": call_id, "cad_event_id": event_id}
            for call_id, event_id in event_by_call.items()
            if stored_event_by_call.get(call_id) != event_id
        ],
        "deleted_crashes": [
            {"cad_event_id": {"_eq": event_id}, "crash_pk": {"_eq": crash_id}}
            for event_id, crash_id in sorted(stored_crashes.keys() - crashes.keys())
        ],
        "crashes": [
            {"cad_event_id": event_id, "crash_pk": crash_id, "match_method": method}
            for (event_id, crash_id), method in crashes.items()
            if stored_crashes.get((event_id, crash_id)) != method
        ],
    }


def get_yearly_counts(events):
    """Count Austin full purpose events by year and category, and events everywhere by year"""
    counts = defaultdict(Counter)
    for event in events:
        year = counts[get_year(event.first_call_timestamp)]
        year["all"] += 1
        if event.in_austin_full_purpose:
            year[event.category] += 1
    return counts


def log_yearly_counts(label, counts):
    for year in sorted(counts):
        logging.info(
            f"{label} {year}: {counts[year]['all']:,} events. Austin full purpose: "
            + ", ".join(f"{category} {counts[year][category]:,}" for category in CATEGORIES)
        )


def get_large_changes(stored_counts, new_counts, current_year):
    """Find years whose number of events, or of events with no report, changed more than expected.

    The current year is expected to grow, so it is only checked for a fall in the number of events.
    """
    problems = []
    for year, stored in sorted(stored_counts.items()):
        for key in ("all", "no_report"):
            change = new_counts[year][key] - stored[key]
            if year == current_year and (key != "all" or change > 0):
                continue
            if abs(change) > max(MAX_CHANGE_COUNT, stored[key] * MAX_CHANGE_SHARE):
                problems.append(
                    f"{year} {key}: {stored[key]:,} to {stored[key] + change:,}"
                )
    return problems


def process_range(start, end, *, dry_run, check_changes):
    """Recalculate the events whose first call is in a date range, and save the differences"""
    started_at = time.monotonic()
    logging.info(f"Processing {start.date()} to {end.date()}")
    context = timedelta(days=CONTEXT_DAYS)
    calls = fetch_calls(start - context, end + context)
    crashes = fetch_crashes(start - context, end + context)
    stored = fetch_stored_events(start, end)
    fetched_at = time.monotonic()

    events = [
        event
        for event in build_events(calls, crashes)
        if start.timestamp() <= event.first_call_timestamp < end.timestamp()
    ]
    built_at = time.monotonic()

    stored_counts, new_counts = get_yearly_counts(stored), get_yearly_counts(events)
    log_yearly_counts("Before", stored_counts)
    log_yearly_counts("After", new_counts)

    changes = get_changes(stored, events)
    logging.info(
        f"{'Would save' if dry_run else 'Saving'} changes: "
        + ", ".join(f"{name} {len(rows):,}" for name, rows in changes.items())
    )

    if check_changes:
        problems = get_large_changes(
            stored_counts, new_counts, datetime.now(tz=TZ).year
        )
        if problems:
            raise Exception(
                f"Nothing saved because yearly counts changed too much: {'; '.join(problems)}. "
                "If this is expected, use --rebuild"
            )

    if not dry_run and any(changes.values()):
        # one mutation is one transaction
        make_hasura_request(query=SAVE_CAD_EVENTS_MUTATION, variables=changes)

    logging.info(
        f"Read {len(calls):,} calls and {len(crashes):,} crashes in {fetched_at - started_at:.1f}s, "
        f"grouped in {built_at - fetched_at:.1f}s, compared and saved in {time.monotonic() - built_at:.1f}s"
    )


def main(args):
    today = datetime.now(tz=TZ).date()
    end = get_midnight(today + timedelta(days=1))

    if args.rebuild:
        for year in range(FIRST_YEAR, today.year + 1):
            process_range(
                datetime(year, 1, 1, tzinfo=TZ),
                min(datetime(year + 1, 1, 1, tzinfo=TZ), end),
                dry_run=args.dry_run,
                check_changes=False,
            )
    else:
        process_range(
            get_midnight(today - timedelta(days=args.days)),
            end,
            dry_run=args.dry_run,
            check_changes=True,
        )


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Group CAD incidents into events and match them to crash reports",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--days",
        type=positive_int,
        default=DEFAULT_DAYS,
        help=f"How many days back to recalculate. Defaults to {DEFAULT_DAYS}",
    )
    mode.add_argument(
        "--rebuild",
        action="store_true",
        help="Recalculate all years, one at a time",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log yearly counts and what would be saved without actually saving it",
    )
    main(parser.parse_args())
