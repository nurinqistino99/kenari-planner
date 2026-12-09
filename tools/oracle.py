"""'Perfect parser': facts taken straight from the scenario's structured events, as of each day.
Used ONLY for evaluation: (1) the upper bound of what message parsing can gain, (2) the answer
key for parser accuracy. The real system never reads scenario files."""


def truth_facts(event, master):
    """Ground-truth normalized facts for one event (same format as facts.normalize)."""
    t = event["type"]
    if t == "breakdown":
        out = []
        for d, m in event["loss"].items():
            kind = "past_loss" if int(d) < event["announce_day"] else "capacity_loss"
            out.append({"kind": kind, "station": event["station"], "day": int(d), "minutes": m})
        return out
    if t == "supplier_delay":
        return [{"kind": "supplier_delay", "supplier": event["supplier"], "arr_from": event["arr_from"], "arr_to": event["arr_to"],
                 "delay_days": event["delay_days"], "announce_day": event["announce_day"]}]
    if t == "bom_change":
        return [{"kind": "ecn", "product": event["product"], "effective_day": event["effective_day"],
                 "remove": event["remove"]["material"], "add": dict(event["add"])}]
    if t == "quality_hold":
        return [{"kind": "quality_hold", "material": event["material"], "qty": event["qty"], "day": event["day"]}]
    if t == "yield_drop":
        return [{"kind": "yield_drop", "station": event["station"], "product": event.get("product"), "scrap": event["scrap"], "days": list(event["days"])}]
    if t in ("change_order", "new_order"):
        oid = event.get("order_id") or event.get("order", {}).get("id")
        return [{"kind": "order_info", "order_id": oid}]
    return []