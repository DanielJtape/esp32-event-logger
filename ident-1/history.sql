WITH matching AS (
  SELECT started_local, stopped_local, run_seconds
  FROM machine_runs
  WHERE device = %(device)s AND ended_by = 'STOPPING' AND run_seconds >= 0
    AND stopped_local >= %(start)s AND stopped_local < %(end)s
), totals AS (
  SELECT count(*) AS cycles, sum(run_seconds)::float8 AS run_seconds,
         avg(run_seconds)::float8 AS mean_cycle
  FROM matching
), page AS (
  SELECT * FROM matching
  ORDER BY stopped_local, started_local, run_seconds
  LIMIT %(limit)s OFFSET %(offset)s
)
SELECT jsonb_build_object(
  'totals', to_jsonb(totals),
  'runs', coalesce((
    SELECT jsonb_agg(to_jsonb(page) ORDER BY stopped_local, started_local, run_seconds) FROM page
  ), '[]'::jsonb)
)
FROM totals
