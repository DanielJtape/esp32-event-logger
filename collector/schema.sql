-- Schema for the ESP32 Event Logger collector.
-- The collector runs this automatically at startup; every statement is idempotent.

-- One row per line of /download (machine), /power-download (power), /counter-download (counter).
CREATE TABLE IF NOT EXISTS events (
    id          bigserial   PRIMARY KEY,
    device      text        NOT NULL,              -- which logger (DEVICE_NAME in collector.ini)
    source      text        NOT NULL CHECK (source IN ('machine', 'power', 'counter')),
    local_time  timestamp   NOT NULL,              -- wall-clock time exactly as the ESP32 logged it
    event_time  timestamptz NOT NULL,              -- the same instant, time-zone aware
    event       text        NOT NULL,              -- STARTING, STOPPING, POWER ON, BOOT POWER OFF, COUNTER ...
    occurrence  int         NOT NULL DEFAULT 1,    -- 2, 3 ... for identical rows in the same second
    collected_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (device, source, local_time, event, occurrence)
);
CREATE INDEX IF NOT EXISTS events_lookup ON events (device, source, event_time);

-- One row per line of /di4-download (one row per stop).
CREATE TABLE IF NOT EXISTS di4_stops (
    id                 bigserial   PRIMARY KEY,
    device             text        NOT NULL,
    local_time         timestamp   NOT NULL,
    event_time         timestamptz NOT NULL,
    run_pulses         int,
    coast_down_pulses  int,                         -- empty on the ESP32 when INTERRUPTED -> NULL
    coast_status       text,                        -- COMPLETE / INTERRUPTED
    occurrence         int         NOT NULL DEFAULT 1,
    collected_at       timestamptz NOT NULL DEFAULT now()
);
-- coast_down_pulses can be NULL, and NULLs never collide in a UNIQUE constraint,
-- so de-duplicate on a NULL-safe expression index instead.
CREATE UNIQUE INDEX IF NOT EXISTS di4_stops_dedupe ON di4_stops
    (device, local_time, coalesce(run_pulses, -1), coalesce(coast_down_pulses, -1),
     coalesce(coast_status, ''), occurrence);

-- One row per poll: live status from the home page, and proof the collector is alive.
CREATE TABLE IF NOT EXISTS device_status (
    id          bigserial   PRIMARY KEY,
    device      text        NOT NULL,
    polled_at   timestamptz NOT NULL DEFAULT now(),
    reachable   boolean     NOT NULL,
    power_on    boolean,                            -- "Machine power: ON/OFF"
    di4_total   int,                                -- the real DI4 count (the page's "zero" button is browser-only)
    new_rows    int         NOT NULL DEFAULT 0,
    error       text
);
CREATE INDEX IF NOT EXISTS device_status_lookup ON device_status (device, polled_at);
-- True when the DI4 pulse counter rose since the previous 3-second check (the machine is turning).
ALTER TABLE device_status ADD COLUMN IF NOT EXISTS moving boolean;


-- ---------- Views for the dashboard ----------

-- Each machine run: a STARTING paired with the event that follows it.
-- ended_by = 'STOPPING' for a normal run; NULL while still running; anything else is an
-- unmatched start (e.g. a STARTING with no STOPPING because power was lost).
CREATE OR REPLACE VIEW machine_runs AS
SELECT device,
       local_time                                   AS started_local,
       next_local                                   AS stopped_local,
       next_event                                   AS ended_by,
       CASE WHEN next_event = 'STOPPING'
            THEN extract(epoch FROM next_time - event_time) END AS run_seconds,
       local_time::date                             AS run_date
FROM (
    SELECT e.*,
           lead(event)      OVER w AS next_event,
           lead(event_time) OVER w AS next_time,
           lead(local_time) OVER w AS next_local
    FROM events e
    WHERE source = 'machine'
    WINDOW w AS (PARTITION BY device ORDER BY event_time, id)
) x
WHERE event = 'STARTING';

-- Power on/off periods. Any event containing "POWER ON" means on, "POWER OFF" means off.
CREATE OR REPLACE VIEW power_periods AS
SELECT device,
       local_time                                   AS from_local,
       lead(local_time) OVER w                      AS to_local,
       CASE WHEN event LIKE '%POWER ON'  THEN 'ON'
            WHEN event LIKE '%POWER OFF' THEN 'OFF' END AS state,
       event LIKE 'BOOT%'                           AS at_boot,
       extract(epoch FROM lead(event_time) OVER w - event_time) AS seconds
FROM events
WHERE source = 'power'
WINDOW w AS (PARTITION BY device ORDER BY event_time, id);

-- One row per device per day.
CREATE OR REPLACE VIEW daily_summary AS
WITH days AS (
    SELECT device, local_time::date AS day FROM events
    UNION SELECT device, local_time::date FROM di4_stops
)
SELECT d.device, d.day,
       (SELECT count(*) FROM machine_runs r
         WHERE r.device = d.device AND r.run_date = d.day)                         AS starts,
       (SELECT round(coalesce(sum(run_seconds), 0) / 60.0, 1) FROM machine_runs r
         WHERE r.device = d.device AND r.run_date = d.day)                         AS run_minutes,
       (SELECT count(*) FROM events e WHERE e.device = d.device AND e.source = 'counter'
           AND e.local_time::date = d.day)                                         AS counter_pulses,
       (SELECT count(*) FROM events e WHERE e.device = d.device AND e.source = 'power'
           AND e.event LIKE 'BOOT%' AND e.local_time::date = d.day)                AS reboots,
       (SELECT count(*) FROM di4_stops s WHERE s.device = d.device
           AND s.coast_status = 'COMPLETE' AND s.local_time::date = d.day)        AS di4_complete,
       (SELECT count(*) FROM di4_stops s WHERE s.device = d.device
           AND s.coast_status = 'INTERRUPTED' AND s.local_time::date = d.day)     AS di4_interrupted
FROM days d;

-- Latest known status per device (for "is it alive / is the machine on" tiles).
CREATE OR REPLACE VIEW latest_status AS
SELECT DISTINCT ON (device)
       device, polled_at, reachable, power_on, di4_total, error,
       (SELECT max(polled_at) FROM device_status s2
         WHERE s2.device = s.device AND s2.reachable)  AS last_seen_ok,
       moving
FROM device_status s
ORDER BY device, polled_at DESC;
