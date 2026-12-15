import base64
import hashlib
import hmac
import json
import os
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from itsdangerous import BadData, URLSafeTimedSerializer

BASE = Path(__file__).resolve().parent
SQL = (BASE / "dashboard.sql").read_text()
HISTORY_SQL = (BASE / "history.sql").read_text()
PODIUM_SQL = (BASE / "podium.sql").read_text()
IDENT_DEVICE = os.environ.get("LOGGER_DEVICE", "esp32-logger-1")
ADVANCED_DEVICE = os.environ.get("ADVANCED_LOGGER_DEVICE", "advanced")
advanced_rolls = os.environ.get("ADVANCED_ROLLS_PER_CYCLE", "")
ADVANCED_ROLLS_PER_CYCLE = (
    int(advanced_rolls) if advanced_rolls.isdecimal() and len(advanced_rolls) <= 6 else 0
)
MACHINES = {
    "ident-1": ("IDENT 1", IDENT_DEVICE, 2),
    "advanced": ("Advanced", ADVANCED_DEVICE, ADVANCED_ROLLS_PER_CYCLE),
}
HISTORY_PAGE_SIZE = 50
TARGET_COOKIE = "__Host-jtape-ident-target"
TARGET_MAX_AGE = 365 * 24 * 60 * 60
app = Flask(__name__, static_folder=None)
cache_locks = {machine: Lock() for machine in MACHINES}
dashboard_cache = {}


def read_logger(sql, **params):
    import psycopg

    with psycopg.connect(
        os.environ["LOGGER_DATABASE_URL"],
        connect_timeout=4,
        options="-c default_transaction_read_only=on -c statement_timeout=5000",
    ) as connection:
        return connection.execute(sql, params).fetchone()[0]


@app.before_request
def require_sign_in():
    if request.path == "/healthz":
        return None

    username = os.environ.get("DASHBOARD_USER", "ident")
    password = os.environ.get("DASHBOARD_PASSWORD")
    if not password or not os.environ.get("LOGGER_DATABASE_URL"):
        return Response("Dashboard setup is incomplete.\n", status=503)

    authorization = request.headers.get("Authorization", "")
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() == "basic":
        try:
            credentials = base64.b64decode(encoded, validate=True)
            if hmac.compare_digest(credentials, f"{username}:{password}".encode()):
                return None
        except ValueError:
            pass

    return Response(
        "Sign in to view the JTAPE dashboards.\n",
        status=401,
        headers={"WWW-Authenticate": 'Basic realm="JTAPE IDENT 1", charset="UTF-8"'},
    )


@app.after_request
def secure_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/")
@app.get("/advanced", defaults={"machine": "advanced"}, strict_slashes=False)
def home(machine="ident-1"):
    label, _, rolls_per_cycle = MACHINES[machine]
    return render_template("index.html", machine=machine, label=label, rolls_per_cycle=rolls_per_cycle)


@app.get("/assets/<path:filename>")
def asset(filename):
    return send_from_directory(BASE / "public", filename)


@lru_cache(maxsize=1)
def target_signer(password):
    key = hashlib.scrypt(
        password.encode("utf-8"), salt=b"JTAPE IDENT 1 target v1", n=16384, r=8, p=1
    )
    return URLSafeTimedSerializer(key, salt="ident-1-daily-target")


@app.route("/api/target", methods=["GET", "POST"])
def production_target():
    admin_password = os.environ.get("DASHBOARD_ADMIN_PASSWORD")
    if request.method == "GET":
        target = None
        token = request.cookies.get(TARGET_COOKIE)
        if admin_password and token:
            try:
                target = target_signer(admin_password).loads(token, max_age=TARGET_MAX_AGE)
            except BadData:
                pass
        return jsonify(target=target, admin_configured=bool(admin_password))

    if not admin_password:
        return jsonify(error="Set DASHBOARD_ADMIN_PASSWORD in Render to enable target edits."), 503
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(error="Enter the target and admin password."), 400
    password = body.get("password")
    if not isinstance(password, str) or not hmac.compare_digest(password.encode(), admin_password.encode()):
        return jsonify(error="Incorrect admin password."), 403
    target = body.get("target")
    if "target" not in body or (target is not None and (type(target) is not int or not 1 <= target <= 9999999)):
        return jsonify(error="Enter a whole-number target from 1 to 9,999,999."), 400

    response = jsonify(target=target, admin_configured=True)
    response.set_cookie(
        TARGET_COOKIE, target_signer(admin_password).dumps(target),
        max_age=TARGET_MAX_AGE, secure=True, httponly=True, samesite="Strict",
    )
    return response


@app.get("/api/dashboard")
@app.get("/advanced/api/dashboard", defaults={"machine": "advanced"})
def dashboard(machine="ident-1"):
    _, device, _ = MACHINES[machine]
    if machine == "advanced" and device == IDENT_DEVICE:
        return jsonify(error="Advanced requires its own logger device name."), 503
    with cache_locks[machine]:
        cached_until, cached_dashboard = dashboard_cache.get(machine, (0, None))
        if monotonic() >= cached_until:
            try:
                cached_dashboard = read_logger(SQL, device=device)
            except Exception as error:
                app.logger.warning("Logger query failed (%s)", type(error).__name__)
                cached_dashboard = None
            cached_until = monotonic() + (0.8 if cached_dashboard is not None else 3)
            dashboard_cache[machine] = (cached_until, cached_dashboard)
        if cached_dashboard is None:
            return jsonify(error="The logger database is unavailable."), 503
        return jsonify(cached_dashboard)


@app.post("/api/podium")
def operator_podium():
    transitions = request.get_json(silent=True)
    if not isinstance(transitions, list) or len(transitions) > 100:
        return jsonify(error="Invalid operator session list."), 400
    previous = None
    for entry in transitions:
        try:
            name = entry["name"]
            started = datetime.fromisoformat(entry["started"])
            if not isinstance(name, str) or len(name) > 80 or started.utcoffset() is None:
                raise ValueError
            if previous is not None and started <= previous:
                raise ValueError
            previous = started
        except (KeyError, TypeError, ValueError):
            return jsonify(error="Invalid operator session."), 400
    if not transitions:
        return jsonify(podium=[])
    try:
        podium = read_logger(PODIUM_SQL, device=IDENT_DEVICE, shifts=json.dumps(transitions))
    except Exception as error:
        app.logger.warning("Operator podium query failed (%s)", type(error).__name__)
        return jsonify(error="Could not update operator standings."), 503
    return jsonify(podium=podium)


@app.get("/api/history")
@app.get("/advanced/api/history", defaults={"machine": "advanced"})
def search_history(machine="ident-1"):
    _, device, _ = MACHINES[machine]
    if machine == "advanced" and device == IDENT_DEVICE:
        return jsonify(error="Advanced requires its own logger device name."), 503
    try:
        day = date.fromisoformat(request.args.get("date", ""))
        start_time = request.args.get("start", "")
        end_time = request.args.get("end", "")
        if any(value and (len(value) != 5 or value[2] != ":") for value in (start_time, end_time)):
            raise ValueError
        start = datetime.combine(day, time.fromisoformat(start_time) if start_time else time.min)
        end = (
            datetime.combine(day, time.fromisoformat(end_time))
            if end_time else datetime.combine(day + timedelta(days=1), time.min)
        )
        page = int(request.args.get("page", "1"))
        if not 1 <= page <= 10000:
            raise ValueError
    except (ValueError, OverflowError):
        return jsonify(error="Enter a valid date, time range and page."), 400

    if start >= end:
        return jsonify(error="Enter an end time after the start time on the same day."), 400

    try:
        result = read_logger(
            HISTORY_SQL, device=device, start=start, end=end,
            limit=HISTORY_PAGE_SIZE, offset=(page - 1) * HISTORY_PAGE_SIZE,
        )
    except Exception as error:
        app.logger.warning("Logger history query failed (%s)", type(error).__name__)
        return jsonify(error="The logger database is unavailable. Try again shortly."), 503
    return jsonify(**result, page=page, page_size=HISTORY_PAGE_SIZE)
