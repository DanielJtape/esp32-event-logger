import base64
import hmac
import os
from pathlib import Path
from threading import Lock
from time import monotonic

from flask import Flask, Response, jsonify, request, send_from_directory

BASE = Path(__file__).resolve().parent
SQL = (BASE / "dashboard.sql").read_text()
DEVICE = os.environ.get("LOGGER_DEVICE", "esp32-logger-1")
app = Flask(__name__, static_folder=None)
cache_lock = Lock()
cached_until = 0
cached_dashboard = None


def read_dashboard():
    import psycopg

    with psycopg.connect(
        os.environ["LOGGER_DATABASE_URL"],
        connect_timeout=4,
        options="-c default_transaction_read_only=on -c statement_timeout=5000",
    ) as connection:
        return connection.execute(SQL, {"device": DEVICE}).fetchone()[0]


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
        "Sign in to view IDENT 1.\n",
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
def home():
    return send_from_directory(BASE / "public", "index.html")


@app.get("/assets/<path:filename>")
def asset(filename):
    return send_from_directory(BASE / "public", filename)


@app.get("/api/dashboard")
def dashboard():
    global cached_until, cached_dashboard
    with cache_lock:
        if monotonic() >= cached_until:
            try:
                cached_dashboard = read_dashboard()
            except Exception as error:
                app.logger.warning("Logger query failed (%s)", type(error).__name__)
                cached_dashboard = None
            cached_until = monotonic() + (0.8 if cached_dashboard is not None else 3)
        if cached_dashboard is None:
            return jsonify(error="The logger database is unavailable."), 503
        return jsonify(cached_dashboard)
