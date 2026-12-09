# ESP32 data connector (for ChatGPT, Claude and Microsoft 365 Copilot)

A remote MCP server that lets AI assistants answer questions about the ESP32 Event Logger
data, e.g. *"How many starts and how much run time did we have each day last week?"* or
*"Which hours had the most interrupted DI4 stops?"*.

- **Each person signs in with their own Microsoft 365 account.** Only accounts in your
  organisation's Entra tenant can sign in; you can narrow that to a group (step 6 below).
- **Read-only.** Queries run as the `esp32_reader` database role, which can only `SELECT`
  from the logger's tables and views, inside a read-only transaction, with a 10-second
  time limit and at most 2,000 rows per answer.
- **Audited.** Every tool call is written to the service log with the user's name and the SQL.

**Server URL for every AI tool:** `https://esp32-data.jtape.com/mcp`

The connector lives on the company domain (a CNAME to `esp32-data-mcp-8g9q.onrender.com`).
Don't use the onrender.com address for sign-in: Chrome's Safe Browsing flags Microsoft
sign-ins that return to a shared hosting domain as possible phishing.

## Tools the AI gets

| Tool | What it does |
|---|---|
| `describe_data` | Lists tables/views, every column and what it means, row counts, date range |
| `daily_summary` | Per day: starts, run minutes, counter pulses, reboots, DI4 complete/interrupted |
| `machine_runs` | Individual runs with start, stop and length |
| `current_status` | Logger online?, machine power, today's totals |
| `run_sql` | Any single read-only PostgreSQL `SELECT` / `WITH` query |

---

## One-time setup (Microsoft Entra admin, about 10 minutes)

Go to **https://entra.microsoft.com → Identity → Applications → App registrations → New registration**.

1. **Register**
   - Name: `ESP32 Data Connector`
   - Supported account types: **Accounts in this organizational directory only (Single tenant)**
   - Redirect URI: platform **Web**, URI `https://esp32-data.jtape.com/auth/callback`
   - Click **Register**. From the **Overview** page copy the **Application (client) ID** and
     **Directory (tenant) ID**.
2. **Client secret:** *Certificates & secrets → Client secrets → New client secret*
   (e.g. 24 months). Copy the **Value** straight away; it is shown only once.
3. **Expose an API:** *Expose an API → Application ID URI → Add* (accept `api://<client-id>`),
   then **Add a scope**:
   - Scope name: `read`
   - Who can consent: **Admins and users**
   - Admin consent display name: `Read ESP32 logger data`
   - Admin consent description: `Lets AI assistants read the ESP32 Event Logger data on your behalf.`
   - State: **Enabled**
4. **Token version:** *Manifest* → set `"requestedAccessTokenVersion": 2`
   (inside the `api` section) → **Save**.
5. **Consent (if your tenant blocks user consent):** *API permissions → Grant admin consent for <your org>*.
6. **Optional, limit who can use it:** *Enterprise applications → ESP32 Data Connector →
   Properties → Assignment required? = Yes → Save*, then *Users and groups → Add user/group*.
7. **Give the values to the connector:** Render → `esp32-data-mcp` service → **Environment** →
   add `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` → **Save, rebuild and deploy**.

Until step 7 is done, `https://esp32-data.jtape.com/mcp` answers with a message listing what is
missing and the exact redirect URI to register.

When the client secret expires, create a new one (step 2) and update `AZURE_CLIENT_SECRET`.

---

## Connecting each AI tool

People do this once each; the first time they use it they are sent to the Microsoft
sign-in page, then a consent page, and then back to their AI tool.

### Claude (claude.ai, Desktop, mobile)
*Settings → Connectors → Add custom connector* → name `ESP32 data`, URL `https://esp32-data.jtape.com/mcp`
→ **Add** → **Connect**. On Team/Enterprise plans an owner adds it once under
*Organization settings → Connectors* and members then just click **Connect**.

### ChatGPT
Add a custom MCP server / connector with URL `https://esp32-data.jtape.com/mcp` and
authentication **OAuth**. On Business/Enterprise workspaces an admin may need to allow
custom connectors first. (OpenAI moves this setting around; see their current
"Add custom MCP server" guide.)

### Microsoft 365 Copilot (via Copilot Studio)
One person builds an agent and shares it:
1. https://copilotstudio.microsoft.com → **Create agent** (e.g. "ESP32 machine data"),
   with instructions such as *"Answer questions about the ESP32 machine logger. Call
   describe_data first, then use the other tools."*
2. **Tools → Add a tool → New tool → Model Context Protocol**
   - Server name `ESP32 data`, Server URL `https://esp32-data.jtape.com/mcp`
   - Authentication **OAuth 2.0** → type **Dynamic discovery** → **Create**
3. Create the connection (sign in when asked) and **Add to agent**.
4. **Publish** to *Microsoft 365 Copilot / Teams*, then share the agent with colleagues.
   Each person signs in with their own account the first time they use it.

---

## Operating notes

- **Who used it:** Render → `esp32-data-mcp` → Logs, search `audit`.
- **Revoke someone:** remove them from the group in step 6, or disable their account. Tokens
  this connector issues expire, and refreshes go back to Microsoft, so access stops promptly.
- **Secrets:** `READER_PASSWORD`, `JWT_SIGNING_KEY` and `STORAGE_ENCRYPTION_KEY` are generated
  by Render. Changing `JWT_SIGNING_KEY` or `STORAGE_ENCRYPTION_KEY` signs everyone out.
- **Local testing** (no sign-in, never on Render):
  `ALLOW_NO_AUTH_FOR_LOCAL_TESTING=1 DATABASE_URL=... READER_PASSWORD=x python server.py`
