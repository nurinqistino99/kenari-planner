# Kenari Planner (Capstone 3)

AI-assisted production and material planner for Kenari Electronics. Every day, and whenever a message
or event arrives, it reads the factory messages, re-plans production by station and purchasing, explains
the plan in plain words, flags the decisions a human must take, and submits the plan to the simulator.

- **AI reads, code decides.** An LLM (`gpt-6-luna`) turns free-text messages into facts; code checks every
  fact and makes every decision. If the AI is slow or down, a regex parser keeps the planner running.
- **Results** (8 scenarios, 40 perturbed runs): **-42.8% total cost** against the baseline client, better on
  40/40 runs; with the LLM the planner scores the same as perfect message reading on all 8 scenarios.
- **Fast:** first plan about 0.2 s after an event; 25/25 plans submitted on time under a 30-user load test.
- **Cheap:** about RM0.00063 of AI per message; RM1.39 a month at 100 messages a day.

## Demo video
`

https://github.com/user-attachments/assets/b5402d8e-1a73-4b48-99a6-78ece318d086

` · captions are on screen,
and also in [docs/demo/kenari_demo.srt](docs/demo/kenari_demo.srt).

It shows sign-in, the overview, a supplier delay and a breakdown arriving as messages, the new plan version
within a second, material and machine screens, a prompt-injection message being held and rejected by the
approver, and the measured results. It was recorded on the practice simulator **without an OpenAI key**, so
the regex fallback reads the messages; the captions say so, and the LLM results come from `docs/EVALUATION.md`.

## Documents
| Document | What is in it |
|---|---|
| [docs/DESIGN.md](docs/DESIGN.md) | users, flow, architecture, AI versus code, planning rules, human approval, screens, security / load / AI harness, known limits |
| [docs/EVALUATION.md](docs/EVALUATION.md) | cost, on-time %, shortages, parsing accuracy, re-plan time, hallucinations, error analysis (raw tables: `eval/results.md`) |
| [docs/COST_ESTIMATE.md](docs/COST_ESTIMATE.md) | AI tokens and cost per message, per day, per 25-day scenario, per month |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | rehearsal on an unseen scenario, 12-minute demo, fallback plan, likely questions |
| [docs/DEVELOPMENT_LOG.md](docs/DEVELOPMENT_LOG.md) | each phase and the measurement behind each decision |

Diagrams are Mermaid blocks: GitHub and VS Code (Markdown preview) draw them.

## Folder layout
```
capstone_project/
├── factory-sim/                 # the given simulator (never modified; may be nested factory-sim/factory-sim)
└── kenari-planner/              # this project
    ├── dashboard.py             # planner screens + API (Flask); with SERVICE_RUN_PLANNER=1 also the live planner
    ├── run.py                   # simple daily loop (manual clock): briefing -> plan -> validate -> dry run -> submit
    ├── live.py                  # live planner without screens (event-driven)
    ├── dashboard/               # index.html (7 screens), login.html
    ├── planner/                 # the planner (see the design document for what each module does)
    ├── tools/                   # tests, evaluation, cost estimate, submission check
    ├── scenarios/own/           # our own test scenarios (made by tools/make_scenarios.py)
    ├── eval/                    # evaluation output (results.md, results.json)
    ├── docs/                    # DESIGN.md, EVALUATION.md, COST_ESTIMATE.md, DEMO_SCRIPT.md, DEVELOPMENT_LOG.md
    │   └── demo/                # kenari_demo.mp4 (2 min, captioned) + kenari_demo.srt
    ├── Dockerfile, docker-compose.yml, docker-compose.testday.yml, requirements.txt
    ├── .env.example             # copy to .env and fill in (never commit .env)
    └── data/planner.db          # created automatically (local runs; Docker uses a volume)
```

## Setup (once)
```
conda create -n factory-sim python=3.12 -y
conda activate factory-sim
pip install -r requirements.txt
copy .env.example .env           # then edit .env: OPENAI_API_KEY, DASHBOARD_USERS, DASHBOARD_SECRET
```
Without `OPENAI_API_KEY` everything still runs with the regex parser.

## Run: practice with Docker (simulator + planner)
```
docker compose up --build -d          # simulator on 127.0.0.1:8090, planner screens on http://127.0.0.1:8050
docker compose logs -f planner        # re-plans, submissions, approvals
docker compose down                   # stop (the database stays in the planner-data volume)
```
Sign in with a user from `DASHBOARD_USERS`. The simulator runs `practice1.json` with a 60 s day
(`SIM_MODE`, `DAY_SECONDS`, `SERVICE_RESET_SCENARIO` in `.env`). Inject an event while practising:
```
curl -X POST http://127.0.0.1:8090/inject -H "Content-Type: application/json" -d "{\"type\":\"breakdown\",\"station\":\"S2\",\"loss\":{\"5\":480},\"message\":{\"text\":\"S2 oven down, back tomorrow\",\"from\":\"Maintenance\",\"channel\":\"MES\"}}"
```

## Run: practice without Docker
```
terminal 1:  cd ..\factory-sim\factory-sim
             set "MODE=auto"
             set "DAY_SECONDS=60"
             python app\server.py
terminal 2:  set "SERVICE_RUN_PLANNER=1"
             set "SERVICE_RESET_SCENARIO=practice1.json"
             python dashboard.py
```
Simplest loop, no screens: `python run.py --scenario practice1.json` (simulator in manual mode).
Run only one of Docker or the local planner at a time: both use ports 8050 and 8090.
In Windows cmd always write `set "NAME=value"` with the quotes: `set MODE=auto && ...` stores `auto `
with a space, and the simulator's days then never advance (the planner log warns about it).

## Test day (a simulator you have not seen)
The simulator is given to you, with practice controls off. The planner must **not** reset it.

1. Check it answers: `curl http://<given host>:8090/clock`
2. Start the planner only, pointed at it:
   - Docker:
     ```
     set "TEST_SIM_URL=http://<given host>:8090"
     docker compose -f docker-compose.testday.yml up --build -d
     ```
     A simulator on this same PC is `http://host.docker.internal:8090` from inside Docker.
   - Without Docker:
     ```
     set "SIM_URL=http://<given host>:8090"
     set "SERVICE_RUN_PLANNER=1"
     set "SERVICE_RESET_SCENARIO="
     python dashboard.py
     ```
3. Open http://127.0.0.1:8050, sign in, and follow the plan live. The planner submits each day's plan
   shortly before the day ends; approve or reject items under **Needs Your Decision**.
4. Watch `/health` (no sign-in) and `/api/metrics` (signed in). At the end:
   `docker compose -f docker-compose.testday.yml logs planner | findstr /C:"total_cost" /C:"Re-plans" /C:"no plan"`

If the reset setting is left on by mistake, the planner logs that the reset was refused and plans the
running scenario anyway.

## Tests and measurements
| Command | What it checks |
|---|---|
| `python tools\smoke_test.py --approver <user:pass> --viewer <user:pass>` | running service: security, sign-in/out, API, live updates (20 checks) |
| `python tools\load_test.py --auth <user:pass> --users 30 --seconds 30 --events 20` | many planners + event bursts; latency and re-plans |
| `python tools\test_llm_harness.py` | LLM harness with a fake model: retries, fallback, injection, tracing (no key needed) |
| `python tools\eval_parser.py --parser llm` | message parsing against the answer key, re-worded messages, attacks |
| `python tools\compare.py --llm` | planners on the practice scenarios and 20 variants |
| `python tools\make_scenarios.py` then `python tools\evaluate.py --llm --variants 5` | full evaluation on 8 scenarios + 40 runs -> `eval/results.md` |
| `python tools\cost_estimate.py` | AI tokens and cost from the real trace |
| `python tools\make_rehearsal.py` | an unseen random scenario for a test-day rehearsal (see `docs/DEMO_SCRIPT.md`) |
| `python tools\demo_inject.py --list` | ready-made events to inject during a live demo (practice simulator) |

## Settings (`.env`)
| Setting | Meaning |
|---|---|
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_REASONING`, `LLM_ENABLED` | message reader; empty key or `LLM_ENABLED=0` = regex parser only |
| `DASHBOARD_USERS` | `name:viewer\|approver:password`, comma separated |
| `DASHBOARD_SECRET` | signs the sign-in cookie (`python -c "import secrets; print(secrets.token_hex(32))"`) |
| `APPROVAL_MODE` and `*_APPROVAL_*` | `flag` (default) or `strict`; thresholds for expedites, purchases, overtime |
| `SIM_URL` | simulator address (Docker practice sets it itself) |
| `SERVICE_RESET_SCENARIO` | practice: `practice1.json`; **test day: empty** |
| `SIM_DIR_HOST`, `SIM_MODE`, `DAY_SECONDS` | Docker practice simulator |
| `PRICE_*_PER_M`, `USD_TO_RM` | prices for the cost trace and estimate |

## Before handing in
```
python tools\check_submission.py                                   # secrets, private files, required files
python tools\check_submission.py --copy-to ..\kenari-planner-submit   # clean copy to hand in
```
`.env`, `data/` and caches are never handed in; the API key and passwords exist only in `.env`.
