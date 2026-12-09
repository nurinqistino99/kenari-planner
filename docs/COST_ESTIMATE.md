# Kenari Planner: AI Cost Estimate

9 Dec 2026

Related documents: [Design Document](DESIGN.md) · [Evaluation Report](EVALUATION.md)

## Summary

The AI costs about **RM0.0006 per factory message**. That is about RM0.01 for a 25-day practice scenario and RM1.39 a month for a busy plant with 100 messages a day. One day of late penalty on one order (RM150–500) pays for 9 to 30 years of AI at that volume.

| Period | Volume | Tokens | Cost (USD) | Cost (RM) |
| --- | --- | ---: | ---: | ---: |
| One message | 1 call | 2,680 | 0.000151 | 0.00063 |
| One day, practice scenarios | 0.36–1.04 messages | 965–2,787 | 0.00005–0.00016 | 0.0002–0.0007 |
| One 25-day scenario | 9–26 messages | 24,118–69,673 | 0.0014–0.0039 | 0.006–0.017 |
| One month in production, 22 working days | 20 messages a day | 1.18 million | 0.07 | 0.28 |
| One month in production, 22 working days | 100 messages a day | 5.90 million | 0.33 | 1.39 |

The cost stays low for three reasons:

1. Only messages go to the LLM. Planning, projections and explanations are code.
2. Each message is read once. Re-plans reuse the cached answer.
3. 95% of each prompt is the same system prompt, which OpenAI bills at a tenth of the price when it is cached.

## What one message costs

One message costs USD0.000151 (RM0.00063). About three quarters of that is output tokens. The token counts below are averages over 123 real OpenAI calls, recorded in the `llm_trace` table of the local database (evaluation and live runs, 9 Dec 2026). None of the 123 messages needed a repair call, and no call failed.

| Item per call | Measured | Price (USD per 1M tokens) | Cost (USD) |
| --- | ---: | ---: | ---: |
| Input tokens, prompt-cached (the system prompt, 95%) | about 2,327 | 0.01 | 0.000023 |
| Input tokens, not cached (the message itself) | about 122 | 0.10 | 0.000012 |
| Output tokens (JSON facts, including 51 reasoning tokens) | 231 | 0.50 | 0.000116 |
| **Total per call** | **2,680** | | **0.000151** |

- **Model:** `gpt-6-luna` with prompt `parse-v2`, structured JSON output and reasoning effort low.
- **Latency:** 2.5 s on average. The two-stage re-plan keeps this out of the critical path: a regex draft plan is ready in about 0.2 s.
- **Exchange rate:** USD1 = RM4.2 (setting `USD_TO_RM`). Recent quotes are around RM4.05–4.24, so RM4.2 errs on the high side.
- **Retries and repairs:** a failed call (timeout, 429, 5xx) is retried and is not billed. A repair call is sent only when the answer fails validation: 0 of 123 messages needed one. `tools/cost_estimate.py` reports the repair rate measured on your own trace.

## Per day and per 25-day scenario

A whole 25-day scenario costs at most RM0.017 (own3, 26 messages). The message counts are taken from the scenario files, and the cost per message from the section above.

| Scenario | Messages | Messages per day | Tokens | Cost per scenario (RM) | Cost per day (RM) |
| --- | ---: | ---: | ---: | ---: | ---: |
| own3-demand-surge | 26 | 1.04 | 69,673 | 0.0165 | 0.00066 |
| own6-hostile-inbox | 23 | 0.92 | 61,634 | 0.0146 | 0.00058 |
| practice2 | 19 | 0.76 | 50,915 | 0.0120 | 0.00048 |
| own5-malay-rojak | 19 | 0.76 | 50,915 | 0.0120 | 0.00048 |
| practice1 | 14 | 0.56 | 37,516 | 0.0089 | 0.00036 |
| own1-breakdowns | 9 | 0.36 | 24,118 | 0.0057 | 0.00023 |
| own2-supplier-crisis | 9 | 0.36 | 24,118 | 0.0057 | 0.00023 |
| own4-ecn-wave | 9 | 0.36 | 24,118 | 0.0057 | 0.00023 |

A live run costs a little more than its scenario file suggests, because messages injected during testing are read too. All Docker runs so far, load tests included, recorded 59 calls for USD0.0085 (RM0.036) in total.

## Per month in production

Even at 500 messages a day, the AI costs under RM7 a month. A real planning office receives far more messages than the practice scenarios, so the estimate covers four volumes over 22 working days a month.

| Messages per day | Tokens per month | Expected (RM per month) | No prompt cache (RM) | Worst case: no cache, every message repaired (RM) | Bigger model, gpt-6-sol (RM) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 5 | 0.29 million | 0.07 | 0.17 | 0.33 | 1.39 |
| 20 | 1.18 million | 0.28 | 0.67 | 1.33 | 5.58 |
| 100 | 5.90 million | 1.39 | 3.33 | 6.66 | 27.90 |
| 500 | 29.5 million | 6.97 | 16.64 | 33.31 | 139.48 |

- **Expected:** the measured average, with 95% of the input served from the prompt cache.
- **No prompt cache:** every input token at the full price, for example if messages arrive too far apart for the cache to stay warm.
- **Worst case:** no prompt cache, and every message needs a second (repair) call.
- **Bigger model:** the same tokens priced for `gpt-6-sol` (USD2 input, USD0.20 cached, USD10 output per 1M tokens), which is 20 times the cost. The evaluation gives no reason to switch: `gpt-6-luna` already scores the same as perfect parsing on all 8 scenarios.

## Assumptions and limits

The estimate covers OpenAI usage only. Hosting and staff time are not included.

- **Only messages use the LLM.** The parser is the system's only AI call. Planning, the 12-day projection, approvals and every explanation sentence are written by code, so a re-plan costs nothing in tokens.
- **Each message is read once.** Answers are cached by prompt version, model and message text (`llm_cache`). The inbox repeats a message all day, and every re-plan re-reads the inbox, yet each message is still billed once.
- **The regex path is free.** In the live service, the regex parser makes the first plan, and the LLM refines it in the background. If OpenAI is down or the key is missing, the planner keeps running on regex alone at zero AI cost.
- **Prices can change.** They live in `.env` (`PRICE_INPUT_PER_M`, `PRICE_CACHED_PER_M`, `PRICE_OUTPUT_PER_M`, `USD_TO_RM`), and the trace and this estimate read them from there.
- **Not included:** the server or Docker host, which is one small container; OpenAI taxes or account discounts; staff time spent on approvals.
- **Possible savings, not used:** OpenAI's Batch API halves the price (USD0.05 input, USD0.25 output), but answers can take hours, which defeats fast re-planning. A shorter system prompt would save little, because cached input is already the cheapest part.

## How to reproduce

Run this from the `kenari-planner` folder after any LLM run, for example `tools/evaluate.py --llm`. It recomputes every table in this document from your own trace and prints the measured repair rate.

```
python tools/cost_estimate.py                      # local database: data/planner.db
python tools/cost_estimate.py --usd-to-rm 4.1      # another exchange rate
```

Live figures are also shown at `/api/metrics` under `llm` (calls, tokens, cost so far).

**Sources**

- [OpenAI API pricing](https://developers.openai.com/api/docs/pricing): gpt-6-luna USD0.10 input, USD0.01 cached input, USD0.50 output per 1M tokens; Batch API USD0.05 and USD0.25.
- [GPT-6 Luna for high-volume API workloads (Apidog)](https://apidog.com/blog/gpt-6-luna-high-volume-api-workloads/): gpt-6-sol USD2.00 input, USD0.20 cached, USD10.00 output per 1M tokens.
- [Wise USD to MYR](https://wise.com/us/currency-converter/usd-to-myr-rate): recent mid-market rates.