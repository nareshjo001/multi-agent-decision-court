// Local synthetic reviews only. Start our own worker and refuse to reuse an occupied port.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const origin = 'http://127.0.0.1:5173';
const api = 'http://127.0.0.1:8000/api';
const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'court-smoke-'));
const db = path.join(folder, 'synthetic.sqlite');
const limit = 'p95 latency < 200 ms';
let worker;

async function start() {
  const script = [
    'import sys, threading, uvicorn',
    'sys.path.insert(0, sys.argv[1])',
    'from app.main import app',
    'server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8000, access_log=False))',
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
      reject(Error('Worker exited. Check dependencies and port 8000.'));
    });
    worker.stderr.on('data', chunk => {
      if (String(chunk).includes('Uvicorn running on http://127.0.0.1:8000')) {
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
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  await page.route('**/*', route => [origin, new URL(api).origin, 'http://localhost:8000'].includes(new URL(route.request().url()).origin)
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
  assert(scenario.result.verdict.review.next_check.includes('matched test of the proposal at 500 RPS'));
  console.log('PASS 100 ms What-If and keyboard confirmation', scenario.scenario_id);

  await stop();
  await start();
  await page.reload();
  await button('Decision').click();
  await page.getByRole('heading', {name: 'Simpler alternative available'}).waitFor();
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
  await button('Confirm and open court').click();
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
  await button('Choose an optional challenge').click();
  await page.waitForFunction(() => document.activeElement.id === 'review-mode');
  assert.equal(await page.locator('#review-mode').inputValue(), 'verified');
  assert.equal(await page.locator('#review-mode option[value="critique"]').count(), 0);
  await button('Decision').click();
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
  await button('Confirm and open court').click();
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
  await page.goto(origin + path19);
  const mode = page.locator('#review-mode');
  assert.equal(await mode.inputValue(), 'verified');
  assert.equal(await mode.locator('option[value="critique"]').count(), 1);
  await mode.selectOption('assumptions');
  await visible('One assumption challenge');
  const saved19 = page.waitForResponse(r => r.url().endsWith('/confirm'));
  await button('Confirm and open court').click();
  assert.equal((await saved19).status(), 200);
  const advice = await post(path19 + '/court/start');
  const report = advice.verdict.review;
  assert.equal(report.route, 'assumptions');
  assert.equal(report.outcome, 'INSUFFICIENT_EVIDENCE');
  assert.equal(report.tasks.assumption_auditor.status, 'complete');
  assert.equal(report.tasks.theory_analyst.status, 'skipped');
  assert(report.opinions.length && !report.calls.length);
  await page.reload();
  await button('Decision').click();
  await visible('Experimental advice · Completed');
  await page.getByRole('combobox', {name:'Optional advice'}).selectOption({label:'Rejected'});
  await page.getByLabel('ACCEPT', {exact:true}).check();
  await page.getByLabel('Review notes').fill('Missing proof acknowledged. Repeat rollback on the current build.');
  const written = page.waitForResponse(r => r.url().endsWith(path19 + '/review'));
  await button('Record decision').click();
  const response19 = await written;
  assert(response19.ok(), await response19.text());
  await page.locator('p').filter({hasText:'Optional advice — Rejected'}).first().waitFor();
  const snapshot19 = await get(path19 + '/runs/' + advice.run_id);
  assert(snapshot19.record.includes('Optional advice — Rejected'));
  assert(snapshot19.record.includes(report.opinions[0].text));
  console.log('PASS narrow keyboard evidence link, opt-in advice and human decision export');

  await page.setViewportSize({width:1440,height:960});
  const history = await post('/cases', {data: {
    problem:'Measure local review history', proposed_decision:'Check budget', claims:['Cost <= 12']
  }});
  const historyPath = '/cases/' + history.case_id;
  await post(historyPath + '/confirm', {data: {version:history.version, provider_scope:scope,
    included_evidence_ids:[], claim_sources:[[]], review_mode:'verified'}});
  for (let count=1; count<=100; count++) {
    const latest = await post(historyPath + '/court/start');
    if (![1,10,100].includes(count)) continue;
    const requests = [];
    const listen = req => {
      if (new URL(req.url()).pathname.startsWith('/api' + historyPath)) requests.push(new URL(req.url()).pathname);
    };
    page.on('request', listen);
    const start = Date.now();
    await page.goto(origin + historyPath);
    await button('Decision').click();
    await visible('Evidence and requirements');
    page.off('request', listen);
    const details = requests.filter(url => url.includes('/runs/'));
    console.log('History', count, 'runs, load to decision', Date.now()-start, 'ms, case requests',
      requests.length, 'detail requests', details.length);
    assert.deepEqual(details, ['/api' + historyPath + '/runs/' + latest.run_id]);
    assert.equal(requests.length, new Set(requests).size);
    if (count === 100) await button('Older runs').click();
  }
  assert.deepEqual(errors, []);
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
    server = await vite.createServer({configFile: false, envFile: false, plugins: [react()],
      server: {host: '127.0.0.1', port: 5173, strictPort: true}});
    await server.listen();
    browser = await chromium.launch({channel: process.env.COURT_BROWSER || 'msedge', headless: true});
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
