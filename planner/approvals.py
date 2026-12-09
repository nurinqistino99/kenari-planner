"""Phase 5: decisions a human should approve, and what happens until they do.

Items:
  held_message   facts from a message that looked like an injection     -> not used until approved
  expedite       expedite premium above EXPEDITE_APPROVAL_RM             -> see MODE
  big_purchase   one purchase worth more than PURCHASE_APPROVAL_RM       -> see MODE
  overtime       more than OVERTIME_APPROVAL_MIN minutes in one day      -> see MODE
  late_rush      a rush order projected late: tell the customer          -> information only

MODE (env APPROVAL_MODE):
  flag   (default) the plan is sent as computed, items wait for a review. Right for an unattended run:
         the factory never waits for a human, but every costly decision is visible and reversible tomorrow.
  strict costly items are left OUT of the plan until approved (approve() then replan).
"""
import os

from planner import config  # noqa: F401  (loads .env)

MODE = os.getenv("APPROVAL_MODE", "flag")
EXPEDITE_APPROVAL_RM = float(os.getenv("EXPEDITE_APPROVAL_RM", "2000"))
PURCHASE_APPROVAL_RM = float(os.getenv("PURCHASE_APPROVAL_RM", "50000"))
OVERTIME_APPROVAL_MIN = int(os.getenv("OVERTIME_APPROVAL_MIN", "240"))


def purchase_value(p, master):
    m = master["materials"][p["material"]]
    opt = next(o for o in m["supplier_options"] if o["supplier"] == p["supplier"])
    qty = max(p["qty"], opt["moq"])
    base = qty * m["unit_cost"] * opt["price_factor"]
    premium = base * (master.get("expedite", {}).get("price_factor", 1.5) - 1) if p.get("expedite") else 0.0
    return base, premium


def collect(briefing, plan, master, held_records, projection, decided=None):
    """Approval items for today's plan. decided = {item_id: 'approved'|'rejected'} from earlier."""
    decided = decided or {}
    d = briefing["day"]
    items = []
    for r in held_records:
        m = r["message"]
        items.append({"id": f"held:{m['id']}", "kind": "held_message", "blocking": True,
                      "fields": {"message_id": m["id"], "sender": m.get("from_"), "reason": "; ".join(r["parsed"].get("injection_hits", []))},
                      "text": f"Message {m['id']} from {m.get('from_')} looks like it contains instructions to the system "
                              f"({'; '.join(r['parsed'].get('injection_hits', []))}). Its facts are NOT used until approved.",
                      "detail": m["text"][:300]})
    for p in plan["purchases"]:
        base, premium = purchase_value(p, master)
        fields = {"material": p["material"], "supplier": p["supplier"], "qty": p["qty"], "value": round(base, 2),
                  "premium": round(premium, 2), "expedite": bool(p.get("expedite")), "reason": p.get("reason", "")}
        if p.get("expedite") and premium > EXPEDITE_APPROVAL_RM:
            items.append({"id": f"exp:{d}:{p['material']}", "kind": "expedite", "blocking": MODE == "strict", "fields": fields,
                          "text": f"Expedite {p['qty']} {p['material']} from {p['supplier']}: premium RM{premium:,.0f}.",
                          "detail": p.get("reason", "")})
        elif base > PURCHASE_APPROVAL_RM:
            items.append({"id": f"buy:{d}:{p['material']}", "kind": "big_purchase", "blocking": MODE == "strict", "fields": fields,
                          "text": f"Buy {p['qty']} {p['material']} from {p['supplier']}: RM{base:,.0f}.",
                          "detail": p.get("reason", "")})
    ot = sum(plan["overtime"].values())
    if ot > OVERTIME_APPROVAL_MIN:
        items.append({"id": f"ot:{d}", "kind": "overtime", "blocking": MODE == "strict",
                      "fields": {"minutes": ot, "value": ot * master["overtime"]["cost_per_min"], "stations": dict(plan["overtime"])},
                      "text": f"Overtime {ot} min today (RM{ot * master['overtime']['cost_per_min']:,.0f}): "
                              + ", ".join(f"{s} {m} min" for s, m in plan["overtime"].items()),
                      "detail": "bought because the 3-day projection shows the penalty saved is larger than its cost"})
    for p in (projection or {}).values():
        if p["rush"] and p["late_days"] > 0:
            items.append({"id": f"late:{p['order']}", "kind": "late_rush", "blocking": False,
                          "fields": {"order": p["order"], "product": p["product"], "qty": p["qty"], "due": p["due"],
                                     "late_days": p["late_days"], "penalty": p["penalty"]},
                          "text": f"Rush order {p['order']} ({p['product']} x{p['qty']}, due day {p['due']}) is projected "
                                  f"{p['late_days']} day(s) late: inform the customer.", "detail": ""})
    for it in items:
        it["status"] = decided.get(it["id"], "pending")
    return items


def apply_strict(plan, items):
    """Remove items a human REJECTED (any mode), and in strict mode also costly items not approved yet.
    Returns the plan actually sent."""
    pending = {i["id"] for i in items if i["status"] == "rejected" and i["kind"] != "held_message"}
    if MODE == "strict":
        pending |= {i["id"] for i in items if i["blocking"] and i["status"] != "approved"}
    if not pending:
        return plan
    d = plan["day"]
    out = dict(plan)
    out["purchases"] = [p for p in plan["purchases"]
                        if f"exp:{d}:{p['material']}" not in pending and f"buy:{d}:{p['material']}" not in pending]
    if f"ot:{d}" in pending:
        out["overtime"] = {}
    return out