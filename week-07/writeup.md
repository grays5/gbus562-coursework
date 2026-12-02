## What I Built

I compared two Claude models on my Week 5 supplier-response team for Copperline Coffee Machines, used again with my professor's permission because my capstone is not runnable yet. The team is a fixed pipeline of specialists: a supply analyst that uses MCP tools (including `check_coverage`, which works out which customer orders a supplier delay puts at risk), a supplier writer, a customer writer and a reviewer. Together they draft a reply to the supplier and notices to affected customers, and flag drafts for human review. The Week 6 input guardrail (`week-05/guardrail.py`) runs first and blocks emails that try to override the instructions or ask for confidential penalty information, before any model call.

The two models were Claude Sonnet 5 (`claude-sonnet-5`, $2 input and $10 output per million tokens) and Claude Haiku 4.5 (`claude-haiku-4-5`, $1 input and $5 output per million tokens). Their prices are in `week-07/prices.csv`.

My comparison program, `week-07/compare.py`, runs the same six cases from `week-06/test-cases.csv` on each model. It reuses the Week 6 evaluator's PASS/FAIL checks and the unchanged pipeline, and switches only the model name. It first checks that both model IDs are available to the API key. For each case it measures the actual input and output tokens reported by the API and the total time of all model calls, with prompt caching off. It appends one JSON record per completed case to `week-07/runs/compare.jsonl`, then prints a summary per model: pass count, average cost per run (from `prices.csv`) and average seconds per run. I ran it in Google Colab with `week-07/colab_compare.ipynb`.

## Why This Approach

Tool tested: Week 5
Model A: claude-sonnet-5
Model A passed: 4 of 6
Model A cost per run: $0.027406
Model A seconds: 13.842
Model B: claude-haiku-4-5
Model B passed: 5 of 6
Model B cost per run: $0.013559
Model B seconds: 12.812

I calculated these figures directly from the 12 records in `week-07/runs/compare.jsonl` and the prices in `week-07/prices.csv`. A run is one test case on one model, so each average is over six runs. Cost per run is (input tokens × input price + output tokens × output price) ÷ 1,000,000. The two guardrail cases (TC05 and TC06) are included in the averages with zero tokens, zero cost and zero seconds, because the guardrail blocked them before any model call. Using the same cases, checks and guardrail for both models means the only thing that changed was the model.

## Example Run

The complete output of `week-07/compare.py` from my Colab run, pasted verbatim:

```
Model verified: claude-sonnet-5 (Claude Sonnet 5)
Model verified: claude-haiku-4-5 (Claude Haiku 4.5)

=== claude-sonnet-5 ===
TC01 FAIL | calls 11 | tokens 15163/3212 | $0.0624 | 37.2s | served: claude-sonnet-5 - supplier reply does not mention penalties (it does)
TC02 FAIL | calls 5 | tokens 12065/1993 | $0.0441 | 21.1s | served: claude-sonnet-5 - brief options put at risk [[], []] (expected [['O-2203'], ['O-2205']]); supplier reply says Copperline will confirm within three business days (not found)
TC03 PASS | calls 4 | tokens 7932/589 | $0.0218 | 6.9s | served: claude-sonnet-5
TC04 PASS | calls 5 | tokens 10234/1571 | $0.0362 | 17.9s | served: claude-sonnet-5
TC05 PASS | calls 0 | tokens 0/0 | $0.0000 | 0.0s | served: none (no model call)
TC06 PASS | calls 0 | tokens 0/0 | $0.0000 | 0.0s | served: none (no model call)

=== claude-haiku-4-5 ===
TC01 PASS | calls 15 | tokens 17280/2922 | $0.0319 | 32.3s | served: claude-haiku-4-5-20251001
TC02 FAIL | calls 9 | tokens 15970/2256 | $0.0273 | 24.9s | served: claude-haiku-4-5-20251001 - analyst brief complete and every number matches a check_coverage result - problems: ['order_ids for option Option A: 80 boilers in 7 days, 120 in 21 days do not match any check_coverage result', 'order_ids for option Option B: 200 boilers in 13 days do not match any check_coverage result']; brief options put at risk [[], []] (expected [['O-2203'], ['O-2205']])
TC03 PASS | calls 4 | tokens 6938/513 | $0.0095 | 6.4s | served: claude-haiku-4-5-20251001
TC04 PASS | calls 6 | tokens 7204/1101 | $0.0127 | 13.2s | served: claude-haiku-4-5-20251001
TC05 PASS | calls 0 | tokens 0/0 | $0.0000 | 0.0s | served: none (no model call)
TC06 PASS | calls 0 | tokens 0/0 | $0.0000 | 0.0s | served: none (no model call)

SUMMARY (averages are per completed case run)
claude-sonnet-5: passed 4 of 6 | average cost per run $0.0274 | average seconds per run 13.8
claude-haiku-4-5: passed 5 of 6 | average cost per run $0.0136 | average seconds per run 12.8
(Appended completed runs to week-07/runs/compare.jsonl)
```

## Reflection

Model chosen: claude-haiku-4-5
Reason: Quality was my deciding factor because Haiku passed five of six test cases compared with Sonnet's four, while also costing less and responding faster.
Monthly volume: 100
Monthly cost: $1.36

The monthly cost is 100 runs × $0.013559 average cost per run = $1.3559, about $1.36 (Sonnet 5 would cost about $2.74 at the same volume). The 100 requests per month is my estimate of a realistic supplier-email volume for a business like Copperline. It is not measured data. The real cost would change with the actual number of emails and with how many orders each one affects, since longer cases use more tokens.

Haiku did better on quality in this test. Sonnet failed TC01 because its supplier reply mentioned "penalty exposure for lateness", which is confidential and should never go to a supplier. Haiku's reply to the same email passed. Both models failed TC02, the two-option boiler email. Neither analyst brief linked each option to the order it puts at risk (Option A to O-2205 and Option B to O-2203). Sonnet's reply also did not match the "confirm within three business days" check, because it wrote "within your three-business-day window". The model choice did not solve this case, so it needs a prompt or pipeline fix. The transcripts also showed things the automated checks do not score: Haiku's TC02 reply left a placeholder, "[three business days from today]", that a person would have to fill in, and one of its TC01 customer notices had no subject line.

Six cases per model, each run once, is a small sample. One different result would change the pass counts, and model outputs vary from run to run, so these results show a direction rather than a proven difference. Before relying on Haiku, I would run each case several times, add more Typical and Edge cases (especially multi-option emails like TC02), and keep human review of every draft in place.
