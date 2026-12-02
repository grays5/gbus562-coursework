# Week 7 Prompts

## Comparison prompt

I want to compare two Claude models on my Week 5 Copperline Coffee supplier-response team because my capstone is not runnable yet. My goal is to determine which model provides the best balance of accuracy, cost and speed.

Start from the latest main branch. Read the existing Week 5 pipeline, Week 6 evaluator, guardrail and week-06/test-cases.csv.

Compare claude-sonnet-5 and claude-haiku-4-5. Verify both API model identifiers. Anthropic's standard prices per million tokens are $2 input and $10 output for Sonnet 5, and $1 input and $5 output for Haiku 4.5.

Create week-07/prices.csv with the exact columns model,input_per_million,output_per_million.

Create week-07/compare.py that runs all six existing test cases on both models using the same Week 6 PASS/FAIL criteria and guardrail.

Append one JSON record per completed case to week-07/runs/compare.jsonl with these exact nine fields: timestamp, model, case_id, input, output, input_tokens, output_tokens, seconds, result.

Measure actual token usage and total elapsed time across all model calls for each case. Keep prompt caching off. Preserve all genuine runs and never manually edit or overwrite the log. Guardrail-blocked cases should have zero model tokens.

Print each case's result and a summary for each model showing its pass count, average cost per run calculated using prices.csv, and average seconds per run.

Read the API key from API-Key.txt in the folder above the repository. Never write, print or commit the credential. Prepare a Colab notebook compatible with my existing API key setup, but do not run live tests yet.

Save my exact prompt under ## Comparison prompt in week-07/prompts.md.

Keep the implementation simple and reuse existing code where possible. Do not change the Week 6 test cases or evaluation criteria. Explain your plan before writing any code.
