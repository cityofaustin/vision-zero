UPSERT_CAD_INCIDENTS_MUTATION = """
mutation UpsertCADIncidents($objects: [cad_incidents_insert_input!]!) {
    insert_cad_incidents(
        objects: $objects, 
        on_conflict: {
            constraint: cad_incidents_master_incident_id_key,
            update_columns: [$updateColumns]
        }
      ) {
        affected_rows
    }
}
"""

UPSERT_CAD_INCIDENT_GROUPS_MUTATION = """
mutation UpsertCADIncidentGRoups($objects: [cad_incident_groups_insert_input!]!) {
    insert_cad_incident_groups(
        objects: $objects,
        on_conflict: {
            constraint: cad_incident_groups_incident_group_id_master_incident_id_key,
            update_columns: []
        }
      ) {
        affected_rows
    }
}
"""

GET_CAD_INCIDENTS_QUERY = """
query GetCADIncidents($start: timestamptz!, $end: timestamptz!, $last_id: bigint!, $limit: Int!) {
    cad_incidents(
        where: {
            id: { _gt: $last_id }
            response_date: { _gte: $start, _lt: $end }
            is_cancelled_call: { _eq: false }
            latitude: { _is_null: false }
            longitude: { _is_null: false }
        }
        order_by: { id: asc }
        limit: $limit
    ) {
        id
        master_incident_id
        master_incident_number
        agency_type_short
        call_disposition
        final_problem
        response_date
        time_first_unit_arrived
        latitude
        longitude
        in_austin_full_purpose
        location_id
    }
}
"""

GET_CAD_INCIDENT_GROUPS_QUERY = """
query GetCADIncidentGroups($ids: [Int!]!) {
    cad_incident_groups(where: { master_incident_id: { _in: $ids } }) {
        incident_group_id
        master_incident_id
    }
}
"""

GET_CRASHES_QUERY = """
query GetCrashes($start: timestamptz!, $end: timestamptz!, $last_id: Int!, $limit: Int!) {
    crashes(
        where: {
            id: { _gt: $last_id }
            crash_timestamp: { _gte: $start, _lt: $end }
            is_deleted: { _eq: false }
        }
        order_by: { id: asc }
        limit: $limit
    ) {
        id
        case_id
        investigat_agency_id
        crash_timestamp
        latitude
        longitude
        is_temp_record
    }
}
"""

GET_CAD_EVENTS_QUERY = """
query GetCADEvents($start: timestamptz!, $end: timestamptz!, $last_id: bigint!, $limit: Int!) {
    cad_events(
        where: { id: { _gt: $last_id }, first_call_at: { _gte: $start, _lt: $end } }
        order_by: { id: asc }
        limit: $limit
    ) {
        id
        category
        first_call_at
        location_id
        in_austin_full_purpose
        cad_event_incidents {
            cad_incident_id
        }
        cad_event_crashes {
            crash_pk
            match_method
        }
    }
}
"""

# Hasura runs these in order, in one transaction
SAVE_CAD_EVENTS_MUTATION = """
mutation SaveCADEvents(
    $deleted_event_ids: [bigint!]!
    $events: [cad_events_insert_input!]!
    $deleted_call_ids: [bigint!]!
    $calls: [cad_event_incidents_insert_input!]!
    $deleted_crashes: [cad_event_crashes_bool_exp!]!
    $crashes: [cad_event_crashes_insert_input!]!
) {
    delete_cad_events(where: { id: { _in: $deleted_event_ids } }) {
        affected_rows
    }
    insert_cad_events(
        objects: $events
        on_conflict: {
            constraint: cad_events_pkey
            update_columns: [category, first_call_at, location_id, in_austin_full_purpose]
        }
    ) {
        affected_rows
    }
    delete_cad_event_incidents(where: { cad_incident_id: { _in: $deleted_call_ids } }) {
        affected_rows
    }
    insert_cad_event_incidents(
        objects: $calls
        on_conflict: { constraint: cad_event_incidents_pkey, update_columns: [cad_event_id] }
    ) {
        affected_rows
    }
    delete_cad_event_crashes(where: { _or: $deleted_crashes }) {
        affected_rows
    }
    insert_cad_event_crashes(
        objects: $crashes
        on_conflict: { constraint: cad_event_crashes_pkey, update_columns: [match_method] }
    ) {
        affected_rows
    }
}
"""
