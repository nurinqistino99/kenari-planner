"""Compare planners on the practice scenarios AND on perturbed variants of them.
Run from the kenari-planner folder:
   python tools/compare.py                  # baseline, no messages, rules parser, oracle
   python tools/compare.py --variants 20    # more variants per practice scenario
   python tools/compare.py --llm            # also the LLM parser (costs tokens once, then cached)

Planners:
  baseline      the weak example client
  no-messages   our planner ignoring the inbox (Phase 3)
  rules-parser  our planner + regex message parser (Phase 4 fallback)
  llm-parser    our planner + OpenAI message parser (Phase 4)
  oracle        our planner + PERFECT facts from the scenario file = upper bound for parsing
Why variants: one scenario is noisy; a change should win on many runs before we keep it."""
import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from offline import load_sim                          # noqa: E402
from oracle import truth_facts                        # noqa: E402
from variants import make_variants                    # noqa: E402
from planner import baseline, facts as F, forecast, rules   # noqa: E402
from planner.paths import find_sim_dir                # noqa: E402
from planner.pipeline import DailyPlanner             # noqa: E402


def play(Sim, master, scenario, kind):
    """Play one scenario (path or dict) with one planner kind. Returns the finished Sim."""
    s = Sim(scenario)
    m = dict(master, calendar=s.sc.get("calendar", {}))
    dp = DailyPlanner(m, {"rules-parser": "rules", "llm-parser": "llm"}.get(kind, "none"))
    while True:
        b = json.loads(json.dumps(s.briefing()))
        if b["finished"]:
            break
        if kind == "baseline":
            plan = baseline.make_plan(b, m)
        elif kind == "oracle":
            norm = [x for e in s.sc["events"] if e["announce_day"] <= b["day"] for x in truth_facts(e, m)]
            plan = rules.make_plan(b, m, F.build_facts(norm, b["day"]))
        else:
            plan, _ = dp.plan(b)
        s.submit(plan)
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-dir", default=None, help="default: found automatically next to this project")
    ap.add_argument("--variants", type=int, default=10, help="variants per practice scenario")
    ap.add_argument("--llm", action="store_true", help="also test the LLM parser")
    args = ap.parse_args()
    try:
        args.sim_dir = find_sim_dir(args.sim_dir)
    except FileNotFoundError as e:
        sys.exit(str(e))
    print(f"factory-sim: {args.sim_dir}\n")
    Sim, master = load_sim(args.sim_dir)
    forecast.HISTORY_DIR = os.path.join(args.sim_dir, "history")
    paths = [os.path.join(args.sim_dir, "scenarios", f"practice{i}.json") for i in (1, 2)]
    kinds = ["baseline", "no-messages", "rules-parser"] + (["llm-parser"] if args.llm else []) + ["oracle"]

    print("== Practice scenarios ==")
    for p in paths:
        for k in kinds:
            r = play(Sim, master, p, k).report()
            print(f"{os.path.basename(p):15} {k:12} cost RM{r['total_cost']:>7,.0f} | late RM{r['cost']['late_penalty']:>6,.0f} | "
                  f"OT RM{r['cost']['overtime']:>4,.0f} | exp RM{r['cost']['expedite']:>6,.0f} | hold RM{r['cost']['holding']:>5,.0f} | "
                  f"obs RM{r['cost']['obsolete']:>4,.0f} | on time {r['kpi']['on_time_pct']:>5}% | open {r['kpi']['open_orders']:>2} | "
                  f"shortages {r['kpi']['shortage_events']}")
        print()

    scs = [v for p in paths for v in make_variants(p, args.variants)]
    print(f"== {len(scs)} variants ==")
    costs = {}
    for k in kinds:
        t0 = time.perf_counter()
        costs[k] = [play(Sim, master, sc, k).total_cost() for sc in scs]
        ms = (time.perf_counter() - t0) / (len(scs) * 25) * 1000
        print(f"{k:12} mean RM{statistics.mean(costs[k]):>8,.0f} | {ms:5.1f} ms per planning day")
    b = costs["baseline"]
    for k in kinds[1:]:
        print(f"{k:12} vs baseline: {100 * (statistics.mean(costs[k]) / statistics.mean(b) - 1):+.1f}%, "
              f"better on {sum(x < y for x, y in zip(costs[k], b))}/{len(scs)}")


if __name__ == "__main__":
    main()