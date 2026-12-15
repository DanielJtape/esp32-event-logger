# IDENT 1 Production Dashboard

The dashboard reads the ESP32 event logger PostgreSQL database and updates every three seconds while the page is visible. The logger supplies movement from the DI4 counter and sends status updates independently of the start/stop logs. A completed run is assigned to the UK date and hour of its stop. Output is estimated at two rolls per completed run. Median and average roll time are calculated from machine cycle duration.

The machine traffic light uses logger movement, power and availability. Running is green, stopped with power on is amber, and powered off or unreachable is red. Stale or conflicting readings are amber and missing readings have no active light.

The production traffic light follows the daily roll target and optional same-day UK shift times. At or above the expected pace is green, up to 10% behind pace is amber, and further behind is red. A reached target is green and a missed target at shift end is red. Before the shift there is no pace signal. Without shift times the light is amber while the daily target is in progress. Expected pace is linear across the entered shift.

IDENT 1 target changes require the admin password. The server signs the target and saves it in a browser cookie for that display. Targets entered before admin protection need to be entered again. Shift times and the works order reference are saved in the browser. Operator, failed rolls and master-roll changes are saved separately for each UK production day. Output is the estimated daily total and failed rolls are logged separately.

Top Dog ranks today's estimated rolls from completed runs. Use **Start operator** to assign subsequent completions to that operator and **End session** to stop assigning them. Sessions are saved on the display where they were started. Completions outside a session are unassigned. Tied operators share a medal.

## Render web service

Place this directory on a dedicated Git branch. Set the Render web service root directory to `ident-1`, or leave it blank if this folder is the repository root.

- Runtime: Python
- Region: Frankfurt
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn --workers 1 --threads 4 --bind 0.0.0.0:$PORT app:app`
- Health check: `/healthz`
- `LOGGER_DATABASE_URL`: PostgreSQL connection URL for a SELECT-only role with access to `machine_runs`, `latest_status`, `daily_summary` and `events`. For a service in a separate Render workspace, use the database's external hostname with TLS verification and have the database owner permit the dashboard's outbound IPs. Dedicated outbound IPs allow a narrower allowlist where available.
- `DASHBOARD_USER`: Browser sign-in username. Defaults to `ident`.
- `DASHBOARD_PASSWORD`: Unique sign-in password, configured as a Render secret.
- `DASHBOARD_ADMIN_PASSWORD`: Separate password for changing the IDENT 1 daily target. Set it as a Render secret. Rotating it requires the target to be entered again.
- `LOGGER_DEVICE`: Optional. Defaults to `esp32-logger-1`.

After deployment, confirm an unsigned request to the main page returns 401. Sign in and compare the dashboard's output and last logger update with the database. The health check confirms the web process is running. The authenticated `/api/dashboard` endpoint confirms the database connection.

## Advanced dashboard

The same service serves the Advanced page at `/advanced` with the same login.
Its current status and history are filtered to the collector name `advanced`.
Set `ADVANCED_LOGGER_DEVICE` only if the Advanced collector uses a different name.
Advanced uses completed cycles for output and pace. Set `ADVANCED_ROLLS_PER_CYCLE`
to a positive integer once the roll yield is confirmed.
Targets and manual entries are saved separately for each machine in the browser.
