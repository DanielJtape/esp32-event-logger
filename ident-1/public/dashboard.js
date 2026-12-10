const field = (id) => document.getElementById(id);
const uk = "Europe/London";
const refreshMs = 3000;
const rollsPerCycle = 2;
const format = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
const time = new Intl.DateTimeFormat("en-GB", { timeZone: uk, timeStyle: "medium" });
const date = new Intl.DateTimeFormat("en-GB", { timeZone: uk, day: "numeric", month: "short" });
const fullDate = new Intl.DateTimeFormat("en-GB", { timeZone: uk, dateStyle: "full" });
const hourOfDay = new Intl.DateTimeFormat("en-GB", { timeZone: uk, hour: "2-digit", hourCycle: "h23" });
let snapshot;
let tableVersion;
let chartVersion;

function put(id, value) {
  if (field(id).textContent !== value) field(id).textContent = value;
}

function tone(id, value) {
  field(id).dataset.tone = value;
}

function display(value, suffix = "") {
  return value == null ? "—" : format.format(value) + suffix;
}

function pollTime(stamp) {
  return stamp ? time.format(new Date(stamp)) : "—";
}

function machineState(state, age) {
  if (!state) return ["No logger data", "neutral"];
  if (!state.reachable) return ["Logger offline", "red"];
  if (age > 125000) return ["Logger data stale", "amber"];
  if (state.moving && state.power_on === false) return ["Check signals", "amber"];
  if (state.moving) return ["Running", "green"];
  if (state.power_on === false) return ["Powered off", "red"];
  if (state.moving === false && state.power_on) return ["Stopped", "amber"];
  return ["State unknown", "neutral"];
}

function showTarget() {
  const target = field("target").valueAsNumber;
  const configured = Number.isInteger(target) && target > 0 && target <= 9999999;
  const progress = field("target-progress");
  progress.hidden = !configured || !snapshot;
  if (!configured || !snapshot) {
    put("target-status", configured ? "Waiting for output" : "Set daily target");
    put("target-detail", "Two rolls per completed run");
    tone("target-status", "neutral");
    return;
  }

  const rolls = snapshot.totals.cycles * rollsPerCycle;
  const met = rolls >= target;
  progress.max = target;
  progress.value = rolls;
  put("target-status", met ? "Target reached" : "In progress");
  tone("target-status", met ? "green" : "amber");
  const remaining = met ? "" : " · " + display(target - rolls) + " to go";
  put("target-detail", display(rolls) + " / " + display(target) + " rolls" + remaining);
}

function makeRows(id, values, columns, emptyText) {
  const rows = values.length ? values : [[emptyText]];
  field(id).replaceChildren(...rows.map((values) => {
    const row = document.createElement("tr");
    for (const value of values) row.insertCell().textContent = value;
    if (values.length === 1) row.cells[0].colSpan = columns;
    return row;
  }));
}

function showChart(data) {
  const currentHour = Number(hourOfDay.format(new Date(data.as_of)));
  const version = JSON.stringify([data.hourly, currentHour]);
  if (version === chartVersion) return;
  chartVersion = version;
  const counts = data.hourly.map((cycles) => cycles * rollsPerCycle);
  const maximum = Math.max(1, ...counts);
  field("hourly").replaceChildren(...counts.map((rolls, hour) => {
    const column = document.createElement("div");
    const label = String(hour).padStart(2, "0");
    const title = label + ":00 · " + display(rolls) + " rolls";
    const meter = document.createElement("meter");
    meter.max = maximum;
    meter.value = rolls;
    meter.setAttribute("aria-label", title);
    column.className = "hour";
    column.title = title;
    column.dataset.current = hour === currentHour;
    const text = document.createElement("span");
    text.textContent = label;
    column.append(meter, text);
    return column;
  }));
  put("hourly-scale", "Peak hour · " + display(Math.max(...counts)) + " rolls");
}

function showTables(data) {
  const version = JSON.stringify([data.day, data.runs, data.history]);
  if (version === tableVersion) return;
  tableVersion = version;
  makeRows("runs", data.runs.map((run) => [
    run.stopped_local.slice(11, 19),
    display(run.run_seconds, " s"),
    display(run.run_seconds / rollsPerCycle, " s"),
  ]), 3, "No completed runs today");
  makeRows("history", data.history.map((day) => [
    date.format(new Date(day.day + "T12:00:00Z")),
    day.recorded ? display(day.cycles * rollsPerCycle) : "—",
    display(day.di3),
    display(day.di4_complete),
    display(day.di4_interrupted),
    display(day.reboots),
  ]), 6, "No days recorded");
}

function render(data) {
  snapshot = data;
  const { status, latest_event: event, totals } = data;
  const age = status ? Date.parse(data.as_of) - Date.parse(status.polled_at) : Infinity;
  const [state, signal] = machineState(status, age);
  put("report-date", fullDate.format(new Date(data.day + "T12:00:00Z")) + " · UK time");
  put("machine-state", state);
  tone("machine", signal);
  if (status?.reachable && age <= 125000) {
    put("connection-text", "Logger connected");
    tone("connection", "green");
  } else {
    put("connection-text", state);
    tone("connection", signal);
  }
  put("device", data.device);
  put("power", status?.power_on == null ? "—" : status.power_on ? "On" : "Off");
  put("event", event ? event.event + " · " + pollTime(event.at) : "—");
  put("poll-time", pollTime(status?.polled_at));
  put("rolls", display(totals.cycles * rollsPerCycle));
  put("cycles", display(totals.cycles));
  put("median", display(totals.median_cycle == null ? null : totals.median_cycle / rollsPerCycle, " s"));
  put("mean", display(totals.mean_cycle == null ? null : totals.mean_cycle / rollsPerCycle, " s"));
  put("runtime", display(totals.run_seconds == null ? null : totals.run_seconds / 60, " min"));
  put("refresh-note", "Dashboard checked " + pollTime(data.as_of) + " · refresh every 3 s");
  showTarget();
  showChart(data);
  showTables(data);
}

function remember(id) {
  const key = "jtape-ident-1:" + id;
  const input = field(id);
  try {
    input.value = localStorage.getItem(key) || "";
  } catch {
    document.querySelector(".settings-caption").textContent = "Display settings last until reload";
  }
  input.addEventListener("input", () => {
    try {
      localStorage.setItem(key, input.value);
    } catch {
      document.querySelector(".settings-caption").textContent = "Display settings last until reload";
    }
    showTarget();
  });
}

let busy = false;
async function refresh() {
  if (busy || document.hidden) return;
  busy = true;
  try {
    const response = await fetch("/api/dashboard", { cache: "no-store", signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw new Error("Dashboard data unavailable");
    render(await response.json());
  } catch {
    put("connection-text", "Data connection interrupted");
    put("machine-state", "Live state unavailable");
    tone("connection", "red");
    tone("machine", "neutral");
    put("refresh-note", snapshot ? "Showing data as of " + pollTime(snapshot.as_of) : "Waiting for database connection");
  } finally {
    busy = false;
  }
}

remember("works-order");
remember("target");
refresh();
window.setInterval(refresh, refreshMs);
document.addEventListener("visibilitychange", refresh);
