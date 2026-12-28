import React, {useEffect, useState} from 'react';
import {apiClient} from '../api/client';
import {Scenario, ScenarioList, Trial} from '../types';
import {actionStyle, inputStyle} from './DraftFields';
import {DecisionGraphViewer} from './DecisionGraphViewer';
import {Excerpt} from './EvidenceExplorer';
import {ImpactSummary} from './ReviewTrace';

function Comparison({scenario}: {scenario: Scenario}) {
  const {input, result, baseline, baseline_reason, change, scenario_id} = scenario;
  const verdict = result.verdict;
  const review = verdict.review;
  const [selected, select] = useState(review?.impact?.recomputed[0] || change.target_id);
  const [source, setSource] = useState<{id: string; line?: number; snapshot?: string}>();
  const excerpt = input.evidence.find(e => e.evidence_id === source?.id && (!source.snapshot || e.metadata.snapshot === source.snapshot));
  const oldPilot = scenario.baseline_investigation?.option ?? null;
  const pilot = review?.investigation?.option ?? null;
  const oldAlternative = scenario.baseline_option;
  const alternative = review?.selected_option;
  const hasPilotHistory = scenario.baseline_investigation !== undefined;
  const hasAlternativeHistory = oldAlternative !== undefined;
  const actions: string[] = [];
  if (hasPilotHistory && oldPilot !== pilot) {
    if (oldPilot) actions.push('Pilot withdrawn · ' + oldPilot);
    if (pilot) actions.push('Pilot available · ' + pilot);
  }
  if (hasAlternativeHistory && oldAlternative !== alternative) {
    if (oldAlternative) actions.push('Alternative removed · ' + oldAlternative);
    if (alternative) actions.push('Alternative selected · ' + alternative);
  }
  const verdictChanged = baseline !== verdict.verdict;
  const changed = verdictChanged || actions.length > 0;
  const changedChecks = review?.impact?.findings.filter(f => f.before !== f.after) ?? [];
  const heading = changed ? 'Recommendation changed' :
    hasPilotHistory && hasAlternativeHistory ?
      'Recommendation unchanged' + (changedChecks.length ? ' — individual checks changed' : '') :
      'Current scenario result';
  const proposal = input.proposed_decision;
  const limit = review?.checks.find(c => c.target_id === change.target_id && c.kind === 'requirement');
  const sameClaim = review?.checks.find(c => c.kind === 'claim' && c.label === scenario.original_label);
  useEffect(() => {
    document.getElementById('scenario-heading')?.focus();
    document.getElementById('scenario-heading')?.scrollIntoView({block: 'start'});
  }, [scenario_id]);
  return <section className="space-y-4 break-words rounded-2xl border border-indigo-500/50 bg-slate-900 p-5">
    <h3 id="scenario-heading" tabIndex={-1} className="scroll-mt-24 text-lg font-bold">{heading}{actions.length > 0 && ' — ' + actions.join(' · ')}</h3>
    {scenario.failed_limit && <p className="font-medium text-amber-200">{scenario.failed_limit}</p>}
    <p>Proposal · {proposal} · {verdictChanged && baseline.toLowerCase().replace(/_/g,' ') + ' → '}
      {review?.label || verdict.verdict}</p>
    {limit?.context?.filter(n => n.option === 'Proposal' && n.purpose === 'excluded' && n.reason)
      .map((n,i) => <p key={i}>Excluded for {proposal} · {n.reason}</p>)}
    {!alternative && !pilot && review?.outcome === 'NOT_JUSTIFIED' && <p>No option qualifies.</p>}
    {alternative && <p>Selected alternative · {alternative}</p>}
    {changedChecks.map(f => <p key={f.target_id}>Proposal check · {f.label} · {f.before || 'New'} → {f.after || 'Removed'}</p>)}
    {review?.investigation && <p>{review.investigation.summary}</p>}
    <p className="text-xs text-slate-400">Hypothetical · {scenario_id} · based on v{change.version} · {change.run_id}</p>
    <p className="text-indigo-200">{change.kind} · {scenario.original_label} → {limit?.label || change.proposed}
      {change.kind === 'workload' && ' ' + change.units}</p>
    <p className="text-sm">Simulated change · {change.original} → {change.proposed} {change.units}.
      {change.kind === 'workload' && ' A different workload needs a new measurement. No performance is predicted.'}</p>
    {limit && <p className="text-sm">The proposal’s revised check is {limit.status.toLowerCase()}.
      {sameClaim && <> The separate claim “{sameClaim.label}” still uses the original threshold.
        Its status is {sameClaim.status.toLowerCase()}.</>}</p>}
    <div className="grid gap-3 text-sm sm:grid-cols-2">
      <div className="rounded-xl bg-slate-950 p-4"><strong>Baseline · {baseline.replace(/_/g,' ')}</strong><p className="mt-2">{baseline_reason}</p></div>
      <div className="rounded-xl bg-indigo-950 p-4"><strong>Scenario · {review?.label || verdict.verdict}</strong><p className="mt-2">{verdict.summary_verdict_rationale}</p></div>
    </div>
    {review?.impact && <ImpactSummary review={review}/>}
    <h4 className="font-semibold">Remaining uncertainty</h4>
    {verdict.missing_information.length ? verdict.missing_information.map((gap,i) => <p className="text-sm text-amber-200" key={i}>{gap}</p>) :
      <p className="text-sm">No unresolved measurement gaps reported.</p>}
    {review?.obligations?.map(a => <p key={a.assumption_id} className="text-sm text-slate-300">
      {a.statement} · {a.status} · {a.reason} {a.citation && <button className="underline"
        onClick={() => setSource({id:a.citation!.evidence_id, line:a.citation!.line, snapshot:a.citation!.snapshot})}>Open line {a.citation.line}</button>}
    </p>)}
    {!review?.obligations && input.assumptions.map((a,i) => <p key={i} className="text-sm text-slate-300">Assumption to verify · {a.statement}</p>)}
    <details><summary className="cursor-pointer text-sm text-indigo-200">Hypothetical report</summary>
      <pre className="my-3 max-h-96 overflow-auto whitespace-pre-wrap text-xs">{result.report.markdown_content}</pre>
    </details>
    <DecisionGraphViewer graph={result.graph_data} review={review} selected={selected}
      onSelect={id => {select(id); setSource(undefined);}}
      onEvidence={(id,line,snapshot) => setSource({id,line,snapshot})} onVerdict={() => document.getElementById('scenario-heading')?.focus()}/>
    {source && !excerpt && <p role="alert">This source version is unavailable in the scenario.</p>}
    {excerpt && <Excerpt item={excerpt} focus={source}/>}
  </section>;
}

export function WhatIfSandbox({trial, archived, onAdopt}: {trial: Trial; archived: boolean; onAdopt: () => void}) {
  const {case_id: id, run_id: run, version} = trial;
  const [list, setList] = useState<ScenarioList>();
  const [key, setKey] = useState('');
  const [value, setValue] = useState('');
  const [confirmed, confirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [scenario, show] = useState<Scenario>();
  const target = list?.targets.find(t => t.target_id === key);
  useEffect(() => {
    let open = true;
    apiClient.scenarios(id, run).then(items => {
      if (!open) return;
      setList(items);
      const review = trial.snapshot.verdict?.review;
      const checks = review?.checks || [];
      const relevant = [
        review?.challenge?.target,
        review?.obligations?.find(o => o.blocking)?.assumption_id,
        checks.find(c => c.hard && c.status === 'UNSATISFIED')?.target_id,
        checks.some(c => c.context?.some(n => n.purpose === 'excluded' && /workload|RPS/i.test(n.reason || '')))
          ? items.targets.find(t => t.kind === 'workload')?.target_id : undefined,
        checks.find(c => c.hard)?.target_id,
      ];
      const first = relevant.map(key => items.targets.find(t => t.target_id === key)).find(Boolean) || items.targets[0];
      setKey(first?.target_id || '');
      setValue(first?.kind === 'evidence' ? 'unavailable' : '');
    })
      .catch(() => {if (open) setMessage('Unable to load scenarios. Refresh the case.');});
    return () => {open = false;};
  }, [id, run, trial]);
  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setMessage('');
    try { await action(); }
    catch (error: any) {
      const detail = error.response?.data?.detail;
      setMessage(typeof detail === 'string' ? detail : 'Could not complete the request. Check the saved trial and value.');
    } finally { setBusy(false); }
  }
  return <div className="min-w-0 space-y-4">
    <div className="space-y-3 rounded-2xl border border-slate-700 bg-slate-900 p-5">
      <h2 className="text-xl font-semibold">What would change the recommendation?</h2>
      <p className="break-words text-sm text-slate-300">Reviewed baseline · v{version} · {run}. Each scenario starts from this trial. Your decision stays intact.</p>
      {archived ? <p>Saved scenarios · read only</p> : list && <fieldset className="space-y-3 text-sm" disabled={busy}>
        <label className="block">Change one input
          <select className={inputStyle} value={key} onChange={e => {
            const item = list.targets.find(t => t.target_id === e.target.value);
            setKey(e.target.value); setValue(item?.kind === 'evidence' ? 'unavailable' : ''); confirm(false); show(undefined); setMessage('');
          }}>
            <option value="">Select a reviewed target</option>
            {list.targets.map(t => <option key={t.target_id} value={t.target_id}>{t.kind} · {t.label} · {t.target_id}</option>)}
          </select>
        </label>
        <p className="text-xs text-slate-400">Choose a measured limit, numeric workload in RPS, assumption or approved excerpt. Add missing inputs in the draft and review it first.</p>
        {target && <>
          <p className="break-words text-indigo-200">Original · {target.original} ({target.units})</p>
          {target.kind === 'requirement' && <p>Only the chosen limit changes. Claims and recorded measurements keep their original values.</p>}
          {target.kind !== 'evidence' && <label className="block">Proposed value · {target.units}
            <input className={inputStyle} value={value} maxLength={4000} onChange={e => {setValue(e.target.value); confirm(false); show(undefined);}}/>
          </label>}
          <label className="flex items-start gap-2 break-words"><input type="checkbox" checked={confirmed} onChange={e => confirm(e.target.checked)}/>
            <span>Confirm {target.original} → {value || '…'} ({target.units}) for this scenario only.
               This scenario runs locally without model advice.</span>
          </label>
          <button className={actionStyle} disabled={!confirmed || !value.trim() || value.trim() === target.original}
            onClick={() => perform(async () => {
              const {kind, original, units, target_id} = target;
              const saved = await apiClient.runWhatIf(id, {run_id:run, version, kind, original, units, target_id, proposed:value, confirmed, allow_live:false});
              show(saved); confirm(false);
              setList({...list, scenarios:[saved, ...list.scenarios]});
            })}>Run scenario</button>
        </>}
      </fieldset>}
      {list && <div className="flex flex-wrap gap-2">
        {list.scenarios.map(s => <button key={s.scenario_id} disabled={busy}
          className="max-w-full break-words rounded-lg border border-slate-600 px-3 py-2 text-left text-xs hover:border-indigo-400"
          onClick={() => perform(async () => {show(await apiClient.scenario(id,run,s.scenario_id)); setKey(''); confirm(false);})}>
          Open {s.change.kind} · {s.change.original} → {s.change.proposed} ({s.change.units}) · {s.scenario_id}</button>)}
        {archived && !list.scenarios.length && <p>No saved scenarios for this trial.</p>}
      </div>}
      {busy && <p role="status">Working on the scenario…</p>}
      {message && <p role="alert" className="text-amber-200">{message}</p>}
    </div>
    {scenario && <>
      <Comparison key={scenario.scenario_id} scenario={scenario}/>
      {!archived && <p className="text-sm text-slate-300">Adoption creates a new draft from this reviewed trial. Confirm the draft and evidence again before running it.</p>}
      {!archived && <button className={actionStyle} disabled={busy} onClick={() => perform(async () => {
        await apiClient.adopt(id, run, scenario.scenario_id); onAdopt();
      })}>Adopt as a new draft</button>}
    </>}
  </div>;
}
