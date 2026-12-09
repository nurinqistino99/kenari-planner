"""Live, event-driven planner in a terminal (Phase 5). The same service also runs inside dashboard.py with SERVICE_RUN_PLANNER=1 (Phase 7).

   python live.py --scenario practice1.json            # reset and follow the simulator's clock
   python live.py                                      # attach to whatever is running (test day)
   python live.py --commit-delay 5                     # manual clock: wait 5 s for more events, then commit

Every simulator event, approval or burst of events triggers ONE re-plan (see planner/service.py).
In auto clock mode the latest draft is submitted shortly before the day ends (--margin seconds).
Target response time: re-plan < 1 s without new messages, < 10 s with new messages (LLM)."""
import argparse
import sys

from planner import config, forecast
from planner.pipeline import PARSERS
from planner.service import PlannerService


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default=None, help="reset to this practice scenario first (practice only)")
    ap.add_argument("--parser", default="llm" if config.OPENAI_API_KEY else "rules", choices=PARSERS)
    ap.add_argument("--margin", type=float, default=None, help="auto mode: submit this many seconds before the day ends")
    ap.add_argument("--commit-delay", type=float, default=0.0, help="manual mode: seconds without events before committing")
    ap.add_argument("--days", type=int, default=0, help="stop after this many days (0 = until the scenario ends)")
    ap.add_argument("--explain", default="short", choices=["short", "full", "none"])
    args = ap.parse_args()
    try:
        forecast.load_history()
    except FileNotFoundError as e:
        sys.exit(f"Cannot start: {e}")
    svc = PlannerService(parser=args.parser, scenario=args.scenario, margin=args.margin, commit_delay=args.commit_delay,
                         days=args.days, explain=args.explain).start()
    try:
        while not svc.finished.wait(0.5):
            pass
    except KeyboardInterrupt:
        print("\nstopping...")
        svc.stop()
        svc.finished.wait(5)


if __name__ == "__main__":
    main()