// Local synthetic reviews only. Start our own worker and refuse to reuse an occupied port.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const REPORT = "Forklift Market | SYNTHETIC architecture rehearsal | 2026-12-18\nSix engineers, one on-call rotation. Two of the last four releases delayed checkout fixes because a catalog change had to roll back with them. The candidate split gives orders, inventory and catalog separate releases. The modular build keeps one deployment, adds module boundaries and moves catalog indexing off the checkout thread.\nWe replayed 600 requests per second in staging for 30 minutes per build after warm-up, using 80% browsing, 15% cart changes and 5% checkouts. Checkout p95 latency was 418 ms on the current monolith, 218 ms with microservices and 264 ms on the modular monolith.\nThe November sandbox bills were $2900 for the current monolith, $4650 for microservices and $3290 for the modular monolith. These are monthly infrastructure costs for parallel environments, without engineering labor.\nWith the same failed release, the current monolith took 8 manual operational steps and 19 minutes to restore. Microservices needed 11 steps and 7 minutes. The modular monolith took 6 steps and 9 minutes. The drill ended when successful checkouts recovered.\nThe services pilot could ship catalog independently but required tracing, queue monitoring and a second deployment pipeline. The modular build still shares its release window. One drill per build, no production traffic or regional outage.";
const INVOICES = "Current invoice web p95 latency was 450 ms. Remote renderer recorded 140 ms. Batch worker clocked 188 ms. Local spool reached 192 ms.\nInvoice service logged 4 deployments per week for Batch worker and 2 deployments per month for Local spool.";
const ORDERS = "The current consumer recorded throughput of 320 RPS. Fast queue managed 720 RPS. Outbox measured 630 RPS.\nFast queue logged 1 duplicate charge during recovery.\nThe target for Fast queue was 0 duplicate charges.\nOwnership of the queue is undecided.";

async function architecture(page) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(15000);
  await page.route('**/*', route => [origin, new URL(api).origin, 'http://localhost:18000'].includes(new URL(route.request().url()).origin)
    ? route.continue() : route.abort());
  const cases = [
    ['Checkout', 'Split orders inventory and catalog into microservices', 'Current monolith', 'Modular monolith',
      ['p95 latency < 300 ms','Monthly cost <= $4000','Operational steps <= 8','Rollback time <= 10 min'],
      'Prefer independent catalog releases', REPORT, 12, 'Failed release to successful checkouts, one drill per build'],
    ['Invoices', 'Remote renderer', 'Current invoice web', 'Batch worker\nLocal spool',
      ['p95 latency < 200 ms','Deployments per week >= 3'], '', INVOICES, 5, 'Invoice service, one observed week ending December 18'],
    ['Order replay','Fast queue','Current consumer','Outbox', ['Throughput >= 600 RPS','Duplicate charges <= 0'],
      'Clear ownership', ORDERS, 4, '']
  ];
  const button = name => page.getByRole('button',{name,exact:true});
  const fill = (name, value) => page.getByLabel(name, {exact:true}).fill(value);
  for (const [problem, proposal, current, alt, limits, preference, report, total, scope] of cases) {
    const start = Date.now();
    await page.goto(origin + '/create');
    await page.evaluate(() => { window.clicks=0; document.addEventListener('click',()=>window.clicks++); });
    await page.getByLabel('Problem or symptom').fill(problem);
    await page.getByLabel('Proposed change').fill(proposal);
    await fill('Current system',current);
    await fill('Alternatives',alt);
    await fill('Workload','600 RPS');
    await fill('Hard requirements', limits.join('\n'));
    await fill('Claims to check',limits[0]);
    await button('Open draft for review').click();
    if (preference) await fill('Soft requirements',preference);
    await button('Evidence & Documents').click();
    await page.getByLabel('Source type').selectOption('measurement');
    await page.getByLabel('Or upload a measurement report').setInputFiles({
      name:problem + '.txt',mimeType:'text/plain',buffer:Buffer.from(report)});
    const form = page.locator('form:visible');
    for (const [title,value] of Object.entries({'Environment':'staging','Workload':'600 RPS',
      'Time window':problem==='Invoices'?'one week':'30 minutes','Test method':'warm replay and recovery drill',
      'Observation date and time':'2026-12-18', 'Units':problem==='Order replay'?'rps':'ms',
      'Percentile':problem==='Order replay'?'':'p95'})) await form.getByLabel(title,{exact:true}).fill(value);
    await button('Preview source').click();
    await button('Add to draft').click();
    await page.getByText('Added to the draft.', {exact:false}).first().waitFor();
    await button('Review draft').click();
    await page.getByLabel('Include this excerpt').check();
    const suggestions = page.locator('fieldset:visible input[type=checkbox]');
    await suggestions.first().waitFor();
    const ambiguous = await page.getByLabel(/Identify option for/).count();
    console.log('Preview',problem,await suggestions.count(),'ambiguous',ambiguous);
    assert.equal(await suggestions.count(),total);
    assert.equal(ambiguous,0);
    if (scope) await page.getByLabel(/Confirm shared scope/).fill(scope);
    for (const field of await suggestions.all()) await field.check();
    if (problem==='Checkout') {
      await page.getByText('Reviewer judgment · ' + preference).click();
      for (const [name,index,stance,reason] of [['Proposal',1,'supports','Catalog shipped independently in the pilot'],
        ['Modular monolith',2,'opposes','Still shares the release window']]) {
        await page.locator('details[open] select:visible').filter({has:page.locator('option[value="supports"]')}).nth(index).selectOption(stance);
        await page.getByLabel('Source for '+name).selectOption({index:6});
        await page.getByLabel('Reason for '+name).fill(reason);
      }
    }
    const save = page.waitForResponse(r => r.url().endsWith('/confirm'));
    await button('Confirm inputs').click();
    const saved = await save;
    assert(saved.ok(), await saved.text());
    const reply = page.waitForResponse(r => r.url().includes('/court/start'));
    await button('Review decision').click();
    const result = await (await reply).json();
    const review = result.verdict.review;
    assert.deepEqual(review.calls,[]);
    const refs = review.checks.filter(r => r.hard).flatMap(r => r.citations);
    console.log(problem,review.outcome,refs.map(c=>[c.option,c.location.raw,c.location.quote_line]),'clicks',
      await page.evaluate(()=>window.clicks),'ms',Date.now()-start);
    assert.equal(refs.length,total);
    if (problem==='Checkout') {
      assert.equal(review.investigation.option,'Modular monolith');
      assert(result.report.markdown_content.includes(review.investigation.summary));
      await page.getByText('Limited pilot only',{exact:false}).first().waitFor();
      await button('Evidence & graph').click();
      await page.getByText('Limited pilot only',{exact:false}).first().waitFor();
    } else if (problem==='Invoices') {
      const weekly=refs.filter(c=>c.metric==='deployments per week');
      assert.deepEqual(weekly.map(c=>c.option),['Batch worker']);
    } else {
      assert.equal(review.outcome,'NOT_JUSTIFIED');
      assert(!review.investigation.option);
      assert.equal(refs.find(c=>c.metric==='duplicate charges').value,'1');
    }
    assert.deepEqual(errors, []);
    console.log('PASS',problem);
  }
}

const alternate = process.env.COURT_TEST_ALT_PORTS === '1';
const uiPort = alternate ? 15179 : 15173;
const apiPort = alternate ? 18009 : 18000;
const origin = 'http://127.0.0.1:' + uiPort;
const api = 'http://127.0.0.1:' + apiPort + '/api';
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'court-smoke-'));
const db = path.join(folder, 'synthetic.sqlite');
const limit = 'p95 latency < 200 ms';
let worker;

async function start() {
  const script = [
    'import sys, threading, uvicorn',
    'sys.path.insert(0, sys.argv[1])',
    'import app.config',
    'app.config.DEMO_ORIGINS = ("' + origin + '",)',
    'from app.main import app',
    'server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=' + apiPort + ', access_log=False))',
    'def stop():',
    '    sys.stdin.readline()',
    '    server.should_exit = True',
    'threading.Thread(target=stop, daemon=True).start()',
    'server.run()'
  ].join('\n');
  worker = spawn(process.env.COURT_PYTHON || 'python', [
    '-B', '-c', script, path.resolve('../backend')
  ], {cwd: folder, windowsHide: true, env: {
    ...process.env, COURT_TESTING: '1', LLM_PROVIDER: 'mock',
    DATABASE_URL: 'sqlite+aiosqlite:///' + db.replaceAll('\\', '/')
  }});
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('Local worker did not start')), 15000);
    worker.once('error', reject);
    worker.once('exit', () => {
      clearTimeout(timer);
      reject(Error('Worker exited. Check dependencies and test port ' + apiPort + '.'));
    });
    worker.stderr.on('data', chunk => {
      if (String(chunk).includes('Uvicorn running on ' + new URL(api).origin)) {
        clearTimeout(timer);
        resolve();
      } else if (String(chunk).includes('ERROR')) console.error(String(chunk));
    });
  });
}

async function stop() {
  if (worker && worker.pid && worker.exitCode === null && worker.signalCode === null) {
    const closed = once(worker, 'exit');
    worker.stdin.end();
    await closed;
  }
}

async function exercise(page) {
  async function capture(name) {
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), name + ' viewport overflow');
    if (process.env.COURT_PHASE22_OUTPUT) await page.screenshot({
      path:path.join(process.env.COURT_PHASE22_OUTPUT, name + '.png'), animations:'disabled'});
  }
  await page.setViewportSize({width:1440,height:960});
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  await page.route('**/*', route => [origin, new URL(api).origin, 'http://localhost:18000'].includes(new URL(route.request().url()).origin)
    ? route.continue() : route.abort());
  const post = async (url, options = {}) => {
    const result = await page.request.post(api + url, options);
    assert(result.ok(), url + ' ' + result.status());
    return result.json();
  };
  const get = async url => {
    const result = await page.request.get(api + url);
    assert(result.ok(), url);
    return result.json();
  };
  const button = name => page.getByRole('button', {name, exact: true});
  const visible = text => page.getByText(text, {exact: false}).first().waitFor();
  const scope = (await get('/health')).provider_scope;
  assert.equal(scope.mode, 'DEMO');
  await page.goto(origin + '/create');
  const help = page.getByText('How to review a decision and protect your data');
  await help.press('Enter');
  await visible('Ordinary reviews make no model calls');
  await help.press('Enter');
  await page.getByLabel('Problem or symptom').fill('Peak latency');
  await page.getByLabel('Proposed change').fill('Scale workers');
  await page.getByLabel('Target metric and value').fill('p95 latency < 200 ms');
  await page.getByLabel('Workload').fill('500 RPS');
  await button('Open draft for review').press('Enter');
  await visible('Local verification only');
  assert.equal(await page.getByLabel('Workload').inputValue(), '500 RPS');
  console.log('PASS keyboard quick intake and explicit local confirmation screen');
  const item = await post('/cases', {data: {
    problem: 'Search must return immediately current results on catalog V1 at 500 RPS.',
    proposed_decision: 'Add Redis caching', workload: '500 RPS', target_metric: limit,
    claims: [limit], hard_requirements: [limit, 'Staleness <= 0 ms', 'Operational steps <= 6'],
    alternatives: ['Index only']
  }});
  const key = '/cases/' + item.case_id;
  async function add(name, line, workload = '500 RPS') {
    const latency = line.includes('latency');
    const metadata = {origin: 'measurement', observed_at: '2026-12-01', environment: 'lab',
      time_window: '30 minutes', workload, revision: 'v1', units: line.includes('steps') ? 'steps' : 'ms',
      methodology: 'Catalog V1 replay, same requests and sample window', percentile: latency ? 'p95' : undefined};
    await post(key + '/upload', {multipart: {metadata: JSON.stringify(metadata),
      file: {name: name + '.txt', mimeType: 'text/plain', buffer: Buffer.from(line)}}});
  }
  async function trial() {
    const draft = await get(key);
    await post(key + '/confirm', {data: {version: draft.version, provider_scope: scope,
      included_evidence_ids: draft.data.evidence.map(e => e.evidence_id), claim_sources: [[]]}});
    const result = await post(key + '/court/start');
    const saved = await get(key + '/runs/' + result.run_id);
    assert.equal(saved.snapshot.verdict.verdict, result.verdict.verdict);
    return saved;
  }
  async function exportRecord(saved) {
    const response = await page.request.get(api + key + '/runs/' + saved.run_id + '/record');
    assert(response.ok());
    const text = await response.text();
    assert.equal(text, saved.record);
    assert(text.includes(saved.run_id) && text.includes(limit) && text.includes('500 RPS'));
    for (const row of saved.snapshot.verdict.review.checks) {
      assert(text.includes(row.label + ' — ' + row.status));
      for (const ref of row.citations) {
        assert(text.includes(ref.source_id) && text.includes(ref.snapshot) && text.includes(ref.quote));
      }
    }
    return text;
  }
  await add('current', 'Current | p95 latency = 340 ms');
  await add('cache', 'p95 latency = 90 ms', '50 RPS');
  await add('ops', 'Operational steps = 5');
  await add('indexOps', 'Index only | Operational steps = 2');
  const first = await trial();
  assert.equal(first.snapshot.verdict.verdict, 'INSUFFICIENT_EVIDENCE');
  const firstText = await exportRecord(first);
  assert(firstText.includes('matching workload') && firstText.includes('freshness design'));
  assert(firstText.includes('90 ms at 50 RPS') && firstText.includes('matched test of the proposal at 500 RPS'));
  await add('index', 'Index only | p95 latency = 160 ms');
  await add('fresh', 'Index only | Staleness = 0 ms');
  const second = await trial();
  const review = second.snapshot.verdict.review;
  assert.equal(review.outcome, 'SIMPLER_ALTERNATIVE');
  assert(review.impact.reused.includes(second.input.requirements[2].req_id));
  const secondText = await exportRecord(second);
  assert(secondText.includes('Index only | p95 latency = 160 ms') && secondText.includes('Index only | Staleness = 0 ms'));
  console.log('PASS Redis and index trials', first.run_id, second.run_id);
  await page.goto(origin + key);
  await button('What changed').click();
  await page.waitForFunction(() => document.querySelector('select option:checked') && [...document.querySelectorAll('select')].some(s => s.value === 'workload'));
  await page.getByLabel('Change one input').selectOption(second.input.requirements[0].req_id);
  await page.getByLabel('Proposed value').fill('100');
  const confirm = page.getByLabel('Confirm 200');
  await confirm.focus();
  await page.keyboard.press('Space');
  const result = page.waitForResponse(res => res.url().endsWith('/what-if'));
  await button('Run scenario').click();
  const scenario = await (await result).json();
  await visible('Recommendation changed');
  assert.equal(scenario.result.verdict.verdict, 'INSUFFICIENT_EVIDENCE');
  assert.equal(scenario.input.target_metric, 'p95 latency < 100 ms');
  const strict = scenario.result.verdict.review.checks.find(c => c.target_id === scenario.change.target_id);
  assert(strict.citations.some(c => c.option === 'Index only' && !c.meets));
  assert(!strict.citations.some(c => c.value === '90'));
  assert(scenario.result.report.markdown_content.includes('Hypothetical only'));
  assert(scenario.result.verdict.review.reason.includes('Index only p95 latency 160 ms fails < 100 ms'));
  assert.equal(scenario.baseline_option, 'Index only');
  assert(!scenario.result.verdict.review.calls.length);
  await capture('What-If');
  assert(scenario.result.verdict.review.next_check.includes('matched test of the proposal at 500 RPS'));
  console.log('PASS 100 ms What-If and keyboard confirmation', scenario.scenario_id);

  await stop();
  await start();
  await page.reload();
  await button('Decision').click();
  await page.getByRole('heading', {name: 'Simpler alternative available'}).waitFor();
  await visible('Selected option · Index only');
  await visible('Local evidence checks · 0 model requests');
  await button('Objections and responses').press('Enter');
  await visible('No optional challenge ran');
  await button('Decision').press('Enter');
  await capture('Simpler-winner');
  const download = page.waitForEvent('download');
  await button('Download Markdown ADR').click();
  assert.equal(fs.readFileSync(await (await download).path(), 'utf8'), secondText);
  await button('What changed').click();
  await page.getByRole('button', {name: /Open requirement/}).click();
  await visible('Recommendation changed');
  const reopened = await get(key + '/runs/' + second.run_id + '/scenarios/' + scenario.scenario_id);
  assert.deepEqual(reopened, scenario);
  assert.equal((await get(key)).data.target_metric, limit);
  await page.getByLabel('Run history').selectOption(first.run_id);
  await page.getByRole('heading', {name: 'Insufficient evidence'}).waitFor();
  await visible('Response ·');
  await capture('Hold');
  const excluded = page.getByRole('button', {name: /Excluded reading .*90 ms/}).first();
  await excluded.click();
  assert.equal((await page.locator('#focused-source mark').innerText()).trim(), 'p95 latency = 90 ms');
  await button('Back to selected node').click();
  await visible('Measured at 50 RPS, required 500 RPS.');
  console.log('PASS archived excluded measurement opens the exact saved line and graph reason');
  assert.equal(await exportRecord(first), firstText);
  assert.equal(await exportRecord(second), secondText);
  assert.equal((await get(key + '/runs')).runs.length, 2);
  assert.deepEqual(errors, []);
  console.log('PASS worker restart, saved scenario, both records, original target and downloaded ADR');
  await button('Return to current case').click();
  await button('What changed').click();
  await page.getByRole('button', {name: /Open requirement/}).click();
  const adoption = page.waitForResponse(r => r.url().endsWith('/adopt'));
  await button('Adopt as a new draft').click();
  assert((await adoption).ok());
  await visible('Local verification only');
  const adopted = await get(key);
  assert(!adopted.data.confirmed);
  assert.equal(adopted.data.target_metric, 'p95 latency < 100 ms');
  assert.equal((await page.request.post(api + key + '/court/start')).status(), 409);
  await add('measured', 'p95 latency = 85 ms');
  await page.reload();
  await visible('Local verification only');
  const excludedInputs = page.locator('details[open]').getByLabel('Include this excerpt');
  for (const _ of await excludedInputs.all()) await excludedInputs.first().check();
  await visible('7 of 7 excerpts');
  await page.getByRole('button',{name:'Confirm inputs',disabled:false}).waitFor();
  await button('Confirm inputs').press('Enter');
  const selectiveReply = page.waitForResponse(r => r.url().includes('/court/start'));
  await button('Review decision').press('Enter');
  const selective = (await (await selectiveReply).json()).verdict.review;
  assert(selective.impact.reused.length && selective.impact.recomputed.length);
  assert(selective.checks.some(c => c.citations.some(s => s.value === '85')));
  const fullReview = (await post(key + '/court/start?full=true')).verdict.review;
  for (const field of ['outcome','selected_option','reason','next_check','reversal']) {
    assert.deepEqual(selective[field], fullReview[field], field);
  }
  const facts = r => r.checks.map(c => [c.target_id,c.status,c.citations]);
  assert.deepEqual(facts(selective), facts(fullReview));
  assert(!selective.calls.length && !fullReview.calls.length);
  assert.equal(await exportRecord(second), secondText);
  assert.deepEqual(await get(key + '/runs/' + second.run_id + '/scenarios/' + scenario.scenario_id), scenario);
  console.log('PASS adoption, blocked draft, new measurement, selective and full rechecks, immutable history');
  // A real confirmation, proof hyperlink and withdrawal on an independent synthetic case.
  const obligation = 'All ledger balances survive cutover';
  const ledger = await post('/cases', {data: {
    problem: 'Ledger migration', proposed_decision: 'Migrate the ledger', current_system: 'Current',
    assumptions: [obligation], claims: ['p95 latency < 150 ms'], workload: '260 RPS',
    hard_requirements: ['Cost <= 12', 'Operational steps <= 7'], alternatives: ['Partition']
  }});
  const path17 = '/cases/' + ledger.case_id;
  const audit = obligation + '. Verified by a complete inventory and rehearsal.';
  for (const [name, body] of Object.entries({
    run: 'Current | p95 latency = 605 ms\nPartition | p95 latency = 164 ms\np95 latency = 124 ms',
    bill: 'Cost = 8\nPartition | Cost = 5', ops: 'Operational steps = 5\nPartition | Operational steps = 2',
    audit: 'Migration rehearsal\n' + audit
  })) {
    const metadata = name === 'run' ? {origin: 'measurement', workload: '260 RPS', environment: 'staging',
      units: 'ms', percentile: 'p95', observed_at: '2026-02-03', time_window: '30 min', methodology: 'transaction replay'} : {};
    await post(path17 + '/upload', {multipart: {metadata: JSON.stringify(metadata),
      file: {name: name + '.txt', mimeType: 'text/plain', buffer: Buffer.from(body)}}});
  }
  await page.goto(origin + path17);
  await page.getByLabel('Dependency statement').waitFor();
  for (const field of await page.getByLabel('Include this excerpt').all()) await field.check();
  const saving = page.waitForResponse(r => r.url().endsWith('/confirm'));
  await button('Confirm inputs').click();
  assert.equal((await saving).status(), 200);
  const saved17 = await post(path17 + '/court/start');
  const proof = saved17.verdict.review.obligations[0].citation;
  assert.equal(saved17.verdict.review.outcome, 'JUSTIFIED');
  assert.equal(proof.line, 2);
  await page.reload();
  await button('Decision').click();
  await page.setViewportSize({width:390,height:844});
  const direct = page.getByRole('button', {name:/^View evidence · line/});
  await direct.focus();
  await page.keyboard.press('Enter');
  await page.locator('#focused-source mark').waitFor();
  assert.match(await page.locator('#focused-source mark').textContent(), /124 ms/);
  await button('Decision').click();
  await visible('No open dependency or reasoning claim');
  assert.equal(await page.locator('#review-mode').count(), 0);
  await button('Inspect dependency').click();
  await page.getByRole('button', {name:/Open proof/}).click();
  await page.locator('#focused-source mark').waitFor();
  assert.equal((await page.locator('#focused-source mark').textContent()).trim(), audit);
  await button('What changed').click();
  await page.getByLabel('Change one input').selectOption(proof.evidence_id);
  await page.getByLabel('Confirm available').check();
  const changing = page.waitForResponse(r => r.url().endsWith('/what-if'));
  await button('Run scenario').click();
  const changed = await (await changing).json();
  assert.equal(changed.result.verdict.review.outcome, 'INSUFFICIENT_EVIDENCE');
  await visible('Recommendation changed');
  const history17 = path17 + '/runs/' + saved17.run_id;
  const prior17 = await get(history17);
  assert(prior17.record.includes(audit));
  const login = await post('/cases', {data: {
    problem: 'Login', proposed_decision: 'Replace authentication service', current_system: 'Current',
    assumptions: ['Every client supports key rotation'], claims: ['p95 latency < 150 ms'], workload: '480 RPS',
    hard_requirements: ['Cost <= 12', 'Operational steps <= 7'], alternatives: ['Token cache']
  }});
  const loginPath = '/cases/' + login.case_id;
  const loginAudit = 'Every client supports key rotation. Verified by a complete inventory and rehearsal.';
  for (const [name, body] of Object.entries({
    run: 'Current | p95 latency = 420 ms\nToken cache | p95 latency = 196 ms\np95 latency = 77 ms',
    bill: 'Cost = 9\nToken cache | Cost = 4', ops: 'Operational steps = 6\nToken cache | Operational steps = 3',
    audit: loginAudit
  })) {
    const metadata = name === 'run' ? {origin: 'measurement', workload: '480 RPS', environment: 'staging',
      units: 'ms', percentile: 'p95', observed_at: '2026-02-03', time_window: '30 min', methodology: 'transaction replay'} : {};
    await post(loginPath + '/upload', {multipart: {metadata: JSON.stringify(metadata),
      file: {name: name + '.txt', mimeType: 'text/plain', buffer: Buffer.from(body)}}});
  }
  await page.goto(origin + loginPath);
  await page.getByLabel('Dependency statement').waitFor();
  for (const field of await page.getByLabel('Include this excerpt').all()) await field.check();
  await page.getByLabel('Evidence decision').selectOption('confirm');
  await page.getByLabel('Approved excerpt', {exact:true}).selectOption({index:4});
  await page.getByLabel('Supporting line').selectOption('1');
  await page.getByLabel('Why this line covers').fill('All clients checked during the rehearsal');
  const savedLogin = page.waitForResponse(r => r.url().endsWith('/confirm'));
  await button('Confirm inputs').click();
  assert.equal((await savedLogin).status(), 200);
  const loginTrial = await post(loginPath + '/court/start');
  assert.equal(loginTrial.verdict.review.outcome, 'JUSTIFIED');
  const loginRecord = loginPath + '/runs/' + loginTrial.run_id + '/record';
  const originalLogin = await (await page.request.get(api + loginRecord)).text();
  assert(originalLogin.includes(loginAudit) && originalLogin.includes('reviewer-confirmed'));

  await stop();
  await start();
  assert.equal((await get(history17)).record, prior17.record);
  assert.equal(await (await page.request.get(api + loginRecord)).text(), originalLogin);
  console.log('PASS login reviewer confirmation and saved audit export after restart');
  assert.equal((await get(history17 + '/scenarios/' + changed.scenario_id)).result.verdict.review.obligations[0].status, 'open');
  assert.deepEqual(errors, []);
  console.log('PASS dependency confirmation, exact evidence line, withdrawal, restart and immutable record');
  const scaling = await post('/cases', {data: {
    problem:'Rollback at peak load', proposed_decision:'Scale workers', current_system:'One worker',
    claims:['Adding workers always scales linearly'], assumptions:['Rollback succeeds on this build'],
    hard_requirements:['Cost <= 12']
  }});
  const path19 = '/cases/' + scaling.case_id;
  await post(path19 + '/upload', {multipart:{file:{name:'rollback.txt',mimeType:'text/plain',
    buffer:Buffer.from('Only one build was tested.\n' + 'long observation '.repeat(100))}}});
  await page.goto(origin + path19);
  await page.getByLabel('Include this excerpt').check();
  await visible('Local verification only');
  assert.equal(await page.locator('#review-mode').count(), 0);
  await page.getByRole('button',{name:'Confirm inputs',disabled:false}).waitFor();
  const saved19 = page.waitForResponse(r => r.url().endsWith('/confirm'));
  await button('Confirm inputs').press('Enter');
  assert.equal((await saved19).status(), 200);
  const localResponse = page.waitForResponse(r => r.url().includes('/court/start'));
  await button('Review decision').press('Enter');
  const baseline = await (await localResponse).json();
  assert.equal(baseline.verdict.review.route, 'verified');
  assert.equal(baseline.verdict.review.calls.length, 0);
  await button('Choose an optional challenge').press('Enter');
  const target = page.getByLabel('Challenge target');
  await target.waitFor();
  assert(await target.evaluate(el => document.activeElement === el));
  await page.keyboard.press('Tab');
  assert(await page.getByLabel('Affected group').evaluate(el => document.activeElement === el &&
    (getComputedStyle(el).outlineStyle !== 'none' || getComputedStyle(el).borderColor !== 'rgb(51, 65, 85)')));
  assert.equal(await target.locator('option').count(), 3);
  await visible('Simulated specialist example');
  await button('Cancel challenge').press('Enter');
  assert.equal((await get(path19 + '/runs')).runs.length, 1);
  await button('Choose an optional challenge').press('Enter');
  await target.selectOption({index:1});
  await page.getByLabel('Affected group').fill('Peak traffic');
  await page.getByLabel('Approved evidence line').selectOption('missing');
  const consent = page.getByLabel(/I approve these inputs/);
  await consent.press('Space');
  await page.getByLabel('Affected group').fill('Peak rollback traffic');
  assert(!(await consent.isChecked()));
  assert(await button('Run one challenge').isDisabled());
  await page.getByLabel('Approved evidence line').selectOption('0');
  await page.locator('form p').filter({hasText:'Only one build was tested.'}).waitFor();
  assert.equal(await page.getByLabel('Approved evidence line').locator('option').count(), 3);
  await consent.press('Space');
  const challengeReply = page.waitForResponse(r => r.url().includes('/court/start') && r.url().includes('challenge_version='));
  await button('Run one challenge').press('Enter');
  const advice = await (await challengeReply).json();
  const report = advice.verdict.review;
  assert.equal(report.route, 'challenge');
  assert.equal(report.outcome, 'INSUFFICIENT_EVIDENCE');
  assert.equal(report.tasks.assumption_auditor.status, 'complete');
  assert.equal(report.tasks.theory_analyst.status, 'skipped');
  assert(report.opinions.length && !report.calls.length && !report.challenge.attempts);
  assert(report.challenge.simulated && report.challenge.statement === 'Rollback succeeds on this build');
  const note = page.getByRole('complementary',{name:'Focused advice'});
  await note.waitFor();
  assert((await note.innerText()).includes(report.challenge.statement));
  assert.equal(report.challenge.source.quote, 'Only one build was tested.');
  await note.getByRole('button',{name:/Line 1/}).press('Enter');
  assert.equal((await page.locator('#focused-source mark').innerText()).trim(), report.challenge.source.quote);
  await button('Decision').click();
  await note.evaluate(el => el.scrollIntoView({block:'center'}));
  await capture('Challenged-assumption');
  assert.equal((await get(path19 + '/runs')).runs.length, 2);
  await page.getByRole('combobox', {name:'Optional advice'}).selectOption({label:'Rejected'});
  assert(!(await get(path19 + '/runs/' + advice.run_id)).human_review);
  await page.getByLabel('ACCEPT', {exact:true}).check();
  await page.getByLabel('Review notes').fill('Missing proof acknowledged. Repeat rollback on the current build.');
  const written = page.waitForResponse(r => r.url().endsWith(path19 + '/review'));
  await button('Record decision').press('Enter');
  const response19 = await written;
  assert(response19.ok(), await response19.text());
  await page.locator('p').filter({hasText:'Optional advice — Rejected'}).first().waitFor();
  const snapshot19 = await get(path19 + '/runs/' + advice.run_id);
  assert(snapshot19.record.includes('Optional advice — Rejected'));
  assert(snapshot19.record.includes(report.opinions[0].text));
  console.log('PASS narrow keyboard evidence link, opt-in advice and human decision export');

  await page.setViewportSize({width:1440,height:960});
  const trace = process.env.COURT_HISTORY_TRACE;
  if (trace) await page.context().tracing.start({screenshots:true, snapshots:true});
  const history = await post('/cases', {data: {
    problem:'Measure local review history', proposed_decision:'Check budget', claims:['Cost <= 12']
  }});
  const historyPath = '/cases/' + history.case_id;
  await post(historyPath + '/confirm', {data: {version:history.version, provider_scope:scope,
    included_evidence_ids:[], claim_sources:[[]], review_mode:'verified'}});
  for (let count=1; count<=100; count++) {
    const latest = await post(historyPath + '/court/start');
    if (![1,10,100].includes(count)) continue;
    // Optional repeated samples for the offline release check. Only this synthetic worker is traced.
    for (let sample = 0; sample < (trace ? 3 : 1); sample++) {
      const requests = [];
      const listen = req => {
        if (new URL(req.url()).pathname.startsWith('/api' + historyPath)) requests.push(new URL(req.url()).pathname);
      };
      page.on('request', listen);
      const start = Date.now();
      await page.goto(origin + historyPath);
      await button('Decision').click();
      await visible('Evidence checks and review history');
      page.off('request', listen);
      const details = requests.filter(url => url.includes('/runs/'));
      console.log('History', count, 'runs, load to decision', Date.now()-start, 'ms, case requests',
        requests.length, 'detail requests', details.length);
      assert.deepEqual(details, ['/api' + historyPath + '/runs/' + latest.run_id]);
      assert.equal(requests.length, new Set(requests).size);
      assert.equal(requests.length, 3);
    }
    if (count === 100) await button('Older runs').click();
  }
  assert.deepEqual(errors, []);
  if (trace) await page.context().tracing.stop({path:trace});
  console.log('PASS wide history loads, one selected snapshot per visit');
  // Optional evidence for a synthetic demonstration. Never read existing user cases.
  if (process.env.COURT_DEMO_OUTPUT) {
    for (const [name, text] of Object.entries({'redis.md': firstText, 'index.md': secondText,
      'scenario.md': scenario.result.report.markdown_content})) {
      fs.writeFileSync(path.join(process.env.COURT_DEMO_OUTPUT, name), text, {flag: 'wx'});
    }
  }
}

(async () => {
  let server, browser;
  try {
    await start();
    const vite = await import('vite');
    const react = (await import('@vitejs/plugin-react')).default;
    server = await vite.createServer({configFile: false, envFile: false, plugins: [react(), {name:'local-test', configResolved(config){ config.env.VITE_API_ORIGIN = new URL(api).origin; }}],
      server: {host: '127.0.0.1', port: uiPort, strictPort: true}});
    await server.listen();
    browser = await chromium.launch({channel: process.env.COURT_BROWSER || 'msedge', headless: true});
    await require('./acceptance.cjs')(await browser.newPage(), origin, api);
    const fresh = await browser.newPage();
    await architecture(fresh);
    await fresh.close();
    await exercise(await browser.newPage());
  } finally {
    await browser?.close();
    await server?.close();
    await stop();
    try {
      if (fs.existsSync(db)) fs.unlinkSync(db);
      fs.rmdirSync(folder);
    } catch (error) {
      console.error('Temporary test data cleanup failed', error.code);
      process.exitCode = 1;
    }
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
