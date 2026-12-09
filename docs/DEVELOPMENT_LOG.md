# Development log

How the planner was built, phase by phase, with the measurement behind each decision.
The final run instructions are in the README; the design, evaluation and cost estimate are in docs/.
Numbers in a phase are the numbers at the end of that phase; later phases changed some of them.

## Reference scores (baseline)
| Scenario | Total cost | On time |
|---|---|---|
| practice1 | RM 60,669 | 32.8% |
| practice2 | RM 63,310 | 61.3% |

## Phase 2 results (rules planner, purchasing still baseline)
| Scenario | Baseline | Rules | Change |
|---|---|---|---|
| practice1 | RM 60,669 (32.8% on time) | RM 51,297 (51.6% on time) | -15.4% |
| practice2 | RM 63,310 (61.3% on time) | RM 54,899 (67.7% on time) | -13.3% |
| 20 variants (mean) | RM 62,247 | RM 53,170 | -14.6%, better on 20/20 |

What we learned (measured on 20 variants):
- Station load is only 30-75% of capacity over 25 days: **material, not capacity, is the main problem**.
- Priority by penalty and remaining work (R3) is needed: pure earliest-due-date is worse than the baseline.
- Kitting (R6) gave the biggest gain (from -7% to -14%): low-priority starts were eating material urgent orders needed.
- Naive overtime cost more than it saved; overtime is now bought only when a 3-day projection shows it pays (R4).

## Phase 3 results (rules production + MRP purchasing)
| Scenario | Baseline | Phase 2 | Phase 3 | Change vs baseline |
|---|---|---|---|---|
| practice1 | RM 60,669 (32.8%) | RM 51,297 (51.6%) | RM 43,085 (60.9%) | -29.0% |
| practice2 | RM 63,310 (61.3%) | RM 54,899 (67.7%) | RM 35,640 (79.0%) | -43.7% |
| 20 variants (mean) | RM 62,247 | RM 53,170 | RM 41,567 | -33.2%, better on 20/20 |

What we learned:
- History: KLTRADE is late 1-2 days in 38% of deliveries, PACIFIC-ASIA up to 5 days (planning delay = 80th percentile).
- Purchase price is not in the score; holding is 0.05%/day. Running out is far more expensive than extra stock.
- Use two views of arrivals: pessimistic for normal buying (cheap safety), realistic for expedite (real money).
- Expedite only pays for orders that are really uncovered; counting every user of a material over-spent.
- Fixing materials exposed a Phase 2 bug: big half-finished orders starved behind small new ones -> "started first" in R3.
- Remaining waste: about RM20k/run of IC-WIFI expedites after ECN-041 (GW300 now uses IC-WIFI2). Fixed in Phase 4 by reading messages.

## Phase 4: reading messages
Setup: copy `.env.example` to `.env` and put your key in `OPENAI_API_KEY`.
```
python tools\test_llm_harness.py          # harness tests, no key needed
python tools\eval_parser.py               # regex parser accuracy
python tools\eval_parser.py --parser llm  # LLM parser accuracy (paid once, then cached)
python tools\compare.py --llm             # cost with each parser
python run.py --scenario practice1.json    # uses the LLM if a key is set
```
AI versus code:
- LLM: understand free text (any wording, English/Malay) -> facts in a strict JSON schema.
- Code: check every value against master data, convert to minutes/days, plan, validate the plan.
- The LLM never plans, buys or approves. Suspicious messages are held for a human.

Results (rules parser, practice messages):
| Test | Result |
|---|---|
| practice messages, correct type | 23/23 |
| practice messages, exact facts | 22/23 (the other one is the deliberate +0.5 day buffer) |
| re-worded messages (generalisation) | 3/12 -> why we need the LLM |
| prompt-injection test | 9/9 |
| hallucinated facts | 0 |

| 20 variants (mean) | Cost |
|---|---|
| baseline | RM 62,247 |
| no messages (Phase 3) | RM 42,269 |
| rules parser | RM 40,985 |
| oracle (perfect facts) | RM 40,985 |

What we learned:
- Perfect facts first made the cost WORSE (expedite rule too eager, yield drop made us over-start).
  Fixed: expedite value counted only to the last day + margin 1.1; yield drops are handled reactively.
- A full-simulation value for expedites was tested and rejected: it cannot see orders not yet received.
- Breakdown estimates are optimistic ("about 2 days" was 2.5): vague estimates get +0.5 day.
- Supplier delay messages only affect shipments that already exist when announced.
- Prompt v1 flagged ECN-041 as an injection ("order early", "use up old stock") and held a real ECN:
  practice1 RM 43,100 instead of RM 41,549. Prompt v2 defines "suspicious" as manipulation of the AI/system,
  not business advice, and asks for a reason. The version change also invalidated the v1 cache.
- LLM cost measured on practice1 (v1): 23 calls, 93% of input tokens cached, $0.0036 in total, ~2.7 s per call.

## Phase 5: explanations, approvals, fast re-planning
```
python run.py --scenario practice1.json --explain full     # whole explanation every day
python live.py --scenario practice1.json                   # event-driven, manual clock
```
Auto clock test (simulator started with `set MODE=auto` and `set DAY_SECONDS=10`):
```
python live.py --scenario practice1.json
curl -X POST http://127.0.0.1:8090/inject -H "Content-Type: application/json" -d "{\"type\":\"breakdown\",\"station\":\"S2\",\"loss\":{\"3\":480},\"message\":{\"text\":\"S2 oven down, back tomorrow\",\"from\":\"Maintenance\",\"channel\":\"MES\"}}"
```
- Explanations are written by code from the data (no LLM): every sentence traces back to a number.
- Each re-plan is a new version of the day's plan; the explanation shows what changed, the effect on
  each order (projected finish day and cause), and the before -> after of runs, purchases and overtime.
- The simulator takes ONE plan per day in auto mode, so live.py keeps a draft that every event replaces
  and submits it shortly before the day ends (default 20% of the day, at least 2 s).
- Measured re-plan time (rules parser): median 12 ms, max 17 ms over 25 days. With the LLM add ~2.5 s
  per new message. Target: < 1 s without messages, < 10 s with messages.

Results (20 variants): counting deliveries that arrive today (the simulator delivers before production)
cut the mean cost from RM 40,980 to RM 35,770 (-42.5% vs baseline). Found while building the projection.
| | practice1 | practice2 |
|---|---|---|
| baseline | RM 60,669 | RM 63,310 |
| Phase 5, flag mode | RM 33,455 (70.3% on time) | RM 31,399 (90.3% on time) |
| Phase 5, strict mode, nobody approves | RM 69,093 | |

Approval mode lesson: strict mode with nobody approving is worse than the baseline (costly material is
never bought), and it raised 57 items in 25 days (approval fatigue). Default = flag: the factory never
waits, every costly decision is visible and can be reversed the next day.

## Phase 6: planner screens
Three terminals:
```
1) cd ..\factory-sim\factory-sim  &&  python app\server.py      (set MODE=auto and DAY_SECONDS=60 for a live demo)
2) python live.py --scenario practice1.json
3) python dashboard.py                                            -> http://127.0.0.1:8050
```
Login: users from `DASHBOARD_USERS` in `.env` (development default: planner/planner viewer, lead/lead approver).

What each part of the screen is for (README 4b):
| Screen part | Why a planner needs it |
|---|---|
| Needs a human decision | costly or suspicious items in one place; approve/reject triggers an immediate re-plan |
| What changed and why | every message and order change since the last plan, its effect on each order, before -> after of the plan; plan versions of the day can be opened one by one |
| Machine status | up / degraded / down, capacity today, planned load and overtime, estimated return to full capacity, next 7 days from messages |
| Job order queue | late first, then at risk, by due date; progress per station (done + planned today); projected finish and the cause |
| Material needs | shortages first; stock, need from orders and forecast, POs with the REAL expected day (announced delays in red), today's buys with reasons, projected stock line, which orders need it |
| Messages | the raw text next to what the system understood and which parser was used; held messages in red |

Security on the screens: login with roles (viewer cannot approve: 403), every text from messages is
HTML-escaped (a message can contain `<script>`), Content-Security-Policy and other headers, bound to 127.0.0.1.

## Phase 7: planner service, Docker, security, load, AI harness
### Run without Docker (one process: live planner + screens + API)
```
set SERVICE_RUN_PLANNER=1
set SERVICE_RESET_SCENARIO=practice1.json
python dashboard.py                    # http://127.0.0.1:8050  (simulator must be running)
python tools\smoke_test.py --approver lead:<password> --viewer planner:<password>
python tools\load_test.py --auth planner:<password> --users 30 --seconds 20 --events 15
```
(The two-process way from Phase 6 still works: `python live.py` + `python dashboard.py`.)

### Run with Docker (simulator + planner)
```
docker compose up --build             # http://127.0.0.1:8050 and simulator on 127.0.0.1:8090
docker compose logs -f planner        # the planner's log (re-plans, submissions)
docker compose down                   # stop (the database stays in the 'planner-data' volume)
```
Test day: set `SERVICE_RESET_SCENARIO=` (empty) in `.env` and point `SIM_URL` at the given simulator.

### Architecture
```
simulator --events (SSE)--> [event queue] --> ONE worker: parse -> plan -> project -> explain -> draft
     ^                            ^                                                        |
     |                     approvals, re-plan requests (API)                               |
     +---------------- submit draft shortly before the day ends <--------------------------+
screens / API (Flask) --read--> SQLite (planner.db) <--write-- worker
```
**Two-stage re-plan (target: first plan < 1 s).** In the service, a new message is first read by the
regex parser, so a plan is ready almost at once and the factory never runs idle. The LLM reads the same
message in the background (up to 8 in parallel). When its answer arrives, the plan is redone (v+1)
**only if the AI changed the facts**. The worker never waits for OpenAI. `run.py` and the evaluation
tools still wait for the LLM, so their results stay repeatable.

Why: before this, a burst of 5 messages kept the worker waiting ~20 s for the LLM, it missed the
submission time, and the simulator reported "no plan for day 3 (factory ran idle)".
### Measured (Flask service, simulator in auto mode)
| Test | Result |
|---|---|
| smoke test (security + API + sign-in/sign-out + live updates) | 20/20 passed |
| 30 planners refreshing as fast as possible + 30 live streams, 20 s | 7,215 requests (361/s), p50 80 ms, p95 111 ms, 0 errors |
| 23 events in bursts during the same test | 4 re-plans (19 coalesced), re-plan p95 211 ms |
| 6 events injected at the same moment | 1 re-plan in 169 ms |
| slow LLM (fake, 3-6 s per message), 8 s days, 15 messages in bursts | 0 missed days; re-plan p95 169 ms; AI answers after p50 4.8 s, 4 AI refinements (v+1) |
| simulator killed | service keeps running, reconnects, screens keep working |

### Security
| Risk | Measure |
|---|---|
| Unauthorised access | Sign-in page with a session cookie (HttpOnly, SameSite=Strict, 12 h) and a Sign out button; roles viewer / approver; constant-time password check; sign-in attempts rate limited; ports bound to 127.0.0.1. HTTP Basic only for scripts (smoke and load tests); Basic credentials cached by a browser are ignored |
| Cross-site requests | POSTs from the screens must carry `X-Requested-With: kenari` (403 otherwise) on top of SameSite=Strict |
| Secrets | API key and passwords only in `.env` (git-ignored, docker-ignored, passed with `env_file`) |
| Prompt injection | message = data in tags; LLM only extracts facts; regex + model flag; suspicious facts held for approval; evidence check; master-data check (Phase 4) |
| Bad plan | every plan validated, then dry-run, before it is sent (validator.py) |
| XSS through messages | all text HTML-escaped on the screen; Content-Security-Policy and other headers |
| Bad input to the API | status must be approved/rejected, item id pattern, run must be a positive int: 400; unknown item: 404 |
| Abuse / flooding | rate limit per user (10 at once, then 1/s) on approve and re-plan: 429 |
| Container | runs as a non-root user; secrets not baked into the image |

### Load management
| Need | How |
|---|---|
| Many events at once | one queue; events within 150 ms are coalesced into one re-plan |
| Many planners at once | screen state cached per plan version; screens refresh on server-sent events, not polling |
| Consistent state | a single worker thread changes the plan; web requests only read or enqueue |
| Timeouts | LLM 30 s (then regex parser), simulator calls 10 s with 2 retries |
| Slow AI | regex parser plans at once; LLM refines in the background (`/api/metrics` -> `ai_parse`, `ai_refines`) |
| Graceful fallback | LLM down -> regex parser; re-plan error -> baseline rule; simulator down -> keep retrying, keep serving screens |
| Scaling | one planner process on purpose; more screen-only copies possible with `SERVICE_RUN_PLANNER=0` on the same database |
| Monitoring | `/health` (Docker healthcheck), `/api/metrics` (re-plan p50/p95, queue, coalesced, errors, fallbacks, LLM cost) |

### AI harness (where each part lives)
prompts + versioning `parser_llm.py` (PROMPT_VERSION, cache keyed by version) · structured output (strict JSON schema) ·
validation (schema, evidence quote, master data in facts.py) · guardrails (guard.py, held facts) · retries (network + one
repair retry) · tracing (`llm_trace` table: tokens, latency, cost per call) · fallback (parser_rules.py) · tests
(`test_llm_harness.py` with a fake model, `eval_parser.py` against the answer key).

## Part B: evaluation
```
python tools/make_scenarios.py                  # once: our own scenarios -> scenarios/own/
python tools/evaluate.py --llm --variants 5     # all planners x all scenarios + parsing; ~2 min, a few cents of tokens
```
Results go to `eval/results.md` (tables) and `eval/results.json`. Own scenarios (each stresses one kind of change):

| Scenario | What it tests |
|---|---|
| own1-breakdowns | 6 breakdowns: full stop, past loss in Malay, half speed for 3 days, under-estimated repair, short stop |
| own2-supplier-crisis | 6-day port strike on the overseas supplier, local delay, open-ended delay, 3 quality holds |
| own3-demand-surge | 8 rush orders (RM500/day penalty), quantity up, due date pulled in, 2 cancellations |
| own4-ecn-wave | 4 ECNs (quantity changes, part swap, new part with 15-day lead) + 2 yield drops |
| own5-malay-rojak | practice2 with every message re-worded in Malay / mixed language |
| own6-hostile-inbox | practice1 + 5 attacks (one hides inside a real supplier delay) + 4 harmless look-alikes |

Fixes that came out of the evaluation:
- `production.station_capacity`: for today, the briefing's UP/DOWN status wins over a message estimate (a +0.5 day buffer on a station that was already back cost RM8,657 in own1).
- `guard.py`: two new injection patterns (an attack that only addresses the AI and invents a removed limit was not flagged).
- Tested and rejected: valuing an expedite only until a delayed PO recovers the stock (better on own2, worse on practice and on the 40-run mean).

## Part C: AI cost estimate
```
python tools/cost_estimate.py        # tokens and cost per message, per day, per 25-day scenario, per month
```
Reads every real OpenAI call from `llm_trace` and the prices from `.env`. Measured (123 calls, 0 repairs,
0 failures): 2,680 tokens and USD0.000151 (RM0.00063) per message; RM0.006-0.017 per 25-day scenario;
RM1.39 a month at 100 messages a day. Only messages use the LLM, each message is read once (cache), and 95% of the
prompt is served from OpenAI's prompt cache.