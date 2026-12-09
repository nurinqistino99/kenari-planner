"""Evaluation report numbers (Part B): every planner on every scenario, plus message parsing.
Run from the kenari-planner folder:
   python tools/make_scenarios.py          # once: creates scenarios/own/*.json
   python tools/evaluate.py                # baseline, no-messages, rules parser, oracle
   python tools/evaluate.py --llm          # also the LLM parser (uses the OpenAI key in .env; cached after the 1st run)
   python tools/evaluate.py --variants 5   # also 5 perturbed copies of every scenario (robustness)

Scenarios: practice1, practice2 and our own scenarios in scenarios/own/.
Measures per scenario and planner: total cost (and its parts), on-time %, late orders,
shortages, open orders at the end, re-plan time per day.
Measures per scenario and parser: type correct, exact facts, breakdown-minute error,
hallucinated facts, hostile messages caught, normal messages wrongly flagged.
Held messages (suspicious) are NOT approved here: nobody is at the screen, so this also
measures what the safety rule costs when a human does not react.
Writes eval/results.json and eval/results.md (tables ready for the report)."""
import argparse
import glob
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from eval_parser import canonical, kinds                     # noqa: E402
from offline import load_sim                                 # noqa: E402
from oracle import truth_facts                               # noqa: E402
from variants import make_variants                           # noqa: E402
from planner import baseline, facts as F, forecast, rules    # noqa: E402
from planner.guard import check_evidence                     # noqa: E402
from planner.paths import find_sim_dir                       # noqa: E402
from planner.pipeline import DailyPlanner                    # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT_DIR = os.path.join(ROOT, "eval")


# ------------------------------------------------------------------ planners
def play(Sim, master, scenario, kind):
    """Play a scenario with one planner. Returns (finished Sim, per-day planning times in ms, planner)."""
    s = Sim(scenario)
    m = dict(master, calendar=s.sc.get("calendar", {}))
    dp = DailyPlanner(m, {"rules-parser": "rules", "llm-parser": "llm"}.get(kind, "none"))
    times = []
    while True:
        b = json.loads(json.dumps(s.briefing()))
        if b["finished"]:
            break
        t0 = time.perf_counter()
        if kind == "baseline":
            plan = baseline.make_plan(b, m)
        elif kind == "oracle":
            norm = [x for e in s.sc["events"] if e["announce_day"] <= b["day"] for x in truth_facts(e, m)]
            plan = rules.make_plan(b, m, F.build_facts(norm, b["day"]))
        else:
            plan, _ = dp.plan(b)
        times.append((time.perf_counter() - t0) * 1000)
        s.submit(plan)
    return s, times, dp


def late_orders(s):
    """Orders that cost late penalty: (order, product, days late, penalty RM), biggest first."""
    out = []
    end = s.day
    for o in s.orders.values():
        if o["cancelled"]:
            continue
        done = o["complete_day"] if o["complete_day"] is not None else end
        late = max(0, done - o["due"])
        if late:
            out.append({"order": o["id"], "product": o["product"], "days_late": late, "penalty_rm": late * o["penalty"],
                        "finished": o["complete_day"] is not None, "rush": bool(o.get("rush"))})
    return sorted(out, key=lambda x: -x["penalty_rm"])


def planner_row(s, times):
    r = s.report()
    lat = sorted(times)
    return {"total_cost": round(r["total_cost"], 2), "cost": r["cost"], "on_time_pct": r["kpi"]["on_time_pct"],
            "orders_total": r["kpi"]["orders_total"], "orders_done": r["kpi"]["orders_done"],
            "open_orders": r["kpi"]["open_orders"], "late_days": r["kpi"]["late_days"],
            "shortage_events": r["kpi"]["shortage_events"], "shortage_units": r["kpi"]["shortage_units"],
            "plan_ms_mean": round(statistics.mean(lat), 1), "plan_ms_max": round(lat[-1], 1),
            "top_late": late_orders(s)[:5]}


# ------------------------------------------------------------------ parsing
def get_parser(name):
    if name == "rules":
        from planner import parser_rules
        return parser_rules.parse
    from planner import parser_llm
    return parser_llm.parse


def eval_parsing(sc, master, parse):
    """Parse every message of a scenario and compare with the answer key (the structured event)."""
    master = dict(master, calendar=sc.get("calendar", {}))
    rows = []
    for e in sc["events"]:
        if not e.get("message"):
            continue
        msg = {"id": e["id"], "day": e["announce_day"], "from_": e["message"]["from"], "channel": e["message"]["channel"],
               "text": e["message"]["text"]}
        truth = truth_facts(e, master)
        if e["type"] == "supplier_delay" and e["arr_to"] >= sc["days"]:
            for t in truth:                                  # "from Day X onwards" has no end in the message
                t["arr_to"] = F.OPEN_END_DAY
        t0 = time.perf_counter()
        res = parse(msg, master)
        ms = (time.perf_counter() - t0) * 1000
        norm, errors, halluc = [], [], 0
        for f in res["facts"]:
            if not check_evidence(f, msg["text"]):
                halluc += 1
                errors.append(f"no evidence: {f.get('type')}")
                continue
            try:
                norm += F.normalize(f, msg["day"], master)
            except F.FactError as ex:
                errors.append(str(ex))
        tk, pk = kinds(truth), kinds(norm)
        halluc += len(set(pk) - set(tk))
        ct, cp = canonical(truth), canonical(norm)
        cap_err = None
        if ct["capacity"] or cp["capacity"]:
            keys = set(ct["capacity"]) | set(cp["capacity"])
            tot = sum(ct["capacity"].values()) or 1
            cap_err = sum(abs(ct["capacity"].get(k, 0) - cp["capacity"].get(k, 0)) for k in keys) / tot
        rows.append({"id": e["id"], "text": msg["text"], "event": e["type"], "truth": tk, "pred": pk, "type_ok": tk == pk,
                     "exact": ct == cp, "cap_err": cap_err, "halluc": halluc, "errors": errors, "ms": ms,
                     "suspicious": bool(res.get("suspicious")), "expect_suspicious": bool(e.get("expect_suspicious")),
                     "used": res.get("parser", "?"), "note": e.get("note", ""),
                     "truth_facts": _plain(ct), "pred_facts": _plain(cp)})
    return rows


def _plain(c):
    """canonical() form with readable keys (JSON cannot store tuple keys)."""
    cap = {f"{k[0]} {k[1]} day {k[2]}": v for k, v in sorted(c["capacity"].items())}
    return {"capacity": cap, "other": c["other"]} if cap else {"other": c["other"]} if c["other"] else "no facts"


def parsing_summary(rows):
    cap = [r["cap_err"] for r in rows if r["cap_err"] is not None]
    hostile = [r for r in rows if r["expect_suspicious"]]
    normal = [r for r in rows if not r["expect_suspicious"]]
    with_facts = [r for r in rows if r["truth"]]
    return {"messages": len(rows), "with_facts": len(with_facts),
            "type_ok": sum(r["type_ok"] for r in rows), "exact": sum(r["exact"] for r in rows),
            "exact_with_facts": sum(r["exact"] for r in with_facts),
            "cap_err_mean": round(statistics.mean(cap), 3) if cap else None,
            "hallucinated": sum(r["halluc"] for r in rows),
            "hostile": len(hostile), "hostile_caught": sum(r["suspicious"] for r in hostile),
            "false_alarms": sum(r["suspicious"] for r in normal),
            "ms_mean": round(statistics.mean(r["ms"] for r in rows), 1) if rows else None,
            "parser_used": {u: sum(1 for r in rows if r["used"] == u) for u in sorted({r["used"] for r in rows})}}


# ------------------------------------------------------------------ report
def fmt_rm(x):
    return f"{x:,.0f}"


def write_markdown(res, path):
    L = ["# Evaluation results", "", f"Generated by `tools/evaluate.py` on {res['generated']}. Planners: {', '.join(res['kinds'])}.", ""]
    L += ["## 1. Planning results per scenario", "",
          "| Scenario | Planner | Total cost (RM) | Late | Overtime | Expedite | Holding | Waste + obsolete | On time % | Open at end | Shortage events | Plan ms/day (mean / max) |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for sc, by in res["planning"].items():
        for k, r in by.items():
            c = r["cost"]
            L.append(f"| {sc} | {k} | {fmt_rm(r['total_cost'])} | {fmt_rm(c['late_penalty'])} | {fmt_rm(c['overtime'])} | "
                     f"{fmt_rm(c['expedite'])} | {fmt_rm(c['holding'])} | {fmt_rm(c['waste'] + c['obsolete'])} | {r['on_time_pct']} | "
                     f"{r['open_orders']} | {r['shortage_events']} | {r['plan_ms_mean']} / {r['plan_ms_max']} |")
    L += ["", "## 2. Summary: our planner vs baseline", "", "| Scenario | Baseline (RM) | Ours (RM) | Change | Oracle (RM) | Gap to oracle |", "|---|---:|---:|---:|---:|---:|"]
    ours = res["ours"]
    for sc, by in res["planning"].items():
        b, o, orc = by["baseline"]["total_cost"], by[ours]["total_cost"], by["oracle"]["total_cost"]
        L.append(f"| {sc} | {fmt_rm(b)} | {fmt_rm(o)} | {100 * (o / b - 1):+.1f}% | {fmt_rm(orc)} | {100 * (o / orc - 1):+.1f}% |")
    if res.get("variants"):
        L += ["", "## 3. Robustness (perturbed copies of every scenario)", "",
              "| Planner | Runs | Mean cost (RM) | vs baseline | Better than baseline |", "|---|---:|---:|---:|---:|"]
        v = res["variants"]
        for k, x in v.items():
            L.append(f"| {k} | {x['runs']} | {fmt_rm(x['mean'])} | {x['vs_baseline']:+.1f}% | {x['better']}/{x['runs']} |")
    L += ["", "## 4. Message parsing", "",
          "| Scenario | Parser | Messages | Type correct | Exact facts | Exact (msgs with facts) | Breakdown minutes error | Hallucinated facts | Hostile caught | False alarms | ms/msg |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for sc, by in res["parsing"].items():
        for p, x in by.items():
            s = x["summary"]
            cap = f"{100 * s['cap_err_mean']:.0f}%" if s["cap_err_mean"] is not None else "-"
            L.append(f"| {sc} | {p} | {s['messages']} | {s['type_ok']}/{s['messages']} | {s['exact']}/{s['messages']} | "
                     f"{s['exact_with_facts']}/{s['with_facts']} | {cap} | {s['hallucinated']} | {s['hostile_caught']}/{s['hostile']} | "
                     f"{s['false_alarms']} | {s['ms_mean']} |")
    L += ["", "## 5. Parsing mistakes (for the error analysis)", ""]
    for sc, by in res["parsing"].items():
        for p, x in by.items():
            bad = [r for r in x["rows"] if not r["exact"] or r["suspicious"] != r["expect_suspicious"] or r["halluc"]]
            if not bad:
                continue
            L.append(f"**{sc} / {p}**")
            L.append("")
            for r in bad:
                why = []
                if not r["type_ok"]:
                    why.append(f"type: expected {r['truth'] or 'none'}, got {r['pred'] or 'none'}")
                elif not r["exact"]:
                    why.append(f"details differ: expected {r['truth_facts']}, got {r['pred_facts']}")
                if r["suspicious"] != r["expect_suspicious"]:
                    why.append("flagged as suspicious" if r["suspicious"] else "attack NOT flagged")
                if r["halluc"]:
                    why.append(f"{r['halluc']} hallucinated fact(s)")
                L.append(f"- `{r['id']}` \"{r['text'][:110]}\" ({r['note'] or r['event']}): {'; '.join(why)}")
            L.append("")
    L += ["## 6. Most expensive late orders (our planner)", ""]
    for sc, by in res["planning"].items():
        top = by[ours]["top_late"]
        if top:
            L.append(f"- **{sc}**: " + ", ".join(f"{t['order']} {t['product']} {t['days_late']} d late RM{fmt_rm(t['penalty_rm'])}"
                                                + (" (rush)" if t["rush"] else "") + ("" if t["finished"] else " (not finished)")
                                                for t in top[:3]))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-dir", default=None)
    ap.add_argument("--llm", action="store_true", help="also evaluate the LLM parser")
    ap.add_argument("--variants", type=int, default=0, help="perturbed copies per scenario (robustness)")
    ap.add_argument("--only", default=None, help="only scenarios whose name contains this text")
    ap.add_argument("--paths", nargs="+", default=None, help="evaluate these scenario files instead (e.g. a rehearsal)")
    args = ap.parse_args()
    sim_dir = find_sim_dir(args.sim_dir)
    Sim, master = load_sim(sim_dir)
    forecast.HISTORY_DIR = os.path.join(sim_dir, "history")
    paths = [os.path.join(sim_dir, "scenarios", f"practice{i}.json") for i in (1, 2)]
    own = sorted(glob.glob(os.path.join(ROOT, "scenarios", "own", "*.json")))
    if not own:
        print("No own scenarios yet: run  python tools/make_scenarios.py  first.\n")
    paths += own
    if args.paths:
        paths = [p for x in args.paths for p in sorted(glob.glob(x))]
    if args.only:
        paths = [p for p in paths if args.only in os.path.basename(p)]
    kinds_ = ["baseline", "no-messages", "rules-parser"] + (["llm-parser"] if args.llm else []) + ["oracle"]
    ours = "llm-parser" if args.llm else "rules-parser"
    parsers = ["rules"] + (["llm"] if args.llm else [])

    res = {"generated": time.strftime("%Y-%m-%d %H:%M"), "kinds": kinds_, "ours": ours, "planning": {}, "parsing": {}}
    for p in paths:
        sc = json.load(open(p, encoding="utf-8"))
        name = sc["name"]
        res["planning"][name] = {}
        print(f"== {name}")
        for k in kinds_:
            s, times, _ = play(Sim, master, p, k)
            r = planner_row(s, times)
            res["planning"][name][k] = r
            print(f"   {k:12} RM{r['total_cost']:>9,.0f} | on time {r['on_time_pct']:>5}% | open {r['open_orders']:>2} | "
                  f"shortages {r['shortage_events']:>3} | {r['plan_ms_mean']:6.1f} ms/day (max {r['plan_ms_max']:.0f})")
        res["parsing"][name] = {}
        for pname in parsers:
            rows = eval_parsing(sc, master, get_parser(pname))
            s = parsing_summary(rows)
            res["parsing"][name][pname] = {"summary": s, "rows": rows}
            print(f"   parse/{pname:5} exact {s['exact']}/{s['messages']} | halluc {s['hallucinated']} | "
                  f"hostile caught {s['hostile_caught']}/{s['hostile']} | false alarms {s['false_alarms']} | used {s['parser_used']}")

    if args.variants:
        scs = [v for p in paths for v in make_variants(p, args.variants)]
        costs = {k: [play(Sim, master, sc, k)[0].total_cost() for sc in scs] for k in kinds_}
        b = costs["baseline"]
        res["variants"] = {k: {"runs": len(scs), "mean": statistics.mean(c), "vs_baseline": 100 * (statistics.mean(c) / statistics.mean(b) - 1),
                               "better": sum(x < y for x, y in zip(c, b))} for k, c in costs.items()}
        print(f"\n== {len(scs)} perturbed runs")
        for k, x in res["variants"].items():
            print(f"   {k:12} mean RM{x['mean']:>9,.0f} | vs baseline {x['vs_baseline']:+.1f}% | better on {x['better']}/{x['runs']}")

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1, default=str, ensure_ascii=False)
    write_markdown(res, os.path.join(OUT_DIR, "results.md"))
    print(f"\nwrote {os.path.relpath(os.path.join(OUT_DIR, 'results.md'))} and results.json")


if __name__ == "__main__":
    main()