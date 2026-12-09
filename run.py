"""Daily planning loop over HTTP.
   python run.py --scenario practice1.json             # LLM parser if OPENAI_API_KEY is set, else rules parser
   python run.py --scenario practice2.json --days 3    # play 3 days only
   python run.py --parser rules                        # no LLM (regex fallback parser)
   python run.py --parser none                         # ignore messages (Phase 3 behaviour)
   python run.py --planner baseline                    # the weak example client, for comparison

Flow for each day:
  1. GET /briefing            -> save to SQLite (including the inbox)
  2. parse new messages       -> facts (held if suspicious), saved with each message
  3. planner makes a plan     -> production + purchasing, using the facts, with projection,
                                 approvals and a plain-words explanation (saved for the screens)
  4. validator                -> drop invalid lines, collect warnings
  5. POST /plan?dry_run=1     -> see what the simulator would cut down
  6. POST /plan               -> submit for real, save the result
"""
import argparse
import json
import sys
import time

from planner import api, baseline, config, forecast
from planner.pipeline import PARSERS, DailyPlanner, describe
from planner.store import Store
from planner.validator import check_dry_run, validate


def plan_one_day(store, run_id, master, planner, verbose=True, explain="short"):
    b = api.get_briefing()
    store.save_briefing(run_id, b)
    if b["finished"]:
        return None

    t0 = time.perf_counter()
    exp = None
    try:
        if planner is None:
            raw, used = baseline.make_plan(b, master), "baseline"
        else:
            raw, exp = planner.replan(b, decided=store.decisions(run_id))
            used = "rules"
    except Exception as e:                       # planner crashed -> fall back, the factory never stops
        print(f"  !! planner failed ({e}), using baseline")
        raw, used = baseline.make_plan(b, master), "baseline(fallback)"
    plan, issues = validate(raw, b, master)
    elapsed_ms = (time.perf_counter() - t0) * 1000

    dry = api.dry_run(plan)
    notes = check_dry_run(dry)
    result = api.submit(plan)
    store.save_plan(run_id, b["day"], plan, issues, dry, result, used, elapsed_ms)

    if verbose:
        print(f"Day {b['day']:>2} | open orders {len(b['orders']):>2} | new msgs {len(b['inbox'])} | "
              f"runs {len(plan['runs']):>2} | buys {len(plan['purchases']):>2} "
              f"(exp {sum(1 for x in plan['purchases'] if x['expedite'])}) | "
              f"issues {len(issues)} | cut {len(notes):>2} | OT {sum(plan['overtime'].values()):>3} | "
              f"{elapsed_ms:.0f} ms | cost RM{result['cost_so_far']:,.0f}")
        recs = {r["message"]["id"]: r for r in (planner.records if planner else [])}
        for m in b["inbox"]:
            print(f"      > [{m['channel']}/{m['from_']}] {m['text'][:110]}")
            r = recs.get(m["id"])
            if r:
                for line in describe(r):
                    print(f"          = {line}")
                print(f"          ({r['parsed']['parser']}, {r['parse_ms']:.0f} ms)")
        if exp and explain == "full":
            print("\n" + "\n".join("      " + x for x in exp["text"].splitlines()) + "\n")
        elif exp and explain == "short":
            for r in exp["risks"][:3]:
                print(f"      ! {r['text']}")
            for a in exp["approvals"]:
                if a["status"] == "pending":
                    print(f"      ? APPROVE [{a['kind']}] {a['text']}")
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="practice1.json")
    ap.add_argument("--planner", default="rules", choices=["rules", "baseline"])
    ap.add_argument("--parser", default="llm" if config.OPENAI_API_KEY else "rules", choices=PARSERS)
    ap.add_argument("--days", type=int, default=99)
    ap.add_argument("--no-reset", action="store_true")
    ap.add_argument("--explain", default="short", choices=["none", "short", "full"],
                    help="short: top risks and approvals each day; full: the whole explanation")
    args = ap.parse_args()

    if args.planner == "rules":                  # fail early with a clear message, not silently fall back
        try:
            forecast.load_history()
        except FileNotFoundError as e:
            sys.exit(f"Cannot start: {e}")
    if not args.no_reset:
        api.reset(args.scenario)
    master = api.get_master()
    store = Store()
    run_id = store.new_run(args.scenario, master)
    planner = DailyPlanner(master, args.parser, store, run_id) if args.planner == "rules" else None
    model = f" ({config.OPENAI_MODEL})" if args.parser == "llm" else ""
    print(f"Run #{run_id}: {args.scenario}, planner = {args.planner}, parser = {args.parser}{model}\n")

    for _ in range(args.days):
        if plan_one_day(store, run_id, master, planner, explain=args.explain) is None:
            break

    rep = api.get_report()
    print("\n=== REPORT ===")
    print(json.dumps(rep, indent=1))
    print(f"\nMessages stored: {len(store.all_messages(run_id))}  (data/planner.db, run_id={run_id})")
    if planner and planner.held():
        print(f"Held for approval: {[r['message']['id'] for r in planner.held()]}")
    if args.parser == "llm":
        from planner import parser_llm
        s = parser_llm.cost_summary()
        if s["calls"]:
            print(f"LLM (all runs so far): {s['calls']} calls, {s['input_tokens']} input tokens "
                  f"({s['cached_tokens']} cached), {s['output_tokens']} output tokens, ${s['cost_usd']:.4f}, "
                  f"avg {s['avg_latency_ms']:.0f} ms")


if __name__ == "__main__":
    main()