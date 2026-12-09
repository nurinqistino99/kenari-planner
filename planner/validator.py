"""Plan validator. Every plan (from code OR from AI) must pass here before it is sent.
This is also a security layer: even if the AI is fooled by a hostile message, an invalid plan is blocked.

Two kinds of issue:
  ERROR   -> the line is dropped
  WARNING -> the plan is still sent, but the planner should know
"""

MAX_PURCHASE_VALUE_RM = 50_000   # a single purchase above this needs human approval (Phase 5)


def validate(plan, briefing, master):
    issues = []
    clean = {"day": briefing["day"], "runs": [], "overtime": {}, "purchases": []}

    def err(msg): issues.append({"level": "ERROR", "msg": msg})
    def warn(msg): issues.append({"level": "WARNING", "msg": msg})

    if plan.get("day") != briefing["day"]:
        err(f"plan is for day {plan.get('day')} but the current day is {briefing['day']}")

    stations, products, materials = master["stations"], master["products"], master["materials"]
    orders = {o["id"]: o for o in briefing["orders"]}

    # --- runs
    for r in plan.get("runs", []):
        o = orders.get(r.get("order"))
        s, q = r.get("station"), r.get("qty")
        if o is None:
            err(f"run {r}: order does not exist or is closed"); continue
        if s not in products[o["product"]]["routing_min_per_unit"]:
            err(f"run {r}: {o['product']} does not use station {s}"); continue
        if not isinstance(q, int) or q <= 0:
            err(f"run {r}: qty must be an integer > 0"); continue
        if q > o["qty"] * 1.15:
            warn(f"run {r}: qty exceeds 115% of order quantity {o['qty']}")
        if briefing["station_status"].get(s) == "DOWN":
            warn(f"run {r}: station {s} is DOWN today")
        clean["runs"].append({"order": o["id"], "station": s, "qty": q})

    # --- overtime
    for s, m in (plan.get("overtime") or {}).items():
        if s not in stations:
            err(f"overtime: station {s} does not exist"); continue
        if not isinstance(m, int) or m < 0:
            err(f"overtime {s}: must be an integer >= 0"); continue
        limit = master["overtime"]["max_min_per_station_per_day"]
        if m > limit:
            warn(f"overtime {s}: {m} min capped to {limit}"); m = limit
        if m:
            clean["overtime"][s] = m

    # --- purchases
    for p in plan.get("purchases", []):
        m, sup, q = p.get("material"), p.get("supplier"), p.get("qty")
        if m not in materials:
            err(f"purchase {p}: material does not exist"); continue
        opts = {o["supplier"]: o for o in materials[m]["supplier_options"]}
        if sup not in opts:
            err(f"purchase {p}: {sup} does not sell {m} (options: {list(opts)})"); continue
        if not isinstance(q, int) or q <= 0:
            err(f"purchase {p}: qty must be an integer > 0"); continue
        opt = opts[sup]
        if q < opt["moq"]:
            warn(f"purchase {m}: qty {q} < MOQ {opt['moq']}, simulator will round it up")
        value = q * materials[m]["unit_cost"] * opt["price_factor"] * (1.5 if p.get("expedite") else 1)
        if value > MAX_PURCHASE_VALUE_RM:
            warn(f"purchase {m}: value RM{value:,.0f} is large, needs human approval")
        line = {"material": m, "supplier": sup, "qty": q, "expedite": bool(p.get("expedite"))}
        if p.get("reason"):
            line["reason"] = str(p["reason"])[:300]   # kept for explanations; the simulator ignores it
        clean["purchases"].append(line)

    return clean, issues


def check_dry_run(dry):
    """Read the dry-run result and list the runs the simulator would cut down."""
    notes = []
    for r in dry.get("runs", []):
        if r.get("limited_by"):
            notes.append(f"{r['order']}@{r['station']}: requested {r['requested']}, got {r['done']} (limited by {r['limited_by']})")
    for w in dry.get("warnings", []):
        notes.append(w)
    return notes