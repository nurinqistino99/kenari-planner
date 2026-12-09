"""Planner screens and planner service (Phases 6 and 7), Flask.

   python dashboard.py                          # screens only: run live.py (or run.py) next to it
   set SERVICE_RUN_PLANNER=1 & python dashboard.py   # ONE process: live planner + screens + API
   http://127.0.0.1:8050

With SERVICE_RUN_PLANNER=1 this process also runs the live planner (planner/service.py: event queue,
coalescing, single worker, submission before the end of the day). That is how it runs in Docker.

Endpoints (all need login except /health and /login):
  GET  /login, POST /login  sign-in page (browsers); POST /logout signs out
  GET  /                    planner screens
  GET  /health              status for Docker / monitoring (no login)
  GET  /api/state           everything the screens show (cached per plan version)
  GET  /api/explanation     the plan explanation as text (?run=&day=&version=)
  GET  /api/stream          server-sent events: 'update' when a new plan or decision is saved
  GET  /api/metrics         re-plan latency, queue, coalesced events, errors, LLM cost
  POST /api/approve         approver only, rate limited: {"run", "item", "status": approved|rejected}
  POST /api/replan          approver only, rate limited: ask for a re-plan now

Access control: roles viewer / approver (planner/auth.py).
  Browsers sign in on /login and get a session cookie (HttpOnly, SameSite=Strict, 12 hours); POST requests
  from the screens must also carry the header X-Requested-With: kenari (protection against cross-site requests).
  Scripts (tools/smoke_test.py, tools/load_test.py) use HTTP Basic auth. A browser never gets a Basic
  challenge, and Basic credentials a browser still has cached are ignored, so Sign out really signs out."""
import json
import logging
import os
import re
import sys
import time
import urllib.request

from datetime import timedelta

from flask import Flask, Response, abort, jsonify, redirect, request, send_from_directory, session

from planner import api as sim_api
from planner import auth
from planner import config  # noqa: F401  (loads .env)
from planner.state import build_state
from planner.store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=None)
# DASHBOARD_SECRET in .env keeps sessions valid across restarts; without it every restart signs everyone out
app.secret_key = os.getenv("DASHBOARD_SECRET") or os.urandom(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_NAME="kenari_session",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12))


class _QuietAccessLog(logging.Filter):
    """Hide successful GET requests (screens refreshing, health checks) so the log shows what matters:
    re-plans, submissions, approvals and errors. LOG_HTTP=1 shows everything."""
    def filter(self, record):
        msg = record.getMessage()
        return not ('"GET ' in msg and ('" 200 ' in msg or '" 304 ' in msg))


if os.getenv("LOG_HTTP", "0") != "1":
    logging.getLogger("werkzeug").addFilter(_QuietAccessLog())
USERS = auth.USERS
LIMITER = auth.RateLimiter(burst=10, per_second=1.0)
ITEM_ID = re.compile(r"^[A-Za-z0-9:_\-\.]{1,80}$")
SERVICE = None                    # PlannerService when SERVICE_RUN_PLANNER=1
PUBLIC = {"/health", "/login"}
CSRF_HEADER = ("X-Requested-With", "kenari")


def _from_browser():
    """Browsers send Sec-Fetch-* headers on every request; scripts do not."""
    return "Sec-Fetch-Site" in request.headers or "Sec-Fetch-Mode" in request.headers


def current_user():
    name = session.get("user")
    if name:
        u = USERS.get(name)
        return {"name": name, "role": u["role"]} if u else None     # a removed user loses access at once
    a = request.authorization
    if a and not _from_browser():                                     # HTTP Basic: scripts only
        return auth.check(a.username, a.password)
    return None


def require_approver():
    user = current_user()
    if user["role"] != "approver":
        abort(403, "approver role needed")
    if not LIMITER.allow(user["name"]):
        abort(429, "too many requests, slow down")
    return user


@app.before_request
def require_login():
    if request.path in PUBLIC:
        return None
    if current_user() is None:
        if request.path.startswith("/api/"):
            return jsonify({"error": "login required"}), 401          # no Basic challenge: no browser pop-up
        return redirect("/login")
    if request.method == "POST" and session.get("user") and request.headers.get(CSRF_HEADER[0]) != CSRF_HEADER[1]:
        return jsonify({"error": "missing X-Requested-With header"}), 403


@app.get("/login")
def login_page():
    if current_user():
        return redirect("/")
    return send_from_directory(os.path.join(HERE, "dashboard"), "login.html")


@app.post("/login")
def login():
    if not LIMITER.allow("login:" + (request.remote_addr or "?")):
        return redirect("/login?error=slow")
    user = auth.check(request.form.get("username", ""), request.form.get("password", ""))
    if not user:
        print(f"[login] failed for {request.form.get('username', '')[:40]!r} from {request.remote_addr}")
        return redirect("/login?error=1")
    session.clear()
    session["user"] = user["name"]
    session.permanent = True
    print(f"[login] {user['name']} ({user['role']}) signed in")
    return redirect("/")


@app.post("/logout")
def logout():
    name = session.get("user")
    session.clear()
    if name:
        print(f"[login] {name} signed out")
    return jsonify({"ok": True})


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"
    return resp


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(429)
def json_error(e):
    return jsonify({"error": e.description}), e.code


def _int_arg(name):
    v = request.args.get(name)
    return int(v) if v and v.isdigit() and int(v) > 0 else None


# ------------------------------------------------------------------ screens
@app.get("/")
def index():
    return send_from_directory(os.path.join(HERE, "dashboard"), "index.html")


@app.get("/health")
def health():
    try:
        with urllib.request.urlopen(sim_api.BASE_URL + "/clock", timeout=2) as r:
            clock, sim_ok = json.load(r), True
    except Exception:
        clock, sim_ok = None, False
    m = SERVICE.metrics() if SERVICE else None
    return jsonify({"status": "ok" if sim_ok and (m is None or not m["error"]) else "degraded", "simulator": sim_ok,
                    "clock": clock, "planner_running": bool(SERVICE and not SERVICE.finished.is_set()),
                    "planner_state": m["state"] if m else "not in this process", "run": m["run_id"] if m else None,
                    "day": m["day"] if m else None, "queue_depth": m["queue_depth"] if m else None})


@app.get("/api/me")
def me():
    return jsonify(current_user())


@app.get("/api/runs")
def runs():
    return jsonify(Store().runs())


@app.get("/api/state")
def state():
    return jsonify(build_state(Store(), _int_arg("run"), _int_arg("day"), _int_arg("version"), current_user()))


@app.get("/api/explanation")
def explanation():
    run, day = _int_arg("run"), _int_arg("day")
    if not run or not day:
        abort(400, "run and day are required")
    exp = Store().explanation(run, day, _int_arg("version"))
    if not exp:
        abort(404, "no plan for that run/day/version")
    return Response(exp["text"], mimetype="text/plain")


@app.get("/api/metrics")
def metrics():
    return jsonify(SERVICE.metrics() if SERVICE else {"planner_running": False,
                                                      "note": "planner runs in another process (live.py)"})


# ------------------------------------------------------------------ decisions
@app.post("/api/approve")
def approve():
    user = require_approver()
    body = request.get_json(silent=True) or {}
    run, item, status = body.get("run"), body.get("item"), body.get("status")
    if not isinstance(run, int) or run < 1 or status not in ("approved", "rejected") \
            or not isinstance(item, str) or not ITEM_ID.match(item):
        abort(400, "need run (int), item (id), status (approved|rejected)")
    st = Store()
    if not any(a["item_id"] == item for a in st.approvals(run)):
        abort(404, "unknown approval item")
    if SERVICE and SERVICE.run_id == run:
        SERVICE.decide(item, status, user["name"])            # the worker re-plans within 0.5 s
    else:
        st.decide(run, item, status)                          # live.py sees it within 0.5 s
        print(f"[approval] {user['name']} {status} {item} (run {run})")
    return jsonify({"ok": True})


@app.post("/api/replan")
def replan():
    user = require_approver()
    if not SERVICE:
        abort(409, "the planner is not running in this process (start with SERVICE_RUN_PLANNER=1)")
    SERVICE.enqueue(f"manual re-plan by {user['name']}")
    return jsonify({"queued": True, "queue_depth": SERVICE.q.qsize()}), 202


@app.get("/api/stream")
def stream():
    """Server-sent events: 'update' whenever the planner saves a new plan version or a decision."""
    run = _int_arg("run")

    def gen():
        st, last, ticks = Store(), None, 0
        while True:
            r = run or next((x["run_id"] for x in st.runs() if x["day"]), None)
            mark = st.latest_change(r) if r else 0
            if mark != last:
                last = mark
                yield f"event: update\ndata: {json.dumps({'run': r, 'mark': mark})}\n\n"
            ticks += 1
            if ticks % 15 == 0:
                yield ": keepalive\n\n"
            time.sleep(1)
    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def start_planner():
    """SERVICE_RUN_PLANNER=1: run the live planner inside this process (used in Docker)."""
    global SERVICE
    from planner import forecast
    from planner.service import PlannerService
    try:
        forecast.load_history()
    except FileNotFoundError as e:
        sys.exit(f"Cannot start the planner: {e}")
    margin = os.getenv("SUBMIT_MARGIN_S")
    SERVICE = PlannerService(parser=os.getenv("PLANNER_PARSER") or None,
                             scenario=os.getenv("SERVICE_RESET_SCENARIO") or None,
                             margin=float(margin) if margin else None,
                             commit_delay=float(os.getenv("COMMIT_DELAY_S", "0")),
                             explain=os.getenv("SERVICE_LOG", "short"), wait_for_reset=True).start()


if __name__ == "__main__":
    port = int(os.getenv("DASHBOARD_PORT", "8050"))
    host = os.getenv("DASHBOARD_HOST", "127.0.0.1")
    found = os.path.isfile(config.DOTENV_PATH)
    if found:
        print(f".env: {config.DOTENV_PATH} (found), DASHBOARD_USERS "
              f"{'read from .env' if 'DASHBOARD_USERS' in config.LOADED_KEYS else 'not in .env'}")
    else:
        print(f".env: not in this folder; settings come from environment variables"
              f" (normal in Docker){'' if os.getenv('DASHBOARD_USERS') else ' - DASHBOARD_USERS not set'}")
    if os.getenv("SERVICE_RUN_PLANNER", "0") == "1":
        start_planner()
    print(f"Planner screens on http://{host}:{port}  (users: {', '.join(f'{k} ({v['role']})' for k, v in USERS.items())})"
          + ("  + live planner in this process" if SERVICE else ""))
    app.run(host=host, port=port, threaded=True)