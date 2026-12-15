WITH clock AS (
  SELECT now() AS utc_now, (now() AT TIME ZONE 'Europe/London')::date AS day,
         %(device)s::text AS device
), completed AS (
  SELECT r.started_local, r.stopped_local, r.run_seconds
  FROM machine_runs r CROSS JOIN clock c
  WHERE r.device = c.device AND r.ended_by = 'STOPPING' AND r.run_seconds >= 0
    AND r.stopped_local >= c.day - 6 AND r.stopped_local < c.day + 1
), today AS (
  SELECT r.*, extract(epoch FROM (
           r.started_local - lag(r.stopped_local) OVER (ORDER BY r.stopped_local, r.started_local)
         )) AS gap_seconds
  FROM completed r CROSS JOIN clock c WHERE r.stopped_local >= c.day
), today_totals AS (
  SELECT count(*) AS cycles, sum(run_seconds)::float8 AS run_seconds,
         sum(greatest(gap_seconds, 0)) FILTER (WHERE gap_seconds IS NOT NULL)::float8 AS between_run_seconds,
         avg(run_seconds)::float8 AS mean_cycle,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY run_seconds) AS median_cycle
  FROM today
), by_day AS (
  SELECT stopped_local::date AS day, count(*) AS cycles
  FROM completed GROUP BY stopped_local::date
), by_hour AS (
  SELECT extract(hour FROM stopped_local)::integer AS hour, count(*) AS cycles
  FROM today GROUP BY 1
), report_days AS (
  SELECT c.day - days_ago AS day, days_ago,
         (c.day - days_ago)::timestamp AT TIME ZONE 'Europe/London' AS begins,
         (c.day - days_ago + 1)::timestamp AT TIME ZONE 'Europe/London' AS ends
  FROM clock c CROSS JOIN generate_series(0, 6) AS dates(days_ago)
), runtime_events AS (
  SELECT e.id, e.event_time, e.event
  FROM events e CROSS JOIN clock c
  WHERE e.device = c.device AND e.source = 'machine'
    AND e.event_time >= (c.day - 6)::timestamp AT TIME ZONE 'Europe/London'
    AND e.event_time <= c.utc_now
  UNION ALL
  (SELECT e.id, e.event_time, e.event
   FROM events e CROSS JOIN clock c
   WHERE e.device = c.device AND e.source = 'machine'
     AND e.event_time < (c.day - 6)::timestamp AT TIME ZONE 'Europe/London'
   ORDER BY e.event_time DESC, e.id DESC LIMIT 1)
), run_intervals AS (
  SELECT event, event_time AS started,
         lead(event) OVER sequence AS next_event,
         lead(event_time) OVER sequence AS stopped
  FROM runtime_events
  WINDOW sequence AS (ORDER BY event_time, id)
), daily_runtime AS (
  SELECT days.day,
         sum(extract(epoch FROM least(r.stopped, days.ends) - greatest(r.started, days.begins)))::bigint AS run_seconds
  FROM report_days days
  JOIN run_intervals r ON r.started < days.ends AND r.stopped > days.begins
  WHERE r.event = 'STARTING' AND r.next_event = 'STOPPING'
  GROUP BY days.day
)
SELECT jsonb_build_object(
  'device', c.device, 'day', c.day, 'as_of', c.utc_now,
  'totals', to_jsonb(t),
  'status', (
    SELECT jsonb_build_object('polled_at', s.polled_at, 'reachable', s.reachable,
      'power_on', s.power_on, 'moving', s.moving, 'last_seen_ok', s.last_seen_ok,
      'di4_total', s.di4_total)
    FROM latest_status s WHERE s.device = c.device
  ),
  'latest_event', (
    SELECT jsonb_build_object('event', e.event, 'at', e.event_time)
    FROM events e WHERE e.device = c.device AND e.source = 'machine'
    ORDER BY e.event_time DESC, e.id DESC LIMIT 1
  ),
  'runs', (
    SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.stopped_local DESC, r.started_local DESC), '[]')
    FROM (SELECT started_local, stopped_local, run_seconds
          FROM today ORDER BY stopped_local DESC, started_local DESC LIMIT 12) r
  ),
  'hourly', (
    SELECT jsonb_agg(coalesce(h.cycles, 0) ORDER BY hours.hour)
    FROM generate_series(0, 23) AS hours(hour) LEFT JOIN by_hour h USING (hour)
  ),
  'history', (
    SELECT jsonb_agg(
      jsonb_build_object('day', dates.day, 'cycles', coalesce(b.cycles, 0),
        'recorded', d.day IS NOT NULL OR b.day IS NOT NULL OR runtime.day IS NOT NULL,
        'run_seconds', coalesce(runtime.run_seconds, 0),
        'starts', d.starts, 'di3', d.counter_pulses,
        'di4_complete', d.di4_complete, 'di4_interrupted', d.di4_interrupted,
        'reboots', d.reboots) ORDER BY dates.days_ago
    )
    FROM report_days dates
    LEFT JOIN by_day b ON b.day = dates.day
    LEFT JOIN daily_runtime runtime ON runtime.day = dates.day
    LEFT JOIN daily_summary d ON d.day = dates.day AND d.device = c.device
  )
) AS dashboard
FROM clock c CROSS JOIN today_totals t
