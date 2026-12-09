"""Phase 6/7: everything one planner screen shows, built from the database.
Used by dashboard.py (screens and API).

build_state() is pure reading: it can be cached by (run, day, version, change mark), which matters
when many planners have the screen open (Phase 7 load management)."""
import json
import os
import threading

from planner import approvals as A
from planner import config
from planner import facts as F
from planner import views

_cache = {}
_cache_lock = threading.Lock()
CACHE_MAX = 64


def build_state(store, run=None, day=None, version=None, user=None):
    all_runs = store.runs()
    run = run or next((r["run_id"] for r in all_runs if r["day"]), None)
    if run is None:
        return {"empty": True, "runs": all_runs, "user": user}
    info = next((r for r in all_runs if r["run_id"] == run), None)
    if info is None or info["day"] is None:
        return {"empty": True, "runs": all_runs, "run": run, "user": user}
    day = day or info["day"]
    mark = store.latest_change(run)
    key = (run, day, version, mark)
    with _cache_lock:
        hit = _cache.get(key)
    if hit is not None:
        return dict(hit, runs=all_runs, user=user, cached=True)

    exp = store.explanation(run, day, version)
    briefing = store.briefing(run, day)
    master = store.master(run)
    if not exp or not briefing or not master:
        return {"empty": True, "runs": all_runs, "run": run, "user": user}
    facts = F.from_json(exp.get("facts"))
    plan, proj = exp.get("plan"), exp.get("projection", {})
    msgs = []
    for m in store.all_messages(run):
        m["parsed"] = json.loads(m["parsed_json"]) if m.get("parsed_json") else None
        m.pop("parsed_json", None)
        msgs.append(m)
    # approvals with their structured fields (amounts, supplier, reason) from the plan version that raised them
    exp_by_day, approvals = {}, []
    for a in store.approvals(run):
        if a["day"] not in exp_by_day:
            e = exp if a["day"] == day else store.explanation(run, a["day"])
            exp_by_day[a["day"]] = {i["id"]: i for i in (e or {}).get("approvals", [])}
        item = exp_by_day[a["day"]].get(a["item_id"], {})
        approvals.append(dict(a, fields=item.get("fields", {}), detail=item.get("detail", ""), blocking=item.get("blocking", False)))

    state = {
        "run": run, "scenario": info["scenario"], "day": day, "last_day": briefing.get("last_day"),
        "date": master.get("calendar", {}).get(str(day), ""), "days_available": list(range(1, info["day"] + 1)),
        "versions": store.versions(run, day), "version": exp["version"], "latest_day": info["day"],
        "cost_so_far": briefing.get("cost_so_far"), "projected_penalty": exp.get("projected_penalty"),
        "cost_history": store.cost_history(run), "approvals": approvals,
        "plan_compare": plan_compare(store, run, day, exp), "settings": settings(),
        "materials": views.materials(briefing, plan, master, facts),
        "orders": views.orders(briefing, plan, master, facts, proj),
        "machines": views.machines(briefing, plan, master, facts),
        "changes": views.changes(exp, msgs), "delays": views.delays_text(facts),
        "change_mark": mark,
    }
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        _cache[key] = state
    return dict(state, runs=all_runs, user=user, cached=False)


def plan_compare(store, run, day, exp):
    """Previous plan version vs this one, per station (runs), purchases and overtime. None for v1."""
    if not exp or exp.get("version", 1) <= 1:
        return None
    prev = store.explanation(run, day, exp["version"] - 1)
    if not prev or not prev.get("plan") or not exp.get("plan"):
        return None
    a, b = prev["plan"], exp["plan"]

    def by_station(plan):
        out = {}
        for r in plan["runs"]:
            out.setdefault(r["station"], {})[r["order"]] = r["qty"]
        return out
    sa, sb = by_station(a), by_station(b)
    stations = []
    for s in sorted(set(sa) | set(sb)):
        orders = sorted(set(sa.get(s, {})) | set(sb.get(s, {})))
        rows = [{"order": o, "before": sa.get(s, {}).get(o, 0), "after": sb.get(s, {}).get(o, 0)} for o in orders]
        stations.append({"station": s, "rows": rows, "changed": any(r["before"] != r["after"] for r in rows)})
    key = lambda p: (p["material"], p["supplier"], bool(p.get("expedite")))   # noqa: E731
    pa, pb = {key(p): p["qty"] for p in a["purchases"]}, {key(p): p["qty"] for p in b["purchases"]}
    purchases = [{"material": k[0], "supplier": k[1], "expedite": k[2], "before": pa.get(k, 0), "after": pb.get(k, 0)}
                 for k in sorted(set(pa) | set(pb)) if pa.get(k, 0) != pb.get(k, 0)]
    overtime = [{"station": s, "before": a["overtime"].get(s, 0), "after": b["overtime"].get(s, 0)}
                for s in sorted(set(a["overtime"]) | set(b["overtime"])) if a["overtime"].get(s, 0) != b["overtime"].get(s, 0)]
    return {"from_version": prev["version"], "to_version": exp["version"], "from_trigger": prev.get("trigger"),
            "to_trigger": exp.get("trigger"), "stations": stations, "purchases": purchases, "overtime": overtime,
            "penalty_before": prev.get("projected_penalty"), "penalty_after": exp.get("projected_penalty")}


def settings():
    """Read-only view of the current configuration (changed in .env, not from the screen). No secrets."""
    from planner import auth
    try:
        from planner import parser_llm
        prompt = parser_llm.PROMPT_VERSION
    except Exception:
        prompt = None
    return {
        "llm_enabled": bool(config.OPENAI_API_KEY) and config.LLM_ENABLED, "model": config.OPENAI_MODEL,
        "reasoning": config.OPENAI_REASONING, "prompt_version": prompt, "llm_timeout_s": config.LLM_TIMEOUT_S,
        "approval_mode": A.MODE, "expedite_approval_rm": A.EXPEDITE_APPROVAL_RM,
        "purchase_approval_rm": A.PURCHASE_APPROVAL_RM, "overtime_approval_min": A.OVERTIME_APPROVAL_MIN,
        "simulator_url": os.getenv("SIM_URL", "http://127.0.0.1:8090"),
        "planner_in_process": os.getenv("SERVICE_RUN_PLANNER", "0") == "1",
        "users": [{"name": k, "role": v["role"]} for k, v in auth.USERS.items()],
    }