const field = (id) => document.getElementById(id);
const uk = "Europe/London";
const refreshMs = 3000;
const { machine } = document.body.dataset;
const rollsPerCycle = Number(document.body.dataset.rollsPerCycle);
const unitsPerCycle = rollsPerCycle || 1;
const unit = rollsPerCycle ? "roll" : "cycle";
const api = machine === "advanced" ? "/advanced/api/" : "/api/";
const format = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 1 });
const time = new Intl.DateTimeFormat("en-GB", { timeZone: uk, timeStyle: "medium" });
const date = new Intl.DateTimeFormat("en-GB", { timeZone: uk, day: "numeric", month: "short" });
const fullDate = new Intl.DateTimeFormat("en-GB", { timeZone: uk, dateStyle: "full" });
const hourOfDay = new Intl.DateTimeFormat("en-GB", { timeZone: uk, hour: "2-digit", hourCycle: "h23" });
const ukDay = new Intl.DateTimeFormat("en-CA", { timeZone: uk, dateStyle: "short" });
const ukMinute = new Intl.DateTimeFormat("en-GB", { timeZone: uk, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dailyFields = ["operator", "failed-rolls", "master-roll-changes"];
let logDay = ukDay.format(new Date());
let snapshot;
let tableVersion;
let chartVersion;
let feedCurrent = false;
let hasLoggerData = false;
let approvedTarget = null;

function put(id, value) {
  if (field(id).textContent !== value) field(id).textContent = value;
}

function tone(id, value) {
  field(id).dataset.tone = value;
  if (machine !== "ident-1" || id !== "production") return;
  if (value === "neutral") delete document.body.dataset.screenTone;
  else document.body.dataset.screenTone = value;
}

function display(value, suffix = "") {
  return value == null ? "—" : format.format(value) + suffix;
}

function displayRunTime(seconds) {
  if (seconds == null) return "—";
  if (seconds > 0 && seconds < 60) return "< 1 min";
  const minutes = Math.floor(seconds / 60);
  return Math.floor(minutes / 60) + " h " + minutes % 60 + " min";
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

function minuteOfDay(value) {
  const [hours, minutes] = value.split(":").map(Number);
  return hours * 60 + minutes;
}

function pace(rolls, target) {
  if (rolls >= target) return ["Target reached", "green", ""];

  const start = minuteOfDay(field("shift-start").value);
  const end = minuteOfDay(field("shift-end").value);
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    return ["In progress", "amber", "Enter shift times to track pace"];
  }
  if (end <= start) return ["Check shift times", "neutral", "Shift must start and end on the same day"];

  const current = minuteOfDay(ukMinute.format(new Date(snapshot.as_of)));
  if (current < start) return ["Before shift", "neutral", ""];
  if (current >= end) return ["Target missed", "red", "Shift ended"];

  const expected = Math.ceil(target * (current - start) / (end - start));
  const detail = display(expected) + " expected by now";
  if (rolls >= expected) return ["On pace", "green", detail];
  if (rolls >= expected * 0.9) return ["Slightly behind", "amber", detail];
  return ["Behind pace", "red", detail];
}

function showTarget() {
  const target = machine === "ident-1" ? approvedTarget : field("target").valueAsNumber;
  const configured = Number.isInteger(target) && target > 0 && target <= 9999999;
  const progress = field("target-progress");
  progress.hidden = !configured || !hasLoggerData;
  if (!configured || !hasLoggerData) {
    put("target-status", configured ? "Waiting for output" : "Set daily target");
    put("target-detail", rollsPerCycle ? display(rollsPerCycle) + " rolls per completed run" : "One count per completed cycle");
    put("rolls-left", "—");
    tone("production", "neutral");
    return;
  }

  const rolls = snapshot.totals.cycles * unitsPerCycle;
  progress.max = target;
  progress.value = rolls;
  put("rolls-left", display(Math.max(0, target - rolls)));
  const [label, color, detail] = feedCurrent ? pace(rolls, target) : ["Output data paused", "neutral", "Last available count"];
  put("target-status", label);
  tone("production", color);
  put("target-detail", display(target) + " " + unit + " target" + (detail ? " · " + detail : ""));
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
  const counts = data.hourly.map((cycles) => cycles * unitsPerCycle);
  const maximum = Math.max(1, ...counts);
  field("hourly").replaceChildren(...counts.map((rolls, hour) => {
    const column = document.createElement("div");
    const label = String(hour).padStart(2, "0");
    const title = label + ":00 · " + (rollsPerCycle ? display(rolls) + " rolls · " : "") + display(data.hourly[hour]) + " cycles";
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
  put("hourly-scale", "Peak hour · " + display(Math.max(...counts)) + " " + unit + "s");
}

function showTables(data) {
  const version = JSON.stringify([data.day, data.runs, data.history]);
  if (version === tableVersion) return;
  tableVersion = version;
  if (machine === "advanced") {
    makeRows("runs", data.runs.map((run) => [
      run.stopped_local.slice(11, 19),
      display(run.run_seconds, " s"),
      ...(rollsPerCycle ? [display(run.run_seconds / unitsPerCycle, " s")] : []),
    ]), rollsPerCycle ? 3 : 2, "No completed runs today");
  }
  makeRows("history", data.history.map((day) => [
    date.format(new Date(day.day + "T12:00:00Z")),
    day.recorded ? display(day.cycles * unitsPerCycle) : "—",
    ...(machine === "advanced" ? [
      display(day.di3), display(day.di4_complete), display(day.di4_interrupted), display(day.reboots),
    ] : [day.recorded ? displayRunTime(day.run_seconds) : "—"]),
  ]), machine === "advanced" ? 6 : 3, "No days recorded");
}

function render(data) {
  snapshot = data;
  if (logDay !== data.day) {
    logDay = data.day;
    for (const id of dailyFields) restore(id, logDay);
    if (machine === "ident-1") refreshPodium();
  }
  const { status, latest_event: event, totals } = data;
  const age = status ? Date.parse(data.as_of) - Date.parse(status.polled_at) : Infinity;
  hasLoggerData = machine !== "advanced" || Boolean(status || event);
  const [state, signal] = hasLoggerData ? machineState(status, age) : ["Awaiting Advanced logger", "neutral"];
  put("report-date", fullDate.format(new Date(data.day + "T12:00:00Z")) + " · UK time");
  put("machine-state", state);
  tone("machine", signal);
  feedCurrent = Boolean(status?.reachable && age <= 125000);
  if (feedCurrent) {
    put("connection-text", "Logger connected");
    tone("connection", "green");
  } else {
    put("connection-text", state);
    tone("connection", signal);
  }
  if (machine === "advanced") {
    const daily = data.history[0];
    put("signal-moving", !feedCurrent || status?.moving == null ? "Unknown / stale" : status.moving ? "🟢 Moving" : "🟠 Stopped");
    put("signal-di3", feedCurrent ? display(daily?.di3) : "Unknown / stale");
    put("signal-di4", feedCurrent ? display(status?.di4_total) : "Unknown / stale");
    put("signal-complete", feedCurrent ? display(daily?.di4_complete) : "Unknown / stale");
    put("signal-interrupted", feedCurrent ? display(daily?.di4_interrupted) : "Unknown / stale");
    put("signal-reboots", feedCurrent ? display(daily?.reboots) : "Unknown / stale");
    const gap = totals.between_run_seconds;
    put("downtime", "Time between completed runs today · " + display(gap == null ? null : gap / 60, " min"));
  }
  put("device", data.device);
  put("power", status?.power_on == null ? "—" : status.power_on ? "On" : "Off");
  put("event", event ? event.event + " · " + pollTime(event.at) : "—");
  put("poll-time", pollTime(status?.polled_at));
  put("rolls", display(hasLoggerData ? totals.cycles * unitsPerCycle : null));
  put("cycles", display(hasLoggerData ? totals.cycles : null));
  put("median", display(totals.median_cycle == null ? null : totals.median_cycle / unitsPerCycle, " s"));
  put("mean", display(totals.mean_cycle == null ? null : totals.mean_cycle / unitsPerCycle, " s"));
  put("runtime", display(totals.run_seconds == null ? null : totals.run_seconds / 60, " min"));
  const yesterday = data.history[1];
  const yesterdayRolls = yesterday?.recorded ? yesterday.cycles * unitsPerCycle : null;
  put("yesterday", display(yesterdayRolls));
  const difference = yesterdayRolls == null ? null : totals.cycles * unitsPerCycle - yesterdayRolls;
  put("yesterday-detail", difference == null ? "No record" : (difference > 0 ? "+" : "") + display(difference) + " today vs yesterday’s total");
  const best = data.history.slice(1).filter((day) => day.recorded)
    .reduce((bestDay, day) => !bestDay || day.cycles > bestDay.cycles ? day : bestDay, null);
  put("record", best ? display(best.cycles * unitsPerCycle) : "—");
  put("record-detail", best ? date.format(new Date(best.day + "T12:00:00Z")) + " · last six days" : "Last six days");
  put("refresh-note", "Dashboard checked " + pollTime(data.as_of) + " · refresh every 3 s");
  showTarget();
  if (hasLoggerData) showChart(data);
  showTables(data);
}

function storageKey(id, day) {
  const key = machine === "advanced" && id === "target" ? id + "-" + unit : id;
  return "jtape-" + machine + ":" + (day ? day + ":" : "") + key;
}

function restore(id, day) {
  try {
    field(id).value = localStorage.getItem(storageKey(id, day)) || "";
  } catch {
    put("settings-note", "Entries and settings last until reload on this display.");
  }
}

function remember(id, daily = false) {
  const input = field(id);
  restore(id, daily ? logDay : undefined);
  input.addEventListener("input", () => {
    if (!input.validity.valid) return;
    try {
      localStorage.setItem(storageKey(id, daily ? logDay : undefined), input.value);
    } catch {
      put("settings-note", "Entries and settings last until reload on this display.");
    }
    showTarget();
  });
}

function setUpHistorySearch() {
  const form = field("history-form");
  const submit = field("history-submit");
  const previous = field("history-prev");
  const next = field("history-next");
  let filters;
  let page = 1;

  field("history-date").value = logDay;

  async function search(requestedPage) {
    if (submit.disabled) return;
    submit.disabled = true;
    previous.disabled = true;
    next.disabled = true;
    field("history-results").hidden = true;
    put("history-status", "Searching production history…");
    try {
      const params = new URLSearchParams(filters);
      params.set("page", requestedPage);
      const response = await fetch(api + "history?" + params, { signal: AbortSignal.timeout(12000) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);

      page = data.page;
      const day = fullDate.format(new Date(filters.get("date") + "T12:00:00Z"));
      const start = filters.get("start") || "00:00";
      const end = filters.get("end") || "24:00";
      const period = day + " · " + start + "–" + end + " UK";
      const { cycles, run_seconds: runtime, mean_cycle: average } = data.totals;
      if (!cycles) {
        put("history-status", period + " · No completed runs found");
        return;
      }

      const first = (page - 1) * data.page_size + 1;
      const last = first - 1 + data.runs.length;
      put("history-status", [
        period, display(cycles) + " completed runs",
        ...(rollsPerCycle ? [display(cycles * unitsPerCycle) + " estimated rolls"] : []),
        display(runtime / 60, " min") + " total run time",
        display(average / unitsPerCycle, " s") + " average per " + unit,
        "Showing " + display(first) + "–" + display(last),
      ].join(" · "));
      makeRows("history-runs", data.runs.map((run) => [
        run.stopped_local.slice(11, 19), display(run.run_seconds, " s"),
        ...(rollsPerCycle ? [display(run.run_seconds / unitsPerCycle, " s")] : []),
      ]), rollsPerCycle ? 3 : 2, "No runs on this page");
      field("history-pages").hidden = cycles <= data.page_size;
      previous.disabled = page <= 1;
      next.disabled = last >= cycles || data.runs.length === 0;
      field("history-results").hidden = false;
    } catch (error) {
      const message = error instanceof SyntaxError || error.name === "TimeoutError" || error instanceof TypeError
        ? "Could not search production history. Try again shortly."
        : error.message;
      put("history-status", message);
    } finally {
      submit.disabled = false;
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    filters = new URLSearchParams(new FormData(form));
    search(1);
  });
  previous.addEventListener("click", () => search(page - 1));
  next.addEventListener("click", () => search(page + 1));
}

async function setUpAdminTarget() {
  const form = field("target-form");
  const save = field("target-save");
  const password = field("target-password");
  const newTarget = field("new-target");
  save.disabled = true;

  function applyTarget(value) {
    approvedTarget = value;
    field("target").value = value ?? "";
    showTarget();
  }

  try {
    const response = await fetch("/api/target", { signal: AbortSignal.timeout(8000) });
    if (!response.ok) throw new Error();
    const result = await response.json();
    applyTarget(result.target);
    if (!result.admin_configured) {
      put("target-message", "An admin password must be configured in Render before targets can be edited.");
      return;
    }
  } catch {
    put("target-message", "Could not load the target. Reload to try again.");
    return;
  }

  save.disabled = false;
  field("target-admin").addEventListener("toggle", () => {
    newTarget.value = approvedTarget ?? "";
    password.value = "";
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    try {
      const response = await fetch("/api/target", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: newTarget.value === "" ? null : newTarget.valueAsNumber, password: password.value }),
        signal: AbortSignal.timeout(8000),
      });
      const result = await response.json();
      if (response.ok) applyTarget(result.target);
      put("target-message", response.ok ? "Daily target saved on this display." : result.error);
    } catch {
      put("target-message", "Could not save the target. Try again.");
    } finally {
      password.value = "";
      save.disabled = false;
    }
  });
}

let podiumRequest = 0;
function operatorSessions() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey("operator-sessions", logDay)) || "[]");
    return Array.isArray(saved) ? saved : [];
  } catch {
    return [];
  }
}

async function refreshPodium() {
  const podiumDate = field("podium-date");
  podiumDate.dateTime = logDay;
  put("podium-date", fullDate.format(new Date(logDay + "T12:00:00Z")));
  if (document.hidden) return;
  const requestId = ++podiumRequest;
  const sessions = operatorSessions();
  const active = sessions.at(-1)?.name;
  put("operator-status", active ? active + " is running this session." : "No active operator session.");
  field("operator-stop").disabled = !active;
  if (!sessions.length) {
    for (const place of [1, 2, 3]) put("podium-" + place, "—");
    put("podium-note", "Start an operator session in the production log.");
    return;
  }
  try {
    const response = await fetch("/api/podium", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(sessions),
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error();
    const { podium } = await response.json();
    if (requestId !== podiumRequest) return;
    for (const place of [1, 2, 3]) {
      const names = podium.filter((operator) => operator.place === place)
        .map((operator) => operator.name + " · " + display(operator.cycles * unitsPerCycle) + " rolls");
      put("podium-" + place, names.join(" / ") || "—");
    }
    put("podium-note", podium.length ? "" : "No completed runs are assigned to an operator yet.");
  } catch {
    if (requestId === podiumRequest) put("podium-note", "Could not update operator standings.");
  }
}

function recordOperator(name) {
  const sessions = operatorSessions();
  if ((sessions.at(-1)?.name || "") === name) return;
  if (sessions.length >= 100) {
    put("operator-status", "This display has reached 100 operator changes today.");
    return;
  }
  const started = new Date().toISOString();
  if (sessions.at(-1)?.started >= started) {
    put("operator-status", "Check the display clock before changing operators.");
    return;
  }
  try {
    sessions.push({ name, started });
    localStorage.setItem(storageKey("operator-sessions", logDay), JSON.stringify(sessions));
  } catch {
    put("operator-status", "Could not save the operator session on this display.");
    return;
  }
  refreshPodium();
}

function setUpPodium() {
  field("operator-start").addEventListener("click", () => {
    const input = field("operator");
    const name = input.value.trim().replace(/\s+/g, " ");
    if (!name) {
      put("operator-status", "Enter an operator name first.");
      input.focus();
      return;
    }
    const existing = operatorSessions().find((entry) => entry.name.toLowerCase() === name.toLowerCase());
    recordOperator(existing?.name || name);
  });
  field("operator-stop").addEventListener("click", () => recordOperator(""));
  refreshPodium();
  window.setInterval(refreshPodium, 15000);
  document.addEventListener("visibilitychange", refreshPodium);
}

let busy = false;
async function refresh() {
  if (busy || document.hidden) return;
  busy = true;
  try {
    const response = await fetch(api + "dashboard", { cache: "no-store", signal: AbortSignal.timeout(12000) });
    if (!response.ok) throw new Error("Dashboard data unavailable");
    render(await response.json());
  } catch {
    feedCurrent = false;
    if (machine === "advanced") {
      for (const id of ["signal-moving", "signal-di3", "signal-di4", "signal-complete", "signal-interrupted", "signal-reboots"]) put(id, "Unknown / stale");
    }
    put("connection-text", "Data connection interrupted");
    put("machine-state", "Live state unavailable");
    tone("connection", "red");
    tone("machine", "neutral");
    showTarget();
    put("refresh-note", snapshot ? "Showing data as of " + pollTime(snapshot.as_of) : "Waiting for database connection");
  } finally {
    busy = false;
  }
}

remember("works-order");
if (machine === "ident-1") {
  setUpAdminTarget();
  setUpPodium();
}
else remember("target");
remember("shift-start");
remember("shift-end");
for (const id of dailyFields) remember(id, true);
setUpHistorySearch();
refresh();
window.setInterval(refresh, refreshMs);
document.addEventListener("visibilitychange", refresh);
