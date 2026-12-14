# ESP32 Event Logger → Postgres collector

Watches the ESP32 Event Logger and copies new rows from its CSV downloads into a Postgres
database:

- **every 3 s** it checks the logger's small home page (about 150 ms of ESP32 time);
- **when that page changes** (machine power, latest DI4 stop, DI4 count) it downloads the CSVs
  straight away, so stops, DI4 results and power changes arrive within a few seconds;
- **every 30 s** it downloads the CSVs anyway, to pick up machine starts and counter pulses,
  which the home page doesn't show;
- it stores a status row whenever something changes, and at least once a minute.

The full CSV download costs the ESP32 about 1.5 s and grows with the log, which is why it isn't
done every few seconds. True sub-second updates need a firmware change (the ESP32 pushing
events, or a tiny "row counts" status page). A dashboard (Power BI, Grafana, Metabase…)
then reads from the database.

```
ESP32 (10.10.44.212) ◀─ every 60 s ─ collector (a PC on that network) ─▶ Postgres (cloud) ◀─ dashboard
```

**It only reads from the logger.** It requests `/`, `/download`, `/power-download`,
`/counter-download` and `/di4-download`, refuses any other path, and never follows redirects.
It never calls `/clear`.

## What gets stored

| Table / view | What it holds |
|---|---|
| `events` | Every row of the machine (`STARTING`/`STOPPING`), power and counter CSVs, tagged by `source` |
| `di4_stops` | Every row of the DI4 CSV: run pulses, coast-down pulses, COMPLETE/INTERRUPTED |
| `device_status` | One row per change (and at least one a minute): logger reachable, machine power ON/OFF, the real DI4 total |
| `machine_runs` (view) | Each STARTING paired with its STOPPING, with run length in seconds |
| `power_periods` (view) | On/off periods with durations; `at_boot` marks rows logged at a reboot |
| `daily_summary` (view) | Per day: starts, run minutes, counter pulses, reboots, DI4 complete/interrupted |
| `latest_status` (view) | Current status and when the logger was last reached successfully |

Each table keeps `local_time` (the time exactly as the ESP32 logged it) and `event_time`
(the same instant, time-zone aware).

**Duplicates:** the logger has no event IDs, so a row is identified by its time, values and
position among identical rows in the same second. Re-reading the same CSV never adds a row twice,
and two genuinely identical events in one second are both kept.

**Outages:** if the logger or the internet is down, the collector logs it and retries. The ESP32
still holds the rows, so the next successful poll catches up. Rows are lost only if the logger
drops them (memory full, or someone presses CLEAR ALL EVENTS) before they are collected.

## Install on a Windows PC on the logger's network

Requirements: Python 3.9 or newer (from python.org, with the `py` launcher). The PC must stay on.

1. Copy this folder to the PC, e.g. `C:\esp32-collector`.
2. Copy `collector.example.ini` to `collector.ini` and fill in `database_url` and `timezone`.
3. Open PowerShell **as Administrator** in that folder and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
   ```
   This runs one test poll, then installs a scheduled task, "ESP32 Event Collector", which starts
   at boot and restarts itself if it stops.

Check `collector.log` in the folder for progress. To stop it:
`Stop-ScheduledTask "ESP32 Event Collector"`. To remove it:
`Unregister-ScheduledTask "ESP32 Event Collector"`.

### Advanced collector on the same Windows PC

Copy the collector into a separate folder, for example `C:\esp32-collector-advanced`.
In that folder's `collector.ini`, set `logger_url` to the Advanced Waveshare's LAN address,
`device_name` to `advanced`, and `database_url` to the same logger database.
The Advanced firmware needs to serve the logger CSV endpoints described above.
Run the installer from the Advanced folder with its own task name:

```powershell
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -TaskName "ESP32 Event Collector - Advanced"
```

Check the new folder's `collector.log` for a successful pull from the Advanced device.

## Run by hand (any OS)

```bash
pip install -r requirements.txt
python collector.py --once   # one poll
python collector.py          # poll forever
```

Any setting in `collector.ini` can also be given as an environment variable
(`DATABASE_URL`, `LOGGER_URL`, `DEVICE_NAME`, `STATUS_SECONDS`, `SWEEP_SECONDS`,
`HEARTBEAT_SECONDS`, `TIMEZONE`). The old `poll_seconds` setting is no longer used.

## Connecting Power BI

Get Data → PostgreSQL database → server `HOST:5432`, database `DBNAME`, then the user and password
from the connection string. Start from the `daily_summary`, `machine_runs`, `power_periods` and
`latest_status` views.
