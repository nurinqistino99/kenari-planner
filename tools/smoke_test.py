"""Smoke test for the running planner service (dashboard.py with SERVICE_RUN_PLANNER=1, or Docker).
Standard library only.
   python tools/smoke_test.py                                   # http://127.0.0.1:8050, lead/lead + planner/planner
   python tools/smoke_test.py --approver lead:Password2026 --viewer planner:change-me
Checks: health, login required, wrong password, security headers, viewer cannot approve, input
validation, state, metrics, explanation, re-plan request, rate limit (429), browser sign-in / sign-out
with a session cookie (and the cross-site request check), server-sent events."""
import argparse
import base64
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def call(url, path, user=None, body=None, method=None, timeout=15):
    headers = {"Content-Type": "application/json"}
    if user:
        headers["Authorization"] = "Basic " + base64.b64encode(user.encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url + path, data=data, headers=headers, method=method or ("POST" if data else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode(errors="replace")), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace"), dict(e.headers)


def call_raw(url, headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8050")
    ap.add_argument("--approver", default="lead:lead")
    ap.add_argument("--viewer", default="planner:planner")
    a = ap.parse_args()
    U, A, V = a.url.rstrip("/"), a.approver, a.viewer
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")

    s, body, _ = call(U, "/health")
    check("health answers without login", s == 200, f"{s} {body if isinstance(body, dict) else ''}")
    for _ in range(30):                                 # wait for the first plan
        s, st, _ = call(U, "/api/state", A)
        if s == 200 and not st.get("empty"):
            break
        time.sleep(1)
    check("state has a plan", s == 200 and not st.get("empty"), f"day {st.get('day') if isinstance(st, dict) else '?'}")
    check("login required", call(U, "/api/state")[0] == 401)
    check("wrong password rejected", call(U, "/api/state", A.split(":")[0] + ":wrong")[0] == 401)
    s, _, h = call(U, "/", A)
    check("screen served with security headers", s == 200 and "Content-Security-Policy" in h and h.get("X-Frame-Options") == "DENY")
    run = st.get("run") if isinstance(st, dict) else 1
    check("viewer cannot approve (403)", call(U, "/api/approve", V, {"run": run, "item": "x", "status": "approved"})[0] == 403)
    check("invalid status rejected (400)", call(U, "/api/approve", A, {"run": run, "item": "x", "status": "maybe"})[0] == 400)
    check("injection-like item id rejected (400)", call(U, "/api/approve", A, {"run": run, "item": "<script>", "status": "approved"})[0] == 400)
    check("unknown item (404)", call(U, "/api/approve", A, {"run": run, "item": "exp:99:NOPE", "status": "approved"})[0] == 404)
    s, m, _ = call(U, "/api/metrics", V)
    check("metrics", s == 200 and "replan_ms" in m, json.dumps(m.get("replan_ms")) if isinstance(m, dict) else str(s))
    s, r, _ = call(U, "/api/replan", A, {})
    check("re-plan request accepted (202)", s == 202, str(r))
    codes = [call(U, "/api/replan", A, {})[0] for _ in range(15)]
    check("rate limit kicks in (429)", 429 in codes, f"codes {sorted(set(codes))}")
    s, txt, _ = call(U, f"/api/explanation?run={run}&day={st.get('day')}", V)
    check("explanation as text", s == 200 and "plan v" in str(txt))

    # browser sign-in with a session cookie
    jar = http.cookiejar.CookieJar()
    web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def wcall(path, form=None, headers=None, method=None):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(U + path, data=data, headers=headers or {}, method=method or ("POST" if data else "GET"))
        try:
            with web.open(req, timeout=10) as r:
                return r.status, r.geturl(), r.read().decode(errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, e.geturl(), e.read().decode(errors="replace")
    s, url, _ = wcall("/")
    check("browser without login is sent to the sign-in page", s == 200 and "/login" in url, url)
    browser_basic = {"Authorization": "Basic " + base64.b64encode(A.encode()).decode(), "Sec-Fetch-Site": "same-origin"}
    check("Basic credentials cached by a browser are ignored", call_raw(U + "/api/state", browser_basic) == 401)
    s, url, _ = wcall("/login", {"username": V.split(":")[0], "password": "wrong"})
    check("sign-in with a wrong password refused", "error" in url, url)
    vu, vp = V.split(":", 1)
    wcall("/login", {"username": vu, "password": vp})
    s, _, body = wcall("/api/me")
    check("sign-in gives a session", s == 200 and vu in body, body[:60])
    s, _, _ = wcall("/logout", {}, method="POST")
    check("POST without X-Requested-With refused (403)", s == 403)
    wcall("/logout", {}, {"X-Requested-With": "kenari"}, "POST")
    s, _, _ = wcall("/api/me")
    check("sign out ends the session (401)", s == 401)

    # server-sent events: the first 'update' arrives immediately
    req = urllib.request.Request(U + "/api/stream", headers={"Authorization": "Basic " + base64.b64encode(A.encode()).decode()})
    got = False
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            for line in r:
                if line.startswith(b"event: update"):
                    got = True
                    break
    except Exception as e:
        print("   stream error:", e)
    check("live updates (server-sent events)", got)
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()