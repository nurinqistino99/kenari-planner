"""HTTP client for the factory simulator.
Every HTTP call goes through this file, so timeouts, retries and error handling live in one place."""
import json
import os
import time
import urllib.error
import urllib.request

# 127.0.0.1 rather than localhost: on Windows "localhost" may try IPv6 (::1) first and be slow or fail
BASE_URL = os.getenv("SIM_URL", "http://127.0.0.1:8090")
TIMEOUT_S = 10


class SimAPIError(Exception):
    pass


def _call(path, body=None, retries=2):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, headers={"Content-Type": "application/json"})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:  # 4xx/5xx: do not retry, surface the error message
            raise SimAPIError(f"{path} -> HTTP {e.code}: {e.read().decode()[:300]}")
        except (urllib.error.URLError, TimeoutError) as e:  # network problem: retry with backoff
            if attempt == retries:
                raise SimAPIError(f"{path} -> simulator unreachable at {BASE_URL}: {e}")
            time.sleep(1 + attempt)


def get_master():
    return _call("/master")


def get_briefing():
    return _call("/briefing")


def get_report():
    return _call("/report")


def dry_run(plan):
    """Test a plan WITHOUT changing anything in the simulator."""
    return _call("/plan?dry_run=1", plan)


def submit(plan):
    """Submit the real plan. In manual mode the simulator advances one day."""
    return _call("/plan", plan)


def reset(scenario="practice1.json"):
    return _call("/reset", {"scenario": scenario})