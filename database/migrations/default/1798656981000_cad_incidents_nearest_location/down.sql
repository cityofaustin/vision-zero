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

COMMENT ON COLUMN cad_incidents.location_id IS 'The location polygon that intersects with this record''s geometry — set via trigger';

-- Clear locations that were assigned by distance: the point is not inside its assigned location or any
-- other active one, so the restored trigger would leave location_id empty
-- Corrections to outdated locations are not reversed.
UPDATE cad_incidents
SET location_id = NULL
FROM locations
WHERE locations.location_id = cad_incidents.location_id
    AND NOT ST_Contains(locations.geometry, cad_incidents.geom)
    AND NOT EXISTS (
        SELECT 1
        FROM locations active
        WHERE active.location_group IN (1, 2)
            AND active.is_deleted = FALSE
            AND ST_Contains(active.geometry, cad_incidents.geom)
    );
