#!/usr/bin/env python3
"""
ESP32 Event Logger collector.

Polls the logger's CSV downloads and copies any new rows into a Postgres database.
It only ever READS from the logger: it never requests /clear.

Usage:
    python collector.py            # poll forever (every POLL_SECONDS)
    python collector.py --once     # poll once and exit (for testing / Task Scheduler)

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
        "POLL_SECONDS": int(get("POLL_SECONDS", "60")),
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


def fetch(cfg, path, attempts=3):
    if path not in ALLOWED_PATHS:  # belt and braces
        raise ValueError(f"refusing to request {path!r}")
    url = cfg["LOGGER_URL"] + path
    last = None
    for i in range(attempts):
        try:
            with _opener.open(url, timeout=20) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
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
    power = re.search(r"Machine power:\s*(ON|OFF)", html, re.I)
    total = re.search(r"const\s+total\s*=\s*(\d+)", html)
    return (
        None if not power else power.group(1).upper() == "ON",
        None if not total else int(total.group(1)),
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


# ---------------------------------------------------------------- one poll

def poll_once(cfg, conn):
    device = cfg["DEVICE_NAME"]
    new_rows, errors = 0, []
    power_on = di4_total = None
    reachable = False

    try:
        power_on, di4_total = parse_home(fetch(cfg, HOME))
        reachable = True
    except Exception as e:
        errors.append(f"home: {e}")

    if reachable:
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

    conn.execute(
        """INSERT INTO device_status (device, reachable, power_on, di4_total, new_rows, error)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (device, reachable, power_on, di4_total, new_rows, "; ".join(errors) or None),
    )
    conn.commit()
    for e in errors:
        log.warning(e)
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
    log.info("collector starting: %s -> database, every %ss", cfg["LOGGER_URL"], cfg["POLL_SECONDS"])

    conn = None
    while True:
        started = time.monotonic()
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(cfg["DATABASE_URL"], connect_timeout=15)
                ensure_schema(conn)
                log.info("connected to database")
            poll_once(cfg, conn)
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
        time.sleep(max(1, cfg["POLL_SECONDS"] - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
