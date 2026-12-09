"""Phase 4: turn parsed messages into planning facts, in CODE (not AI).

Split of work:
  - the parser (LLM or regex fallback) EXTRACTS what a message says, in the schema below
    ("S2 is down for about 2 days from day 6", "ECN: GW300 replaces IC-WIFI with IC-WIFI2 from day 14")
  - this module CHECKS every value against master data and CONVERTS it into numbers the planner
    uses (minutes lost per station per day, delay windows, BOM changes, ...).
So a model can never invent a station, material or supplier, and all arithmetic is deterministic.

Parsed fact schema (one message can give several facts; unused fields are null):
  type                    breakdown | supplier_delay | bom_change | quality_hold | yield_drop | order_info | none
  station                 S1..S6
  start_day, end_day      working days (end_day inclusive)
  duration_days           e.g. 2 or 2.5 (breakdowns)
  capacity_lost_fraction  1.0 = down, 0.5 = half capacity
  hours_lost              when the message gives hours instead of days
  already_resolved        true if the problem is over (e.g. "lost 6 hours yesterday, fixed")
  supplier                KLTRADE | PACIFIC-ASIA
  delay_days              supplier delay
  product, old_material, new_material, qty_per_unit   (bom_change)
  material, qty           (quality_hold)
  yield_pct               e.g. 92 (yield_drop); scrap = 1 - yield
  order_id                (order_info)
  uncertain               true for vague estimates ("about", "maybe", "thinks")
  evidence                short exact quote from the message that supports the fact
"""

FACT_TYPES = ("breakdown", "supplier_delay", "bom_change", "quality_hold", "yield_drop", "order_info", "none")
UNCERTAINTY_BUFFER_DAYS = 0.5   # vague repair estimates are usually optimistic: plan for half a day more
OPEN_END_DAY = 999              # "everything arriving from day 20" has no end
MAX_DAYS_AHEAD = 60
MAX_DELAY_DAYS = 30
MAX_QTY = 1_000_000


class FactError(ValueError):
    pass


def _int(v, name, lo, hi):
    if v is None:
        raise FactError(f"{name} missing")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise FactError(f"{name} not a number: {v!r}")
    if f != int(f):
        raise FactError(f"{name} must be a whole number: {v!r}")
    if not lo <= f <= hi:
        raise FactError(f"{name}={v} out of range [{lo}, {hi}]")
    return int(f)


def _num(v, name, lo, hi):
    if v is None:
        raise FactError(f"{name} missing")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise FactError(f"{name} not a number: {v!r}")
    if not lo <= f <= hi:
        raise FactError(f"{name}={v} out of range [{lo}, {hi}]")
    return f


def _station(v, master):
    if v not in master["stations"]:
        raise FactError(f"unknown station {v!r}")
    return v


def _material(v, master):
    if v not in master["materials"]:
        raise FactError(f"unknown material {v!r}")
    return v


def _product(v, master):
    if v not in master["products"]:
        raise FactError(f"unknown product {v!r}")
    return v


def _supplier(v, master):
    if v not in master["suppliers"]:
        raise FactError(f"unknown supplier {v!r}")
    return v


def normalize(parsed, msg_day, master):
    """Convert ONE parsed fact into planner facts. Raises FactError if anything is invalid.
    Returns a list of normalized facts, each with a 'kind'."""
    t = parsed.get("type")
    if t not in FACT_TYPES:
        raise FactError(f"unknown fact type {t!r}")
    lo, hi = msg_day - 5, msg_day + MAX_DAYS_AHEAD

    if t == "breakdown":
        s = _station(parsed.get("station"), master)
        cap = master["stations"][s]["capacity_min_per_day"]
        if parsed.get("already_resolved"):
            # over already: a loss earlier today still reduces today's capacity; older ones are history
            day = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day - 1, "start_day", lo, hi)
            minutes = int(round(_num(parsed.get("hours_lost") or 0, "hours_lost", 0, 24) * 60))
            return [{"kind": "past_loss" if day < msg_day else "capacity_loss", "station": s, "day": day, "minutes": minutes}]
        start = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day, "start_day", lo, hi)
        frac = _num(parsed.get("capacity_lost_fraction") if parsed.get("capacity_lost_fraction") is not None else 1.0,
                    "capacity_lost_fraction", 0.05, 1.0)
        if parsed.get("duration_days") is not None:
            dur = _num(parsed["duration_days"], "duration_days", 0.1, 30)
        elif parsed.get("end_day") is not None:
            dur = _int(parsed["end_day"], "end_day", start, hi) - start + 1
        elif parsed.get("hours_lost") is not None:
            dur = _num(parsed["hours_lost"], "hours_lost", 0.1, 24 * 30) * 60 / cap / frac
        else:
            raise FactError("breakdown without duration")
        if parsed.get("uncertain"):
            dur += UNCERTAINTY_BUFFER_DAYS
        out, d, left = [], start, dur
        while left > 1e-9:
            part = min(1.0, left)
            out.append({"kind": "capacity_loss", "station": s, "day": d, "minutes": int(round(cap * frac * part))})
            d, left = d + 1, left - part
        return out

    if t == "supplier_delay":
        sup = _supplier(parsed.get("supplier"), master)
        a = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day, "start_day", lo, hi)
        b = parsed.get("end_day")
        b = OPEN_END_DAY if b is None else _int(b, "end_day", a, OPEN_END_DAY)
        delay = _int(parsed.get("delay_days"), "delay_days", 1, MAX_DELAY_DAYS)
        return [{"kind": "supplier_delay", "supplier": sup, "arr_from": a, "arr_to": b, "delay_days": delay, "announce_day": msg_day}]

    if t == "bom_change":
        p = _product(parsed.get("product"), master)
        eff = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day, "start_day", lo, hi)
        new = _material(parsed.get("new_material") or parsed.get("old_material"), master)
        old = parsed.get("old_material") or new
        old = _material(old, master)
        bom = {l["material"]: l for l in master["products"][p]["bom"]}
        if old not in bom:
            raise FactError(f"{p} does not use {old} (cannot replace it)")
        qty = _num(parsed.get("qty_per_unit") if parsed.get("qty_per_unit") is not None else bom[old]["qty"],
                   "qty_per_unit", 0.001, 100)
        qty = int(qty) if qty == int(qty) else qty
        return [{"kind": "ecn", "product": p, "effective_day": eff, "remove": old,
                 "add": {"material": new, "qty": qty, "station": bom[old]["station"]}}]

    if t == "quality_hold":
        m = _material(parsed.get("material"), master)
        q = _int(parsed.get("qty"), "qty", 1, MAX_QTY)
        day = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day, "start_day", lo, hi)
        return [{"kind": "quality_hold", "material": m, "qty": q, "day": day}]

    if t == "yield_drop":
        s = _station(parsed.get("station"), master)
        p = parsed.get("product")
        p = _product(p, master) if p else None
        y = _num(parsed.get("yield_pct"), "yield_pct", 50, 99.9)
        a = _int(parsed.get("start_day") if parsed.get("start_day") is not None else msg_day, "start_day", lo, hi)
        b = _int(parsed.get("end_day") if parsed.get("end_day") is not None else a, "end_day", a, hi)
        return [{"kind": "yield_drop", "station": s, "product": p, "scrap": round(1 - y / 100, 4), "days": list(range(a, b + 1))}]

    if t == "order_info":
        return [{"kind": "order_info", "order_id": str(parsed.get("order_id") or "")[:20]}]
    return []


def build_facts(normalized, today):
    """Aggregate normalized facts (from all messages so far) into the dict the planner reads."""
    f = {"day": today, "capacity_loss": {}, "supplier_delays": [], "ecns": [], "quality_holds": [],
         "yield_drops": [], "past_losses": []}
    for x in normalized:
        k = x["kind"]
        if k == "capacity_loss":
            key = (x["station"], x["day"])
            f["capacity_loss"][key] = max(f["capacity_loss"].get(key, 0), x["minutes"])   # a later update may repeat a loss
        elif k == "supplier_delay":
            f["supplier_delays"].append(x)
        elif k == "ecn":
            f["ecns"].append(x)
        elif k == "quality_hold":
            f["quality_holds"].append(x)
        elif k == "yield_drop":
            f["yield_drops"].append(x)
        elif k == "past_loss":
            f["past_losses"].append(x)
    f["supplier_delays"].sort(key=lambda x: x["announce_day"])
    return f


def to_json(facts):
    """Facts dict -> JSON-safe dict (capacity_loss has tuple keys)."""
    if not facts:
        return None
    out = dict(facts)
    out["capacity_loss"] = [{"station": s, "day": d, "minutes": m} for (s, d), m in sorted(facts["capacity_loss"].items())]
    return out


def from_json(data):
    if not data:
        return None
    out = dict(data)
    out["capacity_loss"] = {(x["station"], x["day"]): x["minutes"] for x in data.get("capacity_loss", [])}
    return out