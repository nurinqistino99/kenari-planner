"""AI cost estimate (Part C) from the tokens the system really used.
Run from the kenari-planner folder (after some LLM runs, e.g. tools/evaluate.py --llm):
   python tools/cost_estimate.py
   python tools/cost_estimate.py --db data/planner.db --usd-to-rm 4.2 --days-per-month 22

Where the numbers come from:
  - tokens per call, prompt-cache share, retry and repair rates: the llm_trace table (every real OpenAI call)
  - prices: planner/config.py (PRICE_*_PER_M, USD_TO_RM), from OpenAI's price list
  - messages per day: the practice scenarios and our own scenarios (scenarios/own)
Only messages are sent to the LLM. Planning, projections and explanations are code and cost nothing
per call. The same message is never sent twice (llm_cache), so re-plans add no AI cost."""
import argparse
import glob
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from planner import config                       # noqa: E402
from planner.paths import find_sim_dir           # noqa: E402
from planner.store import DB_PATH                # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
# A bigger model of the same family, for the sensitivity line (OpenAI price list, USD per 1M tokens)
ALT_MODEL = ("gpt-6-sol", 2.00, 0.20, 10.00)


def trace_stats(db_path, model):
    db = sqlite3.connect(db_path)
    q = "SELECT attempt, status, input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd, latency_ms FROM llm_trace"
    rows = db.execute(q + " WHERE model=?", (model,)).fetchall() if model else db.execute(q).fetchall()
    ok = [r for r in rows if r[1] == "ok"]
    if not ok:
        return None
    n = len(ok)
    first = sum(1 for r in ok if r[0] < 10)                 # attempt 1..: first answer; 10..: repair after validation
    repairs = n - first
    failed = len(rows) - n                                 # timeouts, 429, 5xx (retried)
    avg = lambda i: sum(r[i] for r in ok) / n               # noqa: E731
    return {"calls_ok": n, "first_calls": first, "repairs": repairs, "failed_calls": failed,
            "input": avg(2), "cached": avg(3), "output": avg(4), "reasoning": avg(5), "cost_usd": avg(6),
            "latency_ms": avg(7), "calls_per_message": n / max(1, first)}


def call_cost(inp, cached, out, price_in, price_cached, price_out):
    return ((inp - cached) * price_in + cached * price_cached + out * price_out) / 1e6


def scenario_messages(sim_dir):
    out = []
    paths = [os.path.join(sim_dir, "scenarios", f"practice{i}.json") for i in (1, 2)]
    paths += sorted(glob.glob(os.path.join(ROOT, "scenarios", "own", "*.json")))
    for p in paths:
        sc = json.load(open(p, encoding="utf-8"))
        out.append((sc["name"], sc["days"], sum(1 for e in sc["events"] if e.get("message"))))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--model", default=config.OPENAI_MODEL)
    ap.add_argument("--usd-to-rm", type=float, default=config.USD_TO_RM)
    ap.add_argument("--days-per-month", type=int, default=22, help="working days per month")
    ap.add_argument("--sim-dir", default=None)
    a = ap.parse_args()
    if not os.path.isfile(a.db):
        sys.exit(f"No database at {a.db}. Run the planner with the LLM parser first (e.g. tools/evaluate.py --llm).")
    st = trace_stats(a.db, a.model)
    if st is None:
        sys.exit(f"No successful LLM calls for model {a.model} in {a.db}.")
    rm = a.usd_to_rm
    pin, pc, pout = config.PRICE_INPUT, config.PRICE_CACHED, config.PRICE_OUTPUT

    # cost of one MESSAGE = calls per message (repairs included) x cost per call; failed calls are not billed
    per_msg = st["cost_usd"] * st["calls_per_message"]
    cold = call_cost(st["input"], 0, st["output"], pin, pc, pout) * st["calls_per_message"]
    alt = call_cost(st["input"], st["cached"], st["output"], *ALT_MODEL[1:]) * st["calls_per_message"]
    tok_msg = (st["input"] + st["output"]) * st["calls_per_message"]

    print(f"Model {a.model}  prices USD/1M: input {pin}, cached input {pc}, output {pout}   USD 1 = RM {rm}")
    print(f"Measured from {st['calls_ok']} successful calls in {os.path.relpath(a.db)}:")
    print(f"  per call: {st['input']:,.0f} input tokens ({st['cached'] / max(1, st['input']):.0%} prompt-cached), "
          f"{st['output']:,.0f} output tokens ({st['reasoning']:,.0f} of them reasoning), {st['latency_ms']:,.0f} ms")
    print(f"  repairs: {st['repairs']} of {st['first_calls']} messages ({st['repairs'] / max(1, st['first_calls']):.1%}); "
          f"failed calls retried: {st['failed_calls']}")
    print(f"  per message: USD {per_msg:.6f} = RM {per_msg * rm:.5f}   ({tok_msg:,.0f} tokens)")
    share_out = st["output"] * pout / 1e6 / st["cost_usd"]
    print(f"  output tokens are {share_out:.0%} of the cost")

    sim_dir = find_sim_dir(a.sim_dir)
    print("\nPer 25-day scenario (messages from the scenario files):")
    print(f"  {'scenario':22} {'msgs':>5} {'msgs/day':>8} {'tokens':>9} {'USD':>9} {'RM':>8} {'RM/day':>8}")
    for name, days, n in scenario_messages(sim_dir):
        print(f"  {name:22} {n:5d} {n / days:8.2f} {n * tok_msg:9,.0f} {n * per_msg:9.4f} {n * per_msg * rm:8.4f} {n * per_msg * rm / days:8.5f}")

    print(f"\nPer month in production ({a.days_per_month} working days):")
    print(f"  {'messages/day':>12} {'tokens/month':>13} {'USD/month':>10} {'RM/month':>9} | {'no prompt cache RM':>18} | {ALT_MODEL[0] + ' RM':>14}")
    for per_day in (5, 20, 100, 500):
        n = per_day * a.days_per_month
        print(f"  {per_day:12d} {n * tok_msg:13,.0f} {n * per_msg:10.2f} {n * per_msg * rm:9.2f} | {n * cold * rm:18.2f} | {n * alt * rm:14.2f}")


if __name__ == "__main__":
    main()