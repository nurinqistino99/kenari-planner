"""Users and roles for the planner screens and API (dashboard.py).

DASHBOARD_USERS in .env:  name:role:password,name:role:password   roles: viewer | approver
  viewer    sees everything
  approver  can also approve / reject items and ask for a re-plan
Without DASHBOARD_USERS two development users are used (planner/planner, lead/lead) and a warning
is printed. Passwords are compared in constant time (hmac.compare_digest)."""
import hmac
import os
import sys
import threading
import time

from planner import config  # noqa: F401  (loads .env)

ROLES = ("viewer", "approver")


def load_users():
    raw = os.getenv("DASHBOARD_USERS", "")
    users = {}
    for item in filter(None, (x.strip() for x in raw.split(","))):
        parts = [x.strip() for x in item.split(":", 2)]
        if len(parts) == 3 and parts[1] in ROLES and parts[0] and parts[2]:
            users[parts[0]] = {"role": parts[1], "password": parts[2]}
        else:
            print(f"WARNING: ignored DASHBOARD_USERS entry {parts[0]!r} (format name:viewer|approver:password)", file=sys.stderr)
    if not users:
        print("WARNING: DASHBOARD_USERS not set - using development users planner/planner and lead/lead", file=sys.stderr)
        users = {"planner": {"role": "viewer", "password": "planner"}, "lead": {"role": "approver", "password": "lead"}}
    return users


USERS = load_users()


def check(username, password):
    """Returns {name, role} or None."""
    u = USERS.get(username or "")
    if u is None:
        hmac.compare_digest(password or "", "x" * 12)        # same work for unknown users (timing)
        return None
    if not hmac.compare_digest(password or "", u["password"]):
        return None
    return {"name": username, "role": u["role"]}


class RateLimiter:
    """Token bucket per user: `burst` requests at once, then `per_second` on average.
    Protects the single planner worker from one user (or a script) flooding it."""

    def __init__(self, burst=10, per_second=1.0):
        self.burst, self.rate = burst, per_second
        self.buckets, self.lock = {}, threading.Lock()

    def allow(self, key):
        now = time.monotonic()
        with self.lock:
            tokens, last = self.buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens < 1:
                self.buckets[key] = (tokens, now)
                return False
            self.buckets[key] = (tokens - 1, now)
            return True