"""Phase 2: rule-based production scheduler.

What it improves over the baseline (each rule has a measured reason, see README):
  R1  Scrap-aware start quantity: start enough units at the first station so that, after scrap at
      every later station, at least `qty` good units reach the last station. The baseline starts
      only 103%, so 6-station products (≈3.5% scrap) can get stuck just below qty forever.
  R2  Top-up: if an order's expected good output is still below qty, start extra units
      (never above the simulator's 115% limit).
  R3  Priority: orders that are late or due within URGENT_DAYS go first; among them, orders already
      started first, then highest penalty per minute of remaining work (a late order costs its
      penalty every day it stays open). Other orders follow by earliest due date.
      Without "started first", big half-finished orders starved behind new small ones (Phase 3 test).
  R4  Overtime only when it pays: for stations where urgent work was cut by capacity, project the
      next LOOKAHEAD_DAYS with and without overtime (our own mini simulation) and keep overtime only
      if the projected penalty drops by more than the overtime costs. A naive rule (overtime wherever
      urgent work is cut) cost more than it saved on practice1, because the extra units were still
      blocked by material or by other stations.
  R5  Changeover grouping: runs of the same product on a station are placed next to each other.
  R6  Kitting: start an order at its first station only for units whose material is available for
      ALL its stations, after reserving what units already in progress still need. Without this,
      low-priority starts eat material that urgent orders need later in their route.

`facts` (Phase 4, built by facts.build_facts from the messages): exact capacity loss per station and day,
yield drops, BOM changes (ECNs). Without facts the scheduler works on the briefing alone.
"""
import math

STATUS_FACTOR = {"UP": 1.0, "DEGRADED": 0.5, "DOWN": 0.0}
DEFAULT_SCRAP = {"S5": 0.01}          # every other station 0.5%
BASE_SCRAP = 0.005
MAX_START_FACTOR = 1.15               # simulator rule
URGENT_DAYS = 3                       # due within this many days counts as urgent (tested 0..4, 3 best)
KITTING = True                        # R6, see docstring


def scrap_rate(station, product, facts=None, day=None, include_drops=True):
    """Expected scrap at a station; a known yield drop (Phase 4) applies only on its days.
    include_drops=False is used for start quantities: starting extra units for a temporary yield drop
    wasted scarce material (measured +RM440 on 20 variants); the top-up rule R2 reacts instead."""
    rate = DEFAULT_SCRAP.get(station, BASE_SCRAP)
    if not include_drops:
        return rate
    if day is None:
        day = (facts or {}).get("day")
    for y in (facts or {}).get("yield_drops", []):
        if y["station"] == station and y.get("product") in (None, product) and day in y["days"]:
            rate = max(rate, y["scrap"])
    return rate


def expected_good_output(order, route, facts=None):
    """Good units expected at the last station from what is already done, after future scrap."""
    done = order["wip"]
    total = done[route[-1]]
    for i in range(len(route) - 1):
        waiting = done[route[i]] - done[route[i + 1]]     # units between station i and i+1
        survive = 1.0
        for s in route[i + 1:]:
            survive *= 1 - scrap_rate(s, order["product"], facts, include_drops=False)
        total += waiting * survive
    return total


def start_target(order, route, facts=None):
    """R1 + R2: how many units should have been started at the first station in total."""
    p = order["product"]
    route_yield = 1.0
    for s in route:
        route_yield *= 1 - scrap_rate(s, p, facts, include_drops=False)
    # good units we still expect from what has already been started (after future scrap)
    shortfall = order["qty"] - expected_good_output(order, route, facts)
    started = order["wip"][route[0]]
    target = started + (math.ceil(shortfall / route_yield) + 1 if shortfall > 0 else 0)
    return min(target, math.floor(order["qty"] * MAX_START_FACTOR))


def remaining_minutes(order, master):
    routing = master["products"][order["product"]]["routing_min_per_unit"]
    return sum(max(0, order["qty"] - order["wip"][s]) * ct for s, ct in routing.items())


def priority_key(order, day, master):
    """R3: smaller key = planned first.
    Urgent (late or due within URGENT_DAYS): orders already started first ("finish what you started":
    their material is already spent and they can be stuck forever behind new small orders), then
    highest penalty per minute of remaining work. Others: earliest due date."""
    slack = order["due"] - day
    if slack <= URGENT_DAYS:
        started = order["wip"][next(iter(order["wip"]))] > 0
        density = order["penalty_per_day"] / max(1.0, remaining_minutes(order, master))
        return (0, 0 if started else 1, -density, order["due"])
    return (1, order["due"], -order["penalty_per_day"])


def station_capacity(briefing, master, facts=None, day=None):
    """Minutes available per station. Known losses from messages (Phase 4) give exact minutes;
    otherwise today's status from the briefing (DEGRADED = half, a guess).
    For TODAY the briefing's status wins over a message estimate where it is certain: UP means the
    station is really back (the estimate, or its +0.5 day uncertainty buffer, was too pessimistic)
    and DOWN means nothing runs (the estimate was too optimistic). Found by the evaluation (Part B):
    a buffered half day on a station that was already back cost RM8,657 in one scenario."""
    day = briefing["day"] if day is None else day
    caps = {}
    for s, st in master["stations"].items():
        lost = (facts or {}).get("capacity_loss", {}).get((s, day))
        status = briefing.get("station_status", {}).get(s) if day == briefing["day"] else None
        if status in ("UP", "DOWN"):
            caps[s] = st["capacity_min_per_day"] * STATUS_FACTOR[status]
        elif lost is not None:
            caps[s] = max(0, st["capacity_min_per_day"] - lost)
        elif day == briefing["day"]:
            caps[s] = st["capacity_min_per_day"] * STATUS_FACTOR[briefing["station_status"][s]]
        else:
            caps[s] = st["capacity_min_per_day"]
    return caps


def bom_lines(product, station, master, facts=None, day=None):
    """BOM lines consumed at `station`, with known ECNs applied for `day` (default: today)."""
    if day is None:
        day = (facts or {}).get("day", 0)
    lines = [l for l in master["products"][product]["bom"] if l["station"] == station]
    for ecn in (facts or {}).get("ecns", []):                                     # Phase 4
        if ecn["product"] == product and ecn["effective_day"] <= day:
            lines = [l for l in lines if l["material"] != ecn["remove"]]
            if ecn["add"]["station"] == station:
                lines.append({"material": ecn["add"]["material"], "qty": ecn["add"]["qty"], "station": station})
    return lines


def _allocate(briefing, master, caps, facts):
    """Greedy pass: orders in priority order, each pushed through its stations (station order),
    limited by units available, capacity left (after setup) and material in stock."""
    ST, PR = master["stations"], master["products"]
    cap = dict(caps)
    stock = dict(briefing["stock"])
    last = dict(briefing["last_product_on_station"])
    runs, cut = [], {s: 0.0 for s in ST}     # cut = urgent minutes we could not fit (for R4)
    finished = set()                          # orders projected to complete today
    new_wip = {}                              # projected wip per order at end of day
    blocked = {}                              # order -> why it could not do all it wanted (explanations)

    orders = sorted(briefing["orders"], key=lambda o: priority_key(o, briefing["day"], master))

    # R6 kitting, step 1: units already in progress have first claim on the material they still
    # need at later stations (in priority order), so new starts cannot starve them.
    reserved = {}
    if KITTING:
        for o in orders:
            p = o["product"]
            route = list(PR[p]["routing_min_per_unit"])
            for i, s in enumerate(route[1:], start=1):
                waiting = o["wip"][route[0]] - o["wip"][s]
                for l in bom_lines(p, s, master, facts):
                    reserved[l["material"]] = reserved.get(l["material"], 0) + waiting * l["qty"]
        free = {m: stock.get(m, 0) - reserved.get(m, 0) for m in set(stock) | set(reserved)}

    for o in orders:
        p = o["product"]
        route = list(PR[p]["routing_min_per_unit"])
        done = dict(o["wip"])
        urgent = o["due"] - briefing["day"] <= URGENT_DAYS
        for i, s in enumerate(route):
            ct = PR[p]["routing_min_per_unit"][s]
            if i == 0:
                avail = start_target(o, route, facts) - done[s]
            else:
                avail = done[route[i - 1]] - done[s]
            if avail <= 0:
                continue
            setup = 0 if last[s] == p else ST[s]["setup_min"]
            capq = int((cap[s] - setup) // ct) if cap[s] > setup else 0
            lines = bom_lines(p, s, master, facts)
            mat_by_line = [(int(stock.get(l["material"], 0) // l["qty"]), l["material"]) for l in lines]
            if KITTING and i == 0:
                # R6 kitting, step 2: start only as many units as can get material at EVERY station
                kit = [l for st_ in route for l in bom_lines(p, st_, master, facts)]
                mat_by_line = [(int(max(0, free.get(l["material"], 0)) // l["qty"]), l["material"]) for l in kit]
            matq, short_mat = min(mat_by_line) if mat_by_line else (10 ** 9, None)
            q = min(avail, capq, matq)
            if q < avail and o["id"] not in blocked:
                blocked[o["id"]] = ({"reason": "material", "material": short_mat, "station": s} if matq <= capq
                                    else {"reason": "capacity", "station": s})
            if urgent and capq < min(avail, matq):
                cut[s] += (min(avail, matq) - max(q, 0)) * ct + (setup if q <= 0 else 0)
            if q <= 0:
                continue
            runs.append({"order": o["id"], "station": s, "qty": q})
            cap[s] -= setup + q * ct
            last[s] = p
            # units leaving this station after expected scrap feed the next station today
            done[s] += int(round(q * (1 - scrap_rate(s, p, facts))))
            for l in lines:
                stock[l["material"]] -= l["qty"] * q
            if KITTING and i == 0:   # the kit for these new units is now taken from the free pool
                for st_ in route:
                    for l in bom_lines(p, st_, master, facts):
                        free[l["material"]] = free.get(l["material"], 0) - l["qty"] * q
        new_wip[o["id"]] = done
        if done[route[-1]] >= o["qty"]:
            finished.add(o["id"])
    state = {"wip": new_wip, "stock": stock, "last": last, "blocked": blocked}
    return runs, cut, finished, state


def _group_changeovers(runs, briefing, master):
    """R5: within each station keep the first occurrence order of products but put runs of the same
    product together. The simulator executes runs station by station, so this only removes setups."""
    by_station = {}
    for r in runs:
        by_station.setdefault(r["station"], []).append(r)
    order_product = {o["id"]: o["product"] for o in briefing["orders"]}
    out = []
    for s in sorted(by_station):
        lst = by_station[s]
        first_seen = {}
        for idx, r in enumerate(lst):
            first_seen.setdefault(order_product[r["order"]], idx)
        lst = sorted(enumerate(lst), key=lambda x: (first_seen[order_product[x[1]["order"]]], x[0]))
        out.extend(r for _, r in lst)
    return out


LOOKAHEAD_DAYS = 3


def projected_penalty(briefing, master, caps_today, facts=None, days=LOOKAHEAD_DAYS, arrivals=None):
    """Rolling-horizon estimate: run our own allocator for today (with the given capacity) and the
    next days (known capacity losses, no overtime), and add up the late penalties the simulator would
    charge. `arrivals` = {day: {material: qty}} for the days after today; default = open purchase
    orders on their promised day. Days after the scenario's last day are not counted."""
    if arrivals is None:
        arrivals = {}
        for po in briefing["purchase_orders"]:
            arrivals.setdefault(po["promised_arrival"], {}).setdefault(po["material"], 0)
            arrivals[po["promised_arrival"]][po["material"]] += po["qty"]
    last = briefing.get("last_day", 10 ** 9)
    b = {**briefing, "orders": [dict(o, wip=dict(o["wip"])) for o in briefing["orders"]],
         "stock": dict(briefing["stock"]), "last_product_on_station": dict(briefing["last_product_on_station"])}
    total = 0.0
    for k in range(days):
        day = briefing["day"] + k
        if day > last:
            break
        b["day"] = day
        if k > 0:
            for m, q in arrivals.get(day, {}).items():
                b["stock"][m] = b["stock"].get(m, 0) + q
        caps = caps_today if k == 0 else station_capacity(briefing, master, facts, day=day)   # known future losses
        fx = dict(facts, day=day) if facts else facts          # BOM changes and yield drops of that day
        _, _, finished, st = _allocate(b, master, caps, fx)
        b["stock"], b["last_product_on_station"] = st["stock"], st["last"]
        still_open = []
        for o in b["orders"]:
            o["wip"] = st["wip"].get(o["id"], o["wip"])
            if o["id"] in finished:
                continue
            if day >= o["due"]:
                total += o["penalty_per_day"]
            still_open.append(o)
        b["orders"] = still_open
    return total


def plan_production(briefing, master, facts=None):
    caps = station_capacity(briefing, master, facts)
    runs, cut, _, _ = _allocate(briefing, master, caps, facts)

    # R4: candidate overtime where urgent work was cut by capacity; keep it only if the
    # projected penalty over the next LOOKAHEAD_DAYS drops by more than the overtime costs.
    max_ot = master["overtime"]["max_min_per_station_per_day"]
    ot_cost = master["overtime"]["cost_per_min"]
    candidate = {s: int(min(max_ot, math.ceil(m))) for s, m in cut.items() if m > 0 and caps[s] > 0}
    overtime = {}
    if candidate:
        base_pen = projected_penalty(briefing, master, caps, facts)

        def gain(ot):
            pen = projected_penalty(briefing, master, {s: caps[s] + ot.get(s, 0) for s in caps}, facts)
            return base_pen - pen - ot_cost * sum(ot.values())

        best = gain(candidate)
        if best > 0:
            overtime = dict(candidate)
            for s in list(overtime):               # drop stations whose overtime does not help
                test = {k: v for k, v in overtime.items() if k != s}
                g = gain(test)
                if g >= best:
                    overtime, best = test, g
            runs, _, _, _ = _allocate(briefing, master, {s: caps[s] + overtime.get(s, 0) for s in caps}, facts)

    return _group_changeovers(runs, briefing, master), overtime