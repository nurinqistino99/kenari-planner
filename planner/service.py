"""Phase 7: the planner as a long-running service (used by dashboard.py and live.py).

Load management:
  - one EVENT QUEUE: simulator events (server-sent events), approvals and manual re-plan requests
    all go into it; nothing re-plans directly from a web request
  - one WORKER thread does every re-plan, so the planner state is never changed by two threads
  - COALESCING: events arriving within DEBOUNCE_S of each other (a burst of messages, many planners
    pressing "re-plan") give ONE re-plan, not one each
  - TIMEOUTS: LLM calls have a timeout (config.LLM_TIMEOUT_S) and fall back to the rules parser;
    simulator calls have a timeout and retries (api.py)
  - GRACEFUL FALLBACK: if a re-plan fails, the baseline rule makes the draft so the factory never
    runs without a plan
  - METRICS: queue depth, coalesced events, re-plan latency p50/p95/max, errors, fallbacks, LLM cost

After the last day the service (wait_for_reset=True) keeps serving the screens and starts a new run
when the simulator is reset; live.py (wait_for_reset=False) exits instead.

Submission: in auto clock mode the simulator takes one plan per day, so the latest draft is sent
SUBMIT margin seconds before the day ends; in manual mode after commit_delay seconds without events.
"""
import json
import queue
import threading
import time
import urllib.request

from planner import api, baseline, config
from planner.pipeline import DailyPlanner
from planner.store import Store
from planner.validator import check_dry_run, validate

DEBOUNCE_S = 0.15
IGNORED_EVENTS = {"clock"}


def sse_listener(out_q, stop, log):
    """Read the simulator's server-sent events and put them in the queue. Reconnects on errors."""
    first = True
    while not stop.is_set():
        try:
            with urllib.request.urlopen(api.BASE_URL + "/events/stream", timeout=60) as r:
                event, data = None, ""
                for raw in r:
                    if stop.is_set():
                        return
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data += line[5:].strip()
                    elif line == "" and event:
                        try:
                            payload = json.loads(data) if data else {}
                        except json.JSONDecodeError:
                            payload = {"raw": data}
                        if event == "hello" and first:
                            first = False                    # the start-up re-plan already ran
                        elif event not in IGNORED_EVENTS:
                            out_q.put((event, payload, time.perf_counter()))
                        event, data = None, ""
        except Exception as e:
            if stop.is_set():
                return
            log(f"!! event stream: {e} (reconnecting)")
            first = False                                    # after a reconnect, 'hello' means: re-sync
            time.sleep(2)


class PlannerService:
    def __init__(self, parser=None, scenario=None, margin=None, commit_delay=0.0, days=0, log=print, explain="short",
                 wait_for_reset=False):
        self.parser = parser or ("llm" if config.OPENAI_API_KEY else "rules")
        self.scenario, self.margin, self.commit_delay, self.days = scenario, margin, commit_delay, days
        self.log, self.explain = log, explain
        self.wait_for_reset = wait_for_reset      # service mode: after the last day wait for a reset, do not exit
        self.state = "starting"
        self.q = queue.Queue()
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.run_id = None
        self.error = None
        self.lock = threading.Lock()
        self.m = {"events": 0, "replans": 0, "coalesced": 0, "submits": 0, "errors": 0, "fallbacks": 0,
                  "plan_missed": 0, "ai_refines": 0, "latency_ms": [], "started_at": time.time(), "last_replan": None, "day": None}

    # ------------------------------------------------------------ public API (any thread)
    def start(self):
        threading.Thread(target=self._worker, name="planner-worker", daemon=True).start()
        return self

    def enqueue(self, label, payload=None):
        self.q.put((label, payload or {}, time.perf_counter()))

    def decide(self, item, status, user):
        st = Store()
        st.decide(self.run_id, item, status)
        self.log(f"[approval] {user} {status} {item}")      # the worker sees it within 0.5 s and re-plans

    def stop(self):
        self.stop_event.set()

    def metrics(self):
        with self.lock:
            lat = sorted(self.m["latency_ms"])
            out = {k: v for k, v in self.m.items() if k != "latency_ms"}
        pct = lambda p: round(lat[min(len(lat) - 1, int(p * len(lat)))], 1) if lat else None   # noqa: E731
        out.update(queue_depth=self.q.qsize(), run_id=self.run_id, parser=self.parser,
                   replan_ms={"p50": pct(0.5), "p95": pct(0.95), "max": round(lat[-1], 1) if lat else None, "n": len(lat)},
                   uptime_s=round(time.time() - self.m["started_at"]), finished=self.finished.is_set(), error=self.error,
                   state=self.state)
        dp = getattr(self, "dp", None)
        if dp is not None and dp.async_llm:
            ai = sorted(dp.ai_latency_ms)
            out["ai_parse"] = {"pending": dp.ai_pending(), "done": len(ai),
                               "p50_ms": round(ai[len(ai) // 2], 1) if ai else None,
                               "max_ms": round(ai[-1], 1) if ai else None}
        if self.parser == "llm":
            try:
                from planner import parser_llm
                out["llm"] = parser_llm.cost_summary()
            except Exception as e:                           # metrics must never break the service
                out["llm"] = {"error": str(e)}
        return out

    # ------------------------------------------------------------ worker thread
    def _connect(self):
        delay = 1
        while not self.stop_event.is_set():
            try:
                return api.get_master()
            except api.SimAPIError as e:
                self.log(f"waiting for the simulator at {api.BASE_URL}: {e}")
                time.sleep(delay)
                delay = min(10, delay * 2)

    def _start_run(self, master):
        self.master = master
        self.run_id = self.store.new_run(self.scenario or "live", master)
        if getattr(self, "dp", None) is not None:
            self.dp.close()
        # async_llm: the rules parser answers at once (a plan is always ready to submit),
        # the LLM reads the same messages in the background and refines the plan later
        self.dp = DailyPlanner(master, self.parser, self.store, self.run_id, async_llm=True)
        self.draft, self.submitted_day = None, None
        with self.lock:
            self.m["runs"] = self.m.get("runs", 0) + 1
        self.log(f"Planner service: run {self.run_id}, simulator {api.BASE_URL}, parser {self.parser}")

    def _worker(self):
        try:
            master = self._connect()
            if master is None:
                return
            if self.scenario:                                # practice only; on the test day this is empty
                try:
                    api.reset(self.scenario)
                    master = api.get_master()
                except api.SimAPIError as e:                 # e.g. ALLOW_RESET is off: plan the scenario as it is
                    self.log(f"!! reset to {self.scenario} refused ({e}); planning the running scenario instead")
            self.store = Store()                             # SQLite connection owned by this thread
            threading.Thread(target=sse_listener, args=(self.q, self.stop_event, self.log), daemon=True).start()
            self._start_run(master)
            self.ready.set()
            while not self.stop_event.is_set():
                self.state = "running"
                ended = self._loop()
                if ended != "reset" and not self.wait_for_reset:
                    break
                if ended != "reset" and not self._wait_reset():
                    break
                self._start_run(api.get_master())         # the simulator was reset: a new run
        except Exception as e:
            self.error = str(e)
            self.log(f"!! planner service stopped: {e}")
        finally:
            self.state = "stopped"
            self.ready.set()
            self.finished.set()

    def _wait_reset(self):
        """Scenario finished: keep serving the screens and wait until the simulator is reset."""
        self.state = "waiting"
        self.log("Scenario finished. Waiting for the simulator to be reset (POST /reset) to start a new run ...")
        last_check = time.perf_counter()
        while not self.stop_event.is_set():
            try:
                event, _, _ = self.q.get(timeout=1.0)
                if event == "reset":
                    return True
            except queue.Empty:
                pass
            if time.perf_counter() - last_check > 10:      # missed the event (e.g. stream reconnect)?
                last_check = time.perf_counter()
                try:
                    if not api.get_briefing()["finished"]:
                        return True
                except api.SimAPIError:
                    pass
        return False

    def _loop(self):
        """One run until the scenario finishes ('finished'), the simulator is reset ('reset') or stop."""
        b = self._replan("startup", time.perf_counter())
        days_done, clock, next_clock, next_decided = 0, {}, 0.0, 0.0
        last_decided = self.store.decisions(self.run_id)
        while not self.stop_event.is_set() and not (b or {}).get("finished"):
            try:
                event, data, received = self.q.get(timeout=0.3)
            except queue.Empty:
                event = None
            if event is not None:
                labels, earliest = [], received
                batch = [(event, data, received)]
                t_end = time.perf_counter() + DEBOUNCE_S
                while time.perf_counter() < t_end:           # coalesce a burst into one re-plan
                    try:
                        batch.append(self.q.get(timeout=max(0.0, t_end - time.perf_counter())))
                    except queue.Empty:
                        break
                if any(ev == "reset" for ev, _, _ in batch):
                    self.log("Simulator was reset: closing this run and starting a new one")
                    self._summary()
                    return "reset"
                trigger_needed = False
                for ev, dt, rc in batch:
                    with self.lock:
                        self.m["events"] += 1
                    if ev == "plan_missed":
                        with self.lock:
                            self.m["plan_missed"] += 1
                        self.log(f"!! simulator: no plan for day {dt.get('day')} (factory ran idle)")
                        continue
                    if ev == "day_started":
                        days_done += 1
                    labels.append(f"{ev} {dt.get('id', '')}".strip())
                    earliest = min(earliest, rc)
                    trigger_needed = True
                with self.lock:
                    self.m["coalesced"] += max(0, len(labels) - 1)
                if self.days and days_done >= self.days:
                    break
                if trigger_needed:
                    b = self._replan(" + ".join(labels)[:200], earliest)
                next_clock = 0.0                             # a new day or event: look at the clock again
                continue
            now = time.perf_counter()
            # decisions taken on the screens (local database, cheap): every 0.5 s
            if now >= next_decided:
                next_decided = now + 0.5
                decided = self.store.decisions(self.run_id)
                if decided != last_decided:
                    changed = [k for k in decided if last_decided.get(k) != decided[k]]
                    last_decided = decided
                    if changed:
                        b = self._replan("approval: " + ", ".join(f"{k} {decided[k]}" for k in changed)[:150], time.perf_counter())
                        continue
            # background LLM answers: re-plan only if the AI changed the facts
            if self.dp.async_llm and self.dp.pending:
                refined = self.dp.collect_ai()
                if refined:
                    with self.lock:
                        self.m["ai_refines"] += 1
                    ids = ", ".join(r["message"]["id"] for r in refined)
                    b = self._replan(f"AI understood {ids}"[:200], time.perf_counter(), extra_records=refined)
                    continue
            # simulator clock: only as often as needed (often near the submission time, rarely otherwise)
            if now >= next_clock:
                try:
                    clock = api._call("/clock")
                except api.SimAPIError as e:
                    self.log(f"!! clock: {e}")
                    next_clock = now + 5
                    continue
                next_clock = now + 5
                if clock.get("mode") not in ("auto", "manual") and not getattr(self, "_mode_warned", False):
                    self._mode_warned = True                 # e.g. "auto " from `set MODE=auto ` in Windows cmd
                    self.log(f"!! simulator clock mode is {clock.get('mode')!r}, not 'auto' or 'manual': its days will "
                             f"not advance. Restart the simulator with  set \"MODE=auto\"  (no space at the end).")
                if clock.get("mode") == "auto" and clock.get("seconds_left_in_day") is not None:
                    margin = self.margin if self.margin is not None else max(2.0, 0.2 * clock["day_seconds"])
                    next_clock = now + min(5.0, max(0.5, (clock["seconds_left_in_day"] - margin) / 2))
            if self.draft is None or self.submitted_day == self.draft[0]["day"]:
                continue
            if clock.get("mode") == "auto" and not clock.get("paused"):
                left = clock.get("seconds_left_in_day")
                margin = self.margin if self.margin is not None else max(2.0, 0.2 * clock["day_seconds"])
                if left is not None and left <= margin and not clock.get("plan_submitted_today"):
                    self._submit()
                    next_clock = time.perf_counter() + 5
            elif clock.get("mode") == "manual" and time.perf_counter() - self._last_replan_t >= self.commit_delay:
                self._submit()
        self._summary()
        return "finished"

    def _replan(self, trigger, received, extra_records=()):
        self._last_replan_t = time.perf_counter()
        try:
            b = api.get_briefing()
        except api.SimAPIError as e:
            self.log(f"!! briefing: {e}")
            with self.lock:
                self.m["errors"] += 1
            return None
        self.store.save_briefing(self.run_id, b)
        if b["finished"]:
            return b
        try:
            plan, exp = self.dp.replan(b, trigger=trigger, decided=self.store.decisions(self.run_id),
                                         extra_records=extra_records)
        except Exception as e:                               # graceful fallback: the baseline rule
            self.log(f"!! re-plan failed ({e}); using the baseline rule for day {b['day']}")
            with self.lock:
                self.m["errors"] += 1
                self.m["fallbacks"] += 1
            self.draft = (b, baseline.make_plan(b, self.master), {"version": 0, "elapsed_ms": None})
            return b
        latency = (time.perf_counter() - received) * 1000
        exp["event_to_plan_ms"] = round(latency, 1)
        self.store.save_explanation(self.run_id, exp)
        self.draft = (b, plan, exp)
        with self.lock:
            self.m["replans"] += 1
            self.m["latency_ms"] = (self.m["latency_ms"] + [latency])[-500:]
            self.m["last_replan"] = {"day": b["day"], "version": exp["version"], "trigger": trigger, "ms": round(latency, 1)}
            self.m["day"] = b["day"]
        self._print_replan(b, exp, trigger, latency)
        return b

    def _submit(self):
        b, plan, exp = self.draft
        try:
            clean, issues = validate(plan, b, self.master)
            for i in issues:
                if i["level"] == "ERROR":
                    self.log(f"   validator: {i['msg']}")
            notes = check_dry_run(api.dry_run(clean))
            res = api.submit(clean)
        except api.SimAPIError as e:
            self.log(f"!! submit failed: {e}")
            with self.lock:
                self.m["errors"] += 1
            self.submitted_day = b["day"]                    # do not retry in a loop; the next day re-plans
            return None
        self.store.save_plan(self.run_id, b["day"], clean, issues, {"notes": notes}, res, "rules", exp.get("elapsed_ms"))
        self.submitted_day = b["day"]
        with self.lock:
            self.m["submits"] += 1
        self.log(f"[{time.strftime('%H:%M:%S')}] SUBMITTED day {b['day']} plan v{exp.get('version')} "
                 f"({len(clean['runs'])} runs, {len(clean['purchases'])} buys){'' if res.get('accepted') else ' -> day executed'}")
        return res

    def _print_replan(self, b, exp, trigger, latency):
        note = ""
        if self.submitted_day == b["day"]:
            note = "  (today's plan was already submitted: this re-plan is for the planner and takes effect tomorrow)"
        lines = [f"\n[{time.strftime('%H:%M:%S')}] RE-PLAN day {b['day']} v{exp['version']} after '{trigger}' in {latency:.0f} ms{note}"]
        if self.explain == "full":
            lines += ["   " + x for x in exp["text"].splitlines()]
        elif self.explain == "short":
            lines.append("   " + exp["headline"])
            for title, rows in (("changed", exp["changes"]), ("effect", exp["effect"][:6]), ("before->after", exp["diff"][:8]),
                                ("risk", [r["text"] for r in exp["risks"][:3]])):
                lines += [f"   {title:>13}: {x}" for x in rows]
            lines += [f"   {'APPROVE':>13}: [{a['kind']}] {a['text']}" for a in exp["approvals"] if a["status"] == "pending"]
        self.log("\n".join(lines))

    def _summary(self):
        try:
            rep = api.get_report()
            self.log("\n=== REPORT ===\n" + json.dumps({k: rep[k] for k in ("scenario", "day", "total_cost", "cost")}, indent=1))
        except api.SimAPIError as e:
            self.log(f"!! report: {e}")
        m = self.metrics()
        r = m["replan_ms"]
        self.log(f"Re-plans: {m['replans']} | p50 {r['p50']} ms | p95 {r['p95']} ms | max {r['max']} ms | "
                 f"events {m['events']} (coalesced {m['coalesced']}) | submits {m['submits']} | errors {m['errors']} | fallbacks {m['fallbacks']}")