"""Phase 3: material requirements planning (MRP) and purchasing.

For every material we build a day-by-day projection over HORIZON_DAYS:

    projected[d] = stock + arrivals up to d - demand up to d

  demand   = firm demand from open orders (units still to be processed at the station where the
             material is used, needed NEED_LEAD_DAYS before the due date)
           + forecast demand from expected new orders (history rate, from FORECAST_START_DAYS on)
  arrivals = open purchase orders at their EXPECTED arrival: promised day + the supplier's usual
             delay from history (+ announced delays once Phase 4 reads them from messages)

Then, per material:
  P1  Expedite (2 days, price x1.5) only for FIRM shortages that no normal delivery can cover in
      time, and only if the premium is smaller than the late penalty it avoids (penalty days of the
      orders really left without material, counted up to the scenario's last day).
  P2  Normal purchase: each supplier option has an expected arrival day A (lead + usual delay).
      Buy from an option when the first projected shortage falls in [A, A + 1], i.e. today is the
      last sensible day to order from it. Options are tried cheapest first, so cheap overseas stock
      is ordered early for forecast demand and the local distributor covers what is left.
  P3  Quantity: enough to stay above the safety stock until A + COVER_DAYS, rounded up to the
      supplier's MOQ and order multiple.

Why buy generously: purchase price is not part of the score, holding stock costs only 0.05% of its
value per day, while one late order costs RM150-1500 per day.

Every decision carries a short `reason` string (used for explanations in Phase 5).
"""
import math

from planner import forecast
from planner.production import bom_lines, start_target

HORIZON_DAYS = 20
NEED_LEAD_DAYS = 1          # material for an order is needed this many days before its due date (tested 0..5)
FORECAST_START_DAYS = 3     # new orders received from tomorrow need material from about day t+3
SAFETY_DAYS = 3             # safety stock = this many days of forecast use (tested 0..6)
COVER_DAYS = 8              # a purchase covers demand up to its arrival + this many days (tested 3..12)
EXPEDITE_LEAD = 2           # overwritten from /master
EXPEDITE_FACTOR = 1.5
EXPEDITE_MARGIN = 1.1       # expedite only if penalty avoided > this x premium (1.0-3.0 tested; 1.1 best with facts)
USE_HORIZON_END = True      # expedite value counts penalty days only up to the scenario's last day


def _round_qty(qty, opt):
    qty = max(qty, opt["moq"])
    return int(math.ceil(qty / opt["order_multiple"]) * opt["order_multiple"])


def expected_delay(supplier, history):
    return history["suppliers"].get(supplier, {}).get("planning_delay", 0)


def expected_arrival(po, history, facts=None, pessimistic=True, exp_lead=EXPEDITE_LEAD):
    """When a purchase order will really arrive.
    Announced supplier delays (Phase 4) are applied in the order they were announced, only to POs
    that already existed at the announcement (that is how the supplier's message works: it is about
    shipments already on the way) and whose current expected arrival falls in the delay window.
    Without an announced delay:
      pessimistic=True  -> promised + the supplier's usual delay from history (for normal buying,
                           where extra safety is cheap)
      pessimistic=False -> promised day (for expedite decisions, where being wrong costs real money)
    Expedited orders (2-day air freight) get no history delay: history describes normal shipments."""
    arrival, announced = po["promised_arrival"], False
    for d in (facts or {}).get("supplier_delays", []):
        if (d["supplier"] == po["supplier"] and po.get("ordered_day", 0) < d["announce_day"]
                and d["arr_from"] <= arrival <= d["arr_to"]):
            arrival += d["delay_days"]
            announced = True
    if announced:
        return arrival
    expedited = po["promised_arrival"] - po.get("ordered_day", 0) <= exp_lead and po.get("ordered_day", 0) > 0
    if pessimistic and not expedited:
        return arrival + expected_delay(po["supplier"], history)
    return arrival


def build_demand(briefing, master, history, facts=None):
    """Returns firm[material][day], forecast[material][day] and, for P1, which orders need what."""
    t = briefing["day"]
    days = range(t, t + HORIZON_DAYS)
    firm, fc, users = {}, {}, {}
    for o in briefing["orders"]:
        p = o["product"]
        route = list(master["products"][p]["routing_min_per_unit"])
        target = start_target(o, route, facts)
        need_day = max(t, o["due"] - NEED_LEAD_DAYS)
        for s in route:
            remaining = max(0, target - o["wip"][s])
            if remaining == 0:
                continue
            for l in bom_lines(p, s, master, facts, day=need_day):
                m = l["material"]
                firm.setdefault(m, {}).setdefault(need_day, 0)
                firm[m][need_day] += remaining * l["qty"]
                users.setdefault(m, []).append((o, need_day, remaining * l["qty"]))
    for d in days:
        if d < t + FORECAST_START_DAYS:
            continue
        for p, rate in history["product_rate"].items():
            for s in master["products"][p]["routing_min_per_unit"]:
                for l in bom_lines(p, s, master, facts, day=d):
                    fc.setdefault(l["material"], {}).setdefault(d, 0)
                    fc[l["material"]][d] += rate * l["qty"]
    return firm, fc, users


def projection(m, briefing, firm, fc, arrivals, include_forecast=True):
    t = briefing["day"]
    level = briefing["stock"].get(m, 0)
    out = {}
    for d in range(t, t + HORIZON_DAYS):
        level += arrivals.get(d, 0)
        level -= firm.get(m, {}).get(d, 0)
        if include_forecast:
            level -= fc.get(m, {}).get(d, 0)
        out[d] = level
    return out


def plan_purchases(briefing, master, facts=None, history=None):
    history = history or forecast.load_history()
    t = briefing["day"]
    exp_lead = master.get("expedite", {}).get("lead_days", EXPEDITE_LEAD)
    exp_factor = master.get("expedite", {}).get("price_factor", EXPEDITE_FACTOR)
    firm, fc, users = build_demand(briefing, master, history, facts)
    horizon_end = briefing.get("last_day") if USE_HORIZON_END else None
    rate = forecast.material_rate(master, history)

    # expected arrivals per material and day, pessimistic (normal buying) and realistic (expedite).
    # Quality holds (Phase 4) are negative arrivals.
    arrivals = {"pess": {}, "real": {}}
    for po in briefing["purchase_orders"]:
        for kind, pess in (("pess", True), ("real", False)):
            d = max(t, expected_arrival(po, history, facts, pessimistic=pess, exp_lead=exp_lead))
            arrivals[kind].setdefault(po["material"], {}).setdefault(d, 0)
            arrivals[kind][po["material"]][d] += po["qty"]
    for h in (facts or {}).get("quality_holds", []):
        if h["day"] > t:        # a hold for today is already taken out of stock by rules.make_plan
            for kind in arrivals:
                arrivals[kind].setdefault(h["material"], {}).setdefault(h["day"], 0)
                arrivals[kind][h["material"]][h["day"]] -= h["qty"]

    buys = []
    for m, info in master["materials"].items():
        if m not in firm and m not in fc:
            continue
        arr = arrivals["pess"].setdefault(m, {})
        arr_real = arrivals["real"].setdefault(m, {})
        options = []
        for opt in info["supplier_options"]:
            a = t + opt["lead_days"] + expected_delay(opt["supplier"], history)
            options.append(dict(opt, arrival=a, arrival_promised=t + opt["lead_days"]))
        if not options:
            continue
        earliest_normal = min(o["arrival"] for o in options)
        safety = SAFETY_DAYS * rate.get(m, 0)

        # P1 expedite: FIRM shortages (realistic arrivals) before a normal order placed today would
        # arrive on its promised day. Value = penalty days each affected order avoids after its due date.
        normal_by = min(o["arrival_promised"] for o in options)
        exp_arrival = t + exp_lead
        proj_firm = projection(m, briefing, firm, fc, arr_real, include_forecast=False)
        window = [d for d in proj_firm if exp_arrival <= d < normal_by]
        gap = max([0] + [-proj_firm[d] for d in window])
        if gap > 0:
            # value = penalty days avoided by the orders that are really uncovered (projected firm
            # stock negative on their need day). Tested against a full simulation of the coming days
            # (Phase 4): that one under-valued expedites because it cannot see orders not yet received,
            # which also use the extra (MOQ-rounded) stock, and it scored worse on 20 variants.
            end = horizon_end if horizon_end is not None else 10 ** 9
            avoided, n_orders = 0.0, 0
            for o, nd, _ in users.get(m, []):
                if nd >= normal_by or proj_firm.get(nd, 0) >= 0:
                    continue
                # finishes about one day after the material arrives; penalty days only count up to
                # the end of the planning horizon (briefing last_day; in a live factory set it to None)
                late_without = max(0, min(normal_by + 1, end + 1) - o["due"])
                late_with = max(0, min(exp_arrival + 1, end + 1) - o["due"])
                if late_without > late_with:
                    avoided += o["penalty_per_day"] * (late_without - late_with)
                    n_orders += 1
            best = None
            for opt in options:
                q = _round_qty(math.ceil(gap), opt)
                premium = q * info["unit_cost"] * opt["price_factor"] * (exp_factor - 1)
                if best is None or premium < best[1]:
                    best = (opt, premium, q)
            opt, premium, q = best
            if avoided > EXPEDITE_MARGIN * premium:
                buys.append({"material": m, "supplier": opt["supplier"], "qty": q, "expedite": True,
                             "reason": f"firm shortage of {math.ceil(gap)} before day {normal_by}; "
                                       f"premium RM{premium:,.0f} < penalty avoided RM{avoided:,.0f} ({n_orders} orders)"})
                arr[exp_arrival] = arr.get(exp_arrival, 0) + q
                arr_real[exp_arrival] = arr_real.get(exp_arrival, 0) + q

        # P2 + P3 normal purchase, cheapest option first
        proj = projection(m, briefing, firm, fc, arr)
        below = [d for d in sorted(proj) if proj[d] < safety]
        if not below:
            continue
        first_short = below[0]
        for opt in sorted(options, key=lambda o: (o["price_factor"], o["arrival"])):
            a = opt["arrival"]
            if first_short > a + 1:
                break                     # we can still order this (cheaper) option tomorrow: wait
            if first_short < a and a != earliest_normal:
                continue                  # this option is too slow, try a faster one
            cover_to = min(a + COVER_DAYS, t + HORIZON_DAYS - 1)
            # only days from arrival on: a purchase today cannot help the days before it arrives
            lowest = min(proj[d] for d in proj if a <= d <= cover_to)
            need = safety - lowest
            if need <= 0:
                break
            q = _round_qty(math.ceil(need), opt)
            buys.append({"material": m, "supplier": opt["supplier"], "qty": q, "expedite": False,
                         "reason": f"projected below safety ({safety:,.0f}) from day {first_short}; "
                                   f"arrives ~day {a}, covers to day {cover_to}"})
            break
    return buys