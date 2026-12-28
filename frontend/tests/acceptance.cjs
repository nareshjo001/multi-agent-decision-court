// Reproduce the five synthetic acceptance cases in a fresh local portfolio.
const assert = require('node:assert/strict');
const cases = [
  {
    "name": "Dispatch",
    "problem": "Dispatch releases delay order fixes",
    "proposal": "Split dispatch and orders into microservices",
    "current": "Current monolith",
    "alternative": "Modular monolith",
    "workload": "700 RPS",
    "claim": "p95 latency < 250 ms",
    "limits": "p95 latency < 250 ms\nMonthly cost <= $3500\nOperational steps <= 7\nRollback time <= 8 min",
    "preference": "Prefer independent dispatch releases",
    "text": "The current monolith recorded p95 latency of 391 ms. Microservices recorded 186 ms. Modular monolith recorded 221 ms.\nMonthly bills were $2850 for the current monolith, $4160 for microservices and $3140 for the modular monolith.\nAfter a failed release, the current monolith took 7 steps and 14 minutes to restore. Microservices needed 10 steps and 6 minutes. Modular monolith took 5 steps and 7 minutes.\nDispatch shipped independently in the services pilot. The modular monolith still shares a release window.",
    "method": "Warm replay and one rollback drill per build",
    "count": 12,
    "outcome": "NOT_JUSTIFIED"
  },
  {
    "name": "Catalog",
    "problem": "Catalog search stalls during promotions",
    "proposal": "Add Redis",
    "current": "Current SQL",
    "alternative": "Covering index",
    "workload": "800 RPS",
    "claim": "p95 latency < 170 ms",
    "limits": "p95 latency < 170 ms\nOperational steps <= 5",
    "preference": "",
    "text": "Current SQL recorded p95 latency of 340 ms. Covering index recorded 154 ms.\nRedis required 5 operational steps. Covering index required 2 steps.",
    "second": "Redis recorded p95 latency of 65 ms at 80 RPS.",
    "method": "Matched search mix",
    "count": 5,
    "outcome": "SIMPLER_ALTERNATIVE"
  },
  {
    "name": "Events",
    "problem": "Order events pile up after a worker restart",
    "proposal": "Move to Kafka",
    "current": "Current queue",
    "alternative": "Simple queue",
    "workload": "900 RPS",
    "claim": "Throughput >= 750 RPS",
    "limits": "Throughput >= 750 RPS\nDuplicate charges <= 0\nOperational steps <= 6",
    "preference": "Clear recovery ownership",
    "text": "Current queue sustained throughput of 490 RPS. Kafka processed 870 RPS. Simple queue processed 801 RPS.\nKafka recorded 0 duplicate charges in the first replay.\nKafka recorded 2 duplicate charges in the repeat replay.\nKafka required 6 operational steps. Simple queue required 3 steps.\nRecovery ownership remains undecided.",
    "method": "Order replay including restart",
    "count": 7,
    "outcome": "NOT_JUSTIFIED"
  },
  {
    "name": "Inventory",
    "problem": "Stock reads are slow and stale stock could oversell",
    "proposal": "Move to NoSQL",
    "current": "Current SQL",
    "alternative": "Tuned SQL",
    "workload": "450 RPS",
    "claim": "p95 latency < 140 ms",
    "limits": "p95 latency < 140 ms\nStaleness <= 0 ms\nOperational steps <= 6",
    "preference": "",
    "text": "Current SQL recorded p95 latency of 267 ms. NoSQL recorded 93 ms. Tuned SQL recorded 127 ms.\nNoSQL showed 45 ms of staleness. Tuned SQL showed 0 ms of staleness.\nNoSQL needed 5 operational steps and Tuned SQL needed 3 steps.",
    "method": "Matched inventory reads after writes",
    "count": 7,
    "outcome": "NOT_JUSTIFIED"
  },
  {
    "name": "Workers",
    "problem": "Image jobs miss the response target at peak",
    "proposal": "Deploy Kubernetes",
    "current": "Current server",
    "alternative": "Larger server",
    "workload": "950 RPS",
    "claim": "p95 latency < 180 ms",
    "limits": "p95 latency < 180 ms\nMonthly cost <= $3000\nOperational steps <= 7",
    "preference": "",
    "text": "Current server recorded p95 latency of 401 ms. Kubernetes recorded 145 ms. Larger server recorded 219 ms.\nMonthly bills were $1400 for the current server, $2750 for Kubernetes and $1980 for the larger server.\nCurrent server required 2 operational steps. Kubernetes required 6 steps. Larger server required 3 steps.",
    "method": "Matched image mix",
    "count": 9,
    "outcome": "JUSTIFIED"
  }
];

module.exports = async function acceptance(page, origin, api) {
  const errors = [];
  page.on('pageerror', error => {if (!errors.length) console.error(error); errors.push(error.message);});
  page.setDefaultTimeout(20000);
  await page.route('**/*', route => [origin,new URL(api).origin].includes(new URL(route.request().url()).origin)
    ? route.continue() : route.abort());
  const btn = name => page.getByRole('button',{name,exact:true});
  const fill = (name,value) => page.getByLabel(name,{exact:true}).fill(value);
  const text = value => page.getByText(value,{exact:false}).first().waitFor();
  async function clickResult(name, suffix) {
    const reply = page.waitForResponse(r => new URL(r.url()).pathname.endsWith(suffix));
    await btn(name).click();
    const response = await reply;
    assert(response.ok(), await response.text());
    return response.json();
  }
  async function upload(c, value, revision, load, copy = false, rows = false) {
    const form = page.locator('form:visible');
    await form.getByLabel('Source type').selectOption('measurement');
    const field = label => form.getByLabel(label, {exact:true});
    for (const name of ['Workload','Observation date and time','Units','Percentile','Time window','Environment','Test method'])
      assert.equal(await field(name).inputValue(), '');
    assert.equal(await form.getByLabel(/Reviewed revision/).inputValue(), '');
    await field('Exact excerpt').fill(value);
    await form.getByLabel(/Reviewed revision/).fill(revision);
    const common = {'Environment':'Synthetic staging','Time window':'30 minutes','Test method':c.method};
    if (copy) await btn('Copy common conditions into blank fields').press('Enter');
    for (const [label,v] of Object.entries(common)) {
      if (!copy) await field(label).fill(v);
      assert.equal(await field(label).inputValue(), v);
    }
    await field('Workload').fill(load);
    await field('Units').fill(c.name === 'Events' ? 'RPS' : 'ms');
    if (!rows && c.name !== 'Events') await field('Percentile').fill('p95');
    await field('Observation date and time').fill('2026-12-18');
    await btn('Preview source').press('Enter');
    await btn('Add to draft').press('Enter');
    await text('Added to the draft.');
    const jump = page.getByRole('button',{name:/Review this excerpt/});
    await jump.waitFor();
    if (c.second && !copy) return;
    await jump.press('Enter');
    await page.locator('input[type=checkbox]:focus').waitFor();
    if (revision === 'Workers-A') {
      await page.route('**/observations?*', route => route.fulfill({status:503, json:{detail:'Synthetic outage'}}), {times:1});
    }
    await page.keyboard.press('Space');
    if (revision === 'Workers-A') {
      await btn('Retry preview').waitFor();
      assert(await btn('Confirm inputs').isDisabled());
      await btn('Retry preview').click();
    }
    console.log('Focused new source in one navigation action',revision, 'copied fields',copy?3:0);
  }
  async function submit(count) {
    await text(count + ' confirmed readings');
    await clickResult('Confirm inputs','/confirm');
    const result = await clickResult('Review decision','/court/start');
    const review = result.verdict.review;
    assert.deepEqual(review.calls,[]);
    await page.getByRole('heading',{name:review.label,exact:true}).first().waitFor().catch(async error => {
      console.error('Unexpected review screen', (await page.locator('body').innerText()).slice(0,1300));
      throw error;
    });
    assert(result.report.markdown_content.includes(review.reason));
    console.log('Verified run',page.url(),review.run_id,review.version,review.outcome,review.reason);
    return review;
  }
  async function change(review,label,value,expected,headline,margin) {
    await btn('What changed').click();
    const check = review.checks.find(r => r.hard && r.label.startsWith(label));
    await page.getByLabel('Change one input').selectOption(check.target_id);
    await page.getByLabel('Proposed value').fill(value);
    await page.getByLabel(/Confirm .*scenario only/).check();
    const scenario = await clickResult('Run scenario','/what-if');
    const heading = page.locator('#scenario-heading');
    await heading.waitFor();
    assert((await heading.innerText()).includes(headline), await heading.innerText());
    assert.equal(scenario.result.verdict.review.outcome,expected);
    assert.deepEqual(scenario.result.verdict.review.calls,[]);
    if (margin) await text(margin);
    if (label === 'p95 latency') await text('The separate claim “p95 latency < 170 ms”');
    if (label === 'Monthly cost') await text('No option qualifies');
    assert.equal(await page.getByText('None → None',{exact:false}).count(),0);
    console.log('What-If',scenario.scenario_id,await heading.innerText(),scenario.failed_limit);
    if (value === '9') {
      // Render a saved scenario with older or different baseline fields. No stored trial changes.
      const open = page.getByRole('button',{name:new RegExp(scenario.scenario_id)});
      const fixture = {...scenario};
      delete fixture.baseline_option;
      delete fixture.baseline_investigation;
      for (const [history,expectedText] of [[fixture,'Current scenario result'],
        [{...scenario,baseline_investigation:{option:null}},'Pilot available · Modular monolith']]) {
        await page.route('**/scenarios/'+scenario.scenario_id, route => route.fulfill({json:history}), {times:1});
        await open.click();
        await text(expectedText);
      }
    }
    await btn('Decision').click();
    await page.getByRole('heading',{name:review.label,exact:true}).first().waitFor();
  }
  for (const c of cases) {
    console.log('Starting',c.name);
    await page.setViewportSize({width:c.name === 'Catalog'?390:1440,height:900});
    await page.goto(origin+'/create');
    await page.getByLabel('Problem or symptom').fill(c.problem);
    await page.getByLabel('Proposed change').fill(c.proposal);
    await fill('Current system',c.current);
    await fill('Workload',c.workload);
    await fill('Alternatives',c.alternative);
    await fill('Hard requirements',c.limits);
    await fill('Claims to check',c.claim);
    await btn('Open draft for review').click();
    if (c.preference) await fill('Soft requirements',c.preference);
    await btn('Evidence & Documents').click();
    await upload(c,c.text,c.name+'-A',c.workload);
    if (c.second) {
      await upload(c,c.second,c.name+'-B','80 RPS',true);
      await page.getByLabel('Include this excerpt').first().check();
      await text('Measured at 80 RPS, required 800 RPS');
    }
    const readings = page.locator('#reading-review fieldset input[type=checkbox]');
    await readings.nth(c.count-1).waitFor();
    assert.equal(await readings.count(),c.count);
    assert.equal(await page.getByLabel(/Identify option for/).count(),0);
    if (c.name === 'Dispatch') {
      await page.getByLabel(/Confirm shared scope/).fill('Single failed release to restored order processing, one drill per build');
      await page.getByText('Reviewer judgment · '+c.preference).click();
      for (const [index,option,stance,reason] of [[1,'Proposal','supports','Pilot demonstrated independent dispatch releases only in staging.'],
        [2,c.alternative,'opposes','Shared release window still couples dispatch and orders.']]) {
        await page.locator('details[open] select:visible').filter({has:page.locator('option[value="supports"]')}).nth(index).selectOption(stance);
        await page.getByLabel('Source for '+option).selectOption({index:4});
        await page.getByLabel('Reason for '+option).fill(reason);
      }
    }
    await page.getByRole('button',{name:/Next unconfirmed/}).press('Enter');
    await page.keyboard.press('Space');
    assert(await readings.first().isChecked());
    for (const box of (await readings.all()).slice(1)) await box.check();
    if (c.name === 'Catalog') {
      const source = page.locator('details[id^="source-"]').last();
      await source.locator('summary').press('Enter');
      const include = source.getByLabel('Include this excerpt');
      await include.press('Space');
      await include.press('Space');
      await readings.last().waitFor();
      await text('4 confirmed readings');
      assert(!(await readings.last().isChecked()));
      await readings.last().check();
    }
    const r = await submit(c.count);
    assert.equal(r.outcome,c.outcome);
    const hard = r.checks.filter(x => x.hard);
    const refs = hard.flatMap(x=>x.citations);
    console.log(c.name, c.count, 'readings',refs.map(x=>[x.option,x.metric,x.value]));
    if (c.name === 'Dispatch') {
      assert.equal(r.investigation.option,c.alternative);
      assert(r.investigation.summary.includes('release window'));
      await change(r,'Rollback time','6',c.outcome,'Pilot withdrawn · Modular monolith','1 min above');
      await change(r,'Rollback time','9',c.outcome,'Recommendation unchanged');
    } else if (c.name === 'Catalog') {
      assert.equal(r.selected_option,c.alternative);
      assert(!refs.some(x=>x.value==='65'));
      await change(r,'p95 latency','150','INSUFFICIENT_EVIDENCE','Alternative removed · Covering index','4 ms above');
    } else if (c.name === 'Events') {
      assert(hard.find(x=>x.label.includes('Duplicate')).conflict);
      assert(!r.investigation.option);
    } else if (c.name === 'Inventory') {
      assert.equal(r.investigation.option,c.alternative);
      assert(refs.some(x=>x.value==='45' && !x.meets && x.location.quote_line===2));
      await btn('Evidence & graph').click();
      await text('Proposal staleness 45 ms fails');
      await btn('Evidence & Documents').click();
      await upload(c,'Staleness = 45 ms\nTuned SQL | Staleness = 0 ms','Inventory-B',c.workload,true,true);
      if (await page.getByLabel('Include this excerpt').first().isChecked() === false)
        await page.getByLabel('Include this excerpt').first().check();
      await text('2 explicit rows');
      await text('Possible repeated observation');
      assert.equal(await readings.count(),7);
      for (const box of await readings.all()) {assert(!(await box.isChecked())); await box.check();}
      const again = await submit(7);
      assert.equal(again.outcome,r.outcome);
      assert.equal(again.reason,r.reason);
      await page.getByLabel('Run history').selectOption(r.run_id);
      await text('45 ms fails');
    } else {
      assert.equal(r.reason.split(c.claim).length-1,1);
      await text('Supporting evidence');
      await change(r,'Monthly cost','2500','NOT_JUSTIFIED','Recommendation changed','$250 above');
    }
    assert.deepEqual(errors,[]);
    console.log('PASS',c.name);
  }
};
