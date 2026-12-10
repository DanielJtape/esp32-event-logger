#!/usr/bin/env python3
"""
ESP32 Event Logger collector.

Copies new rows from the logger's CSV downloads into a Postgres database.
It only ever READS from the logger: it never requests /clear.

How it polls (the full CSVs cost the ESP32 about 1.5 s per round, so they are not
fetched every few seconds):
  * every STATUS_SECONDS (default 3): fetch only the small home page (~150 ms);
  * when the home page shows a change (machine power, latest DI4 stop result), fetch
    the CSVs straight away -> stops and power changes arrive within seconds. The DI4
    count is a running pulse counter that changes constantly while the machine turns,
    so it is recorded but never treated as a change;
  * every SWEEP_SECONDS (default 30) fetch the CSVs anyway, to pick up what the home
    page doesn't show (machine starts, counter pulses);
  * "moving" = the DI4 pulse counter rose since the previous check, i.e. the machine is
    turning right now; it is stored the moment it flips, so the dashboard can show
    Running within seconds (machine STARTING events only arrive with the next sweep);
  * a status row is stored when anything changes, and at least every
    HEARTBEAT_SECONDS (default 60) so the dashboard can see the collector is alive.

Usage:
    python collector.py            # run forever
    python collector.py --once     # one full poll and exit (for testing)

Configuration comes from collector.ini next to this file (see collector.example.ini),
and any setting can be overridden by an environment variable of the same name.
"""
import configparser
import csv
import io
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

HERE = Path(__file__).resolve().parent

# The only paths this collector will ever request. /clear is deliberately absent.
FEEDS = {
    "machine": "/download",
    "power": "/power-download",
    "counter": "/counter-download",
    "di4": "/di4-download",
}
HOME = "/"
ALLOWED_PATHS = set(FEEDS.values()) | {HOME}

log = logging.getLogger("collector")


# ---------------------------------------------------------------- config

def load_config():
    ini = configparser.ConfigParser()
    ini.read(HERE / "collector.ini")
    section = ini["collector"] if ini.has_section("collector") else {}

    def get(name, default=None):
        return os.environ.get(name) or section.get(name.lower()) or default

    cfg = {
        "LOGGER_URL": get("LOGGER_URL", "http://10.10.44.212").rstrip("/"),
        "DEVICE_NAME": get("DEVICE_NAME", "esp32-logger-1"),
        "DATABASE_URL": get("DATABASE_URL"),
        "STATUS_SECONDS": max(1.0, float(get("STATUS_SECONDS", "3"))),
        "SWEEP_SECONDS": max(10.0, float(get("SWEEP_SECONDS", "30"))),
        "HEARTBEAT_SECONDS": max(10.0, float(get("HEARTBEAT_SECONDS", "60"))),
        "TIMEZONE": get("TIMEZONE", "Europe/London"),
        "DATE_FORMAT": get("DATE_FORMAT", "%d/%m/%Y %H:%M:%S"),
        "LOG_FILE": get("LOG_FILE", str(HERE / "collector.log")),
    }
    if not cfg["DATABASE_URL"]:
        sys.exit("DATABASE_URL is not set: put it in collector.ini or the environment.")
    cfg["TZ"] = ZoneInfo(cfg["TIMEZONE"])
    return cfg


# ---------------------------------------------------------------- talking to the ESP32

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects, so a redirect can't lead us to /clear."""
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def fetch(cfg, path, attempts=3, timeout=20):
    if path not in ALLOWED_PATHS:  # belt and braces
        raise ValueError(f"refusing to request {path!r}")
    url = cfg["LOGGER_URL"] + path
    last = None
    for i in range(attempts):
        try:
            with _opener.open(url, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
            if i + 1 < attempts:
                time.sleep(2 * (i + 1))  # the ESP32 handles one request at a time; back off
    raise ConnectionError(f"{url}: {last}")


# ---------------------------------------------------------------- parsing

def parse_csv(text, cfg):
    """Return (rows, bad_lines). Each row is the CSV dict plus local_time/event_time/occurrence."""
    rows, bad = [], 0
    seen = Counter()
    reader = csv.DictReader(io.StringIO(text.strip()))
    for raw in reader:
        if not raw or not any((v or "").strip() for v in raw.values()):
            continue
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        try:
            local = datetime.strptime(f"{row['Date']} {row['Time']}", cfg["DATE_FORMAT"])
        except (KeyError, ValueError):
            bad += 1
            log.warning("skipping unparseable line: %r", raw)
            continue
        # Identical rows in the same second are real, separate events: number them
        # so each gets its own key and re-polling the same CSV never duplicates them.
        key = tuple(sorted(row.items()))
        seen[key] += 1
        row["local_time"] = local
        row["event_time"] = local.replace(tzinfo=cfg["TZ"])
        row["occurrence"] = seen[key]
        rows.append(row)
    return rows, bad


def to_int(value):
    value = (value or "").strip()
    return int(value) if value.lstrip("-").isdigit() else None


def parse_home(html):
    """Return (power_on, di4_total, latest_stop_text) from the logger's home page."""
    power = re.search(r"Machine power:\s*(ON|OFF)", html, re.I)
    total = re.search(r"const\s+total\s*=\s*(\d+)", html)
    stop = re.search(r"latest stop\)\s*</strong>(.*?)</p>", html, re.I | re.S)
    return (
        None if not power else power.group(1).upper() == "ON",
        None if not total else int(total.group(1)),
        None if not stop else re.sub(r"<[^>]+>|\s+", " ", stop.group(1)).strip(),
    )


# ---------------------------------------------------------------- database

def ensure_schema(conn):
    conn.execute((HERE / "schema.sql").read_text())
    conn.commit()


def store_events(conn, device, source, rows):
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO events (device, source, local_time, event_time, event, occurrence)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            [(device, source, r["local_time"], r["event_time"], r.get("Event", ""), r["occurrence"])
             for r in rows],
        )
        return max(cur.rowcount, 0)


def store_di4(conn, device, rows):
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO di4_stops (device, local_time, event_time, run_pulses,
                                      coast_down_pulses, coast_status, occurrence)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            [(device, r["local_time"], r["event_time"], to_int(r.get("RunPulses")),
              to_int(r.get("CoastDownPulses")), r.get("CoastStatus") or None, r["occurrence"])
             for r in rows],
        )
        return max(cur.rowcount, 0)


# ---------------------------------------------------------------- polling

def sweep(cfg, conn):
    """Fetch all four CSVs and store any new rows. Returns (new_rows, errors)."""
    device = cfg["DEVICE_NAME"]
    new_rows, errors = 0, []
    for source, path in FEEDS.items():
        try:
            rows, bad = parse_csv(fetch(cfg, path), cfg)
            if bad:
                errors.append(f"{path}: {bad} unparseable line(s)")
            if source == "di4":
                n = store_di4(conn, device, rows)
            else:
                n = store_events(conn, device, source, rows)
            conn.commit()
            new_rows += n
            if n:
                log.info("%s: %d new of %d rows", path, n, len(rows))
        except psycopg.Error:
            conn.rollback()
            raise  # database trouble: let the main loop reconnect
        except Exception as e:
            errors.append(f"{path}: {e}")
    return new_rows, errors


class Poller:
    """Remembers what the last check saw, to decide when to sweep and when to store status."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.home = None          # (power_on, latest_stop_text) last seen; not the pulse counter
        self.last_sweep = None    # monotonic time of the last full sweep
        self.last_status = None   # (reachable, power_on, di4_total, error) last stored
        self.last_status_at = None
        self.prev_total = None    # DI4 pulse counter at the previous successful check

    def tick(self, conn, force_sweep=False):
        cfg, now = self.cfg, time.monotonic()
        errors, new_rows, reachable, home = [], 0, False, None
        try:
            # A quick check: one attempt with a short timeout, so an offline logger
            # doesn't stall the 3-second rhythm.
            home = parse_home(fetch(cfg, HOME, attempts=1, timeout=5))
            reachable = True
        except Exception as e:
            errors.append(f"home: {e}")

        if reachable:
            signature = (home[0], home[2])  # power + latest stop; di4_total changes constantly
            changed = self.home is not None and signature != self.home
            due = self.last_sweep is None or now - self.last_sweep >= cfg["SWEEP_SECONDS"]
            if changed or due or force_sweep:
                if changed:
                    log.info("logger status changed, fetching new rows")
                new_rows, sweep_errors = sweep(cfg, conn)
                errors += sweep_errors
                self.last_sweep = now
            self.home = signature

        power_on, di4_total = (home[0], home[1]) if home else (None, None)
        moving = None
        if di4_total is not None:
            if self.prev_total is not None:
                # A drop means the logger restarted and its counter reset: not "moving".
                moving = di4_total > self.prev_total
            self.prev_total = di4_total
        error = "; ".join(errors) or None
        # di4_total is stored with each row but its constant changes don't trigger one.
        status = (reachable, power_on, moving, error)
        if (status != self.last_status or new_rows or self.last_status_at is None
                or now - self.last_status_at >= cfg["HEARTBEAT_SECONDS"]):
            conn.execute(
                """INSERT INTO device_status (device, reachable, power_on, di4_total, moving, new_rows, error)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (cfg["DEVICE_NAME"], reachable, power_on, di4_total, moving, new_rows, error),
            )
            conn.commit()
            if error and status != self.last_status:
                log.warning(error)
            self.last_status, self.last_status_at = status, now
        return new_rows


# ---------------------------------------------------------------- main loop

def setup_logging(cfg):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers = [logging.StreamHandler()]
    try:
        handlers.append(RotatingFileHandler(cfg["LOG_FILE"], maxBytes=2_000_000, backupCount=3))
    except OSError:
        pass
    for h in handlers:
        h.setFormatter(fmt)
        log.addHandler(h)
    log.setLevel(logging.INFO)


def main():
    cfg = load_config()
    setup_logging(cfg)
    once = "--once" in sys.argv
    log.info("collector starting: %s -> database; status check every %ss, full sweep every %ss",
             cfg["LOGGER_URL"], cfg["STATUS_SECONDS"], cfg["SWEEP_SECONDS"])

    poller = Poller(cfg)
    conn = None
    while True:
        started = time.monotonic()
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(cfg["DATABASE_URL"], connect_timeout=15)
                ensure_schema(conn)
                log.info("connected to database")
            poller.tick(conn, force_sweep=once)
        except psycopg.Error as e:
            # Nothing is lost: the ESP32 still holds the rows, and the next
            # successful poll copies everything that was missed.
            log.error("database error, will retry: %s", e)
            try:
                if conn:
                    conn.close()
            except Exception:
                pass
            conn = None
        except Exception:
            log.exception("unexpected error, will retry")
        if once:
            break
        time.sleep(max(0.5, cfg["STATUS_SECONDS"] - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
