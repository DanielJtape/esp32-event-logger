"""
ESP32 Event Logger dashboard.

A small read-only web app over the collector's Postgres database:
  /              the dashboard page (static/index.html)
  /api/overview  status tiles, per-day series and recent events for a date range
  /api/timeline  one day's power periods, machine runs, reboots and DI4 stops
  /healthz       health check for Render (no login)

Every page and API call needs the login in DASHBOARD_USER / DASHBOARD_PASSWORD.
The database connection is read-only.
"""
import hmac
import logging
import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ["DATABASE_URL"]
USER = os.environ.get("DASHBOARD_USER", "jtape")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
TIMEZONE = os.environ.get("TIMEZONE", "Europe/London")
STATIC = Path(__file__).resolve().parent / "static"

# Show the connection pool's warnings (e.g. why it can't reach the database) in Render's logs.
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

app = Flask(__name__, static_folder=None)

# One connection pool per worker process, created on first use inside that process.
# Opening it at import time would let gunicorn's forked workers share the same SSL
# connections, which corrupts them ("decryption failed or bad record mac").
_pool, _pool_pid = None, None


def get_pool():
    global _pool, _pool_pid
    if _pool is None or _pool_pid != os.getpid():
        _pool_pid = os.getpid()
        _pool = ConnectionPool(
            DATABASE_URL,
            min_size=1,
            max_size=4,
            timeout=15,
            max_idle=300,
            check=ConnectionPool.check_connection,  # drop connections the server has closed
            open=True,
            kwargs={
                "options": "-c default_transaction_read_only=on",
                "row_factory": dict_row,
                "connect_timeout": 10,
            },
        )
    return _pool


# ---------------------------------------------------------------- login

@app.before_request
def require_login():
    if request.path == "/healthz":
        return None
    if not PASSWORD:
        return Response("DASHBOARD_PASSWORD is not set on the server.", 503)
    auth = request.authorization
    if (auth and auth.type == "basic"
            and hmac.compare_digest(auth.username or "", USER)
            and hmac.compare_digest(auth.password or "", PASSWORD)):
        return None
    return Response("Login required.", 401,
                    {"WWW-Authenticate": 'Basic realm="ESP32 dashboard", charset="UTF-8"'})


@app.after_request
def no_cache(resp):
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


# ---------------------------------------------------------------- helpers

def query(sql, params=None):
    with get_pool().connection() as conn:
        return conn.execute(sql, params or {}).fetchall()


def jsonable(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def clean(rows):
    return [{k: jsonable(v) for k, v in r.items()} for r in rows]


def local_today():
    return query("SELECT (now() AT TIME ZONE %(tz)s)::date AS d", {"tz": TIMEZONE})[0]["d"]


def pick_device():
    # device_status gets a row at least once a minute from every running collector.
    devices = [r["device"] for r in query(
        "SELECT DISTINCT device FROM device_status WHERE polled_at > now() - interval '30 days' ORDER BY 1")
    ] or [r["device"] for r in query("SELECT DISTINCT device FROM events ORDER BY 1")]
    wanted = request.args.get("device")
    return (wanted if wanted in devices else (devices[0] if devices else None)), devices


# ---------------------------------------------------------------- routes

@app.get("/healthz")
def healthz():
    query("SELECT 1")
    return "ok"


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/api/overview")
def overview():
    days = max(1, min(int(request.args.get("days", 7)), 366))
    device, devices = pick_device()
    today = local_today()
    start = today - timedelta(days=days - 1)
    p = {"dev": device, "start": start, "end": today, "tz": TIMEZONE}

    status = query("""
        SELECT polled_at, reachable, power_on, di4_total, error, last_seen_ok,
               (SELECT count(*) FROM device_status s
                 WHERE s.device = %(dev)s AND s.polled_at > now() - interval '1 hour') AS polls_last_hour,
               (SELECT count(*) FROM device_status s
                 WHERE s.device = %(dev)s AND s.polled_at > now() - interval '1 hour'
                   AND NOT s.reachable) AS failed_last_hour
        FROM latest_status WHERE device = %(dev)s""", p)

    machine = query("""
        SELECT e.event, e.local_time AS since_local,
               extract(epoch FROM now() - e.event_time) AS seconds,
               (SELECT power_on FROM latest_status WHERE device = %(dev)s) AS power_on
          FROM events e
         WHERE e.device = %(dev)s AND e.source = 'machine'
         ORDER BY e.event_time DESC, e.id DESC
         LIMIT 1""", p)

    daily = query("""
        WITH d AS (SELECT generate_series(%(start)s::date, %(end)s::date, interval '1 day')::date AS day)
        SELECT d.day,
               coalesce(r.starts, 0)       AS starts,
               coalesce(r.run_seconds, 0)  AS run_seconds,
               coalesce(e.counter, 0)      AS counter_pulses,
               coalesce(e.reboots, 0)      AS reboots,
               coalesce(s.complete, 0)     AS di4_complete,
               coalesce(s.interrupted, 0)  AS di4_interrupted
        FROM d
        LEFT JOIN (SELECT run_date AS day, count(*) AS starts,
                          coalesce(sum(run_seconds), 0) AS run_seconds
                     FROM machine_runs
                    WHERE device = %(dev)s AND run_date BETWEEN %(start)s AND %(end)s
                    GROUP BY 1) r USING (day)
        LEFT JOIN (SELECT local_time::date AS day,
                          count(*) FILTER (WHERE source = 'counter') AS counter,
                          count(*) FILTER (WHERE source = 'power' AND event LIKE 'BOOT%%') AS reboots
                     FROM events
                    WHERE device = %(dev)s AND local_time >= %(start)s
                      AND local_time < %(end)s::date + 1
                    GROUP BY 1) e USING (day)
        LEFT JOIN (SELECT local_time::date AS day,
                          count(*) FILTER (WHERE coast_status = 'COMPLETE')    AS complete,
                          count(*) FILTER (WHERE coast_status = 'INTERRUPTED') AS interrupted
                     FROM di4_stops
                    WHERE device = %(dev)s AND local_time >= %(start)s
                      AND local_time < %(end)s::date + 1
                    GROUP BY 1) s USING (day)
        ORDER BY d.day""", p)

    recent = query("""
        SELECT * FROM (
            SELECT local_time, source, event AS detail, id FROM events
             WHERE device = %(dev)s AND local_time >= %(start)s
            UNION ALL
            SELECT local_time, 'di4',
                   coast_status || ' · run ' || coalesce(run_pulses::text, '–')
                   || ' · coast ' || coalesce(coast_down_pulses::text, '–'), id
              FROM di4_stops
             WHERE device = %(dev)s AND local_time >= %(start)s
        ) x ORDER BY local_time DESC, id DESC LIMIT 200""", p)

    return jsonify({
        "device": device, "devices": devices, "timezone": TIMEZONE,
        "today": today.isoformat(), "start": start.isoformat(), "days": days,
        "status": clean(status)[0] if status else None,
        "machine": clean(machine)[0] if machine else None,
        "daily": clean(daily),
        "recent": clean(recent),
    })


@app.get("/api/live")
def live():
    """Small and cheap, polled every few seconds: logger status and whether the machine is turning."""
    device, _ = pick_device()
    p = {"dev": device}
    # to_jsonb(s) so this works whether or not the collector has added newer columns (e.g. moving).
    latest = query("""
        SELECT to_jsonb(s) AS j FROM device_status s
         WHERE device = %(dev)s ORDER BY polled_at DESC LIMIT 1""", p)
    status = latest[0]["j"] if latest else None
    moving_since = None
    if status:
        ok = query("""SELECT polled_at FROM device_status WHERE device = %(dev)s AND reachable
                       ORDER BY polled_at DESC LIMIT 1""", p)
        status["last_seen_ok"] = ok[0]["polled_at"] if ok else None
        if status.get("moving") is not None:
            # When the current moving / not-moving spell began.
            p["m"] = status["moving"]
            moving_since = query("""
                SELECT min(polled_at) AS since FROM device_status
                 WHERE device = %(dev)s AND polled_at > coalesce(
                       (SELECT max(polled_at) FROM device_status
                         WHERE device = %(dev)s AND moving IS DISTINCT FROM %(m)s), '-infinity')""",
                p)[0]["since"]
    machine = query("""
        SELECT event, local_time AS since_local, extract(epoch FROM now() - event_time) AS seconds
          FROM events WHERE device = %(dev)s AND source = 'machine'
         ORDER BY event_time DESC, id DESC LIMIT 1""", p)
    return jsonify({
        "device": device,
        "status": {k: jsonable(v) for k, v in status.items()} if status else None,
        "moving_since": jsonable(moving_since),
        "machine": clean(machine)[0] if machine else None,
    })


@app.get("/api/timeline")
def timeline():
    device, _ = pick_device()
    try:
        day = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        day = local_today()
    p = {"dev": device, "day": day, "tz": TIMEZONE}

    power = query("""
        SELECT from_local, coalesce(to_local, now() AT TIME ZONE %(tz)s) AS to_local,
               to_local IS NULL AS ongoing, state, at_boot
          FROM power_periods
         WHERE device = %(dev)s AND from_local < %(day)s::date + 1
           AND coalesce(to_local, now() AT TIME ZONE %(tz)s) > %(day)s::date
         ORDER BY from_local""", p)
    runs = query("""
        SELECT started_local, stopped_local, ended_by, run_seconds
          FROM machine_runs
         WHERE device = %(dev)s AND started_local < %(day)s::date + 1
           AND coalesce(stopped_local, now() AT TIME ZONE %(tz)s) >= %(day)s::date
         ORDER BY started_local""", p)
    boots = query("""
        SELECT local_time, event FROM events
         WHERE device = %(dev)s AND source = 'power' AND event LIKE 'BOOT%%'
           AND local_time::date = %(day)s ORDER BY local_time""", p)
    di4 = query("""
        SELECT local_time, run_pulses, coast_down_pulses, coast_status FROM di4_stops
         WHERE device = %(dev)s AND local_time::date = %(day)s ORDER BY local_time""", p)
    counter = query("""
        SELECT local_time FROM events
         WHERE device = %(dev)s AND source = 'counter' AND local_time::date = %(day)s
         ORDER BY local_time""", p)

    return jsonify({
        "device": device, "date": day.isoformat(),
        "power": clean(power), "runs": clean(runs), "boots": clean(boots),
        "di4": clean(di4), "counter": clean(counter),
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), debug=False)
