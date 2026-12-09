"""Phase 5: project the coming days with our own scheduler to tell the planner, for every open order,
WHEN it will finish and WHY it would be late. Used for explanations, risk flags and before/after.

The projection uses: today's plan capacity, known capacity losses, BOM changes on their day, open
purchase orders at their expected arrival (announced delays included) and the purchases planned
today. It does not know orders that have not arrived yet, so it is a best estimate, not a promise."""
from planner import forecast
from planner.production import _allocate, station_capacity
from planner.purchasing import expected_arrival

HORIZON_DAYS = 12


def _arrivals(briefing, master, facts, plan):
    """{day: {material: qty}} from open POs (realistic arrival) and today's planned purchases."""
    t = briefing["day"]
    history = forecast.load_history()
    out = {}
    for po in briefing["purchase_orders"]:
        d = max(t, expected_arrival(po, history, facts, pessimistic=False))
        out.setdefault(d, {}).setdefault(po["material"], 0)
        out[d][po["material"]] += po["qty"]
    for p in (plan or {}).get("purchases", []):
        opt = next((o for o in master["materials"][p["material"]]["supplier_options"] if o["supplier"] == p["supplier"]), None)
        if not opt:
            continue
        d = t + (master.get("expedite", {}).get("lead_days", 2) if p.get("expedite") else opt["lead_days"])
        q = max(p["qty"], opt["moq"])
        out.setdefault(d, {}).setdefault(p["material"], 0)
        out[d][p["material"]] += q
    return out


def project_orders(briefing, master, facts=None, plan=None, days=HORIZON_DAYS):
    """Returns {order_id: {finish_day, late_days, penalty, cause, ...}} and the arrivals used.
    cause = most frequent blocking reason before the order finishes (or until the horizon)."""
    t, last = briefing["day"], briefing.get("last_day", 10 ** 9)
    arrivals = _arrivals(briefing, master, facts, plan)
    b = {**briefing, "orders": [dict(o, wip=dict(o["wip"])) for o in briefing["orders"]],
         "stock": dict(briefing["stock"]), "last_product_on_station": dict(briefing["last_product_on_station"])}
    caps_today = station_capacity(briefing, master, facts)
    for s, m in (plan or {}).get("overtime", {}).items():
        caps_today[s] = caps_today.get(s, 0) + m
    finish, causes = {}, {}
    for k in range(days):
        day = t + k
        if day > last or not b["orders"]:
            break
        b["day"] = day
        for m, q in arrivals.get(day, {}).items():      # deliveries arrive before production starts
            b["stock"][m] = b["stock"].get(m, 0) + q
        caps = caps_today if k == 0 else station_capacity(briefing, master, facts, day=day)
        fx = dict(facts, day=day) if facts else facts
        _, _, finished, st = _allocate(b, master, caps, fx)
        b["stock"], b["last_product_on_station"] = st["stock"], st["last"]
        for oid, why in st["blocked"].items():
            key = (why["reason"], why.get("material") or why["station"])
            causes.setdefault(oid, {}).setdefault(key, 0)
            causes[oid][key] += 1
        still = []
        for o in b["orders"]:
            o["wip"] = st["wip"].get(o["id"], o["wip"])
            if o["id"] in finished:
                finish[o["id"]] = day
            else:
                still.append(o)
        b["orders"] = still

    end = min(t + days - 1, last)
    out = {}
    for o in briefing["orders"]:
        fd = finish.get(o["id"])
        late = max(0, (fd if fd is not None else end + 1) - o["due"]) if (fd is None or fd > o["due"]) else 0
        horizon_late = fd is None and end < last          # unknown: did not finish within the horizon
        c = causes.get(o["id"], {})
        main = max(c, key=c.get) if c else None
        out[o["id"]] = {
            "order": o["id"], "product": o["product"], "qty": o["qty"], "due": o["due"], "rush": o.get("rush", False),
            "penalty_per_day": o["penalty_per_day"], "finish_day": fd, "late_days": late,
            "penalty": late * o["penalty_per_day"], "beyond_horizon": horizon_late,
            "cause": {"reason": main[0], "what": main[1]} if main else None,
            "next_arrival": next((d for d in sorted(arrivals) if main and main[0] == "material" and main[1] in arrivals[d]), None),
        }
    return out


def cause_text(p, facts=None):
    """Plain-words reason for one projected order."""
    c = p.get("cause")
    if not c:
        return "not enough working time before the due date" if p["late_days"] else ""
    if c["reason"] == "material":
        arr = f"; next delivery expected day {p['next_arrival']}" if p.get("next_arrival") else "; no delivery on order yet"
        return f"waiting for {c['what']}{arr}"
    s = c["what"]
    losses = sorted(d for (st, d), m in (facts or {}).get("capacity_loss", {}).items() if st == s and m > 0)
    if losses:
        return f"{s} capacity reduced (days {losses[0]}-{losses[-1]}) and busy with higher-priority orders"
    return f"{s} fully booked by higher-priority orders"