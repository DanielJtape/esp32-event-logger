# IDENT 1 Production Dashboard

The dashboard reads the ESP32 event logger PostgreSQL database and updates every three seconds while the page is visible. The logger supplies movement from the DI4 counter and sends status updates independently of the start/stop logs. A completed run is assigned to the UK date and hour of its stop. Output is estimated at two rolls per completed run. Median and average roll time are calculated from machine cycle duration.

Daily roll target and works order reference are saved in the browser for that display. The order reference is a display label. Output counts are for the entire UK production day.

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
- `LOGGER_DEVICE`: Optional. Defaults to `esp32-logger-1`.

After deployment, confirm an unsigned request to the main page returns 401. Sign in and compare the dashboard's output and last logger update with the database. The health check confirms the web process is running. The authenticated `/api/dashboard` endpoint confirms the database connection.
