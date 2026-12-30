CREATE TABLE cad_events (
    id bigint PRIMARY KEY REFERENCES cad_incidents (id) ON UPDATE CASCADE ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    category text NOT NULL CHECK (
        category IN ('has_report', 'probably_reported', 'no_report', 'report_missing', 'possible', 'unconfirmed')
    ),
    first_call_at timestamptz NOT NULL,
    location_id text REFERENCES locations (location_id) ON UPDATE CASCADE ON DELETE SET NULL,
    in_austin_full_purpose boolean NOT NULL
);

CREATE TRIGGER set_updated_at_timestamp_cad_events BEFORE
UPDATE ON cad_events FOR EACH ROW
EXECUTE FUNCTION public.set_updated_at_timestamp ();

CREATE INDEX idx_cad_events_first_call_at ON cad_events (first_call_at);

CREATE INDEX idx_cad_events_location_id ON cad_events (location_id);

COMMENT ON TABLE cad_events IS 'Groups of CAD incidents that describe the same event. Calculated by the CAD incidents ETL (link_incidents.py): rows can be deleted and rebuilt at any time and must not be edited by hand';

COMMENT ON COLUMN cad_events.id IS 'The cad_incidents.id of the earliest incident in the event. Can change when incidents are regrouped, so do not store it outside of the cad_event tables';

COMMENT ON COLUMN cad_events.category IS 'The event''s strongest evidence of a crash. has_report: matched to a crash report by case ID. probably_reported: near a crash report which has no case ID match. no_report: a crash with no crash report. report_missing: CAD indicates that a report was written but it is not in our database. possible: officers were unable to locate a crash. unconfirmed: no evidence that a crash was confirmed';

COMMENT ON COLUMN cad_events.first_call_at IS 'The response_date of the earliest incident in the event';

COMMENT ON COLUMN cad_events.location_id IS 'The location of the incident with the strongest evidence that has one';

COMMENT ON COLUMN cad_events.in_austin_full_purpose IS 'If any incident in the event is in the Austin Full Purpose jurisdiction';

CREATE TABLE cad_event_incidents (
    cad_incident_id bigint PRIMARY KEY REFERENCES cad_incidents (id) ON UPDATE CASCADE ON DELETE CASCADE,
    cad_event_id bigint NOT NULL REFERENCES cad_events (id) ON UPDATE CASCADE ON DELETE CASCADE
);

CREATE INDEX idx_cad_event_incidents_cad_event_id ON cad_event_incidents (cad_event_id);

COMMENT ON TABLE cad_event_incidents IS 'The CAD incidents that belong to each CAD event. An incident belongs to one event at most. Calculated by the CAD incidents ETL (link_incidents.py)';

COMMENT ON COLUMN cad_event_incidents.cad_incident_id IS 'The cad_incidents foreign key';

COMMENT ON COLUMN cad_event_incidents.cad_event_id IS 'The cad_events foreign key';

CREATE TABLE cad_event_crashes (
    cad_event_id bigint NOT NULL REFERENCES cad_events (id) ON UPDATE CASCADE ON DELETE CASCADE,
    crash_pk integer NOT NULL REFERENCES crashes (id) ON UPDATE CASCADE ON DELETE CASCADE,
    match_method text NOT NULL CHECK (match_method IN ('case_id', 'nearby')),
    PRIMARY KEY (cad_event_id, crash_pk)
);

CREATE INDEX idx_cad_event_crashes_crash_pk ON cad_event_crashes (crash_pk);

COMMENT ON TABLE cad_event_crashes IS 'The crash reports matched to each CAD event. An event can match several crashes, and several events can match the same crash. Calculated by the CAD incidents ETL (link_incidents.py)';

COMMENT ON COLUMN cad_event_crashes.cad_event_id IS 'The cad_events foreign key';

COMMENT ON COLUMN cad_event_crashes.crash_pk IS 'The crashes foreign key';

COMMENT ON COLUMN cad_event_crashes.match_method IS 'How the crash was matched. case_id: the APD case ID matches the CAD incident number. nearby: the closest unmatched crash report by distance and time';
