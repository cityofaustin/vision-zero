CREATE OR REPLACE FUNCTION cad_incidents_set_spatial_attributes () RETURNS trigger AS $$
DECLARE
    v_location_id text;
BEGIN
    --
    -- Create geometry
    --
    NEW.geom := ST_SetSRID(
        ST_MakePoint(NEW.longitude, NEW.latitude),
        4326
    );
    --
    -- Set location_id
    --
    -- Find location_id with group priority (1 first, then 2)
    SELECT location_id INTO v_location_id
    FROM locations
    WHERE location_group = 1 
        AND NEW.geom && geometry 
        AND ST_Contains(geometry, NEW.geom)
        AND is_deleted = FALSE
    LIMIT 1;
    -- If no group 1 location found, try group 2
    IF v_location_id IS NULL THEN
        SELECT location_id INTO v_location_id
        FROM locations
        WHERE location_group = 2 
            AND NEW.geom && geometry 
            AND ST_Contains(geometry, NEW.geom)
            AND is_deleted = FALSE
        LIMIT 1;
    END IF;
    -- If the point is not inside any location, use the nearest one within 30 meters
    IF v_location_id IS NULL THEN
        SELECT location_id INTO v_location_id
        FROM locations
        WHERE location_group IN (1, 2)
            AND is_deleted = FALSE
            -- cheap index filter: 0.0004 degrees is at least 38 meters in the Austin area
            AND geometry && ST_Expand(NEW.geom, 0.0004)
            AND ST_DWithin(geometry::geography, NEW.geom::geography, 30)
        ORDER BY ST_Distance(geometry::geography, NEW.geom::geography), location_group, location_id
        LIMIT 1;
    END IF;
    NEW.location_id = v_location_id;
    --
    -- Set in_austin_full_purpose
    --    
    NEW.in_austin_full_purpose = EXISTS (
        SELECT
            1
        FROM
            geo.jurisdictions
        WHERE
            JURISDICTION_LABEL = 'AUSTIN FULL PURPOSE'
            AND ST_Intersects (geometry, NEW.geom)
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

COMMENT ON COLUMN cad_incidents.location_id IS 'The location polygon that contains this record''s geometry, or the nearest one within 30 meters if none does — set via trigger';

-- Recalculate location_id for all existing records using the same rule as the trigger. This fills in records
-- that have no location, and corrects records whose location polygon has since changed or been deleted.
-- Only rows whose location changes are updated. Updating location_id does not fire the spatial attributes trigger.
UPDATE cad_incidents
SET location_id = matched.location_id
FROM (
    SELECT c.id, l.location_id
    FROM cad_incidents c
    LEFT JOIN LATERAL (
        SELECT candidate.location_id
        FROM (
            SELECT
                locations.location_id,
                location_group,
                CASE
                    WHEN ST_Contains(geometry, c.geom) THEN -1
                    ELSE ST_Distance(geometry::geography, c.geom::geography)
                END AS meters -- -1 means the location contains the point
            FROM locations
            WHERE location_group IN (1, 2)
                AND is_deleted = FALSE
                AND geometry && ST_Expand(c.geom, 0.0004)
        ) candidate
        WHERE meters <= 30
        -- where locations overlap, keep the current one if it is still valid
        ORDER BY meters, location_group, (candidate.location_id = c.location_id) DESC NULLS LAST, candidate.location_id
        LIMIT 1
    ) l ON TRUE
) matched
WHERE cad_incidents.id = matched.id
    AND cad_incidents.location_id IS DISTINCT FROM matched.location_id;
