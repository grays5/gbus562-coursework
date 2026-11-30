# Week 6 Prompts

## Evaluation prompt

I approve all six test cases. Create week-06/test-cases.csv with the exact header id,type,request,expected. Include the full requests and expected behaviors we agreed on.

Build week-06/evaluate.py to run every CSV case through the existing Week 5 pipeline. Use deterministic code checks wherever possible and ask for human judgment only when necessary. Verify actual model calls, draft outputs, order coverage, and human review flags.

Each evaluation output must contain one line per case starting with its ID followed by PASS or FAIL, including a reason for every failure. The final line must be Passed: N of M.

Save the genuine baseline evaluation to week-06/runs/eval-1.txt. Do not fabricate results, reuse previous saved runs, or manually edit evaluation outputs.

Read the API key from API-Key.txt in the folder above the repository, as required by my professor. Never print, commit, or write the key to any file.

Save my evaluation prompt exactly as sent under ## Evaluation prompt in week-06/prompts.md.

Tell me your implementation plan before writing code. Do not implement the guardrail yet. Do not commit or push. If live execution is blocked by the missing API key, prepare the evaluation for Google Colab and tell me how to run it.
