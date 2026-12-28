import React, { useEffect, useRef, useState } from 'react';
import { CaseResponse, DecisionCaseData, DraftInput, ProviderScope } from '../types';
import { ObservationReview, Edits } from './ObservationReview';
import { apiClient } from '../api/client';

export const inputStyle = 'mt-1.5 block w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2.5 text-sm text-slate-100 focus:border-indigo-400 focus:outline-none';
export const actionStyle = 'rounded-lg bg-indigo-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-indigo-500 disabled:opacity-50';

const labels = {
  problem: 'Problem or symptom', proposed_decision: 'Proposed change',
  workload: 'Workload', target_metric: 'Target metric and value',
  current_system: 'Current system', alternatives: 'Alternatives', title: 'Decision title', units: 'Units',
  context: 'Context', hard_requirements: 'Hard requirements',
  requirements: 'Soft requirements', constraints: 'Constraints', assumptions: 'Assumptions',
  known_gaps: 'Known gaps', claims: 'Claims to check',
};
type Key = keyof typeof labels;
const lists = new Set<Key>(['requirements', 'hard_requirements', 'constraints', 'assumptions', 'alternatives', 'known_gaps', 'claims']);
export type FormState = Partial<Record<Key, string>>;
export const splitLines = (value = '') => value.split('\n').map(s => s.trim()).filter(Boolean);
export function toDraft(form: FormState): DraftInput {
  return Object.fromEntries((Object.keys(labels) as Key[]).map(k =>
    [k, lists.has(k) ? splitLines(form[k]) : form[k]?.trim() || null]));
}
function fromDraft(d: DecisionCaseData): FormState {
  return {
    title: d.title, current_system: d.current_system, problem: d.problem, proposed_decision: d.proposed_decision,
    target_metric: d.target_metric, units: d.units, workload: d.workload, context: d.context,
    hard_requirements: d.requirements.filter(r => r.is_critical).map(r => r.description).join('\n'),
    requirements: d.requirements.filter(r => !r.is_critical).map(r => r.description).join('\n'),
    constraints: d.constraints.map(c => c.description).join('\n'),
    assumptions: '',
    alternatives: d.alternatives.map(a => a.title).join('\n'),
    known_gaps: d.known_gaps?.join('\n'), claims: d.claims.map(c => c.statement).join('\n'),
  };
}

export function DraftFields({ form, change, inferred = [], compact = false, adding = false }: {
  compact?: boolean; adding?: boolean;
  form: FormState; change: (data: FormState) => void; inferred?: string[];
}) {
  return <div className="grid gap-4 sm:grid-cols-2">
    {(Object.keys(labels) as Key[]).map(key => {
      if (compact && !['problem','proposed_decision','workload','target_metric','current_system','alternatives','claims','hard_requirements'].includes(key)) return null;
      const required = key === 'problem' || key === 'proposed_decision';
      return <label key={key} className={'text-sm text-slate-300 ' + (key === 'claims' ? 'sm:col-span-2' : '')}>
        {adding && key === 'assumptions' ? 'New assumptions' : labels[key]}{required && ' *'}
        {inferred.includes(key) && <span className="ml-2 text-amber-300">Suggested · verify</span>}
        <textarea className={inputStyle} value={form[key] ?? ''} required={required}
          rows={lists.has(key) ? 3 : 2}
          placeholder={lists.has(key) ? 'One per line' : required ? 'Required' : 'Unknown if empty'}
          onChange={event => change({ ...form, [key]: event.target.value })} />
      </label>;
    })}
  </div>;
}

export function routeDescription(route = 'verified') {
  if (route === 'challenge') return 'One focused challenge per confirmation. No retries or fallback.';
  if (route !== 'verified') return 'Historical route. Confirm a fresh local review to continue.';
  return 'Local verification only. No model calls. The graph and What-If remain available.';
}

export function ProviderBanner({ scope }: {scope: ProviderScope}) {
  return <div className="rounded-xl border border-amber-400/30 bg-amber-500/5 px-4 py-3 text-sm text-amber-200 break-words">
    <strong>{scope.mode === 'DEMO' ? 'DEMO · Local checks and optional simulated advice' : 'LIVE provider configured'}</strong>
    <span className="ml-3">{scope.provider} / {scope.model} · {scope.destination}</span>
    <p className="mt-1 text-xs">Only confirmed decision fields and selected excerpts enter the review. The server stores drafts and history. Assigned reviewers see a summary and any evidence you explicitly share. Check any wording copied into the fields.</p>
  </div>;
}

type ProofEdit = {
  action?: 'confirm' | 'retire' | 'reopen' | 'proposal_only';
  reason?: string;
  evidence_id?: string;
  line?: number;
  statement?: string;
};

function TargetPreview({form, change}: {form:FormState; change:(form:FormState)=>void}) {
  const {target_metric, units, claims, hard_requirements, constraints} = form;
  const request = JSON.stringify(toDraft({target_metric, units, claims, hard_requirements, constraints}));
  const [preview, setPreview] = useState<{request:string; result?:Awaited<ReturnType<typeof apiClient.previewTarget>>}>();
  useEffect(() => {
    if (!target_metric?.trim()) return;
    let current = true;
    const timer = window.setTimeout(() => {
      apiClient.previewTarget(JSON.parse(request)).then(result => {
        if (current) setPreview({request, result});
      }).catch(() => {if (current) setPreview({request});});
    }, 200);
    return () => {current = false; window.clearTimeout(timer);};
  }, [request, target_metric]);
  if (!target_metric?.trim()) return null;
  if (preview?.request !== request) return <p>Checking target…</p>;
  const check = preview.result;
  if (!check) return <p className="text-amber-200">Target unresolved. Check the comparator, units and connection. Try p95 latency &lt; 175 ms.</p>;
  function add(key:'claims'|'hard_requirements') {
    if (check) change({...form, [key]:[...splitLines(form[key]), check.limit].join('\n')});
  }
  return <div className="flex flex-wrap items-center gap-3 text-indigo-200">
    <strong>{check.limit}</strong>
    {check.claim ? 'Matching claim' : <button type="button" className="underline" onClick={() => add('claims')}>Use this target as a claim</button>}
    {check.hard ? 'Mandatory limit' : <button type="button" className="underline" onClick={() => add('hard_requirements')}>Also require this limit</button>}
    {!check.claim && !check.hard && <span className="text-amber-200">No matching check yet. Edit the fields below or leave unresolved.</span>}
  </div>;
}

export function ReviewDraft({ item, scope, active, onConfirmed }: {
  active: boolean;
  item: CaseResponse; scope: ProviderScope; onConfirmed: () => void;
}) {
  const d = item.data;
  const [form, setForm] = useState(() => fromDraft(d));
  const [proof, setProof] = useState<Record<string, ProofEdit>>({});
  function updateProof(id: string, edit: ProofEdit) {
    setProof(previous => ({...previous, [id]: {...previous[id], ...edit}}));
  }
  const [included, setIncluded] = useState<string[]>(() => d.confirmed &&
    (Object.keys(scope) as (keyof ProviderScope)[]).every(k => d.provider_scope?.[k] === scope[k]) ? d.included_evidence_ids :
    scope.mode === 'DEMO' && d.included_evidence_ids?.length ? d.included_evidence_ids :
    []);
  const [links, setLinks] = useState<string[][]>(() => d.claims.map(c => c.source_evidence_ids ?? []));
  function updateForm(next: FormState) {
    const previous = splitLines(form.claims);
    const after = splitLines(next.claims);
    if (form.claims !== next.claims) {
      setLinks(after.map((text, i) => {
        const index = previous.indexOf(text);
        if (index >= 0) return links[index] ?? [];
        return previous.length === after.length && !after.includes(previous[i]) ? links[i] ?? [] : [];
      }));
    }
    setForm(next);
  }
  const [previewStatus, setPreviewStatus] = useState('');
  const [interpretation, setInterpretation] = useState<Edits>({readings:[],judgments:[],definitions:{}});
  const [priority, setPriority] = useState(d.comparison_priority || '');
  const [complexity, setComplexity] = useState(d.complexity_reason || '');

  const [reset, setReset] = useState(false);
  const version = useRef(item.version);
  useEffect(() => {
    if (version.current === item.version) return;
    version.current = item.version;

    if (d.confirmed) {
      setForm(fromDraft(d));
      setReset(false);
      setProof({});
      setLinks(d.claims.map(c => c.source_evidence_ids ?? []));
      setIncluded(d.included_evidence_ids);
    } else {
      const available = new Set(d.evidence.map(e => e.evidence_id));
      setIncluded(ids => ids.filter(id => available.has(id)));
      setLinks(prior => prior.map(ids => ids.filter(id => available.has(id))));
      // Retain edited wording but never transfer a proof decision onto a new snapshot.
      setProof(previous => Object.fromEntries(Object.entries(previous)
        .map(([key, edit]) => [key, {statement:edit.statement}])));
      setReset(true);
    }
    // New excerpts added while editing stay excluded until explicitly selected.
  }, [item.version, d]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const claims = splitLines(form.claims);

  const original = fromDraft(d);
  const changed = (Object.keys(labels) as Key[]).filter(k => (form[k] || '') !== (original[k] || ''));
  const selected = d.evidence.filter(e => included.includes(e.evidence_id));

  async function confirm(event: React.FormEvent) {
    event.preventDefault();
    if (selected.length && !previewStatus) return;
    setBusy(true);
    try {
      await apiClient.confirm(item.case_id, {
        version: item.version, included_evidence_ids: included,
        edits: {...toDraft(form), assumptions: [
          ...d.assumptions.map(a => proof[a.assumption_id]?.statement?.trim() || a.statement),
          ...splitLines(form.assumptions),
        ]},
        assumption_ids: [...d.assumptions.map(a => a.assumption_id), ...splitLines(form.assumptions).map(() => null)],
        dependency_reviews: d.assumptions.flatMap(({assumption_id}) => {
          const edit = proof[assumption_id];
          return edit?.action ? [{assumption_id, action: edit.action, reason: edit.reason,
            evidence_id: edit.evidence_id, line: edit.line}] : [];
        }),
        provider_scope: scope, allow_live: false, review_mode: 'verified',
        interpretation, comparison_priority: priority, complexity_reason: complexity,
        claim_sources: claims.map((_, i) => (links[i] ?? []).filter(id => included.includes(id))),
      });
      onConfirmed();
    } catch (err: any) {
      const detail = err.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Check the assumption, proof and scope fields.');
    } finally { setBusy(false); }
  }
  return <form className="space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-6" onSubmit={confirm}>

    <div>
      <h2 className="text-xl font-bold">Review the decision · Version {item.version}</h2>
      <section className="mt-3 space-y-2 rounded-xl border border-indigo-400/40 bg-indigo-950/60 p-4 text-sm [overflow-wrap:anywhere]">
        <p role="status" className="font-semibold">1 · Select sources ({selected.length} of {d.evidence.length} excerpts) → 2 · Confirm inputs → 3 · Review decision</p>
        {!selected.length && <p className="text-amber-200">No sources selected. Continue only to review gaps. Approval needs evidence.</p>}
        {(reset || (!d.confirmed && d.evidence.some(e => e.metadata?.replaces))) &&
          <p role="alert">Sources changed. Check new excerpts, claim links and dependency decisions again. Replacements need fresh selection.</p>}
        <div className="flex flex-wrap gap-4">
          <button className="underline" type="button" onClick={() => document.getElementById('source-step')?.focus()}>Review source selection</button>
          <button className="underline" type="button" onClick={() => document.getElementById('confirm-step')?.focus()}>Check edits and confirm</button>
        </div>
        {d.title === 'Guided review · Redis or index' && <p>Try baseline.txt (current speed), redis.txt (low load) and operations.txt (effort). Then add index-speed.txt and index-freshness.txt, or choose all five individually now.</p>}
        <p>{form.current_system || 'Unknown baseline'} → {form.proposed_decision} · {form.workload || 'Unknown load'} · Alternatives · {form.alternatives || 'None'}</p>
        <p>Mandatory · {[...splitLines(form.hard_requirements), ...splitLines(form.constraints)].join(' · ') || 'None'}</p>
        <p>Claims · {claims.join(' · ') || 'None. Add a measurable claim to resolve this review.'}</p>
        {active && <TargetPreview form={form} change={updateForm}/>}
        {form.known_gaps && <p className="text-amber-200">Unresolved · {splitLines(form.known_gaps).join(' · ')}</p>}
        {claims.some((_, i) => !links[i]?.some(id => included.includes(id))) &&
          <p>Without direct links · {claims.filter((_, i) => !links[i]?.some(id => included.includes(id))).join(' · ')}. Selected excerpts can still be checked.</p>}
        <p>{d.confirmed ? 'Previously confirmed' : 'Supplied'} fields are editable. Check suggestions or clear them. Only approved evidence can verify a claim.</p>
      </section>
      {d.raw_text && <details className="mt-3 text-sm text-indigo-300">
        <summary className="cursor-pointer">Original narrative · saved with this draft</summary>
        <pre className="mt-3 whitespace-pre-wrap break-words text-slate-300">{d.raw_text}</pre>
      </details>}
    </div>
    <ProviderBanner scope={scope}/>
    <h3 id="source-step" tabIndex={-1} className="scroll-mt-24 font-semibold">Source selection · add files in Evidence & Documents</h3>
    {d.evidence.map(e => <details id={'source-' + e.evidence_id} key={e.evidence_id} open={!included.includes(e.evidence_id)} className="rounded-lg border border-slate-700 p-3">
      <summary className="cursor-pointer break-words text-sm">{included.includes(e.evidence_id) ? 'Included' : 'Excluded'} · {e.source_reference} · {e.metadata?.revision || e.metadata?.source_id?.slice(-8)} {e.metadata?.workload && ' · ' + e.metadata.workload}</summary>
      <label className="mt-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={included.includes(e.evidence_id)}
        onChange={ev => {
          if (!ev.target.checked) setLinks(old => old.map(ids => ids.filter(id => id !== e.evidence_id)));
          setIncluded(ev.target.checked ? [...included, e.evidence_id] : included.filter(id => id !== e.evidence_id));
        }}/>Include this excerpt</label>
      <p className="my-2 text-xs text-slate-400">{e.provenance_reason}</p>
      <p className="text-sm text-indigo-200">{e.metadata?.replaces ? 'Replacement · review this version again' :
        e.metadata?.observations?.length ? 'Previously reviewed · confirm readings again for a new version' :
        'Check the source and conditions before including it'}</p>
      {e.metadata?.observations?.map((r:{line:number; metric:string; raw:string; option:string},i:number) =>
        <p key={i} className="text-xs text-slate-400">Previous choice · line {r.line} · {r.option} · {r.metric} · {r.raw}</p>)}
      {e.metadata?.limitations?.map((note: string) => <p key={note} className="text-xs text-amber-300">{note}</p>)}
      <pre className="mt-3 max-h-52 overflow-auto whitespace-pre-wrap break-words text-xs">{e.content}</pre>
    </details>)}
    {!selected.length && <p className="text-sm text-amber-300">Without a selected source, the result will be insufficient evidence.</p>}

    <details className="rounded-lg border border-indigo-400/30 p-4 text-sm text-slate-300">
      <summary className="cursor-pointer font-medium text-indigo-200">How the court checks a limit</summary>
      <p className="mt-3">Use one limit per line. For example, enter <code>Cost &lt;= 10</code> as a hard requirement and add <code>Cost = 11</code> as evidence. This blocks approval.</p>
      <p className="mt-3">For <code>p95 latency &lt;= 200 ms</code>, add a measurement with the same workload, units and percentile. Link it to the claim below. On separate lines, enter <code>Current | p95 latency = 250 ms</code> and <code>p95 latency = 180 ms</code>.</p>
      <p className="mt-3">For rollback time or recovery time use s, min or h. For weekly deployment counts use Deployments per week ≥ 3. Define a custom count such as Manual interventions per release ≤ 2 and confirm its scope below. This bounded check also covers cost (including explicit support or transfer scope), latency, staleness, age, replica lag, throughput, restart survival, duplicate charges, prior reader failures and operational steps. Use whole numbers for incident counts. For immediate freshness, use <code>Staleness &lt;= 0 ms</code> with a dated measurement, workload, environment, time window and test method. Label alternative readings with their exact option name followed by a vertical bar. Unmatched text stays unverified.</p>
    </details>

    <p className="text-sm text-slate-300">Unresolved assumptions and gaps block approval.
      For a nonblocking note, use “Informational: note because reason”. For a support charge,
      specify “Monthly cost including support &lt;= $10” or “Monthly cost excluding support &lt;= $10”.</p>
    <DraftFields form={form} change={updateForm} inferred={d.inferred_fields} adding={!!d.assumptions.length}/>
    {(active || !!interpretation.readings.length || !!interpretation.judgments.length) && <ObservationReview key={item.version} item={item} draft={toDraft(form)} included={included} onChange={setInterpretation} onStatus={setPreviewStatus}/>}
    {(!form.workload?.trim() || (!form.target_metric?.trim() && !claims.length)) &&
      <p className="text-sm text-amber-300">If performance determines this choice, specify the target and workload. You can continue with these unknown.</p>}
    {!!d.assumptions.length && <section className="space-y-3">
      <h3 className="font-semibold">Decision dependencies</h3>
      <p className="text-sm text-slate-300">Existing assumptions stay with the case. A full audit can support an exact statement.
        For other wording, link a verified line and explain who or what it covers. Retiring a dependency requires a change of scope.</p>
      {d.assumptions.map(a => {
        const id = a.assumption_id;
        const edit = proof[id] || {};
        const source = selected.find(e => e.evidence_id === edit.evidence_id);
        return <fieldset key={id} className="space-y-3 rounded-lg border border-slate-700 p-4 text-sm">
          <legend className="text-xs text-indigo-200">{id}</legend>
          <label className="block">Dependency statement
            <input className={inputStyle} required pattern=".*\S.*" value={edit.statement ?? a.statement}
              onChange={e => updateProof(id, {statement: e.target.value})}/>
          </label>
          {a.decision && <p className="text-slate-300">Last review · v{a.decision.version} · {a.decision.reason}</p>}
          <label className="block">Evidence decision
            <select className={inputStyle} value={edit.action ?? ''}
              onChange={e => updateProof(id, {action: (e.target.value || undefined) as ProofEdit['action'],
                evidence_id: undefined, line: undefined, reason: ''})}>
              <option value="">Recheck existing evidence</option>
              <option value="confirm">Confirm a source line</option>
              <option value="reopen">Reopen for fresh proof</option>
              <option value="proposal_only">Limit this blocker to the proposal</option>
              <option value="retire">Retire after changing scope</option>
            </select>
          </label>
          {edit.action === 'confirm' && <>
            <label className="block">Approved excerpt
              <select aria-label="Approved excerpt" required className={inputStyle} value={source?.evidence_id ?? ''}
                onChange={e => updateProof(id, {evidence_id: e.target.value, line: undefined})}>
                <option value="">Choose an included excerpt</option>
                {selected.map(e => <option key={e.evidence_id} value={e.evidence_id}>{e.source_reference}</option>)}
              </select>
            </label>
            {source && <label className="block">Supporting line
              <select aria-label="Supporting line" required className={inputStyle} value={edit.line ?? ''}
                onChange={e => updateProof(id, {line: Number(e.target.value) || undefined})}>
                <option value="">Choose the exact line</option>
                {source.content.split(/\r?\n/).map((text, index) => {
                  const line = (source.metadata.line_start || 1) + index;
                  return text.trim() && <option key={line} value={line}>{line} · {text.slice(0, 110)}</option>;
                })}
              </select>
            </label>}
          </>}
          {(edit.action === 'confirm' || edit.action === 'retire' || edit.action === 'proposal_only') && <label className="block">
            {edit.action === 'confirm' ? 'Why this line covers the whole dependency' :
              edit.action === 'proposal_only' ? 'Why the alternatives are independent of this blocker' :
              'Why the new scope no longer depends on this'}
            <textarea className={inputStyle} required minLength={10} maxLength={500} value={edit.reason ?? ''}
              onChange={e => updateProof(id, {reason: e.target.value})}/>
          </label>}
        </fieldset>;
      })}
    </section>}
    {claims.map((text, i) => <div key={i} id={'claim-input-' + d.claims[i]?.claim_id} tabIndex={-1} className="space-y-2 rounded-lg bg-slate-950 p-4 text-sm">
      <div className="text-xs uppercase text-indigo-300">{d.claims[i]?.origin || 'supplied'} {d.claims[i]?.source_line && ' · narrative line ' + d.claims[i].source_line}</div>
      <p>{text}</p>
      {/percentile (response time|latency)|milliseconds?/i.test(text) && <p className="text-amber-200">
        Confirm interpretation · {text.replace(/^(?:keep (?:the )?)?(\d{2})th percentile (?:response time|latency)\b/i, 'p$1 latency').replace(/\bmilliseconds?\b/gi, 'ms')}
      </p>}
      {d.claims[i]?.original_statement && d.claims[i].original_statement !== text &&
        <p className="text-xs text-slate-400">Original wording · {d.claims[i].original_statement}</p>}
      {!!selected.length && <label className="block text-slate-400">Source excerpts for this claim · select any that apply
        <select className={inputStyle} multiple value={links[i] ?? []} onChange={event => {
          const next = [...links];
          next[i] = Array.from(event.target.selectedOptions, o => o.value);
          setLinks(next);
        }}>{selected.map(e => <option key={e.evidence_id} value={e.evidence_id}>{e.source_reference} · {e.content.slice(0, 80)}</option>)}</select>
      </label>}
      {selected.filter(e => links[i]?.includes(e.evidence_id)).map(e => <button type="button" key={e.evidence_id}
        className="block text-left text-amber-200 underline" onClick={() => {
          setLinks(old => old.map((ids,j) => j === i ? ids.filter(id => id !== e.evidence_id) : ids));
        }}>Remove incorrect link · {e.source_reference}</button>)}
      {!!selected.length && <p className="text-xs text-slate-400">Removing a link keeps the excerpt searchable. Uncheck the excerpt above to exclude it from the new version.</p>}
    </div>)}
    <details className="rounded-lg border border-slate-700 p-4 text-sm">
      <summary className="cursor-pointer text-indigo-200">Comparison priorities and added complexity</summary>
      <label className="mt-3 block">When eligible options trade off, prefer
        <select value={priority} className={inputStyle} onChange={e => {setPriority(e.target.value);}}>
          <option value="">Show trade-offs without choosing</option>
          <option value="latency">Latency</option><option value="cost">Cost</option>
          <option value="operational steps">Operational steps</option>
        </select>
      </label>
      <label className="mt-3 block">Additional burden that requires a simpler comparison
        <input className={inputStyle} value={complexity} maxLength={240} placeholder="Optional · e.g. on-call support"
          onChange={e => {setComplexity(e.target.value);}}/>
      </label>
    </details>
    <p tabIndex={-1} id="confirm-step" className="scroll-mt-24 text-sm text-slate-300">Changes since opening this version · {[
      ...(interpretation.readings.length ? [interpretation.readings.length + ' confirmed readings'] : []),
      ...(interpretation.judgments.length ? [interpretation.judgments.length + ' reviewer judgments'] : []),
      ...changed.map(k => labels[k]), ...Object.keys(proof).map(id => 'Dependency ' + id),
      ...(priority !== (d.comparison_priority || '') || complexity !== (d.complexity_reason || '') ? ['Comparison'] : []),
      ...(JSON.stringify(included) !== JSON.stringify(d.included_evidence_ids) ? ['Included evidence'] : []),
      ...(JSON.stringify(links) !== JSON.stringify(d.claims.map(c => c.source_evidence_ids ?? [])) ? ['Claim links'] : []),
    ].join(' · ') || 'No edits'}</p>
    <p role="status" className="text-sm text-indigo-200">{routeDescription()} After the review you can challenge one open dependency or reasoning claim.</p>
    {error && <p role="alert" className="text-rose-300">{String(error)}</p>}
    {!selected.length && <p className="text-amber-200">Confirming with zero sources will leave proof unresolved.</p>}
    {!!selected.length && <p role="status">{previewStatus || 'Check the measurement preview before confirming.'}
      <button type="button" className="ml-2 underline" onClick={() => document.getElementById('reading-review')?.focus()}>Review measurements</button>
    </p>}
    <button disabled={busy || (!!selected.length && !previewStatus)} className={actionStyle}>{busy ? 'Saving…' : 'Confirm inputs'}</button>
  </form>;
}
