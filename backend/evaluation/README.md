# Technical review benchmark

This is a separate command-line experiment for Python 3.12. Run in a clean copy of the published application with the evaluation package present, using the app's existing backend dependencies. No interactive app server or persistent case database is needed. Use a dedicated process because the experiment temporarily patches review roles and configuration. Do not import its runner into the web server.

## Which result answers which question?

The product starts with a local verified decision. For current regression use the repository-root command below. It requires no provider key. The release fixtures are developer-authored examples, including paraphrases and irrelevant evidence. They exercise known examples and do not estimate general accuracy.

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests/test_phase21.py backend/tests/test_phase22.py backend/tests/test_phase23.py
~~~

- The original Phase 20 Gemini screen used 24 synthetic decisions. It compared a specific prompt and model under the historical routes. It did not test ChatGPT or isolate how much the graph helped.
- A separate blind AI review rated displayed outputs. The reviewers shared a model family. Those judgments informed the design and cannot stand in for human validation.
- The current verified route retains local objections. The only ordinary optional route is a single confirmed target with at most one attempt. Its quality and latency with live providers remain open. No agent has qualified for automatic use.
- For the archived Phase 20 comparison use revision `6ac3721`, the original frozen inputs and a separate output directory. A fresh freeze on another revision defines a different experiment. Do not change earlier hashes, answer keys or approvals. The instructions below document historical research. Commands that contact a provider are outside local acceptance.

## Phase 20 offline comparison

Use Python 3.12 in the backend directory of the clean, reviewed snapshot. Choose two new, private directories in the assigned task workspace. Do not reuse a previous run's folder.

~~~powershell
python -B -m evaluation.phase20 --freeze --frozen "$task\frozen"
python -B -m evaluation.phase20 --frozen "$task\frozen" --out "$task\rehearsal"
~~~

The first command fixes the 24 synthetic inputs, private expectations, scoring, prompt, quota, code and route definitions before a result exists. The second checks the stored hashes, blocks socket connections and exercises the non-demo schemas with simulated replies. There is no live switch. Preserve the original artifacts. A changed key or rubric requires a different benchmark version. The code fingerprint includes application and evaluation Python files. Use the isolated copy when unrelated working edits exist.

Phase 20 uses A for a single prompt, B for the verified local reviewer with its local disputes (internal method `L`), C for assumptions, D for a single relevant technical critique and E for full review. C0, D0 and E0 keep each route's local work and suppress model advice. Earlier phase letters retain their old meanings in their own commands. Keep skipped cases in overall totals and report eligibility separately. Treat all fixture responses and the mechanics-only repetitions as plumbing checks. Only B can be evaluated as a real local decision here.

Give a reviewer only checked, anonymized cards and the public instructions. Keep private-key.json, private-map.json, progress.json and screen.json private. Review generated text for identifying clues. Score by the frozen rules. The Python helpers in value20 validate returned cards, identify possible additions, select a candidate from independently attributed findings and assess repeated, matched comparisons. There is no automatic promotion or human score before independent review.

## Rehearse offline

From the repository root in PowerShell, point the output at a new folder under the assigned project's task directory. Replace the task path when running a new assignment.

~~~powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pytest -q backend/tests/test_phase16.py
Set-Location backend
$out = 'D:\Gpt Business Plan Tasks\Multi Agent Decision Court\tasks\P02-030\rehearsal'
& $python -m evaluation --out $out --cents 500 --ablate
~~~

No credential is needed. Each output must be new. The offline CLI blocks socket connections during the experiment. The in-process fixture deliberately exercises the non-demo role schemas, including calls skipped by the app's demo provider. Its answers are placeholders. Never rank models using these scores.

- A single structured review gets one request. B applies the graph, verification and option policy without debate or model calls. C reuses A, retains the local verdict and attaches unverified advice only if action and option match and all cited lines occur in checked citations or context. This is a benchmark control, not semantic validation. C inherits A's spend when deployed alone. D runs triggered roles. E adds the eligible full court. The decision policy has final authority. Separate model advice, judge draft, policy result, failures and fallback are recorded.
- All methods see the same approved synthetic facts. The harness supplies the source packet to every model call, including specialists whose normal prompts may carry less context. Role instructions and internal schemas differ. The exported review dimensions are shared. Inputs include no target labels. The answer key is hand-authored for this small test set and has no independent expert sign-off.
- Use --ablate to omit each completed optional role once in D and E. Independent specialist outputs are replayed in memory. Dependent judge and sensitivity steps are rerun when applicable. Unlike the single prompt, role calls include a graph task header. Mandatory verification, risk and option checks stay active. Local dispute roles are compared together in graph.json. Intake is outside the confirmed-decision benchmark.
- Use --families S01 S03 to select whole pairs. Use --passes 3 for separate repetitions. Budget applies to the entire invocation. A capped attempt remains in the denominator. A fresh output directory starts a separate budget. Never split a run to bypass a previously approved total.
- graph.json contains full-material, keyword-only and graph selection tests, revision replay, growing distractor sets and a conflicting reading. The flat comparator supplies all documents to each target while retaining the original selector metadata. Compare actions, check statuses and source references separately from exact citation objects. Selected bytes are repeated local payload sizes, not measured API tokens or savings.

## Reading the output

- plan.json records mode, pinned model, rates and fingerprints. packets.json contains all inputs. rubric.json is for adjudicators only. rows.json includes every primary attempt and omission. Calls record status, estimated size, time, reservations in nanodollars and provider usage when available. summary.json separates passes, methods, comparison pairs, role costs and omission effects. REVIEW all critical flags even when the total is high. A successful fallback to B does not demonstrate a successful model.
- For an actual ChatGPT comparison, use chatgpt.json in fresh sessions with the same visible model and no additional tools or memory. Copy responses as JSON strings into a copy of responses-template.json. Enter the model and date and leave failures null. Run with --out NEW --cents 500 --compare RUN RESPONSES.json to evaluate them beside the first pass. This import is offline. Record feature differences separately. There is no API cost or latency inference for the ChatGPT product.
- Share only blind.json with an authorized scorer. Keep mapping-private.json and all route-labelled material separate. On a copy, enter 0 (absent or wrong), 1 (partial) or 2 (clear, correct and supported) for each rating. Score support for whether the sources justify the reasoning, risk for material objections, uncertainty for limitations and gaps, usefulness for a specific next test and reversal condition. Mark critical_error true or false and record a supported novel finding with line references, if any. Style may still reveal the method.
- Run with --out RUN --cents 500 --ratings SCORED.json to create rated.json. This local command never sends data. All returned answers need ratings. Failed answers receive zero. Automatic points cover the decision (25), decisive line coverage with no invented references (10), correct alternative or correctly declining to choose one (10), and both decisions in the pair (10). Human points cover support (10), risk (15), uncertainty (10) and usefulness (10). No 100-point score is shown until rating. Do not compare the unpaired omission scores with primary totals. Inspect the matched finding and its disappearance when removed.
- Review unique findings against supplied lines. A critical error blocks promotion. Require a specialist's material gain over B and C on two independent families, each reproduced in two of three attempts, lost on omission and restored on return, without regressions and within approved cost and time. A helpful explanation alone can justify on-demand use. Prefer the cheaper method in a tie.

## Gemini Free benchmark

Choose this route for a no-spend trial. The existing OpenAI route remains separate. No credentials, internet access, or billing setup are needed for an offline rehearsal. From the backend directory, using the Python environment from the setup above, choose a new task output directory.

~~~powershell
$out = 'D:\Gpt Business Plan Tasks\Multi Agent Decision Court\tasks\P02-033\new-rehearsal'
& $python -m evaluation --provider gemini --families S01 --ablate --out $out
~~~

Omit --families S01 for all 12 paired decisions. --passes 3 repeats the selected pairs. Gemini accepts only an omitted or zero --cents value. Model, endpoint, provider, quotas, code, cases, labels, passes and omissions are part of the approval fingerprint. The CLI uses the native [generateContent endpoint](https://ai.google.dev/api/generate-content) with structured JSON output, no tools, redirects, model switches or paid fallback. The main app settings and database remain separate.

### Quotas and resume

The defaults are rehearsal settings. Before approving a live plan, copy limits from the selected project's [AI Studio rate limits](https://aistudio.google.com/rate-limit) or set smaller limits and repeat the rehearsal. The account's remaining quota cannot be discovered offline.

| Flag | Default | Effect |
| --- | ---: | --- |
| --rpm | 5 | Requests in a rolling minute |
| --tpm | 30000 | Conservative framed input bytes used to reserve input tokens per minute |
| --rpd | 20 | Requests until the next Pacific midnight |
| --retries | 3 | Additional automatic attempts per transient failure sequence, maximum 5 |
| --max-wait | 90 | Longest single automatic sleep in seconds before saving and exiting |

One dispatcher serializes requests across roles. It counts attempted requests including retries before sending. The offline clock advances virtually over quota boundaries. The live path observes HTTP Retry-After and Google retryDelay, with exponential backoff and jitter for 429 and selected transient server errors. A daily quota pauses until the next Pacific midnight. On systems without Pacific timezone data, the conservative fallback may wait until 08:00 UTC. A time limit, uncertain in-flight request, invalid usage, zero quota, blocked response or non-retryable HTTP failure stops the run for review. Read the failure type in progress.json. Do not start another output folder to circumvent limits.

If the command reports a quota pause, wait until the indicated UTC time. Repeat the exact same command and approval settings with --resume and the original output directory. Explicit resume renews the bounded retry cycle and preserves the cooldown, request counts and completed answers. Keep the project, key and code unchanged. Never edit progress.json. It contains the synthetic output cache and timing records. Keep it private. The runner rejects changed plans, changed mode, a busy output directory, unknown in-flight status and completed runs. It cannot track traffic from other folders, users or tools. Use a dedicated project with one run at a time. Wait statistics are separate from active method times. A resumed interrupted method can understate its original elapsed time.

### Future authorization for Gemini only

Use only a project explicitly marked Free in Google AI Studio with no billing linked. [Free-tier inputs and outputs may be used for product improvement](https://ai.google.dev/gemini-api/docs/pricing). Use only the built-in synthetic inputs. The CLI cannot determine the project's billing status from the key. Zero amounts are conditional on the free tier and are not a provider invoice. Stop if the console requests payment.

A later authorized run requires a fresh output directory, --provider gemini, --live and --approve with the reviewed fingerprint. The dedicated shell must contain COURT_BENCH_LIVE set to AUTHORIZED, COURT_BENCH_GEMINI_TIER set to FREE_UNBILLED after verification and a privately entered COURT_BENCH_GEMINI_KEY. Never put a key in the command, repository or chat. Clear temporary variables after running. Never use the paid provider key here. Only simulated requests have been tested.

## Separate future OpenAI authorization

Stage 1 grants no live permission. The CLI ignores ambient app model keys, .env files and provider URLs. A live invocation needs all of the following together.

1. Verify pricing, model access, the full synthetic inputs and the approved aggregate spend. Rehearse with the same arguments offline. Compare the full plan and code fingerprint against the approved run. Prefer a dedicated project with a provider-side spend limit.
2. Only after separate authorization, supply a project key privately via COURT_BENCH_KEY in a dedicated shell and set COURT_BENCH_LIVE to AUTHORIZED. Do not put a key on a command line, in reports or in the repository.
3. The separate switches --live and --approve FINGERPRINT must match the rehearsal plan exactly, including families, pass count, ablations and cap. Use a fresh output directory and keep the total across invocations within authorization. Clear the temporary variables immediately afterward.

The fixed Chat Completions endpoint uses GPT-5.4 mini 2026-03-17 with reasoning disabled, no tools, redirects, retries or fallback. Each route has a 150 second deadline, 90,000 conservative input units and 10,000 completion tokens. A can spend its full output allowance at once. Specialists share it at up to 2,000 each. The ledger reserves UTF-8 bytes plus framing and maximum completion tokens before each call. It reconciles only valid token counts at uncached rates. Transport errors, uncertain usage or exhausted batch funding stop additional requests. Reservations are conservative estimates, not provider guarantees. Consult [model pricing](https://developers.openai.com/api/docs/models/gpt-5.4-mini) before every funded run. Never infer general model superiority from synthetic results.
