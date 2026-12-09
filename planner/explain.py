"""Phase 5: explain a plan in plain words, and what changed compared with the previous version.

Explanations are written by CODE from the data (facts, projection, decisions and their reasons), not
by the LLM: every sentence can be traced back to a number, and nothing can be invented. The LLM's
job stops at reading messages.

build() returns a dict (stored in SQLite for the planner screens) with a ready-to-print 'text'."""
from planner import facts as F
from planner import projection as PJ


def describe(rec):
    """One plain-English line per normalized fact, for the console and the planner screens."""
    out = []
    caps = {}
    for x in rec["normalized"]:
        k = x["kind"]
        if k in ("capacity_loss", "past_loss"):
            caps.setdefault((k, x["station"]), []).append((x["day"], x["minutes"]))
        elif k == "supplier_delay":
            window = f"from day {x['arr_from']} onwards" if x["arr_to"] >= F.OPEN_END_DAY else f"on days {x['arr_from']}-{x['arr_to']}"
            out.append(f"{x['supplier']} deliveries due {window} arrive {x['delay_days']} days late")
        elif k == "ecn":
            add = x["add"]
            if add["material"] == x["remove"]:
                out.append(f"BOM change: from day {x['effective_day']}, {x['product']} needs {add['qty']} x {add['material']} per unit")
            else:
                out.append(f"BOM change: from day {x['effective_day']}, {x['product']} uses {add['material']} (x{add['qty']}) "
                           f"instead of {x['remove']}")
        elif k == "quality_hold":
            out.append(f"{x['qty']} {x['material']} blocked by quality on day {x['day']} (removed from usable stock)")
        elif k == "yield_drop":
            days = f"day {x['days'][0]}" if len(x["days"]) == 1 else f"days {x['days'][0]}-{x['days'][-1]}"
            out.append(f"Scrap at {x['station']} rises to {x['scrap']:.0%} for {x['product'] or 'all products'} on {days} "
                       f"(more units must be started)")
        elif k == "order_info":
            oid = x.get("order_id")
            out.append(f"About order {oid}: the order book already has it, nothing extra to plan" if oid else
                       "About an order: the order book already has it, nothing extra to plan")
    for (k, s), days in caps.items():
        parts = ", ".join(f"{m} min on day {d}" for d, m in sorted(days))
        out.append(f"{s} lost {parts} (already happened, recorded only)" if k == "past_loss" else f"{s} loses {parts}")
    if rec["held"]:
        out.append("HELD for human approval: the message also gives instructions to the system ("
                   + ", ".join(rec["parsed"].get("injection_hits", [])) + ")")
    for e in rec["errors"]:
        out.append(f"Not used: {e}")
    return out or [NO_FACTS]


NO_FACTS = "Nothing in this message changes the plan"


def _orders_diff(prev, now):
    if prev is None:
        return []
    p = {o["id"]: o for o in prev["orders"]}
    n = {o["id"]: o for o in now["orders"]}
    out = []
    for oid, o in n.items():
        if oid not in p:
            tag = "RUSH " if o.get("rush") else ""
            out.append(f"New {tag}order {oid}: {o['qty']} x {o['product']}, due day {o['due']}, penalty RM{o['penalty_per_day']}/day")
        else:
            q = p[oid]
            if q["qty"] != o["qty"]:
                out.append(f"Order {oid} quantity {q['qty']} -> {o['qty']}")
            if q["due"] != o["due"]:
                out.append(f"Order {oid} due day {q['due']} -> {o['due']}")
    for oid in p:
        if oid not in n:
            out.append(f"Order {oid} closed (completed or cancelled)")
    return out


def _station_diff(prev, now):
    out = []
    for s, st in now["station_status"].items():
        before = prev["station_status"].get(s) if prev else "UP"
        if st != before:
            out.append(f"{s} is {st} (was {before})")
    return out


def _plan_diff(before, after):
    """Before/after of a re-plan: which runs, purchases and overtime changed."""
    if not before:
        return []
    out = []
    rb = {(r["order"], r["station"]): r["qty"] for r in before["runs"]}
    ra = {(r["order"], r["station"]): r["qty"] for r in after["runs"]}
    for k in sorted(set(rb) | set(ra), key=lambda k: (k[1], k[0])):
        a, b = rb.get(k, 0), ra.get(k, 0)
        if a != b:
            out.append(f"run {k[0]} @ {k[1]}: {a} -> {b}")
    pb = {(p["material"], p["supplier"], p["expedite"]): p["qty"] for p in before["purchases"]}
    pa = {(p["material"], p["supplier"], p["expedite"]): p["qty"] for p in after["purchases"]}
    for k in sorted(set(pb) | set(pa)):
        a, b = pb.get(k, 0), pa.get(k, 0)
        if a != b:
            out.append(f"buy {k[0]} from {k[1]}{' (expedite)' if k[2] else ''}: {a} -> {b}")
    for s in sorted(set(before["overtime"]) | set(after["overtime"])):
        a, b = before["overtime"].get(s, 0), after["overtime"].get(s, 0)
        if a != b:
            out.append(f"overtime {s}: {a} -> {b} min")
    return out


def _production_lines(plan, briefing):
    prod = {o["id"]: o["product"] for o in briefing["orders"]}
    by_station = {}
    for r in plan["runs"]:
        by_station.setdefault(r["station"], []).append(r)
    out = []
    for s in sorted(by_station):
        runs = by_station[s]
        products = [prod.get(r["order"]) for r in runs]
        changes = sum(1 for i in range(1, len(products)) if products[i] != products[i - 1])
        first = briefing["last_product_on_station"].get(s)
        changes += 1 if products and products[0] != first else 0
        ot = plan["overtime"].get(s)
        out.append(f"{s}: " + ", ".join(f"{r['order']} {prod.get(r['order'])} x{r['qty']}" for r in runs)
                   + f"  ({changes} changeover{'s' if changes != 1 else ''}{f', +{ot} min overtime' if ot else ''})")
    return out


def build(briefing, plan, facts, master, new_records=(), prev_briefing=None, prev_plan=None, prev_projection=None,
          approvals=(), trigger="daily plan", version=1, proj=None):
    proj = proj if proj is not None else PJ.project_orders(briefing, master, facts, plan)
    late = sorted((p for p in proj.values() if p["late_days"] > 0), key=lambda p: -p["penalty"])
    total_pen = sum(p["penalty"] for p in late)

    changes = []
    for r in new_records:
        m = r["message"]
        changes.append(f"Message {m['id']} ({m.get('from_')}): " + "; ".join(describe(r)))
    changes += _orders_diff(prev_briefing, briefing) + _station_diff(prev_briefing, briefing)

    risks = []
    for p in late[:10]:
        when = f"day {p['finish_day']}" if p["finish_day"] else "after the planning horizon"
        risks.append({"order": p["order"], "late_days": p["late_days"], "penalty": p["penalty"],
                      "text": f"{p['order']} {p['product']} x{p['qty']} (due day {p['due']}{', RUSH' if p['rush'] else ''}) "
                              f"finishes {when}: {p['late_days']} day(s) late, about RM{p['penalty']:,} "
                              f"-> {PJ.cause_text(p, facts) or 'see production plan'}"})

    effect = []
    if prev_projection is not None:
        for oid, p in proj.items():
            q = prev_projection.get(oid)
            if q and q["late_days"] != p["late_days"]:
                word = "now" if p["late_days"] > q["late_days"] else "improved to"
                effect.append(f"{oid}: {word} {p['late_days']} day(s) late (was {q['late_days']})"
                              + (f" because {PJ.cause_text(p, facts)}" if p["late_days"] > q["late_days"] else ""))
        prev_pen = sum(q["penalty"] for q in prev_projection.values())
        effect.insert(0, f"Projected late penalty over the horizon: RM{prev_pen:,.0f} -> RM{total_pen:,.0f}")

    purchases = [f"{'EXPEDITE ' if p['expedite'] else ''}{p['qty']} {p['material']} from {p['supplier']}"
                 + (f" - {p['reason']}" if p.get("reason") else "") for p in plan["purchases"]]
    diff = _plan_diff(prev_plan, plan)
    headline = (f"Day {briefing['day']} plan v{version} ({trigger}): {len(plan['runs'])} runs, "
                f"{len(plan['purchases'])} purchases ({sum(1 for p in plan['purchases'] if p['expedite'])} expedited), "
                f"{sum(plan['overtime'].values())} min overtime. {len(late)} of {len(proj)} open orders projected late "
                f"(about RM{total_pen:,.0f}). {sum(1 for a in approvals if a['status'] == 'pending')} item(s) need approval.")

    lines = [headline]
    for title, rows in (("What changed", changes), ("Effect on orders", effect), ("Orders at risk", [r["text"] for r in risks]),
                        (f"Production on day {briefing['day']} by station", _production_lines(plan, briefing)), ("Purchases", purchases),
                        ("Before -> after this re-plan", diff), ("Needs approval", [f"[{a['status']}] {a['text']}" for a in approvals])):
        if rows:
            lines.append(f"\n{title}:")
            lines += [f"  - {x}" for x in rows]
    return {"day": briefing["day"], "version": version, "trigger": trigger, "headline": headline, "changes": changes,
            "effect": effect, "risks": risks, "purchases": purchases, "diff": diff, "approvals": list(approvals),
            "projection": proj, "projected_penalty": total_pen, "text": "\n".join(lines)}