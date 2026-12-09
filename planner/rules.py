"""Planner = rule-based production (production.py) + material planning (purchasing.py),
both reading the facts extracted from messages (Phase 4)."""
from planner import forecast, production, purchasing


def apply_todays_holds(briefing, facts):
    """A quality hold announced for today removes stock before production runs, but the briefing
    still shows it. Plan with the stock we will really have."""
    holds = [h for h in (facts or {}).get("quality_holds", []) if h["day"] == briefing["day"]]
    if not holds:
        return briefing
    stock = dict(briefing["stock"])
    for h in holds:
        stock[h["material"]] = max(0, stock.get(h["material"], 0) - h["qty"])
    return {**briefing, "stock": stock}


def production_stock(briefing, facts):
    """Stock production can use today: the simulator delivers purchase orders due today BEFORE
    production runs, but the briefing does not include them yet. Only POs expected today (announced
    delays applied) are counted; if one is late after all, the simulator just cuts the run.
    Measured on 20 variants: RM 40,980 -> about RM 35,700 (the factory no longer waits a day for
    every delivery)."""
    history = forecast.load_history()
    stock = dict(briefing["stock"])
    for po in briefing["purchase_orders"]:
        if purchasing.expected_arrival(po, history, facts, pessimistic=False) <= briefing["day"]:
            stock[po["material"]] = stock.get(po["material"], 0) + po["qty"]
    return {**briefing, "stock": stock}


def make_plan(briefing, master, facts=None):
    briefing = apply_todays_holds(briefing, facts)
    runs, overtime = production.plan_production(production_stock(briefing, facts), master, facts)
    return {"day": briefing["day"], "runs": runs, "overtime": overtime,
            "purchases": purchasing.plan_purchases(briefing, master, facts)}