"""The daily planning pipeline, used by run.py (HTTP) and by the offline tools:

    new messages -> parser (LLM, or rules fallback) -> guard + normalize (code) -> facts
    briefing + facts -> planner (rules.py) -> plan

Facts from SUSPICIOUS messages (possible prompt injection) are held: they are not used until a
human approves them (approve()). Everything a parser produced is kept, so the planner can always
show which message led to which fact."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

from planner import approvals as A
from planner import explain, parser_rules, rules
from planner import facts as F
from planner import projection as PJ
from planner.explain import describe  # noqa: F401  (re-exported for run.py)
from planner.guard import check_evidence

PARSERS = ("llm", "rules", "none")
PARSE_WORKERS = 8               # parallel LLM calls for a burst of messages


def _key(normalized):
    """Order-free fingerprint of a record's facts, to tell if the LLM changed anything."""
    return sorted(json.dumps(x, sort_keys=True, default=str) for x in normalized)


def _get_parser(name):
    if name == "llm":
        from planner import parser_llm
        return parser_llm.parse
    if name == "rules":
        return parser_rules.parse
    return None


class DailyPlanner:
    def __init__(self, master, parser="llm", store=None, run_id=None, async_llm=False):
        """async_llm=True (the live service): a new message is first read by the rules parser
        (instant, so a plan is always ready in time), and the LLM reads it in the background.
        collect_ai() swaps in the LLM's answer when it arrives. async_llm=False (run.py and the
        evaluation tools): wait for the LLM, so results are repeatable."""
        if parser not in PARSERS:
            raise ValueError(f"parser must be one of {PARSERS}")
        self.master, self.parser_name, self.parse = master, parser, _get_parser(parser)
        self.store, self.run_id = store, run_id
        self.async_llm = bool(async_llm) and parser == "llm"
        self.pool = ThreadPoolExecutor(max_workers=PARSE_WORKERS) if self.async_llm else None
        self.pending = {}        # message id -> (future, start time) while the LLM is still reading it
        self.ai_latency_ms = []  # how long the background LLM took per message (for /api/metrics)
        self.records = []        # one per message: message, parse result, normalized facts, errors, held
        self.seen = set()        # message ids already parsed (the inbox repeats them within a day)
        self.last = None         # last plan version: day, version, briefing, plan, projection
        self.history = []        # every plan version (for the screens)

    def _make_record(self, m, res, parse_ms):
        """Guard + normalize one parse result into a record (code, not AI, decides what is usable)."""
        norm, errors = [], []
        for f in res["facts"]:
            if not check_evidence(f, m["text"]):
                errors.append(f"{f.get('type')}: evidence not found in message")
                continue
            try:
                norm += F.normalize(f, m["day"], self.master)
            except F.FactError as e:
                errors.append(f"{f.get('type')}: {e}")
        rec = {"message": m, "parsed": res, "normalized": norm, "errors": errors,
               "held": bool(res.get("suspicious")) and any(x["kind"] != "order_info" for x in norm),
               "approved": False, "parse_ms": parse_ms}
        rec["lines"] = describe(rec)
        return rec

    def _timed(self, parse, m):
        t0 = time.perf_counter()
        return parse(m, self.master), round((time.perf_counter() - t0) * 1000, 1)

    def ingest(self, messages):
        """Parse new messages. Returns the records created (for printing / the planner screens).
        LLM calls mostly wait for the network, so a burst of messages is parsed IN PARALLEL (up to
        PARSE_WORKERS at once): 20 messages take about as long as the slowest few, not the sum.
        In async mode the LLM work is only started here; the records are rules-parser drafts."""
        new = []
        if self.parse is None:
            return new
        todo = [m for m in messages if m["id"] not in self.seen]
        self.seen.update(m["id"] for m in todo)
        results = {}
        if self.async_llm:
            for m in todo:                               # fast path: rules now, LLM in the background
                res, ms = self._timed(parser_rules.parse, m)
                res = dict(res, parser="rules (provisional, AI pending)")
                results[m["id"]] = (res, ms)
                self.pending[m["id"]] = (self.pool.submit(self._timed, self.parse, m), time.perf_counter())
        elif len(todo) > 1 and self.parser_name == "llm":
            with ThreadPoolExecutor(max_workers=min(PARSE_WORKERS, len(todo))) as ex:
                for m, r in zip(todo, ex.map(lambda m: self._timed(self.parse, m), todo)):
                    results[m["id"]] = r
        else:
            for m in todo:
                results[m["id"]] = self._timed(self.parse, m)
        for m in todo:                                   # facts are checked in message order
            rec = self._make_record(m, *results[m["id"]])
            rec["ai_pending"] = self.async_llm
            self.records.append(rec)
            new.append(rec)
            if self.store is not None:
                self.store.save_parsed(self.run_id, m["id"], rec)
        return new

    def ai_pending(self):
        return len(self.pending)

    def collect_ai(self):
        """Swap in the LLM's answers that have arrived. Returns the records whose usable facts
        (or held status) CHANGED - only those need a new plan. Call from the planning thread."""
        changed = []
        for mid in [k for k, (fut, _) in self.pending.items() if fut.done()]:
            fut, t0 = self.pending.pop(mid)
            idx = next(i for i, r in enumerate(self.records) if r["message"]["id"] == mid)
            old = self.records[idx]
            try:
                res, ms = fut.result()
            except Exception as e:                       # LLM failed: keep the rules draft
                old["ai_pending"] = False
                old["errors"] = old["errors"] + [f"AI parse failed, rules result kept: {e}"]
                continue
            self.ai_latency_ms.append(round((time.perf_counter() - t0) * 1000, 1))
            rec = self._make_record(old["message"], res, ms)
            rec["ai_pending"] = False
            rec["approved"] = old["approved"]
            self.records[idx] = rec
            if self.store is not None:
                self.store.save_parsed(self.run_id, mid, rec)
            if _key(rec["normalized"]) != _key(old["normalized"]) or rec["held"] != old["held"]:
                changed.append(rec)
        return changed

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def approve(self, msg_id):
        """A human approves the facts of a held message."""
        for r in self.records:
            if r["message"]["id"] == msg_id:
                r["approved"] = True

    def facts(self, today):
        usable = [x for r in self.records if not r["held"] or r["approved"] for x in r["normalized"]]
        return F.build_facts(usable, today)

    def held(self):
        return [r for r in self.records if r["held"] and not r["approved"]]

    def plan(self, briefing):
        self.ingest(briefing.get("inbox", []))
        fx = self.facts(briefing["day"]) if self.parse else None
        return rules.make_plan(briefing, self.master, fx), fx

    def replan(self, briefing, trigger="daily plan", decided=None, extra_records=()):
        """Phase 5: plan + projection + approvals + explanation, versioned per day.
        decided = {approval_item_id: 'approved'|'rejected'} from the planner screens.
        Returns (plan_to_send, explanation)."""
        t0 = time.perf_counter()
        decided = decided or {}
        for r in self.records:                       # a human approved a held message
            if decided.get(f"held:{r['message']['id']}") == "approved" and not r["approved"]:
                r["approved"] = True
                if self.store is not None:
                    self.store.save_parsed(self.run_id, r["message"]["id"], r)
        new = list(extra_records) + self.ingest(briefing.get("inbox", []))
        fx = self.facts(briefing["day"]) if self.parse else None
        plan = rules.make_plan(briefing, self.master, fx)
        proj = PJ.project_orders(briefing, self.master, fx, plan)
        items = A.collect(briefing, plan, self.master, self.held(), proj, decided)
        to_send = A.apply_strict(plan, items)
        same_day = self.last is not None and self.last["day"] == briefing["day"]
        version = self.last["version"] + 1 if same_day else 1
        exp = explain.build(briefing, to_send, fx, self.master, new_records=new,
                            prev_briefing=self.last["briefing"] if self.last else None,
                            prev_plan=self.last["plan"] if same_day else None,
                            prev_projection=self.last["projection"] if self.last else None,
                            approvals=items, trigger=trigger, version=version, proj=proj)
        exp["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        exp["plan"] = to_send                       # kept for the screens (before/after, materials)
        exp["facts"] = F.to_json(fx)
        self.last = {"day": briefing["day"], "version": version, "briefing": briefing, "plan": to_send, "projection": proj}
        self.history.append(exp)
        if self.store is not None:
            self.store.save_explanation(self.run_id, exp)
        return to_send, exp