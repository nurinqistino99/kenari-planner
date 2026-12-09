"""Load test: many planners on the screens + bursts of simulator events, at the same time.
   python tools/load_test.py --url http://127.0.0.1:8050 --users 30 --seconds 30 --events 20
   (needs the simulator with ALLOW_RESET=1 for --events: practice only)

Simulates:
  --users N     planners, each refreshing /api/state as fast as it can (worst case; a real screen
                refreshes only on updates) and keeping one server-sent event stream open
  --events M    events injected into the simulator in bursts of 5 (new rush orders)
Reports latency p50/p95/max, errors, and the service metrics (re-plans, coalesced events, queue)."""
import argparse
import base64
import json
import statistics
import threading
import time
import urllib.error
import urllib.request


def get(url, auth, timeout=20):
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + base64.b64encode(auth.encode()).decode()})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
            return r.status, (time.perf_counter() - t0) * 1000
    except urllib.error.HTTPError as e:
        return e.code, (time.perf_counter() - t0) * 1000
    except Exception:
        return 0, (time.perf_counter() - t0) * 1000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8050")
    ap.add_argument("--sim", default="http://127.0.0.1:8090")
    ap.add_argument("--auth", default="planner:planner")
    ap.add_argument("--users", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--events", type=int, default=10)
    a = ap.parse_args()
    stop = time.time() + a.seconds
    lat, codes, lock = [], {}, threading.Lock()

    def planner_screen():
        while time.time() < stop:
            s, ms = get(a.url + "/api/state", a.auth)
            with lock:
                lat.append(ms)
                codes[s] = codes.get(s, 0) + 1

    def sse_client():
        req = urllib.request.Request(a.url + "/api/stream", headers={"Authorization": "Basic " + base64.b64encode(a.auth.encode()).decode()})
        try:
            with urllib.request.urlopen(req, timeout=a.seconds + 5) as r:
                for _ in r:
                    if time.time() > stop:
                        return
        except Exception:
            pass

    def injector():
        sent = 0
        while sent < a.events and time.time() < stop:
            for _ in range(min(5, a.events - sent)):
                sent += 1
                body = {"type": "new_order", "order": {"id": f"LOAD{int(time.time() * 1000) % 10 ** 8}{sent}", "product": "SA700", "qty": 30, "due": 30},
                        "message": {"text": f"Load test rush order {sent}", "from": "Sales", "channel": "test"}}
                req = urllib.request.Request(a.sim + "/inject", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                try:
                    urllib.request.urlopen(req, timeout=5).read()
                except Exception as e:
                    print("inject failed:", e)
            time.sleep(max(1.0, a.seconds / max(1, a.events / 5) / 2))

    before = json.loads(urllib.request.urlopen(urllib.request.Request(a.url + "/api/metrics", headers={
        "Authorization": "Basic " + base64.b64encode(a.auth.encode()).decode()}), timeout=10).read())
    threads = [threading.Thread(target=planner_screen) for _ in range(a.users)]
    threads += [threading.Thread(target=sse_client, daemon=True) for _ in range(a.users)]
    if a.events:
        threads.append(threading.Thread(target=injector))
    print(f"{a.users} planners + {a.users} live streams for {a.seconds} s, {a.events} injected events ...")
    for t in threads:
        t.start()
    for t in threads:
        if not t.daemon:
            t.join()
    time.sleep(2)
    after = json.loads(urllib.request.urlopen(urllib.request.Request(a.url + "/api/metrics", headers={
        "Authorization": "Basic " + base64.b64encode(a.auth.encode()).decode()}), timeout=10).read())
    lat.sort()
    p = lambda q: lat[min(len(lat) - 1, int(q * len(lat)))] if lat else 0   # noqa: E731
    print(f"\n/api/state requests: {len(lat)} ({len(lat) / a.seconds:.0f}/s) | p50 {p(0.5):.0f} ms | p95 {p(0.95):.0f} ms | "
          f"max {lat[-1] if lat else 0:.0f} ms | mean {statistics.mean(lat) if lat else 0:.0f} ms")
    print(f"HTTP codes: {codes}")
    print(f"Planner: re-plans +{after['replans'] - before['replans']}, events +{after['events'] - before['events']}, "
          f"coalesced +{after['coalesced'] - before['coalesced']}, errors +{after['errors'] - before['errors']}, "
          f"queue now {after['queue_depth']}, re-plan latency {after['replan_ms']}")


if __name__ == "__main__":
    main()