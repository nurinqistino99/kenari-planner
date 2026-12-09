"""Planner v0: same logic as baseline_client.py, restructured as functions.
Purpose: (1) a reference score to beat, (2) the FALLBACK when another planner fails.
Split into plan_production() and plan_purchases() so later phases can replace one part at a time."""
import math

STATUS_FACTOR = {"UP": 1, "DEGRADED": 0.5, "DOWN": 0}


def plan_production(briefing, master):
    ST, PR = master["stations"], master["products"]
    cap = {s: ST[s]["capacity_min_per_day"] * STATUS_FACTOR[briefing["station_status"][s]] for s in ST}
    stock = dict(briefing["stock"])
    last = dict(briefing["last_product_on_station"])
    done = {o["id"]: dict(o["wip"]) for o in briefing["orders"]}
    runs = []

    # Earliest due date first, each order pushed through its stations in order
    for o in sorted(briefing["orders"], key=lambda o: (o["due"], -o["penalty_per_day"])):
        route = list(PR[o["product"]]["routing_min_per_unit"])
        for i, s in enumerate(route):
            ct = PR[o["product"]]["routing_min_per_unit"][s]
            if i == 0:
                avail = math.ceil(o["qty"] * 1.03) - done[o["id"]][s]
            else:
                avail = done[o["id"]][route[i - 1]] - done[o["id"]][s]
            setup = 0 if last[s] == o["product"] else ST[s]["setup_min"]
            capq = int((cap[s] - setup) // ct) if cap[s] > setup else 0
            lines = [l for l in PR[o["product"]]["bom"] if l["station"] == s]
            matq = min([int(stock.get(l["material"], 0) // l["qty"]) for l in lines] or [10 ** 9])
            q = min(avail, capq, matq)
            if q <= 0:
                continue
            runs.append({"order": o["id"], "station": s, "qty": q})
            cap[s] -= setup + q * ct
            last[s] = o["product"]
            done[o["id"]][s] += q
            for l in lines:
                stock[l["material"]] -= l["qty"] * q
    return runs, {}


def plan_purchases(briefing, master):
    """Naive rule: need - stock - on order, always from the fastest supplier."""
    PR, MT = master["products"], master["materials"]
    need, onorder = {}, {}
    for o in briefing["orders"]:
        first = list(PR[o["product"]]["routing_min_per_unit"])[0]
        rem = max(0, o["qty"] - o["wip"][first])
        for l in PR[o["product"]]["bom"]:
            need[l["material"]] = need.get(l["material"], 0) + rem * l["qty"]
    for p in briefing["purchase_orders"]:
        onorder[p["material"]] = onorder.get(p["material"], 0) + p["qty"]
    buys = []
    for m, n in need.items():
        short = n - briefing["stock"].get(m, 0) - onorder.get(m, 0)
        if short > 0 and m in MT:
            opt = sorted(MT[m]["supplier_options"], key=lambda x: x["lead_days"])[0]
            buys.append({"material": m, "supplier": opt["supplier"], "qty": int(short * 1.1), "expedite": False})
    return buys


def make_plan(briefing, master):
    runs, overtime = plan_production(briefing, master)
    return {"day": briefing["day"], "runs": runs, "overtime": overtime, "purchases": plan_purchases(briefing, master)}