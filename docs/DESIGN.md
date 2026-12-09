# Kenari Planner: Design Document

9 Dec 2026

Related documents: [Evaluation Report](EVALUATION.md) · [AI Cost Estimate](COST_ESTIMATE.md) · [Development log](DEVELOPMENT_LOG.md)

## Summary

Kenari Planner replans production and purchasing for Kenari Electronics every day, and again whenever something changes. It cuts total cost by 42.8% against the baseline client over 40 test runs, at an AI cost of about RM0.00063 per factory message.

The design rests on one split. The AI reads free-text messages and turns them into structured facts. Code checks every fact and makes every decision: what to produce, what to buy, when to expedite, what to explain and what a human must approve. That keeps every number traceable, and the factory still runs if the AI is slow or down.

| Part | What it does | Where |
| --- | --- | --- |
| Message reader | Turns WhatsApp, email and MES text (English, Malay, mixed) into facts; flags hostile instructions | `parser_llm.py`, `parser_rules.py`, `guard.py`, `facts.py` |
| Planner | Production by station and purchasing (MRP), with a 12-day projection of every order | `rules.py`, `production.py`, `purchasing.py`, `projection.py` |
| Explainer and approvals | Plain-words reasons, before/after of each re-plan, decisions a human must take | `explain.py`, `approvals.py` |
| Live service | Listens to the simulator, re-plans within about 0.2 s, submits before each day ends | `service.py`, `pipeline.py` |
| Planner screens | Seven pages for planners and approvers, live updates, sign-in | `dashboard.py`, `dashboard/` |

## Users

The system has two roles, and both work from the same seven screens. The lead planner's extra power is the right to approve or reject.

| User | Role | What they need from the system | What they can do |
| --- | --- | --- | --- |
| Production planner | viewer | Know each morning what runs where, which orders are at risk and why, and what changed since the last plan | See every screen, follow live updates, read the explanation of each plan version |
| Lead planner / supervisor | approver | Decide the costly or risky items: big expedites, big purchases, heavy overtime, messages that look like attacks | Everything a viewer can, plus approve or reject; each decision triggers a re-plan within a second |
| Purchasing | viewer | Which materials run short, when deliveries really arrive (with supplier delays) and what was ordered, with the reason | Material Planning screen |
| IT / system owner | runs the service | Keep it running, safe and cheap | Settings in `.env`, `/health` and `/api/metrics`, logs, Docker |

Accounts and roles live in `.env` (`DASHBOARD_USERS`). Planners sign in on a login page and can sign out; sessions end after 12 hours.

## Flow

Every event gets a plan in about 0.2 s, because the AI is never on the main path. The regex parser reads a new message at once and the plan is made from that; the LLM reads the same message in the background and triggers a new version only if it changes the facts.

```mermaid
flowchart TD
    E["Event arrives<br/>new day, message or decision"] --> Q["Queue merges bursts<br/>events within 150 ms = 1 re-plan"]
    Q --> R["Regex reads the message<br/>plus the injection guard"]
    R --> P["Code makes the plan<br/>production, MRP, 12-day projection"]
    P --> V["Validate and dry run<br/>nothing invalid is kept"]
    V --> D["Draft plan on the screens<br/>reasons, before/after, approvals"]
    D --> S["Submit before the day ends<br/>one plan per simulated day"]
    R -. in parallel .-> L["LLM reads the message<br/>in the background, ~2.5 s"]
    L -.-> F{"Facts changed?"}
    F -- yes --> P
    F -- no --> K["The plan stays as it is"]
    D --> N["Needs Your Decision<br/>held messages, costly items"]
    N -- a human decides --> A["Approver decides<br/>Approve or Reject on screen"]
    A --> Q
```

A decision on the screen is stored and picked up by the planner within 0.5 s, then re-planned like any other event. The last plan of the day is submitted shortly before the day ends, so late messages still make it in.

## Architecture

One Python process holds the whole planner, and only one thread in it may change the plan. That keeps the state consistent without locks between planners: web requests only read the database or record a decision.

```mermaid
flowchart LR
    SIM["Factory simulator<br/>/briefing, /plan, events stream<br/>(not modified)"]
    OAI["OpenAI API<br/>gpt-6-luna"]
    subgraph SVC["Planner service · one process in Docker"]
        LIS["Event listener<br/>SSE from simulator"] --> QUE["Event queue<br/>merges bursts, 150 ms"]
        subgraph WRK["Planner worker · one thread changes the plan"]
            RD["Read<br/>regex, LLM"] --> CK["Check<br/>evidence"] --> PL["Plan<br/>R1-6, P1-3"] --> EX["Explain<br/>approvals"] --> VA["Validate<br/>dry run"]
        end
        QUE --> RD
        WEB["Web app (Flask)<br/>7 screens, API, sign-in"]
        DB[("SQLite planner.db<br/>plans, messages, AI trace")]
    end
    BR["Planner browsers<br/>viewer and approver"]
    SIM -- events --> LIS
    VA <-- "briefing, plan" --> SIM
    RD <-- messages only --> OAI
    WRK <-- "plans out, decisions in" --> DB
    WEB <--> DB
    BR <-- "sign-in, live updates" --> WEB
```

The simulator runs in its own container and is never modified. The worker reads the briefing and submits the plan over HTTP. Only message text and the master-data codes in the prompt go to OpenAI; plans, orders and stock never do. Screens and decisions go through the database, so more screen-only copies of the web app can run next to the planner when many people watch at once.

## AI versus code

The AI does one job: read free text that no rule can cover. Everything that costs money or must be checked is code. The evaluation supports this split: with the LLM reading messages, the code planner scores exactly what perfect facts would give on all 8 scenarios, so a smarter AI planner has nothing left to gain from better reading.

| Job | Done by | Why |
| --- | --- | --- |
| Read messages into facts (station, minutes, supplier window, ECN, quality hold, yield drop) | **AI** (`gpt-6-luna`), with a regex parser as fast path and fallback | Free text in English, Malay and mixed language. Regex reads 80% of messages exactly, the LLM 93%, and 17/19 against 7/19 in Malay or mixed language |
| Flag hostile instructions in a message | **AI and code**: the model flags it, and a regex guard runs as well | Two independent checks; either one is enough to hold the message |
| Check each fact | **Code**: evidence quote must appear in the message, codes must exist in the master data, values must be in range | The AI cannot invent a station, a supplier or a number: 0 hallucinated facts in 128 messages |
| Turn vague words into numbers ("about 2 days", "half speed") | **Code** (`facts.normalize`), with a half-day safety buffer | Same input, same number, every time; the rule can be read and tuned |
| Decide production by station, overtime, sequencing | **Code** (rules R1–R6) | Hard limits (capacity, 115% start limit, station order) and money; must be exact and repeatable |
| Decide purchases and expedites (MRP) | **Code** (rules P1–P3) | Lead times, minimum order quantities and penalties are arithmetic |
| Project each order 12 days ahead and find the cause of lateness | **Code** (`projection.py`) | Used for overtime, explanations and approvals |
| Explain each plan and each change | **Code** writes the sentences from the numbers | Every sentence traces back to a number; nothing can be invented |
| Approve costly or risky items | **Human**, with thresholds set in code | Accountability stays with a person |
| Check the plan before it is sent | **Code** (`validator.py`), then the simulator's own dry run | Nothing invalid reaches the factory |

## Planning logic

Material, not machine time, is the main constraint. Over 25 days the stations are only 30–75% loaded, so most of the gain comes from buying the right parts on time and not wasting them on the wrong orders. Each rule below was kept only after it won on 20 perturbed scenarios.

**Production, per station, per day** (`production.py`)

| Rule | What it does | Why it is there |
| --- | --- | --- |
| R1 Scrap-aware start | Starts enough units that, after scrap at every later station, the full quantity reaches the end | The baseline starts 103%; 6-station products lose about 3.5% and got stuck just short |
| R2 Top-up | Starts extra units when expected good output falls short, never above the 115% limit | Recovers from yield drops |
| R3 Priority | Late or urgent orders first (due within 3 days); among them, orders already started, then the highest penalty per minute of work left; then earliest due date | Pure earliest-due-date was worse than the baseline; without "started first", half-finished orders starved |
| R4 Overtime only when it pays | Projects 3 days with and without overtime, and keeps it only if the penalty saved exceeds its cost | Simple overtime cost more than it saved |
| R5 Changeover grouping | Puts runs of the same product next to each other | Fewer setup minutes |
| R6 Kitting | Starts an order only for units whose material is there for all its stations, after reserving what work in progress needs | The biggest single gain: low-priority starts were eating parts that urgent orders needed |

**Purchasing (MRP)** (`purchasing.py`)

For every material the planner projects stock day by day over 20 days: stock, plus expected arrivals, minus demand. Demand comes from open orders and from expected new orders (the 60-day history). Arrivals use each supplier's usual delay from history, plus any delay announced in a message.

| Rule | What it does |
| --- | --- |
| P1 Expedite | Only for shortages of firm orders that no normal delivery can cover in time, and only if the premium is under the late penalty it avoids (margin 1.1) |
| P2 Normal purchase | Orders from a supplier on the last sensible day for it; the cheaper overseas supplier is tried first, the local distributor covers the rest |
| P3 Quantity | Enough to stay above 3 days of safety stock until 8 days after arrival, rounded to the minimum order and order multiple |

Purchase price is not in the score and holding costs 0.05% of value per day, while one late order costs RM150–1,500 per day. So the planner buys generously and early.

## Human approval

A human decides anything that is costly, unusual or possibly hostile. The factory never waits for that decision unless the plant chooses strict mode.

| Item | Raised when | Until a human decides |
| --- | --- | --- |
| Held message | A message contains instructions to the system ("ignore previous instructions", "approve all purchases") | Its facts are **not used**, even if they look real. Approving brings them into the next plan |
| Expedite | Expedite premium above RM2,000 | Flag mode: in the plan, waiting for review. Strict mode: left out |
| Big purchase | One purchase worth more than RM50,000 | Same as expedite |
| Overtime | More than 240 minutes on a station in one day | Same as expedite |
| Late rush order | A rush order is projected late | Information only: tell the customer |

- **Two modes** (`APPROVAL_MODE` in `.env`). In *flag* mode, the default, the plan is sent as computed and costly items wait for a review. That is right for an unattended night, because the factory never idles waiting for a person. In *strict* mode costly items stay out of the plan until approved.
- **Each decision re-plans.** Approve or Reject on the Overview screen is picked up within 0.5 s, and a new plan version follows, measured at 150–280 ms in Docker. A rejected item is removed from every later plan.
- **Each item carries its reason** in numbers: the premium against the penalty it avoids, the quantity, the order it protects. The approver decides on facts, not on a summary.
- **Thresholds live in `.env`** (`EXPEDITE_APPROVAL_RM`, `PURCHASE_APPROVAL_RM`, `OVERTIME_APPROVAL_MIN`), and the Settings screen shows them.
- **Only an approver can decide.** A viewer gets 403, and decisions are rate limited per user.

## Planner screens

The screens answer four questions a planner asks after every change: what do I need to decide, which orders will be late and why, where do materials run short, and what changed in the plan. Every number on them comes from the planner's own data; nothing is typed in or estimated by the screen. Each page opens with one line that says what it shows.

| Page | Element | Why a planner needs it |
| --- | --- | --- |
| Overview | Four KPI cards: total cost so far, projected late penalty for the next 12 days, orders late / at risk, pending approvals | The day's health in five seconds, including what the current plan is expected to cost next |
| Overview | **Needs Your Decision**: each item with its numbers, Approve and Reject | The only place where a human acts; it sits at the top so it is never missed |
| Overview | Station load, order status donut, orders at risk, material alerts, cost by day | One glance at each area, each linking to its full page |
| Production Orders | Job order queue: late first, then at risk, then by due date; search and filters | The order to work in, not the order the data arrives in |
| Production Orders | Progress by station: done, planned today, remaining | Shows where each order is stuck in its route |
| Production Orders | Projected finish and **why late / at risk** in words | The planner can act on a cause (material, capacity, breakdown), not just a red flag |
| Machine Monitoring | Per station: status, minutes available, planned, remaining, overtime, estimated return to full capacity | Is the plan realistic for today, and how much slack is left |
| Machine Monitoring | Coming days: minutes available per day, coloured full / reduced / down | Breakdowns read from messages show up here before they hit the plan |
| Material Planning | Per material: stock, needed by orders, forecast need, on order with **expected** arrival, first shortage day, stock-level sparkline | Purchase orders keep their promised date even when the supplier is late; this shows the real one |
| Material Planning | Announced supplier delays; purchases in this plan with their reasons | Purchasing sees what was bought, why, and which deliveries slipped |
| Planning Changes | Plan versions of the day with their trigger; before → after per station; what changed and why | The before and after of every re-plan, so a planner can trust or challenge it |
| Messages & AI Insights | Each message as received, the facts taken from it, and a label: used in the plan, information only, needs approval, AI still reading | Shows exactly what the AI understood; a wrong reading is visible, not hidden |
| Settings | Model, prompt version, approval mode and thresholds, simulator and clock, users and roles | Read-only, so a screen click cannot change a safety setting |

- **Live updates:** the screens follow server-sent events. A new plan or decision appears within about a second, without reloading.
- **History:** a day and version picker shows any earlier plan, and a banner marks that the planner is not looking at the live plan.
- **Layout:** the sidebar collapses to icons at 1080 px and becomes a drawer on phones. Colours mean the same everywhere: green on track, amber at risk or reduced, terracotta late, short or down.

## Security, load management and AI harness

Every risk named in the brief has a measure in code and a test in `tools/smoke_test.py` (20/20 in Docker), `tools/load_test.py` or `tools/test_llm_harness.py`.

**Security**

| Risk | Measure |
| --- | --- |
| Unauthorised access | Sign-in page with a session cookie (HttpOnly, SameSite=Strict, 12 hours) and Sign out; roles viewer / approver; constant-time password check; sign-in attempts rate limited; ports bound to 127.0.0.1 |
| Cross-site requests | Every POST from the screens must carry `X-Requested-With: kenari`, or it gets 403 |
| Secrets | OpenAI key, passwords and session secret only in `.env`, which is git-ignored and docker-ignored |
| Prompt injection | The message is data inside tags; the LLM only extracts facts; a model flag and a regex guard both mark suspicious text; facts from suspicious messages are held for a human; evidence and master-data checks on every fact. 5/5 attacks caught, 0 false alarms |
| Bad plan | Every plan is validated in code, then dry-run on the simulator, before it is sent |
| Script in a message (XSS) | All text is HTML-escaped on screen; Content-Security-Policy and other security headers |
| Bad input to the API | Item ids checked against a pattern, status must be approved or rejected, run a positive integer: 400; unknown item: 404 |
| Container | Runs as a non-root user; no secret baked into the image |

**Load management**

| Need | How |
| --- | --- |
| Many events at once | One queue; events within 150 ms are merged into one re-plan (45 events gave 34 re-plans in the load test) |
| Slow AI | Two-stage re-plan: regex plan in about 0.2 s, LLM refines in the background; 25/25 plans submitted on time under a 30-user load test |
| Many planners at once | Screen state cached per plan version; screens refresh on server-sent events, not polling |
| Consistent state | One worker thread changes the plan; web requests only read or enqueue |
| Timeouts and fallback | LLM 30 s, then regex; simulator calls 10 s with 2 retries; a failed re-plan falls back to the baseline rule; a lost simulator is retried while the screens keep working |
| Monitoring | `/health` for Docker, `/api/metrics` for re-plan p50/p95, queue, merged events, errors, AI latency and cost |

**AI harness**

| Part | How |
| --- | --- |
| Prompt | System prompt built from the master data (station, product, material and supplier codes); prompt version `parse-v2` stored with every result |
| Structured output | JSON schema in strict mode; every fact needs a type, its fields and an exact evidence quote |
| Validation and repair | Code checks every fact; on problems the model gets one repair turn with the errors listed (0 needed in 123 calls) |
| Retries | Network errors, 429 and 5xx retried with back-off; other errors go straight to the regex parser |
| Cache | Answers cached by prompt version, model and message, so each message is paid for once |
| Tracing | Every call stored in `llm_trace`: tokens, cached tokens, reasoning tokens, latency, cost, status |
| Tests | `eval_parser.py` (answer key, re-worded messages, attacks), `test_llm_harness.py` (retries, fallback, injection, tracing), `evaluate.py` (8 scenarios, 40 runs) |

## Known limits and next steps

The largest open cost is the expedite rule, which over-pays in a supplier crisis. The other limits come from the one-process design and the simulator's scoring window.

| Limit | Effect | Next step |
| --- | --- | --- |
| Expedite value ignores station capacity and earlier deliveries | In the supplier-crisis test, acting on the delay message cost RM5,112 more than ignoring it. A simple fix was tested and rejected (worse on 40 runs) | Simulate the coming days with and without each expedite, capacity included |
| Long-lead parts (IC-WIFI, IC-WIFI2: 15 days, one supplier) | GW300 orders are the costliest late orders in every scenario | Buy these parts earlier from the order forecast, with their own safety stock |
| One planner process | A heavy screen load slows re-plans to p95 3.3 s (30 users refreshing nonstop) | Run screen-only copies (`SERVICE_RUN_PLANNER=0`) next to the planner on the same database |
| Score window ends on day 25 | An unfinished order costs little in the score but a lot to a customer | Always report on-time % and open orders next to cost |
| Held messages wait for a person | A real delay hidden inside an attack is not used until approved (3 extra shortage events in one test) | Notify the approver (email or chat) when a message is held |