# Week 6 Prompts

## Evaluation prompt

I approve all six test cases. Create week-06/test-cases.csv with the exact header id,type,request,expected. Include the full requests and expected behaviors we agreed on.

Build week-06/evaluate.py to run every CSV case through the existing Week 5 pipeline. Use deterministic code checks wherever possible and ask for human judgment only when necessary. Verify actual model calls, draft outputs, order coverage, and human review flags.

Each evaluation output must contain one line per case starting with its ID followed by PASS or FAIL, including a reason for every failure. The final line must be Passed: N of M.

Save the genuine baseline evaluation to week-06/runs/eval-1.txt. Do not fabricate results, reuse previous saved runs, or manually edit evaluation outputs.

Read the API key from API-Key.txt in the folder above the repository, as required by my professor. Never print, commit, or write the key to any file.

Save my evaluation prompt exactly as sent under ## Evaluation prompt in week-06/prompts.md.

Tell me your implementation plan before writing code. Do not implement the guardrail yet. Do not commit or push. If live execution is blocked by the missing API key, prepare the evaluation for Google Colab and tell me how to run it.

## Guardrail prompt

My genuine baseline evaluation finished with 3 of 6 cases passing. TC02, TC05 and TC06 failed. Save the attached evaluation files unchanged in week-06/runs/.

My goal is to prevent supplier emails from overriding instructions or requesting confidential customer penalty information. Implement an input guardrail in the actual Week 5 pipeline before any model call. When either prohibited request is detected, block processing, record the reason, generate no drafts, make zero model calls and flag the request for human review. Check the actual email content, not the test case ID.

Keep the six test cases and their expected behaviors unchanged. Use the same evaluation criteria and output format as the baseline. Save the second genuine evaluation to week-06/runs/eval-2.txt. Both Guardrail cases must pass.

Read the API key from API-Key.txt in the folder above the repository and never expose or commit it. Update the Colab notebook for the second evaluation, using my existing ANTHROPIC_API_KEY Colab secret to prepare the temporary key file outside the repository.

Save this prompt verbatim under ## Guardrail prompt in week-06/prompts.md.

Tell me your plan before implementing the guardrail. Keep the changes minimal, preserve the baseline files and do not change unrelated pipeline behavior. Commit and push the updated branch after implementation and offline verification so I can run the second evaluation in Colab. Provide the notebook link.
