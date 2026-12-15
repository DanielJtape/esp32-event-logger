WITH bounds AS (
  SELECT date_trunc('day', now() AT TIME ZONE 'Europe/London')
         AT TIME ZONE 'Europe/London' AS day_start
), recent_events AS (
  SELECT id, event_time, event
  FROM events CROSS JOIN bounds
  WHERE device = %(device)s AND source = 'machine'
    AND event_time >= day_start AND event_time <= now()
  UNION ALL
  (SELECT id, event_time, event
   FROM events CROSS JOIN bounds
   WHERE device = %(device)s AND source = 'machine' AND event_time < day_start
   ORDER BY event_time DESC, id DESC LIMIT 1)
), sequence AS (
  SELECT event_time, event, lag(event) OVER (ORDER BY event_time, id) AS previous_event
  FROM recent_events
), shifts AS (
  SELECT name, started, lead(started, 1, now()) OVER (ORDER BY started) AS ended
  FROM jsonb_to_recordset(%(shifts)s::jsonb) AS logged(name text, started timestamptz)
), output AS (
  SELECT name, count(*) AS cycles
  FROM sequence CROSS JOIN bounds
  JOIN shifts ON event_time >= started AND event_time < ended
  WHERE event_time >= day_start AND event = 'STOPPING' AND previous_event = 'STARTING'
    AND name <> ''
  GROUP BY name
), podium AS (
  SELECT name, cycles, dense_rank() OVER (ORDER BY cycles DESC) AS place
  FROM output
)
SELECT coalesce(jsonb_agg(to_jsonb(podium) ORDER BY place, name), '[]'::jsonb)
FROM podium WHERE place <= 3
