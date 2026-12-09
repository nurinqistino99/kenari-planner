"""Phase 6: the data behind the four planner screens (README section 4b), computed from what the
planner saved (briefing, plan version, facts, explanation). Pure functions, so they can be tested.

  materials()  what each material is needed for, stock, what is on order and when it REALLY arrives
               (announced delays included), where shortages happen, what we decided to buy
  orders()     job order queue by due date and priority, progress per station, risk and cause,
               what is planned today at each station
  machines()   up / degraded / down, estimated return, capacity left today and next days, overtime
  changes()    what changed and why, effect on the plan, before -> after, messages and approvals
"""
from planner import forecast, purchasing
from planner import projection as PJ
from planner.facts import OPEN_END_DAY

HORIZON = 12


def _po_rows(briefing, master, facts):
    history = forecast.load_history()
    rows = []
    for po in briefing["purchase_orders"]:
        exp = purchasing.expected_arrival(po, history, facts, pessimistic=False)
        rows.append({"po": po["id"], "material": po["material"], "supplier": po["supplier"], "qty": po["qty"],
                     "ordered_day": po["ordered_day"], "promised": po["promised_arrival"], "expected": exp,
                     "delay": exp - po["promised_arrival"]})
    return rows


def materials(briefing, plan, master, facts):
    t = briefing["day"]
    history = forecast.load_history()
    firm, fc, users = purchasing.build_demand(briefing, master, history, facts)
    pos = _po_rows(briefing, master, facts)
    buys = {}
    for p in (plan or {}).get("purchases", []):
        opt = next(o for o in master["materials"][p["material"]]["supplier_options"] if o["supplier"] == p["supplier"])
        arrive = t + (master.get("expedite", {}).get("lead_days", 2) if p.get("expedite") else opt["lead_days"])
        buys.setdefault(p["material"], []).append(dict(p, arrives=arrive, qty=max(p["qty"], opt["moq"])))
    rows = []
    for m, info in master["materials"].items():
        m_pos = [x for x in pos if x["material"] == m]
        if m not in firm and m not in fc and not m_pos and m not in buys:
            continue
        level, series, first_short, worst = briefing["stock"].get(m, 0), [], None, 0
        for d in range(t, t + HORIZON):
            level += sum(x["qty"] for x in m_pos if max(t, x["expected"]) == d)
            level += sum(b["qty"] for b in buys.get(m, []) if b["arrives"] == d)
            level -= firm.get(m, {}).get(d, 0)
            series.append(round(level, 2))
            if level < 0 and first_short is None:
                first_short = d
            worst = min(worst, level)
        need = sum(v for d, v in firm.get(m, {}).items() if d < t + HORIZON)
        fc_need = sum(v for d, v in fc.get(m, {}).items() if d < t + HORIZON)
        top = {}
        for o, nd, q in users.get(m, []):
            top.setdefault(o["id"], {"order": o["id"], "product": o["product"], "need_day": nd, "qty": 0})
            top[o["id"]]["qty"] += q
        status = "SHORT" if first_short is not None else ("LOW" if level - fc_need < 0 else "OK")
        rows.append({
            "material": m, "name": info["name"], "unit_cost": info["unit_cost"], "stock": briefing["stock"].get(m, 0),
            "need_orders": round(need, 2), "need_forecast": round(fc_need), "on_order": m_pos,
            "on_order_qty": sum(x["qty"] for x in m_pos), "buys": buys.get(m, []), "series": series,
            "first_short_day": first_short, "short_qty": round(-worst, 2) if worst < 0 else 0, "status": status,
            "users": sorted(top.values(), key=lambda x: x["need_day"])[:6],
            "suppliers": [o["supplier"] for o in info["supplier_options"]],
        })
    order = {"SHORT": 0, "LOW": 1, "OK": 2}
    rows.sort(key=lambda r: (order[r["status"]], r["first_short_day"] or 999, r["material"]))
    return rows


def orders(briefing, plan, master, facts, proj):
    t = briefing["day"]
    planned = {}
    for r in (plan or {}).get("runs", []):
        planned.setdefault(r["order"], {})[r["station"]] = r["qty"]
    rows = []
    for o in briefing["orders"]:
        p = proj.get(o["id"], {})
        route = list(master["products"][o["product"]]["routing_min_per_unit"])
        late_now = t > o["due"]
        status = "LATE" if late_now else ("AT RISK" if p.get("late_days") else "ON TRACK")
        rows.append({
            "order": o["id"], "product": o["product"], "qty": o["qty"], "due": o["due"], "days_left": o["due"] - t,
            "penalty_per_day": o["penalty_per_day"], "rush": o.get("rush", False), "status": status,
            "progress": [{"station": s, "done": o["wip"][s], "planned": planned.get(o["id"], {}).get(s, 0)} for s in route],
            "finish_day": p.get("finish_day"), "late_days": p.get("late_days", 0), "penalty_est": p.get("penalty", 0),
            "cause": PJ.cause_text(p, facts) if p.get("late_days") else "",
        })
    rank = {"LATE": 0, "AT RISK": 1, "ON TRACK": 2}
    rows.sort(key=lambda r: (rank[r["status"]], r["due"], -r["penalty_per_day"]))
    return rows


def machines(briefing, plan, master, facts):
    t = briefing["day"]
    prod = {o["id"]: o["product"] for o in briefing["orders"]}
    losses = (facts or {}).get("capacity_loss", {})
    used, last = {}, dict(briefing["last_product_on_station"])
    for r in (plan or {}).get("runs", []):
        s, p = r["station"], prod.get(r["order"])
        if p is None:
            continue
        setup = 0 if last.get(s) == p else master["stations"][s]["setup_min"]
        used[s] = used.get(s, 0) + setup + r["qty"] * master["products"][p]["routing_min_per_unit"][s]
        last[s] = p
    rows = []
    for s, st in master["stations"].items():
        cap = st["capacity_min_per_day"]
        loss_today = losses.get((s, t))
        status = briefing["station_status"][s]
        cap_today = cap - loss_today if loss_today is not None else cap * {"UP": 1, "DEGRADED": 0.5, "DOWN": 0}[status]
        ot = (plan or {}).get("overtime", {}).get(s, 0)
        nxt = [{"day": d, "capacity": cap - losses.get((s, d), 0), "loss": losses.get((s, d), 0)} for d in range(t, t + 7)]
        back = None
        if status != "UP" or loss_today:
            back = next((x["day"] for x in nxt if x["loss"] == 0 and x["day"] > t), None)
        rows.append({
            "station": s, "name": st["name"], "status": status, "capacity": cap, "capacity_today": round(cap_today),
            "used_today": round(used.get(s, 0)), "overtime": ot,
            "utilisation": round(100 * used.get(s, 0) / max(1, cap_today + ot)), "left_today": round(max(0, cap_today + ot - used.get(s, 0))),
            "back_to_full": back, "next_days": nxt, "last_product": briefing["last_product_on_station"].get(s),
            "past_losses": [x for x in (facts or {}).get("past_losses", []) if x["station"] == s],
        })
    return rows


def changes(exp, messages):
    msgs = []
    for m in messages:
        rec = m.get("parsed") or {}
        parsed = rec.get("parsed") or {}
        types = sorted({f.get("type") for f in parsed.get("facts", []) if f.get("type") not in (None, "none")})
        msgs.append({"id": m["msg_id"], "day": m["day"], "from": m["sender"], "channel": m["channel"], "text": m["text"],
                     "facts": rec.get("lines", []), "parser": parsed.get("parser", ""), "types": types,
                     "errors": rec.get("errors", []), "parsed": bool(rec), "suspicious": bool(parsed.get("suspicious")),
                     "held": rec.get("held", False), "approved": rec.get("approved", False),
                     "affects_plan": any(x.get("kind") != "order_info" for x in rec.get("normalized", [])),
                     "ai_pending": bool(rec.get("ai_pending"))})
    return {"headline": exp.get("headline"), "changes": exp.get("changes", []), "effect": exp.get("effect", []),
            "diff": exp.get("diff", []), "risks": exp.get("risks", []), "purchases": exp.get("purchases", []),
            "trigger": exp.get("trigger"), "version": exp.get("version"), "elapsed_ms": exp.get("elapsed_ms"),
            "event_to_plan_ms": exp.get("event_to_plan_ms"), "messages": list(reversed(msgs))}


def delays_text(facts):
    out = []
    for d in (facts or {}).get("supplier_delays", []):
        end = "open" if d["arr_to"] >= OPEN_END_DAY else d["arr_to"]
        out.append(f"{d['supplier']}: deliveries day {d['arr_from']}-{end} +{d['delay_days']} days (announced day {d['announce_day']})")
    return out