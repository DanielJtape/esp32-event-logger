# ESP32 Event Logger: collector and dashboard

```
ESP32 (10.10.44.212) ◀─ every 60 s ─ collector (PC on the office network) ─▶ Render Postgres ◀─ dashboard (Render web service)
```

| Folder | What it is |
|---|---|
| [`collector/`](collector/README.md) | Python script on an office PC that copies new rows from the logger's CSVs into Postgres. Read-only towards the logger; never calls `/clear`. |
| [`dashboard/`](dashboard/) | Flask web app on Render showing live status, per-day charts, a day timeline and the event log. Password-protected; read-only database connection. |
| [`mcp/`](mcp/README.md) | AI data connector (remote MCP server) so ChatGPT, Claude and Microsoft 365 Copilot can query the data read-only; each person signs in with Microsoft 365. |
| `render.yaml` | Render Blueprint for the dashboard and the connector (project `ESP32-EVENT-LOGGER`). |

## Dashboard

- **Login:** user `jtape`, password in Render → `esp32-event-dashboard` → Environment → `DASHBOARD_PASSWORD`.
- **Shows:** logger online/offline, machine power, starts, run time, DI4 stops (complete / interrupted),
  ESP32 reboots; per-day charts for 1/7/30/90 days; a 24-hour timeline for any day; the latest 200 events.
- Refreshes every minute. Times are the logger's own local time (`TIMEZONE`, default Europe/London).

Run locally:

```bash
cd dashboard
pip install -r requirements.txt
DATABASE_URL=postgresql://... DASHBOARD_PASSWORD=choose-one python app.py   # http://localhost:8000
```

## Database

Render Postgres `esp32-event-logger-db` (Frankfurt). The collector creates the tables and views from
[`collector/schema.sql`](collector/schema.sql) on start-up. External access is limited by the
database's IP allow list (office IP plus Render's query tool).
