"""Phase 3: statistics from the history/ files.
  - demand rate per product (units per working day) from orders_history.csv
  - supplier delay (actual - promised lead days) from supplier_history.csv
Loaded once and cached; the folder is found by paths.find_history_dir() (or HISTORY_DIR)."""
import csv
import functools
import os
import statistics

from planner.paths import find_history_dir

HISTORY_DIR = None          # set to a path to override; None = find it automatically
DELAY_PERCENTILE = 0.8      # plan for the delay that 80% of past deliveries did not exceed


@functools.lru_cache(maxsize=4)
def load_history(history_dir=None):
    d = history_dir or HISTORY_DIR or find_history_dir()
    if not os.path.isdir(d):
        raise FileNotFoundError(f"history folder not found: {os.path.abspath(d)} (set HISTORY_DIR)")
    with open(os.path.join(d, "orders_history.csv"), newline="") as f:
        orders = list(csv.DictReader(f))
    with open(os.path.join(d, "supplier_history.csv"), newline="") as f:
        deliveries = list(csv.DictReader(f))

    # demand: total quantity per product divided by the number of days covered
    days = [int(r["order_day"]) for r in orders]
    span = max(days) - min(days) + 1
    rate = {}
    for r in orders:
        rate[r["product"]] = rate.get(r["product"], 0) + int(r["qty"]) / span
    lead = [int(r["requested_lead_days"]) for r in orders]

    # supplier reliability
    delays = {}
    for r in deliveries:
        delays.setdefault(r["supplier"], []).append(int(r["actual_lead_days"]) - int(r["promised_lead_days"]))
    reliability = {}
    for sup, v in delays.items():
        v = sorted(v)
        reliability[sup] = {
            "mean_delay": round(statistics.mean(v), 2),
            "planning_delay": v[min(len(v) - 1, int(DELAY_PERCENTILE * len(v)))],
            "on_time_pct": round(100 * sum(1 for x in v if x == 0) / len(v), 1),
            "samples": len(v),
        }
    return {"product_rate": rate, "median_requested_lead": statistics.median(lead), "suppliers": reliability}


def material_rate(master, history):
    """Expected material use per day from expected new orders: sum over products of rate x BOM qty."""
    out = {}
    for p, rate in history["product_rate"].items():
        for l in master["products"][p]["bom"]:
            out[l["material"]] = out.get(l["material"], 0) + rate * l["qty"]
    return out