# Multi-Agent Decision Court

A local technical decision reviewer for developers and architects. Try a question such as “Do we need Redis for search?” Enter the current problem, proposal, constraints and alternatives, approve specific excerpts, then inspect what the evidence supports. A saved recommendation is a draft for a human reviewer.

**Use synthetic, non-sensitive data on one machine with one backend worker.** The demo uses a local identity. Anyone with access to its API can act as that reviewer. Keep both services on loopback. A browser origin check and local audit log provide no tenant isolation or tamper-proof record.

## Fresh setup on Windows

Tested with Python 3.12.10, Node.js 24.18.0, npm 11.16.0 and Microsoft Edge. Direct Python dependencies are pinned in [backend/requirements.txt](backend/requirements.txt). The [npm lockfile](frontend/package-lock.json) records frontend versions, including the Playwright development dependency. Use a clean checkout. The first installation needs package access or a populated package cache.

In PowerShell at the repository root, run the following.

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -m pip check
Set-Location frontend
npm ci
Set-Location ..
~~~

### Verify the installation

Use a fresh shell at the repository root with no database or provider overrides. The browser test uses dedicated loopback ports 15173 and 18000. Leave those ports free.

~~~powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m pytest -q -s backend/tests/test_local_evaluation.py
$env:COURT_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
Set-Location frontend
npm run build
npm test
~~~

Pytest sets the mock provider and an in-memory database before loading the application, blocks external HTTP transports and refuses conflicting settings. Storage and recovery tests use disposable files. The second command prints per-case measurements, including failures, roles, estimates and timings. It reruns a subset of the first command. The build runs TypeScript and produces a Vite bundle. The browser test launches its own temporary SQLite worker and Vite server. It checks keyboard intake, a tighter limit, scenario adoption, a fresh measurement, a simulated challenge, separate human review, worker restarts and saved histories of up to 100 runs. To capture the synthetic history trace, set COURT_HISTORY_TRACE to a new absolute ZIP path in your private test folder before npm test. It defaults to installed Edge. Set COURT_BROWSER to chrome to select installed Chrome instead.

### Run interactively

From the repository root in a separate shell, choose a fresh local database filename for the first demo. Reuse that filename to reopen saved trials.

~~~powershell
$env:LLM_PROVIDER = 'mock'
$env:DATABASE_URL = 'sqlite+aiosqlite:///./demo.sqlite'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
~~~

In another shell from the repository root, start the interface.

~~~powershell
Set-Location frontend
npm run dev -- --host 127.0.0.1 --strictPort
~~~

Open [the workspace](http://127.0.0.1:5173). Check [health](http://127.0.0.1:8000/api/health) and the **DEMO** banner. No model key or environment file is required. Outside tests, existing environment files can affect settings. A live provider can send confirmed case text and selected evidence off the machine. Only use an explicitly authorized provider and inputs. The offline rehearsal uses simulated responses. The separate research CLI also has live commands requiring their own explicit authorization.

### Data boundaries

In the default mock setup, your browser sends the draft, approved and unapproved uploads and review actions to the local server. It stores case versions in the SQLite file. Only included excerpts enter the review. Anyone able to use this local API acts as the same demo user. Keep it on loopback and run a single worker. In shared mode data travels to the configured server and authorized reviewers can receive the summary and explicitly shared evidence. Shared mode requires mock processing. See the restrictions below.

The ordinary review, graph, saved history, exports and What-If make zero model requests. After a local review with a live provider configured, an explicitly approved challenge may send the target ID, kind and statement, group, workload, chosen excerpt with reference or missing-evidence marker, and instructions and response format to the displayed destination. Approval covers one attempt. Check the text for confidential information. Cancel before confirming to send nothing. Exported Markdown is a separate copy under your control. Treat it as sensitive and open it in a text editor.

## How to try a review

1. Create a decision case. Review the extracted or manual fields, split claims and requirements onto separate lines, and correct the draft. A claim is a statement about the proposal. A hard requirement sets a limit for every option.
2. In Evidence & Documents, preview a selected file, pasted excerpt or measurement. Include the workload, environment, time window, method, units, observation date and percentile where applicable. Approve the excerpts in the draft and review the links before confirming.
3. Choose **Confirm inputs**, then **Review decision**. Open the recommendation, measured lines, simpler options and next test. Expand the checks or inspect a dependency in the graph. A missing measurement remains unknown.
4. Edit or replace evidence in a new version. The next trial searches the approved excerpts again and can reuse unchanged verified checks. Comparisons and final policy run again. A full recheck is available in the courtroom.
5. What-If changes one reviewed limit, numeric workload, assumption or evidence availability at a time. A separate claim keeps its own threshold. Adopting a scenario creates an unconfirmed draft. Run history preserves the original review.
6. Record the human decision and download the Markdown architecture decision record for the selected completed trial. A later human decision adds review history to the export. A scenario report is hypothetical. A failed trial cannot be signed off.

### Read the result and try a change

- **Justified** means the measured proposal clears the checked constraints and has a demonstrated reason to change. **Simpler alternative available** names the option that qualified with less operating effort. **Not justified as submitted** means the proposal failed. **Insufficient evidence** or an unresolved comparison calls for more evidence or an explicit priority. Read any conditions attached to a recommendation.
- Select **View evidence** or **Trace in graph** to inspect the saved quote, line and revision. Excluded readings explain a gap. A scope note about a shared resource cannot establish throughput. Expand the checks for source details, dispute responses and skipped steps.
- Use **Test a change locally** to adjust one input. Confirm and compare the selected option, affected checks and remaining uncertainty. A simulated workload does not predict latency. **Adopt as a new draft** requires approval again. To obtain new proof, add an independently measured excerpt in Evidence & Documents.
- For an eligible target, select **Choose an optional challenge**. Select one dependency or reasoning claim, enter the affected group and select a line or indicate missing evidence. Check the preview and confirm. Demo responses are canned examples. Use new evidence to resolve a question. The advice selector alone cannot record a decision.
- Under **Human decision**, choose an action and add notes. A modification or rejection requires an explanation. Accepting a hold acknowledges missing proof. Save the full record with **Download Markdown ADR**. Reopen the file locally in a text editor. To inspect the interactive source trail again, restart with the same database and select the version in **Run history**. There is no Markdown reimport.

## Try a report with multiple options

1. Open a new case for slow checkout. Set the workload to 600 RPS and the current system to Current monolith. Propose splitting into microservices. Add Modular monolith as an alternative.
2. Use p95 latency < 300 ms as both a claim and a hard limit. Add Monthly cost <= $4000, Operational steps <= 8 and Rollback time <= 10 min as separate hard limits. In the draft, add a soft preference for independent catalog releases.
3. Open Evidence & Documents and choose Measurement. Upload the synthetic Checkout report from the browser test or paste its contents. Enter staging, 600 RPS, a 30 minute window, warm replay and recovery drill, ms, p95 and 2026-12-18. Preview, add and include the excerpt.
4. Confirm the shared rollback definition (one failed release to restored checkouts per build). Check each of the twelve highlighted spans against its named option. Link the two release judgments to the last line and explain them in your own words. Confirm inputs and run locally.
5. Expect rejection on cost and effort, with a separate limited modular pilot. In What-If increase the budget to 5000, then separately reduce rollback time to 8 minutes. The first keeps the effort failure. The second removes the pilot. Neither signs off a rollout.

### Reading the evidence review

After adding a measurement, choose **Review this excerpt** to focus its inclusion control. A separate source starts with blank test conditions. **Copy common conditions into blank fields** can reuse environment, method and observation window from the displayed source. Enter the actual load, units, date, percentile and revision for each test.

Included explicit rows are listed before confirmation. They enter checks with their source. Confirm highlighted prose individually. Context quotes alone cannot verify a number. A repeated observation warning asks whether two readings describe the same experiment. Check both source lines before drawing a conclusion. A changed version requires fresh approval.

For example, with a zero-staleness requirement and the named options NoSQL and Tuned SQL, a dated report can state “NoSQL showed 45 ms of staleness. Tuned SQL showed 0 ms of staleness.” Keep ordinary staleness separate from percentile latency. A percentile-only freshness result cannot prove zero stale reads. Check the lines and test conditions, including any excluded evidence.

What-If separates the proposal verdict from the selected alternative and any limited pilot. A pilot may disappear even if the original proposal stays rejected. Review the measured difference before adopting a new draft.

To run the offline Edge tests alongside the standard demo test ports, set COURT_TEST_ALT_PORTS to 1 in the test shell for loopback ports 15179 and 18009.

Suggestions use a limited English vocabulary. Ambiguous options require a selection. If a label is wrong, omit the reading and supply clearer source material. Reviewers supply shared scope and test conditions. The checker cannot verify that those statements are true. A missing hard check blocks qualification. Review the original line in the graph. The option table and Markdown report separate measurements, reviewer judgments and follow-up experiments.

## What the checks mean

| Example requirement | Example measured line | Conditions |
| --- | --- | --- |
| p95 latency < 200 ms | Current &#124; p95 latency = 340 ms | Measurement with matching workload, ms, p95, environment, method, date and observation window |
| Staleness <= 0 ms | Index only &#124; Staleness = 0 ms | Dated freshness measurement with workload, units, environment, time window and method |
| Throughput >= 500 RPS | Throughput = 600 RPS | Matching workload and units |
| Restart survival >= 100% | Restart survival = 100% | Dated restart test with matching workload, %, method, environment and window |
| Cost <= 10 | Cost = 8 | Use consistent currencies and units |
| Operational steps <= 6 | Index only &#124; Operational steps = 2 | Measure each option's operating effort |
| Rollback time <= 10 min | Rollback time = 540 s | Confirm one event and endpoint. Recovery time and mean recovery time are separate metrics. |
| Deployments per week >= 3 | Deployments per week = 4 | Identify the service and a one-week measurement window. |
| Manual interventions per release <= 2 | Manual interventions per release = 1 | Use the same case-local count name and release scope. |

In the explicit measured-line format only, a line without an option prefix describes the proposal. Use the exact alternative name followed by a vertical bar. A matching line proves only what the supplied observation states. Zero observed staleness gives evidence for the tested workload, with no guarantee about future requests.

The reader accepts selected PDF, DOCX, text, log, JSON, code and configuration excerpts. See [the ingestion limits and extension list](backend/app/evidence/doc_ingestion.py). Limits include 2 MiB per file, 8 MiB per case, 24 sources, 128 excerpts and 120,000 extracted characters per case. Remove credentials before input. Exclusions can miss sensitive data. Code can show structure. The reviewer does not execute it or crawl the repository. Unrecognized claims need clarification or human review.

## Reviewing a change

Use **Review progress** to inspect saved steps and **Objections and responses** to inspect each issue. The header shows the current setup. Each saved decision shows the recorded mode separately. A simulated specialist example uses a local fixture. It supplies no proof. An older record may lack attempt information.

In Quick start, enter a target such as `p95 latency < 175 ms`, open the draft and choose **Use this target as a claim**. Choose **Also require this limit** only when every option must meet it. Unclear narrative phrases need review. Compare any suggestions against the saved original and correct or clear them before confirmation.

Use Quick start for a short draft, or create the guided Redis and index example. The example saves five synthetic excerpts. Select the first three and confirm. The Redis test is at the wrong load. Add the last two to the next confirmed version to see the simpler index. Under What changed, set the hard latency limit to 100 ms. The claim retains its original limit. When you add measured results for a new workload, confirm only the excerpts that apply to the new comparison. Keeping a rehearsal beside a peak test can leave a scope conflict. The old trial keeps its original evidence. Never discard an adverse reading that applies to the same conditions.

Product routing `focused-v1` saves the route in each review and its replay fingerprint. Confirm `verified` for a local review with no model calls. What-If is always local. Only a completed review can open a challenge. Choose one open dependency or reasoning claim, an affected group and one approved source line or explicit missing evidence. Confirm the preview again after any change. A live challenge allows one outbound attempt with no retry or fallback. Demo advice is simulated locally. A failed challenge leaves the verified result available in history. A suggestion cannot change proof or sign off a decision.

The API rejects experimental multi-role requests by default. Historical reports remain readable. For historical comparisons use the original benchmark commands at revision `4ff5a23` in an isolated checkout with the original frozen inputs. Only isolated local tests opt into the legacy API through the research fixture. Shared access never enables it. Run `python -m pytest -q backend/tests/test_phase22.py backend/tests/test_review_integrity.py` from the repository root to check the two contracts offline.

- Measured performance needs a workload, matching units and percentile where applicable, environment, method, date and window. Optional validity dates use YYYY-MM-DD. Check the source for qualifications and withdrawals. Recognition covers a bounded English vocabulary. A reviewer still needs to verify the underlying material.
- For an ambiguous bill, confirm a requirement such as Monthly cost including support <= $10 or Monthly cost excluding support <= $10. Use Quoted monthly cost <= $10 with Quoted monthly cost = $8 only for a price quote. Keep the full approved invoice together. Excluding another excerpt of the same source can leave its scope unresolved.
- Treat unknown assumptions as blocking by default. Enter “Informational: note because reason” to explain a nonblocking note. Set a comparison priority only when the team has agreed how to resolve a trade-off. A priority cannot rescue a hard breach.
- **Trace in graph** opens the deciding check. Select a role under the measurement to compare its uses, open the filename and return with **Back to selected node**. Enter review notes for any decision and an override reason to modify or reject. Reopen a completed case on Decision to see the app and reviewer outcomes separately. Acknowledging a hold leaves the technical gap unresolved.
- Decision opens the action and next test. Evidence & graph opens the source trail. What changed contains isolated scenarios. Save the short summary for discussion and the full Markdown record for the audit trail. Shared drafts are stored on the server. Use only synthetic data in this demonstration.

## How the court works

- A run builds a typed decision graph and a local BM25 keyword index over approved excerpts. Links, independent counter-search and exact metric lines guide selection. The trace records coverage, omissions, source ranges and approximate input sizes. There is no persistent vector index in this path.
- The routing plan activates specialists according to the case. Some roles are deterministic checks or local comparisons. Debate focuses on material disputes. Advisory opinions remain unverified. A required failure prevents sign-off. The final policy separates feasibility from justification. Numerical legacy confidence fields are uncalibrated.
- A measured simpler option can win when it meets every checked limit, demonstrably reduces operating steps and addresses a comparable baseline failure, even if the proposal lacks matched latency or freshness data. The missing proposal results remain visible. A hard breach still blocks approval.
- SQLite stores versions, trials, scenarios, audit events and human decisions. Event replay supports reconnects. The Markdown record includes source references and limitations. Hashes and the event log support inspection but cannot prove the truth of the input.
- The benchmark compares retrieval methods, a single prompt, a rules-only control, specialist routing and selective versus full reruns. A canned mock answer cannot establish accuracy, savings or superiority over another assistant.

### Architecture and recovery

React sends versioned requests to FastAPI. SQLite stores the draft and immutable run inputs. The server filters approved source snapshots, then builds a graph linking requirements, claims and dependencies to measured lines. Verification runs before option comparison and policy. A focused note runs only after that policy. The saved graph, events, decision record and optional human review belong to a run ID. A What-If carries its own baseline. A selective rerun can reuse unchanged checks, while a full recheck runs all targets. Both recompute the decision.

If a browser disconnects, reopen the case and check its saved status and event history before starting again. After a worker restart inspect incomplete attempts in Run history. Reconfirm a local draft when necessary. Treat any interrupted live request as potentially sent. No automatic retry is authorized. Preserve the old database and its sidecars before changing versions. Use a fresh synthetic store for troubleshooting and test recovery on a separate copy.

## Restricted shared mode

The default HTTP demo stays on loopback. Use only synthetic data. A shared trial requires separate approval for the host, storage, directory, retention and recovery controls. Never expose the demo behind a proxy.

Shared mode is intended for one worker and a small team. Serve the built frontend and API from the same HTTPS origin, including WSS. Forward the original host and verified scheme only from a trusted proxy. Disable raw HTTP access logs and debug output. Set these server options before process startup.

| Option | Shared setting |
| --- | --- |
| ACCESS_MODE | shared |
| COURT_ORIGIN | One exact HTTPS origin, for example https://court.example.test without a trailing slash |
| COURT_DIRECTORY | Absolute path to a read-only, operator-managed JSON file outside the web root and repository |
| DATABASE_URL | Explicit dedicated SQLite location. Never reuse the demo file. |
| LLM_PROVIDER, LLM_ALLOW_FALLBACK, DEBUG | mock, false, false |
| SESSION_MINUTES | 30 by default, 1 through 60 allowed |

The directory is a JSON array. Each row has user_id, organization_id, role and key_digest. Use unique, permanent user IDs. Use letters, digits, underscores or hyphens for IDs. Issue each person a different cryptographically random 32-byte key encoded as unpadded URL-safe Base64 (43 characters). Store only the lowercase SHA-256 hex digest of that encoded string. This scheme requires random credentials, never human passwords. Deliver keys individually through a protected channel. Replace the directory atomically for revocation or rotation. Restart the worker to clear all sessions. Protect these files and backups with OS access controls and encryption.

An ANALYST owns cases they create, chooses approved evidence, runs comparisons and exports records. On the current completed recommendation, assign an in-organization REVIEWER by ID. A summary-only reviewer can acknowledge or request a revision. Preview the exact evidence and explicitly share it to permit acceptance. A new summary-only assignment removes that permission. An edit or rerun clears the assignment. The operator must never recycle IDs. Shared mode ignores legacy rows without an explicit ownership record. No automatic ownership conversion is provided.

The server issues a secure, HTTP-only session cookie. Requests and live sends recheck access. Shared analysis uses local simulated responses only. Case history persists until authorized disposal. No automated deletion or production deployment is included. The isolated tests in [test_shared_access.py](backend/tests/test_shared_access.py) cover separation, recovery and rollback.

## Local recovery and license

If the browser disconnects, reload and inspect Run history before retrying. On a single-worker restart, abandoned trials are marked failed. A retry creates a separate attempt. Stop the worker before making an offline backup of the database and any SQLite sidecar files. Rehearse upgrades on copies. Startup creates missing tables, with no general migration guarantee for older schemas.

No license file was found in this checkout. The owner needs to confirm licensing terms before redistribution.
